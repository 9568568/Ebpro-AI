"""Offline checkpoint replay. The editor port supplies a native list and a separate archive."""
from contextlib import nullcontext
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile

from core import ebpro_canvas_reader as reader
from core.canvas_changes import ChangeConflict
from core.ebpro_executor import EBProExecutor
from core.layout_checkpoint import LayoutCheckpoint, LayoutStopped, inspect_checkpoint
from core.local_selection import PLAIN, header_size, local_export, selection
from core.plc_driver_registry import checked_profiles
from core.plc_profile import match


def entries_of(raw):
    return [(w["type_id"], w["x"], w["y"], w["x"]+w["width"]-1, w["y"]+w["height"]-1)
            for w in reader.parse_clipboard_objects(raw)["widgets"]]


class CheckpointTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.ex = EBProExecutor()
        self.ex.asset_inbox = Path(folder.name)
        self.page = dict(project="Bench.emtp", window_no=10, window_name="Demo")
        self.scope = "same"
        self.entries, self.raw = [], b""
        main = Mock(NativeWindowHandle=None, Name="EasyBuilder Pro : Bench.emtp - [10 - Demo]")
        def native(ex, editor, operation, number):
            self.assertIs(ex, self.ex)
            self.assertIs(editor, main)
            self.assertEqual(number, 10)
            return {reader.enumerate_canvas_native:self.entries, reader.read_canvas_native:self.raw}[operation]
        for name, fn in (
                ("_editor", lambda _: nullcontext((None, main))),
                ("_object_scope", lambda *_: self.scope),
                ("_window_context", lambda *_, **kw: self.page.copy()),
                ("_native_or_unavailable", native)):
            handle = patch.object(reader, name, fn)
            handle.start()
            self.addCleanup(handle.stop)
        self.widgets = [self.ex._validate_widget(w) for w in [
            dict(type="rectangle", x=0, y=0, width=800, height=450),
            dict(type="text", x=40, y=10, width=120, height=36, label="TempPV"),
            dict(type="numeric", x=70, y=55, width=144, height=39, address="LW-12",
                 blob_properties={"data_format":"32-bit Float", "input_enabled":False}),
            dict(type="bit_switch", x=70, y=120, width=130, height=42, address="LB-23",
                 mode="复归型", blob_properties={}),
            dict(type="function_key", x=50, y=245, width=95, height=50, mode="切换基本窗口",
                 blob_properties={"window_no":12}),
            dict(type="line", x=1, y=400, width=500, height=1),
            dict(type="date_time", x=50, y=330, width=180, height=38),
        ]]

    def checkpoint(self, resume=False, key="Test_10"):
        return LayoutCheckpoint(self.ex, self.widgets, 10, key, resume)

    def test_prepared_target_rechecked_before_creating_a_checkpoint(self):
        from core.canvas_changes import digest
        before = digest([self.page, self.scope])
        self.scope = "other"
        with self.assertRaisesRegex(ChangeConflict, "预检后"):
            LayoutCheckpoint(self.ex, self.widgets, 10, "Demo_10", expected_scope=before)
        self.assertFalse((self.ex.asset_inbox / "_layout_checkpoints").exists())

    def progress_port(self, count):
        from tests.test_local_lamp_batch import LocalLampBatchTests, points

        port = LocalLampBatchTests()
        self.addCleanup(port.doCleanups)
        port.setUp()
        port.executor.asset_inbox = self.ex.asset_inbox
        self.ex = port.executor
        self.widgets = points(count)

        def paste(pid, path, blobs, **options):
            added = sum(struct.unpack_from("<H", data, 101)[0] for data in blobs)
            self.simulate(len(self.entries) + added)
            return dict(pasted=len(blobs), active_window=10)

        port.send.side_effect = paste
        port.read.side_effect = lambda *args: self.raw
        port.geometry.side_effect = lambda *args: self.entries[:]
        return port

    def place_with_progress(self, callback, *, resume=False):
        return self.ex.place_widgets(self.widgets, lambda _: None, window_no=10,
                                     checkpoint_id="Test_10", resume=resume, checkpoint_progress=callback)

    def test_progress_requires_a_checkpoint_and_callable(self):
        with self.assertRaisesRegex(ValueError, "checkpoint_id"):
            self.ex.place_widgets(self.widgets, window_no=10, checkpoint_progress=Mock())
        with self.assertRaisesRegex(TypeError, "checkpoint_progress"):
            self.place_with_progress(False)
        self.assertFalse((self.ex.asset_inbox / "_layout_checkpoints").exists())

    def test_stop_before_first_paste_preserves_a_zero_checkpoint(self):
        port = self.progress_port(41)
        with self.assertRaises(LayoutStopped) as error:
            self.place_with_progress(Mock(side_effect=LayoutStopped(0, 41)))
        self.assertEqual((error.exception.confirmed_count, error.exception.total_count), (0, 41))
        port.send.assert_not_called()
        self.assertEqual(self.query()["recorded_count"], 0)

    def test_stop_after_first_local_group_resume_absolute_progress_and_finish_race(self):
        port = self.progress_port(81)
        seen = []
        def progress(confirmed, total):
            data = (self.ex.asset_inbox / "_layout_checkpoints" / "layout-Test_10.json").read_bytes()
            self.assertEqual(json.loads(data)["confirmed"], confirmed)
            seen.append((confirmed, total))
            if len(seen) == 2 or confirmed == total:
                raise LayoutStopped(confirmed, total)

        with self.assertRaises(LayoutStopped) as error:
            self.place_with_progress(progress)
        self.assertEqual((error.exception.confirmed_count, error.exception.total_count), (40, 81))
        self.assertEqual(seen, [(0, 81), (40, 81)])
        self.assertIsNone(self.ex._batch_main_win)
        self.assertFalse(self.ex.is_busy)
        port.send.assert_called_once()
        r = self.place_with_progress(progress, resume=True)
        self.assertEqual(r["checkpoint"]["resumed_count"], 40)
        self.assertEqual(r["count"], 81)
        self.assertEqual(seen[2:], [(40, 81), (80, 81), (81, 81)])
        self.assertEqual(self.place_with_progress(progress, resume=True)["checkpoint"]["resumed_count"], 81)
        self.assertEqual(seen[5:], [(81, 81)])
        self.assertEqual(port.send.call_count, 3)

    def test_multi_selection_progress_requires_each_group_to_pass_readback(self):
        port = self.progress_port(81)
        seen = []
        port.read.side_effect = lambda *args: b"" if len(self.entries) > 40 else self.raw
        with self.assertRaisesRegex(RuntimeError, "未确认"):
            self.place_with_progress(lambda *args: seen.append(args))
        self.assertEqual(seen, [(0, 81), (40, 81)])
        self.assertEqual(len(self.entries), 80)
        self.assertEqual(self.query()["recorded_count"], 40)

    def test_progress_reports_each_local_selection_even_with_one_remaining_widget(self):
        self.progress_port(81)
        seen = []
        r = self.place_with_progress(lambda *args: seen.append(args))
        self.assertEqual(seen, [(0, 81), (40, 81), (80, 81), (81, 81)])
        self.assertEqual((r["local_selection_count"], r["local_selection_batches"]), (81, 3))
        self.assertEqual(self.query()["state"], "verified")

    def test_unselected_editor_cannot_switch_projects_between_native_groups(self):
        port = self.progress_port(41)
        self.assertIsNone(self.ex.requested_instance)

        def progress(count, total):
            if count == 40:
                self.page["project"] = "OtherBench.emtp"

        with (patch("core.local_part_batch.prepare_runs", return_value={}),
              self.assertRaisesRegex(ChangeConflict, "断点")):
            self.place_with_progress(progress)
        self.assertEqual(port.send.call_count, 1)
        self.assertEqual(self.ex.paste_index, 40)
        self.page["project"] = "Bench.emtp"
        self.assertEqual(self.query()["confirmed_count"], 40)

    def test_checkpoint_rechecks_mdi_after_native_preparation_without_exporting_again(self):
        from core import layout_checkpoint
        port = self.progress_port(2)
        with (patch("core.local_part_batch.prepare_runs", return_value={}),
              patch("core.ebpro_executor.ensure_editor_paste_cache", side_effect=lambda _: setattr(self, "scope", "new-mdi")),
              patch.object(layout_checkpoint, "_capture", wraps=layout_checkpoint._capture) as capture,
              self.assertRaisesRegex(ChangeConflict, "断点")):
            self.place_with_progress(None)
        port.send.assert_not_called()
        capture.assert_called_once()

    def test_local_selection_cannot_adopt_another_page_after_initial_checkpoint(self):
        port = self.progress_port(2)
        with self.assertRaisesRegex(ChangeConflict, "断点"):
            self.place_with_progress(lambda *_: self.page.update(window_no=11))
        port.send.assert_not_called()

    def test_checkpoint_rejects_switched_page_before_next_dialog(self):
        port = self.progress_port(2)

        def edit(widget, **kw):
            self.simulate(1)
            return True

        def progress(count, total):
            if count:
                self.page.update(window_no=11)

        with (patch("core.local_part_batch.prepare_runs", return_value={}),
              patch("core.ebpro_native_bridge.switch_window_native") as switch,
              patch.object(self.ex, "_extract_native_clipboard_blob", return_value=None),
              patch.object(self.ex, "_activate"), patch.object(self.ex, "_focus_canvas"),
              patch.object(self.ex, "place_single_widget", side_effect=edit) as single,
              self.assertRaisesRegex(ChangeConflict, "断点")):
            self.place_with_progress(progress)
        switch.assert_not_called()
        single.assert_called_once()
        port.send.assert_not_called()

    def test_checkpoint_rechecks_dialog_target_after_clipboard_preparation(self):
        port = self.progress_port(1)
        target = Mock()
        with (patch("core.local_part_batch.prepare_runs", return_value={}),
              patch("core.ebpro_native_bridge.switch_window_native"),
              patch.object(self.ex, "_extract_native_clipboard_blob", return_value=None),
              patch.object(self.ex, "_activate"), patch.object(self.ex, "_focus_canvas"),
              patch.object(self.ex, "_blob_paste_target", return_value=target),
              patch.object(self.ex, "_paste_snapshot", return_value={"window_no": 10}),
              patch("core.ebpro_executor.write_clipboard_payloads", side_effect=lambda _: setattr(self, "scope", "new-mdi")),
              self.assertRaisesRegex(RuntimeError, "断点")):
            self.place_with_progress(None)
        target.SendKeys.assert_not_called()
        port.send.assert_not_called()
        self.assertEqual(self.ex.paste_index, 0)
        self.assertIsNone(self.ex._batch_checkpoint)

    def external_lamp_port(self):
        self.progress_port(1)
        self.widgets = [dict(type="bit_lamp", device="BenchFX", address="M-4",
                             x=20, y=20, width=144, height=39)]
        self.ex._main_window.return_value.WindowControl.return_value.Exists.return_value = False
        for handle in (patch.object(self.ex, "_activate"), patch.object(self.ex, "_focus_canvas"),
                       patch.object(self.ex, "_blob_paste_target"),
                       patch.object(self.ex, "_resolve_register_widgets", side_effect=lambda widgets: widgets),
                       patch("core.ebpro_native_bridge.switch_window_native", side_effect=AssertionError("switch"))):
            handle.start()
            self.addCleanup(handle.stop)

    def test_checkpoint_rechecks_external_view_before_paste_message(self):
        self.external_lamp_port()

        def switched(main):
            self.scope = "new-mdi"
            return {"window_no": 10, "hwnd": 42}

        with (patch.object(self.ex, "_paste_snapshot", return_value={"window_no": 10}),
              patch("core.ebpro_executor.write_clipboard_payloads"),
              patch("core.canvas_drop._active_view", side_effect=switched) as view,
              patch("win32gui.SendMessageTimeout") as send,
              self.assertRaisesRegex(RuntimeError, "断点")):
            self.place_with_progress(None)
        view.assert_called_once()
        send.assert_not_called()
        self.assertEqual(self.ex.paste_index, 0)

    def test_checkpoint_rechecks_after_selection_before_editing_external_properties(self):
        self.external_lamp_port()

        def selected(*args):
            self.page.update(project="OtherBench.emtp")
            return self.widgets[0], b""

        with (patch.object(self.ex, "_send_standard_paste", return_value=True),
              patch.object(self.ex, "_select_new_device_widget", side_effect=selected) as select,
              patch("core.ebpro_change_editor.ChangeEditor.edit_selected") as edit,
              self.assertRaisesRegex(RuntimeError, "断点")):
            self.place_with_progress(None)
        select.assert_called_once()
        edit.assert_not_called()
        self.assertIsNone(self.ex._batch_checkpoint)

    def test_stop_at_confirmed_dialog_boundary_keeps_address_ledger(self):
        port = self.progress_port(2)
        seen = []
        def progress(confirmed, total):
            seen.append((confirmed, total))
            if confirmed:
                self.ex._register_addresses.assert_called_once()
                raise LayoutStopped(confirmed, total)

        def edit(widget, **kw):
            self.assertEqual(seen, [(0, 2)])
            self.simulate(1)
            return True

        with (patch("core.local_part_batch.prepare_runs", return_value={}),
              patch("core.ebpro_native_bridge.switch_window_native"),
              patch.object(self.ex, "_extract_native_clipboard_blob", return_value=None),
              patch.object(self.ex, "_activate"), patch.object(self.ex, "_focus_canvas"),
              patch.object(self.ex, "place_single_widget", side_effect=edit) as single,
              self.assertRaises(LayoutStopped)):
            self.place_with_progress(progress)
        single.assert_called_once()
        port.send.assert_not_called()
        self.assertEqual(seen, [(0, 2), (1, 2)])
        self.assertEqual(self.query()["confirmed_count"], 1)

    def query(self, key="Test_10"):
        with (patch.object(LayoutCheckpoint, "_save", side_effect=AssertionError("checkpoint write")),
              patch.object(self.ex, "place_widgets", side_effect=AssertionError("unexpected paste")),
              patch.object(self.ex, "_resolve_register_widgets", side_effect=AssertionError("live settings"))):
            result = inspect_checkpoint(self.ex, self.widgets, 10, key)
        self.assertTrue(result["read_only"])
        self.assertEqual(result["checkpoint_id"], key)
        self.assertEqual(result["total_count"], len(self.widgets))
        return result

    def simulate(self, count, items=None):
        if not count:
            self.raw, self.entries = b"", []
            return
        blobs = [self.ex._prepare_payloads(w, absolute=True, stamp_clipboard_id=False)[0][1]
                 for w in (items or self.widgets)[:count]]
        self.entries = [(b[120], *struct.unpack_from("<4i", b, 24)) for b in blobs]
        payload = selection(blobs)
        self.raw = payload[:14] + struct.pack("<H", 10) + payload[16:]

    def test_resume_revalidates_only_original_request_and_recovers_after_restart(self):
        cp = self.checkpoint()
        self.simulate(2)
        cp.record(2)
        for private in ("Bench.emtp", "TempPV", "LB-23", "LW-12", str(self.ex.asset_inbox)):
            self.assertNotIn(private, cp.path.read_text("utf8"))
        self.scope = "reopened"
        self.raw = self.raw[:2] + bytes(4) + self.raw[6:]
        self.widgets[0] = dict(reversed(list(self.widgets[0].items())))
        cp = self.checkpoint(True)
        self.assertEqual(cp.confirmed, 2)
        self.simulate(7)
        cp.record(7)
        self.assertEqual(cp.summary(), dict(checkpoint_id="Test_10", confirmed_count=7,
                                          total_count=7, resumed_count=2, state="verified"))
        self.assertEqual(self.checkpoint(True).confirmed, 7)
        self.assertEqual(len(list(cp.path.parent.iterdir())), 1)

    def test_rest_retry_after_second_group_failure_never_replays_first_40(self):
        from fastapi.testclient import TestClient
        from server.api_mcp_server import create_app
        from tests.test_local_lamp_batch import LocalLampBatchTests, points

        port = LocalLampBatchTests()
        self.addCleanup(port.doCleanups)
        port.setUp()
        port.executor.asset_inbox = self.ex.asset_inbox
        self.ex = port.executor
        self.widgets = points(41)
        delivered = []

        def paste(pid, path, blobs, **options):
            count = sum(struct.unpack_from("<H", data, 101)[0] for data in blobs)
            if port.send.call_count == 2:
                raise RuntimeError("fixture stop")
            delivered.append(count)
            self.simulate(sum(delivered))
            return dict(pasted=len(blobs), active_window=10)

        port.send.side_effect = paste
        port.read.side_effect = lambda *args: self.raw
        request = dict(widgets=self.widgets, window_no=10, checkpoint_id="Partial")
        with TestClient(create_app(port.executor, "fixture"), headers={"X-API-Key":"fixture"}) as client:
            response = client.post("/api/generate", json=request)
            self.assertEqual(response.status_code, 503, response.text)
            self.assertEqual(delivered, [40], response.text)
            for resumed in (40, 41):
                response = client.post("/api/generate", json=dict(request, resume=True))
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["count"], 41)
                self.assertEqual(response.json()["checkpoint"]["resumed_count"], resumed)
                self.assertEqual(delivered, [40, 1])

    def test_missing_local_receipt_requires_exact_reencoding(self):
        cp = self.checkpoint()
        self.simulate(1)
        cp.record(1)
        self.simulate(4)
        self.raw = self.raw[:-1] + bytes([self.raw[-1] ^ 1])
        with self.assertRaises((RuntimeError, ChangeConflict)):
            self.checkpoint(True)
        self.assertEqual(json.loads(cp.path.read_bytes())["confirmed"], 1)
        self.simulate(4)
        self.assertEqual(self.checkpoint(True).confirmed, 4)
        self.assertEqual(json.loads(cp.path.read_bytes())["confirmed"], 4)

    def test_query_missing_checkpoint_never_creates_folder_or_adopts_existing_controls(self):
        self.ex.asset_inbox /= "empty"
        self.ex.paste_index = 14
        with patch("core.layout_checkpoint.Path.mkdir", side_effect=AssertionError("mkdir")):
            empty = self.query()
            self.simulate(1)
            conflict = self.query()
        self.assertEqual((empty["state"], empty["next_action"]), ("not_started", "generate"))
        self.assertEqual((empty["confirmed_count"], empty["remaining_count"]), (0, 7))
        self.assertEqual((conflict["state"], conflict["next_action"]), ("needs_review", "review"))
        self.assertEqual((conflict["observed_count"], conflict["reason_code"]), (1, "missing_checkpoint"))
        self.assertIsNone(conflict["confirmed_count"])
        self.assertFalse(self.ex.asset_inbox.exists())
        self.assertEqual(self.ex.paste_index, 14)

    def test_query_reports_verified_prefix_and_proven_pending_receipts_without_writing(self):
        cp = self.checkpoint()
        self.assertEqual(self.query()["next_action"], "resume")
        self.simulate(1)
        cp.record(1)
        first = cp.path.read_bytes()
        self.assertEqual(self.query()["recorded_count"], 1)
        self.simulate(4)
        result = self.query()
        self.assertEqual((result["state"], result["next_action"]), ("resumable", "resume"))
        self.assertEqual(result["reason_code"], "unrecorded_tail")
        self.assertEqual((result["recorded_count"], result["confirmed_count"], result["recovered_count"],
                          result["remaining_count"]), (1, 4, 3, 3))
        self.assertEqual(cp.path.read_bytes(), first)
        self.raw = self.raw[:-1] + bytes([self.raw[-1] ^ 1])
        blocked = self.query()
        self.assertEqual((blocked["state"], blocked["recorded_count"]), ("needs_review", 1))
        self.assertIsNone(blocked["confirmed_count"])
        self.assertIsNone(blocked["remaining_count"])
        with self.assertRaises((RuntimeError, ValueError)):
            self.checkpoint(True)
        self.assertEqual(cp.path.read_bytes(), first)

    def test_query_recovers_resized_styled_text_only_if_entire_body_matches(self):
        self.widgets = [dict(self.widgets[1], blob_properties={
            "font": "Arial", "font_size": 16, "italic": True, "align_in_box": True})]
        cp = self.checkpoint()
        resolved = dict(self.widgets[0], x=cp.positions[0][1], y=cp.positions[0][2], width=85, height=26,
                        blob_properties=dict(self.widgets[0]["blob_properties"], align_in_box=False))
        self.simulate(1, [resolved])
        result = self.query()
        self.assertEqual((result["next_action"], result["recovered_count"], result["remaining_count"]),
                         ("resume", 1, 0))
        self.assertEqual(json.loads(cp.path.read_bytes())["confirmed"], 0)
        self.simulate(1, [dict(resolved, blob_properties=dict(resolved["blob_properties"], italic=False))])
        self.assertEqual(self.query()["state"], "needs_review")
        self.simulate(1, [resolved])
        self.assertEqual(self.checkpoint(True).resumed, 1)
        self.assertEqual(self.query()["state"], "verified")

    def test_query_does_not_migrate_session_and_blocks_reordered_or_corrupt_state(self):
        cp = self.checkpoint()
        self.simulate(7)
        cp.record(7)
        original = cp.path.read_bytes()
        self.scope = "new"
        self.raw = self.raw[:10] + b"abcd" + self.raw[14:]
        result = self.query()
        self.assertEqual((result["state"], result["next_action"]), ("verified", "done"))
        self.assertEqual(cp.path.read_bytes(), original)
        self.widgets.reverse()
        bad = self.query()
        self.assertEqual(bad["reason_code"], "request_mismatch")
        self.assertIsNone(bad["recorded_count"])
        self.widgets.reverse()
        cp.path.write_bytes(b"{}")
        self.assertEqual(self.query()["reason_code"], "invalid_checkpoint")
        self.assertEqual(cp.path.read_bytes(), b"{}")

    def test_query_preserves_modal_and_omits_sensitive_diagnostics(self):
        from core.editor_windows import modal_blocked
        for error, code in [(modal_blocked(0, "BenchPrivate"), "modal_dialog"),
                            (RuntimeError("BenchPrivate 待处理的对话框"), "modal_dialog"),
                            (PermissionError("BenchPrivate"), "read_failed")]:
            with self.subTest(code=code), patch("core.layout_checkpoint._capture", side_effect=error):
                result = self.query()
                self.assertEqual((result["state"], result["reason_code"]), ("needs_review", code))
                self.assertEqual(result["next_action"], "review")
                self.assertNotIn("BenchPrivate", str(result))
                self.assertIsNone(result["observed_count"])

    def test_query_detects_concurrent_advance_and_invalid_setup(self):
        from core.layout_checkpoint import _CheckpointProof
        self.checkpoint()
        self.simulate(1)
        verify = _CheckpointProof._verify
        def interrupted(proof, *args, **kwargs):
            raw = verify(proof, *args, **kwargs)
            proof.path.write_bytes(b"{}")
            return raw
        with patch.object(_CheckpointProof, "_verify", interrupted):
            self.assertEqual(self.query()["state"], "needs_review")
        for key in ("", "../file", None):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.query(key)
        self.ex.base_x = 1
        with self.assertRaises(ValueError):
            self.query()

    def test_query_unacknowledged_s7_db_lamps_requires_exact_calibrated_record(self):
        from tests.test_external_plc_blob import s7_lamp_pairs
        pair = list(s7_lamp_pairs(english=True))[-1]
        self.widgets = [record[0] for record in pair]
        cp = self.checkpoint()
        raw = pair[0][1]
        single = raw[:14] + struct.pack("<H", 10) + raw[16:]
        self.entries, self.raw = entries_of(single), single
        self.assertEqual(self.query()["recovered_count"], 1)
        self.assertEqual(json.loads(cp.path.read_bytes())["confirmed"], 0)
        self.raw = single[:-1] + bytes([single[-1] ^ 1])
        self.assertEqual(self.query()["state"], "needs_review")
        with self.assertRaises(ChangeConflict):
            self.checkpoint(True)
        self.raw = single
        self.assertEqual(self.checkpoint(True).resumed, 1)
        self.assertEqual(self.query()["recovered_count"], 0)
        self.raw = single.replace("100007".encode("utf-16-le"), "100006".encode("utf-16-le"))
        self.assertNotEqual(self.raw, single)
        self.assertEqual(self.query()["state"], "needs_review")
        with self.assertRaises(ChangeConflict):
            self.checkpoint(True)

    def test_unconfirmed_clock_requires_review_but_confirmed_clock_can_be_read_again(self):
        cp = self.checkpoint()
        self.simulate(6)
        cp.record(6)
        self.simulate(7)
        result = self.query()
        self.assertEqual((result["state"], result["reason_code"]), ("needs_review", "unverified_clock"))
        with self.assertRaisesRegex(ChangeConflict, "日期时间"):
            self.checkpoint(True)
        self.assertEqual(json.loads(cp.path.read_bytes())["confirmed"], 6)
        cp.record(7)
        self.assertEqual(self.query()["state"], "verified")

    def test_changed_old_record_rejected_even_with_valid_new_records(self):
        cp = self.checkpoint()
        self.simulate(2)
        cp.record(2)
        self.simulate(5)
        changed = bytearray(self.raw)
        changed[200] ^= 1
        self.raw = bytes(changed)
        with self.assertRaisesRegex(ChangeConflict, "原有"):
            cp.record(5)
        with self.assertRaisesRegex(ChangeConflict, "原有"):
            self.checkpoint(True)
        self.simulate(1)
        with self.assertRaisesRegex(ChangeConflict, "数量"):
            self.checkpoint(True)

    def test_wrong_text_navigation_address_mode_permissions_and_format_rejected(self):
        cp = self.checkpoint()
        for index, updates, error in [
            (0, dict(x=5), "位置"),
            (1, dict(label="SpeedPV"), "label"),
            (2, dict(address="LW-112"), "address"),
            (2, dict(blob_properties=dict(input_enabled=True, data_format="32-bit Float")), "input_enabled"),
            (2, dict(blob_properties=dict(input_enabled=False, data_format="32-bit Signed")), "data_format"),
            (3, dict(mode="切换开关"), "mode"),
            (4, dict(blob_properties=dict(window_no=11)), "window_no"),
        ]:
            with self.subTest(field=error):
                observed = deepcopy(self.widgets)
                observed[index].update(updates)
                self.simulate(5, observed)
                with self.assertRaisesRegex(ChangeConflict, error):
                    cp.record(5)
                self.assertEqual(cp.confirmed, 0)

    def test_foreign_request_or_project_cannot_resume_or_replace(self):
        self.checkpoint()
        with self.assertRaises(ChangeConflict):
            self.checkpoint()
        self.simulate(2)
        with self.assertRaises(ChangeConflict):
            self.checkpoint(key="new")
        self.page["project"] = "Other.emtp"
        with self.assertRaises(ChangeConflict):
            self.checkpoint(True)
        self.page["project"] = "Bench.emtp"
        self.widgets[2]["address"] = "LW-22"
        with self.assertRaises(ChangeConflict):
            self.checkpoint(True)

    def test_source_word_changes_only_on_restart_and_never_tolerates_other_edits(self):
        cp = self.checkpoint()
        self.simulate(2)
        cp.record(2)
        self.raw = self.raw[:10] + b"abcd" + self.raw[14:]
        with self.assertRaises(ChangeConflict):
            self.checkpoint(True)
        self.scope = "new"
        self.assertEqual(self.checkpoint(True).confirmed, 2)
        self.raw = self.raw[:10] + b"efgh" + self.raw[14:]
        with self.assertRaises(ChangeConflict):
            self.checkpoint(True)
        self.scope = "third"
        self.raw = self.raw[:17] + bytes([self.raw[17] ^ 1]) + self.raw[18:]
        with self.assertRaises(ChangeConflict):
            self.checkpoint(True)

    def test_clock_descriptor_is_normalized_only_for_proven_native_clock_and_guards(self):
        cp = self.checkpoint()
        self.simulate(7)
        valid = self.raw
        start = valid.index(reader._CLOCK_PREFIX)
        self.raw = valid[:start+179] + b"\x01\x01\x42" + valid[start+182:]
        self.assertNotEqual(reader._archive_digest(valid), reader._archive_digest(self.raw))
        cp.record(7)
        self.assertEqual(self.raw[start+179:start+182], b"\x01\x01\x42")
        for volatile in (b"\x01\x01\x48", b"\x01\x00\x00", bytes(3)):
            self.raw = valid[:start+179] + volatile + bytes(2) + b"\x23\x42" + valid[start+186:]
            self.assertEqual(self.checkpoint(True).confirmed, 7)
        for offset in (0, 3, 44, 164, 178, 182, 183, 186, 199, 215):
            changed = bytearray(valid)
            changed[start+offset] ^= 1
            self.raw = bytes(changed)
            with self.subTest(offset=offset), self.assertRaises(ChangeConflict):
                self.checkpoint(True)
        self.raw = valid
        self.entries[-1] = (21, *self.entries[-1][1:])
        with self.assertRaises(ChangeConflict):
            self.checkpoint(True)

    def test_missing_or_invalid_archive_wrong_scope_and_wrong_page_block_progress(self):
        cp = self.checkpoint()
        self.simulate(2)
        original = self.raw
        for bad in (b"", original[:24], original[:14] + b"\x0b\0" + original[16:]):
            self.raw = bad
            with self.assertRaises((RuntimeError, ValueError)):
                cp.record(2)
        self.raw = original
        self.scope = "other"
        with self.assertRaises(ChangeConflict):
            cp.record(2)
        self.page["window_no"] = 11
        with self.assertRaises(ChangeConflict):
            self.checkpoint(True)
        self.assertEqual(cp.confirmed, 0)

    def test_invalid_path_corruption_and_concurrent_change(self):
        for key in ("", "../Demo", "Demo:File", "a.b", "a" * 49, "CON.", "账户", None):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.checkpoint(key=key)
        with self.assertRaises(ChangeConflict):
            self.checkpoint(True)
        cp = self.checkpoint()
        other = self.checkpoint(True)
        self.simulate(1)
        cp.record(1)
        with self.assertRaisesRegex(ChangeConflict, "其他任务"):
            other.record(1)
        cp.path.write_bytes(b"{}")
        with self.assertRaises(ChangeConflict):
            self.checkpoint(True)

    def test_real_421s_external_after_and_reopened_pages(self):
        with ZipFile(Path(__file__).parent / "fixtures" / "421s_plc_profile_bits.zip") as z:
            after, reopened = (z.read(f"DemoBitsA.{state}.page") for state in ("after", "reopened"))
        self.widgets = []
        for item in reader.parse_clipboard_objects(after, fields=True)["widgets"]:
            request = {k:item[k] for k in ("type", "device", "address", "x", "y", "width", "height")}
            if item["type"] == "numeric":
                request["properties"] = {"一般属性":{"1206":False}, "格式":{"1952":"16-bit Signed"}}
            if item["type"] == "bit_switch":
                request["properties"] = {"一般属性":{"1151":"复归型"}}
            self.widgets.append(request)
        self.checkpoint()
        self.entries, self.raw = entries_of(after), after
        self.assertEqual(self.checkpoint(True).confirmed, 22)
        self.entries, self.raw, self.scope = entries_of(reopened), reopened, "other"
        self.assertEqual(self.checkpoint(True).confirmed, 22)

    def styled(self):
        with ZipFile(Path(__file__).parent / "fixtures" / "421s_s7_styles.zip") as z:
            self.samples = [z.read(f"sample-0-{i}.raw") for i in range(9)]
        profiles = checked_profiles()[0]
        self.widgets = []
        for sample in self.samples:
            w, = reader.parse_clipboard_objects(sample, fields=True)["widgets"]
            req = {key:w[key] for key in ("type", "x", "y", "width", "height", "device", "address")}
            # Select the request by its signed sample. Readback now includes
            # extra styles and is not itself a creation request.
            sample_id = sha256(sample).hexdigest()
            style, = [s for p in profiles for s in p.get("styles", ()) if sample_id in s["samples"]]
            self.assertEqual(style["size"], (w["width"], w["height"]))
            self.assertEqual(style["fields"].get("mode"), w.get("mode"))
            if w["type"] == "numeric":
                for key in ("data_format", "input_enabled"):
                    self.assertEqual(style["fields"]["blob_properties"][key], w["blob_properties"][key])
            req.update(style["fields"])
            req["blob_properties"] = dict(req["blob_properties"])
            self.widgets.append(req)

    def test_styled_unacknowledged_tail_restores_verified_header_and_old_records(self):
        self.styled()
        cp = self.checkpoint()
        first = self.samples[0]
        self.raw, self.entries = first, entries_of(first)
        cp.record(1)
        combined = selection([local_export(sample) for sample in self.samples])
        raw = combined[:82] + first[82:header_size(first)-2] + combined[PLAIN-2:]
        self.entries = entries_of(raw)
        self.raw = raw[:-1] + bytes([raw[-1] ^ 1])
        with self.assertRaises(ChangeConflict):
            self.checkpoint(True)
        self.assertEqual(json.loads(cp.path.read_bytes())["confirmed"], 1)
        self.raw = raw
        self.assertEqual(self.checkpoint(True).confirmed, 9)

    def test_styled_numeric_needs_matching_body_signature_and_observed_address(self):
        self.styled()
        cp = self.checkpoint()
        self.raw = self.samples[0]
        self.entries = entries_of(self.raw)
        with patch("core.plc_profile.match", return_value=None), self.assertRaisesRegex(ChangeConflict, "样式"):
            cp.record(1)
        profile = match(self.widgets[0], checked_profiles()[0])
        wrong = dict(profile, style=next(s for s in profile["styles"] if s != profile["style"]))
        with patch("core.plc_profile.match", return_value=wrong), self.assertRaisesRegex(ChangeConflict, "签名"):
            cp.record(1)
        self.raw = self.raw.replace("10002".encode("utf-16-le"), "10004".encode("utf-16-le"))
        with self.assertRaisesRegex(ChangeConflict, "address"):
            cp.record(1)
        self.assertEqual(cp.confirmed, 0)
