"""Prepared pages across the REST and MCP boundaries, with a simulated native editor."""
import asyncio
from contextlib import ExitStack, nullcontext
import json
from pathlib import Path
import struct
from threading import Event
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from mcp.server.fastmcp.exceptions import ToolError

from core import ebpro_canvas_reader as reader
from core.ebpro_executor import EBProExecutor, serialized
from core.layout_checkpoint import LayoutCheckpoint
from core.local_selection import selection
from core.plc_tags import PLCTagStore
from server.api_mcp_server import create_app
from server.prepared_layouts import PreparedLayouts


class PreparedPageTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.ex = EBProExecutor()
        self.ex.asset_inbox = Path(stack.enter_context(TemporaryDirectory()))
        self.page = dict(project="Demo.emtp", window_no=10, window_name="Bench")
        self.scope = "editor-A"
        self.size = dict(window_no=10, width=1024, height=600)
        self.entries, self.raw = [], b""
        main = Mock(NativeWindowHandle=None, Name="Demo")

        def native(ex, editor, op, *args):
            self.assertIs(ex, self.ex)
            self.assertIs(editor, main)
            self.assertTrue(ex._thread_state.owns_lock)
            if op == reader.list_windows_native:
                return dict(active_window=10, windows=[dict(window_no=10)])
            self.assertEqual(args, (10,))
            return {reader.enumerate_canvas_native: self.entries, reader.read_canvas_native: self.raw,
                    reader.get_window_properties_native: self.size}[op]

        def place(widgets, **options):
            self.assertTrue(self.ex._thread_state.owns_lock)
            return dict(count=len(widgets), checkpoint=dict(checkpoint_id=options["checkpoint_id"]))

        stack.enter_context(patch.multiple(
            reader, _editor=lambda _: nullcontext((None, main)), _object_scope=lambda *_: self.scope,
            _window_context=lambda *a, **kw: self.page.copy(), _native_or_unavailable=native,
            get_window_properties=lambda *_: self.size.copy()))
        self.ex.check_ebpro_running = Mock(return_value=True)
        self.ex.place_widgets = Mock(side_effect=place)
        self.ex._resolve_register_widgets = Mock(side_effect=AssertionError("unexpected device dialog"))
        self.app = create_app(self.ex, "demo-layout")
        self.client = stack.enter_context(TestClient(self.app, base_url="http://127.0.0.1",
                                                     headers={"X-API-Key": "demo-layout"}))
        self.req = dict(window_no=10, checkpoint_id="Bench10", reset_cascade=True, auto_style=True,
                        widgets=[dict(type="numeric", tag=f"TempPV{i}", x=10+i*150, y=14, width=121, height=40)
                                 for i in range(2)])
        self.table = self.import_points(1)

    def import_points(self, block):
        (self.ex.asset_inbox / "Bench.csv").write_text(
            "Name,Address,Type,Access\n"
            f"TempPV0,DB{block}.DBD8,REAL,RO\nTempPV1,DB{block}.DBD12,REAL,RO\n", encoding="utf8")
        return PLCTagStore(self.ex.asset_inbox).import_file("Bench.csv", address_mode="s7_absolute",
                                                            target_device="BenchS7")["table_id"]

    def rest(self, data, *, generate=False, status=200):
        path = "/api/generate" if generate else "/api/layout/validate"
        response = self.client.post(path, json=data)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def mcp(self, data, *, generate=False):
        name = "generate_hmi_layout" if generate else "validate_hmi_layout"
        result = asyncio.run(self.app.state.mcp.call_tool(name, data))
        return json.loads(result[0].text)

    def test_only_audited_tag_bindings_count_toward_snapshot_coverage(self):
        request = dict(self.req, tag_table=self.table)
        key = self.mcp(dict(request, prepare=True))["layout_id"]
        failed = self.rest(dict(check="audit", layout_id=key))
        self.assertNotIn("audit_id", failed["audit"])
        with patch("core.layout_audit.audit_layout", return_value=dict(ok=True, plc_count=2)):
            receipt = self.mcp(dict(check="audit", layout_id=key))["audit"]["audit_id"]
        check = dict(check="coverage", audit_ids=[receipt])
        with patch.object(reader, "_editor", side_effect=AssertionError("unexpected editor call")):
            result = self.rest(check)
            self.assertEqual(result, self.mcp(check))
            self.assertTrue(result["ok"])
            self.assertEqual(result["coverage"]["covered_count"], 2)
            self.assertEqual(result["coverage"]["multiple_writer_count"], 0)
            self.assertNotIn("TempPV", repr(result))
            self.rest(dict(check, layout_id=key), status=422)
            self.rest(dict(check, check="task"), status=422)
            self.rest(dict(check, audit_ids=[key]), status=422)
        self.ex.place_widgets.assert_not_called()

    def test_compact_request_round_trips_across_both_transports(self):
        for prepare, write in ((self.mcp, self.rest), (self.rest, self.mcp)):
            with self.subTest(prepare=prepare.__name__):
                info = prepare(dict(self.req, prepare=True, tag_table=self.table))
                self.assertTrue(info["ok"])
                self.assertEqual((info["binding_count"], info["auto_style_count"]), (2, 2))
                self.assertEqual(info["performance"]["fast_rate_percent"], 50)
                self.assertEqual(info["checkpoint"]["next_action"], "generate")
                self.assertEqual(info["expires_in_seconds"], PreparedLayouts.lifetime)
                self.assertNotIn("bound_widgets", info)
                self.assertNotIn("tag_bindings", info)
                key = info["layout_id"]
                self.assertRegex(key, "^[0-9a-f]{32}$")
                reply = write(dict(layout_id=key), generate=True)
                self.assertEqual((reply["ok"], reply["layout_id"], reply["binding_count"]), (True, key, 2))
                self.assertNotIn("tag_bindings", reply)
                (widgets,), opts = self.ex.place_widgets.call_args
                self.assertEqual([w["address"] for w in widgets], ["DBDn-10008", "DBDn-10012"])
                for w in widgets:
                    self.assertEqual(w["device"], "BenchS7")
                    self.assertEqual(w["blob_properties"]["data_format"], "32-bit Float")
                    self.assertIs(w["blob_properties"]["input_enabled"], False)
                self.assertTrue(opts["reset_first"])
                self.assertEqual((opts["window_no"], opts["checkpoint_id"], opts["resume"]), (10, "Bench10", False))
        self.assertEqual(self.ex.place_widgets.call_count, 2)

    def test_expiry_is_absolute_and_full_request_still_supports_read_only_progress(self):
        with patch("server.prepared_layouts.monotonic", return_value=50) as now:
            key = self.rest(dict(self.req, prepare=True))["layout_id"]
            now.return_value += PreparedLayouts.lifetime - 1
            reply = self.mcp(dict(layout_id=key, check="progress"))
            self.assertEqual(reply["checkpoint"]["next_action"], "generate")
            now.return_value += 1
            error = self.rest(dict(layout_id=key), generate=True, status=422)
            self.assertIn("失效", str(error))
            with self.assertRaisesRegex(ToolError, "失效"):
                self.mcp(dict(layout_id=key, check="audit"))
        self.assertTrue(self.rest(dict(self.req, check="progress"))["checkpoint"]["read_only"])
        self.ex.place_widgets.assert_not_called()

    def test_dialog_blocks_short_lookup_without_disclosing_a_cached_target(self):
        from core.editor_windows import modal_blocked
        key = self.rest(dict(self.req, prepare=True))["layout_id"]
        with patch("server.prepared_layouts.active_scope", side_effect=modal_blocked(0, "Demo")):
            for check, field in (("progress", "checkpoint"), ("audit", "audit")):
                report = self.mcp(dict(layout_id=key, check=check))
                self.assertFalse(report["ok"])
                self.assertEqual(report[field]["reason_code"], "modal_dialog")
                self.assertEqual(report[field]["next_action"], "review")
                self.assertNotIn("checkpoint_id", report[field])
                self.assertNotIn("Demo", str(report))
        self.ex.place_widgets.assert_not_called()

    def test_page_project_instance_or_size_changes_block_generation(self):
        key = self.rest(dict(self.req, prepare=True))["layout_id"]
        for change in (dict(window_no=11), dict(project="Other.emtp")):
            with self.subTest(change=change), patch.dict(self.page, change):
                self.rest(dict(layout_id=key), generate=True, status=422)
                with self.assertRaises(ToolError):
                    self.mcp(dict(layout_id=key, check="progress"))
        self.scope = "editor-B"
        self.rest(dict(layout_id=key), generate=True, status=422)
        self.scope = "editor-A"
        self.size["width"] = 800
        self.rest(dict(layout_id=key), generate=True, status=422)
        info = self.mcp(dict(self.req, prepare=True))
        self.assertFalse(info["ok"])
        self.assertNotIn("layout_id", info)
        self.ex.place_widgets.assert_not_called()

    def test_replacing_implicit_table_requires_new_preflight(self):
        key = self.mcp(dict(self.req, prepare=True))["layout_id"]
        self.import_points(2)
        with self.assertRaisesRegex(ToolError, "绑定"):
            self.mcp(dict(layout_id=key), generate=True)
        for mode in ("audit", "progress"):
            with self.subTest(mode=mode):
                error = self.rest(dict(layout_id=key, check=mode), status=422)
                self.assertIn("绑定", str(error))
        self.ex.place_widgets.assert_not_called()

    def test_target_switch_during_rebind_invalidates_read_and_write_results(self):
        key = self.rest(dict(self.req, prepare=True))["layout_id"]
        load = PLCTagStore.load

        def switch(store, table_id):
            self.scope = "editor-B"
            return load(store, table_id)

        with patch.object(PLCTagStore, "load", switch):
            for check in ("audit", "progress", None):
                with self.subTest(check=check):
                    self.scope = "editor-A"
                    data = dict(layout_id=key)
                    if check:
                        data["check"] = check
                    self.rest(data, generate=not check, status=422)
        self.ex.place_widgets.assert_not_called()

    def test_read_only_modes_never_create_a_checkpoint_or_paste(self):
        key = self.rest(dict(self.req, prepare=True))["layout_id"]
        with patch.object(LayoutCheckpoint, "_save", side_effect=AssertionError("unexpected checkpoint change")):
            for call, source in ((self.rest, dict(layout_id=key)), (self.mcp, self.req)):
                progress = call(dict(source, check="progress"))
                self.assertTrue(progress["checkpoint"]["read_only"])
                self.assertEqual(progress["checkpoint"]["confirmed_count"], 0)
                report = call(dict(source, check="audit"))
                self.assertFalse(report["ok"])
                self.assertEqual(report["audit"]["state"], "mismatch")
                self.assertEqual(report["audit"]["expected_count"], 2)
                self.assertEqual(report["audit"]["count"], 0)
        self.assertFalse((self.ex.asset_inbox / "_layout_checkpoints").exists())
        self.ex.place_widgets.assert_not_called()
        self.ex._resolve_register_widgets.assert_not_called()

    def test_partial_page_progress_resume_and_full_audit(self):
        widgets = [dict(type="rectangle", x=20, y=20+i*65, width=100, height=50) for i in range(2)]
        request = dict(window_no=10, widgets=widgets, checkpoint_id="Local10")
        key = self.mcp(dict(request, prepare=True))["layout_id"]
        checked, _, _ = self.ex._prepare_layout(widgets, 10)
        blobs = [self.ex._prepare_payloads(w, absolute=True, stamp_clipboard_id=False)[0][1] for w in checked]

        def show(count):
            self.entries = [(blob[120], *struct.unpack_from("<4i", blob, 24)) for blob in blobs[:count]]
            archive = selection(blobs[:count])
            self.raw = archive[:14] + struct.pack("<H", 10) + archive[16:]

        @serialized
        def record_partial(ex):
            proof = LayoutCheckpoint(ex, checked, 10, "Local10")
            show(1)
            proof.record(1)
            return proof

        proof = record_partial(self.ex)
        before = proof.path.read_bytes()
        progress = self.mcp(dict(layout_id=key, check="progress"))["checkpoint"]
        self.assertEqual((progress["next_action"], progress["confirmed_count"]), ("resume", 1))
        self.assertEqual(before, proof.path.read_bytes())
        self.rest(dict(layout_id=key, resume=True), generate=True)
        self.ex.place_widgets.assert_called_once()
        self.assertTrue(self.ex.place_widgets.call_args.kwargs["resume"])
        self.assertEqual(len(self.ex.place_widgets.call_args.args[0]), 2)
        show(2)
        report = self.rest(dict(layout_id=key, check="audit"))
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["audit"]["matched_count"], 2)
        self.assertEqual(report, self.mcp(dict(check="audit", window_no=10, widgets=widgets)))
        self.assertEqual(before, proof.path.read_bytes())
        # A visually correct page does not authorize a new checkpoint on top of it.
        other = self.rest(dict(request, checkpoint_id="Other10", prepare=True))
        self.assertFalse(other["ok"])
        self.assertEqual(other["checkpoint"]["next_action"], "review")
        self.assertNotIn("layout_id", other)
        self.ex.place_widgets.assert_called_once()

    def test_incompatible_options_rejected_before_writing(self):
        key = self.rest(dict(self.req, prepare=True))["layout_id"]
        for parameters in (
            {"layout_id": key}, {"layout_id": key, "check": "audit", "widgets": self.req["widgets"]},
            {"layout_id": key, "check": "progress", "resume": True},
            dict(self.req, prepare=True, check="progress"), dict(self.req, prepare=True, resume=True),
            dict(self.req, prepare=True, checkpoint_id=None), dict(self.req, prepare=True, window_no=None),
            dict(self.req, check="progress", resume=True), dict(self.req, auto_style="true"),
        ):
            with self.subTest(parameters=parameters):
                self.rest(parameters, status=422)
        for extra in (dict(window_no=10), dict(auto_style=True), dict(canvas_width=800),
                      dict(widgets=self.req["widgets"]), dict(checkpoint_id="Other"), dict(tag_table=self.table)):
            with self.subTest(extra=extra), self.assertRaises(ToolError):
                self.mcp(dict(layout_id=key, **extra), generate=True)
        self.ex.place_widgets.assert_not_called()

    def test_bounded_cache_eviction_and_byte_limit(self):
        with patch.object(PreparedLayouts, "limit", 1):
            first = self.rest(dict(self.req, prepare=True))["layout_id"]
            second = self.mcp(dict(self.req, prepare=True))["layout_id"]
            self.assertNotEqual(first, second)
            self.rest(dict(layout_id=first), generate=True, status=422)
            self.assertTrue(self.rest(dict(layout_id=second, check="progress"))["ok"])
        with patch.object(PreparedLayouts, "max_bytes", 32):
            self.rest(dict(self.req, prepare=True), status=422)

    def test_background_progress_and_stop_while_writer_holds_the_executor(self):
        key = self.rest(dict(self.req, prepare=True))["layout_id"]
        ready, finish = Event(), Event()
        jobs = self.app.state.layout_jobs

        @serialized
        def write(ex, opts):
            mark = opts["checkpoint_progress"]
            mark(0, 2)
            ready.set()
            if not finish.wait(8):
                raise RuntimeError("Timeout")
            mark(1, 2)
            mark(2, 2)
            return {"count": 2}

        self.ex.place_widgets.side_effect = lambda ws, **opts: write(self.ex, opts)
        try:
            request = dict(layout_id=key, background=True)
            task = self.mcp(request, generate=True)
            self.assertTrue(ready.wait(4))
            task_id = task["task_id"]
            self.assertEqual(self.rest(request, generate=True)["task_id"], task_id)
            snap = self.mcp(dict(check="task", task_id=task_id))
            self.assertEqual((snap["state"], snap["total_count"], snap["remaining_count"]), ("running", 2, 2))
            self.assertEqual(self.rest(dict(check="task", layout_id=key))["task_id"], task_id)
            report = self.rest(dict(check="progress", layout_id=key))["checkpoint"]
            self.assertEqual((report["source"], report["next_action"]), ("task", "poll"))
            self.assertEqual(self.rest(dict(stop_task_id=task_id), generate=True)["state"], "stopping")
        finally:
            finish.set()
            self.assertTrue(jobs.wait(5))
        last = self.rest(dict(check="task", task_id=task_id))
        self.assertEqual((last["state"], last["confirmed_count"], last["next_action"]), ("stopped", 1, "check_progress"))
        self.ex.place_widgets.assert_called_once()

    def test_waiting_writer_stops_without_touching_the_busy_executor(self):
        jobs, lock = self.app.state.layout_jobs, self.ex._lock
        waiting = Event()

        def acquire(*args, **kwargs):
            waiting.set()
            return lock.acquire(*args, **kwargs)

        for close_service in (False, True):
            key = self.rest(dict(self.req, prepare=True))["layout_id"]
            waiting.clear()
            with lock, patch.object(self.ex, "_lock", wraps=lock) as tracked, patch.object(PreparedLayouts, "get") as lookup:
                tracked.acquire.side_effect = acquire
                task = self.mcp(dict(layout_id=key, background=True), generate=True)
                self.assertTrue(waiting.wait(3))
                self.assertEqual(self.rest(dict(check="task", layout_id=key))["state"], "queued")
                if close_service:
                    jobs.close()
                else:
                    self.rest(dict(stop_task_id=task["task_id"]), generate=True)
                self.assertTrue(jobs.wait(3))
                self.assertTrue(lock.locked())
                status = self.mcp(dict(check="task", task_id=task["task_id"]))
                self.assertEqual((status["state"], status["confirmed_count"]), ("stopped", 0))
                lookup.assert_not_called()
                self.ex.place_widgets.assert_not_called()

    def test_background_retry_requires_matching_live_checkpoint_decision(self):
        widgets = [dict(type="rectangle", x=20, y=20, width=100, height=50)]
        request = dict(window_no=10, checkpoint_id="Local10", widgets=widgets, prepare=True)
        key = self.rest(request)["layout_id"]
        jobs = self.app.state.layout_jobs

        def write(items, **options):
            self.assertTrue(self.ex._thread_state.owns_lock)
            if options["resume"]:
                return dict(count=len(items))
            checked, _, _ = self.ex._prepare_layout(items, 10)
            proof = LayoutCheckpoint(self.ex, checked, 10, "Local10")
            proof.report_progress(options["checkpoint_progress"])
            raise RuntimeError("AlarmBit")

        self.ex.place_widgets.side_effect = write
        initial = dict(layout_id=key, background=True)
        retry = dict(initial, resume=True)
        first = self.rest(initial, generate=True)
        self.assertTrue(jobs.wait(3))
        replay = self.mcp(retry, generate=True)
        self.assertEqual((replay["task_id"], replay["state"]), (first["task_id"], "failed"))
        self.assertEqual(self.rest(dict(check="task", layout_id=key))["next_action"], "check_progress")
        report = self.mcp(dict(check="progress", layout_id=key))
        self.assertEqual(report["checkpoint"]["next_action"], "resume")
        self.assertEqual(self.rest(initial, generate=True)["task_id"], first["task_id"])
        self.ex.place_widgets.assert_called_once()
        second = self.mcp(retry, generate=True)
        self.assertNotEqual(first["task_id"], second["task_id"])
        self.assertTrue(jobs.wait(3))
        replay = self.rest(retry, generate=True)
        self.assertEqual((replay["task_id"], replay["state"]), (second["task_id"], "completed"))
        self.assertEqual(self.ex.place_widgets.call_count, 2)

    def test_background_arguments_are_disjoint_from_ordinary_writes(self):
        key = self.rest(dict(self.req, prepare=True))["layout_id"]
        for body in (dict(background=True, **self.req), dict(background=True, layout_id=key, window_no=10),
                     dict(background=True, stop_task_id="unknown"), dict(stop_task_id=key),
                     dict(stop_task_id=key, widgets=self.req["widgets"])):
            self.rest(body, generate=True, status=422)
        for body in (dict(check="task"), dict(check="task", task_id=key, layout_id=key),
                     dict(check="task", layout_id=key, prepare=True), dict(task_id=key)):
            self.rest(body, status=422)
        self.ex.place_widgets.assert_not_called()
        self.ex.place_widgets.assert_not_called()
