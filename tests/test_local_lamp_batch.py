"""Regression tests for 421s Local HMI multi-selection writes."""
from contextlib import ExitStack, nullcontext
import struct
import unittest
from unittest.mock import Mock, patch

from core import ebpro_native_bridge as bridge, local_part_batch as lamps
from core.ebpro_executor import EBProExecutor
from core.clipboard_translation import archive_address_widgets


def points(n):
    return [dict(type="bit_lamp", x=4+i%40*25, y=3+i//40*23, width=24, height=22,
                 address=f"LB-{i+100}", blob_properties={}) for i in range(n)]


class LocalLampBatchTests(unittest.TestCase):
    def setUp(self):
        self.executor = ex = EBProExecutor()
        stack = ExitStack()
        self.addCleanup(stack.close)
        main = Mock(ProcessId=42, Name="EasyBuilder Pro V6.10.02.421s : Demo.emtp - [10 - Test ]")
        for name, result in {"_main_window": main, "_checked_editor_hwnd": 9,
                             "_ui_context": nullcontext(), "_require_no_modal": None,
                             "_standard_paste_selected": False, "_register_addresses": None,
                             "_external_scope": (42, 9, "Demo", 100)}.items():
            stack.enter_context(patch.object(ex, name, return_value=result))
        stack.enter_context(patch.object(lamps, "ensure_editor_paste_cache"))
        stack.enter_context(patch("core.ebpro_executor.ensure_editor_paste_cache"))
        self.geometry = stack.enter_context(patch.object(bridge, "enumerate_canvas_native", return_value=[]))
        self.send = stack.enter_context(patch.object(bridge, "paste_blobs_native",
            side_effect=lambda pid, path, blobs, **kw: dict(pasted=len(blobs), active_window=10)))
        self.read = stack.enter_context(patch.object(bridge, "read_canvas_native"))

    def place(self, items):
        return self.executor.place_widgets(items, lambda _: None, window_no=10)

    def test_rest_and_mcp_reach_the_same_verified_selection_with_omitted_fields(self):
        import asyncio
        import json
        from fastapi.testclient import TestClient
        from server.api_mcp_server import create_app

        items = points(41)
        for item in items:
            del item["blob_properties"]
        blobs = lamps.prepare(self.executor, items)
        self.read.side_effect = [lamps._selection(blobs[:n]) for n in (40, 41)] * 2
        app = create_app(self.executor, "fixture")
        request = dict(widgets=items, window_no=10, reset_cascade=True)
        with TestClient(app, headers={"X-API-Key": "fixture"}) as client:
            rest = client.post("/api/generate", json=request)
            self.assertEqual(rest.status_code, 200, rest.text)
        mcp = asyncio.run(app.state.mcp.call_tool("generate_hmi_layout", request))
        for receipt in (rest.json(), json.loads(mcp[0].text)):
            self.assertEqual((receipt["count"], receipt["paste_index"]), (41, 41))
            self.assertEqual((receipt["local_selection_count"], receipt["local_selection_batches"]), (41, 2))
        self.assertEqual(self.read.call_count, 4)
        self.assertEqual([len(c.args[2]) for c in self.send.call_args_list], [1, 1, 1, 1])

    def test_unknown_fields_on_dialog_or_implicit_lamp_stop_before_preflight(self):
        for extra in ({"security_address": "LB-200"},
                      {"device": "Practice", "address": "Pump.Ready", "unknown_option": True}):
            items = points(3)
            del items[-1]["blob_properties"]
            items[-1].update(extra)
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, r"widgets\[2\].*未识别"):
                self.place(items)
        self.geometry.assert_not_called()
        self.send.assert_not_called()

    def test_receipt_with_boolean_archive_count_is_not_confirmation(self):
        self.send.side_effect = [dict(pasted=True, active_window=10)]
        with self.assertRaisesRegex(RuntimeError, "未确认.*回执"):
            self.place(points(41))
        self.read.assert_not_called()
        self.executor._register_addresses.assert_not_called()
        self.assertEqual(self.executor.paste_index, 0)

    def test_nonempty_page_never_follows_a_wrong_native_receipt(self):
        self.geometry.return_value = [(23, 1, 1, 23, 23)]
        for receipt in (dict(pasted=40, active_window=11), dict(pasted=39, active_window=10),
                        dict(pasted=40, active_window=-1), None):
            self.send.reset_mock()
            self.send.side_effect = [receipt]
            with self.subTest(receipt=receipt), self.assertRaisesRegex(RuntimeError, "回执"):
                self.place(points(41))
            self.send.assert_called_once()
            self.executor._register_addresses.assert_not_called()
            self.assertEqual(self.executor.paste_index, 0)

    def test_implicit_target_is_pinned_to_the_first_native_receipt(self):
        self.send.side_effect = [dict(pasted=40, active_window=10), dict(pasted=40, active_window=11)]
        with self.assertRaisesRegex(RuntimeError, "第 41–80 件.*回执"):
            self.executor.place_widgets(points(81), lambda _: None)
        self.assertEqual([c.kwargs["window_no"] for c in self.send.call_args_list], [None, 10])
        self.executor._register_addresses.assert_called_once()
        self.assertEqual(self.executor.paste_index, 40)

    def test_groups_match_real_header_and_count_objects_instead_of_archives(self):
        items = points(81)
        for w in items:
            del w["blob_properties"]
        blobs = lamps.prepare(self.executor, items)
        self.read.side_effect = [lamps._selection(blobs[:i]) for i in (40, 80, 81)]
        with patch.object(self.executor, "_payload_template", wraps=self.executor._payload_template) as load:
            result = self.place(items)
            load.assert_called_once_with("bit_lamp")
        self.assertEqual((result["count"], result["paste_index"], result["mode"]), (81, 81, "native"))
        groups = [call.args[2] for call in self.send.call_args_list]
        self.assertEqual([len(g) for g in groups], [1, 1, 1])
        self.assertEqual([struct.unpack_from("<H", g[0], 6)[0] for g in groups], [1, 1, 1])
        self.assertEqual([struct.unpack_from("<H", g[0], 101)[0] for g in groups], [40, 40, 1])
        self.assertEqual(len({g[0][2:6] for g in groups}), 3)
        self.assertEqual([w["address"] for g in groups for w in archive_address_widgets(g[0])],
                         [w["address"] for w in items])
        self.assertEqual(self.executor._register_addresses.call_count, 3)
        for call in self.executor._register_addresses.call_args_list:
            self.assertEqual(call.kwargs["key"], (42, 9, "Demo", 10))

    def test_checked_handle_rechecks_live_pid_project_and_active_child(self):
        runner = EBProExecutor()
        main = Mock(ProcessId=42, NativeWindowHandle=9, Name="EasyBuilder Pro : Demo - [10 - Test ]")
        runner._batch_main_win = main
        with (patch("core.ebpro_canvas_reader._active_mdi_child", return_value=100) as child,
              patch("win32gui.GetWindowText", return_value=main.Name) as title,
              patch("win32process.GetWindowThreadProcessId", return_value=(7, 42)) as process,
              patch.object(runner, "_checked_editor_hwnd", return_value=9)):
            initial = runner._external_scope()
            self.assertEqual(initial, (42, 9, "EasyBuilder Pro : Demo", 100))
            lamps.check_target(runner, main, 10, initial)
            child.assert_called_with(9)
            for caption, pid, active in (("EasyBuilder Pro : Other - [10 - Test ]", 42, 100),
                                         (main.Name, 41, 100), (main.Name, 42, 101),
                                         (main.Name, 42, None), ("", 42, 100),
                                         ("EasyBuilder Pro : Demo - [11 - Next ]", 42, 100)):
                title.return_value = caption
                process.return_value = (7, pid)
                child.return_value = active
                with self.subTest(caption=caption, pid=pid, active=active), self.assertRaisesRegex(RuntimeError, "已变化"):
                    lamps.check_target(runner, main, 10, initial)

    def test_no_grouping_for_unverified_fields_or_offsets(self):
        for change in (dict(device="PLC"), dict(label_tag="tag"), dict(description="test"),
                       dict(type="bit_switch"), dict(address="LW-1"), dict(x=-1),
                       dict(blob_properties={"invert": True}), dict(properties={"安全": {}})):
            items = points(2)
            items[1].update(change)
            self.assertIsNone(lamps.prepare(self.executor, items))
        for ex in (EBProExecutor(base_x=20), EBProExecutor(cascade_step=20)):
            self.assertIsNone(lamps.prepare(ex, points(2)))
        self.assertIsNone(lamps.prepare(self.executor, points(1001)))

    def test_nonempty_page_preserves_individual_blobs(self):
        self.geometry.return_value = [(23, 1, 1, 23, 23)]
        self.assertEqual(self.place(points(3))["count"], 3)
        self.assertEqual(len(self.send.call_args.args[2]), 3)
        self.read.assert_not_called()

    def test_invalid_last_rectangle_stops_before_writing(self):
        items = points(81)
        items[-1]["width"] = 0
        with self.assertRaises(ValueError):
            self.place(items)
        self.send.assert_not_called()

    def test_edit_to_previous_group_blocks_third_group(self):
        items = points(81)
        first = lamps._selection(lamps.prepare(self.executor, items[:40]))
        changed = points(80)
        changed[0]["address"] = "LB-993"
        self.read.side_effect = [first, lamps._selection(lamps.prepare(self.executor, changed))]
        with self.assertRaisesRegex(RuntimeError, "LB-100.*LB-993"):
            self.place(items)
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self.executor.paste_index, 40)
        self.executor._register_addresses.assert_called_once()
        self.assertIsNone(self.executor._batch_main_win)

    def test_uncertain_receipt_or_read_never_replays_a_group(self):
        self.send.side_effect = [dict(pasted=1, active_window=11), dict(pasted=1, active_window=10),
                                 bridge.NativeOperationUnavailable("unavailable")]
        self.read.return_value = b""
        for count in (1, 2, 3):
            with self.assertRaisesRegex(RuntimeError, "未确认"):
                self.place(points(41))
            self.assertEqual(self.send.call_count, count)
            self.assertEqual(self.executor.paste_index, 0)
        self.executor._register_addresses.assert_not_called()

    def test_same_number_different_instance_scope_stops_before_send(self):
        self.executor._external_scope.side_effect = [(42, 9, "A", 100), (42, 9, "B", 101)]
        with self.assertRaisesRegex(RuntimeError, "窗口已变化"):
            self.place(points(41))
        self.send.assert_not_called()

    def test_full_thousand_records_and_corrupt_header(self):
        items = points(1000)
        data = lamps._selection(lamps.prepare(self.executor, items))
        self.assertEqual(len(archive_address_widgets(data)), 1000)
        for offset in (0, 6, 14, 24, 101, len(data)-1):
            broken = bytearray(data)
            broken[offset] ^= 1
            with self.assertRaises(RuntimeError):
                lamps._verify_page(10, bytes(broken), data, items)
