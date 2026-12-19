import asyncio
import hashlib
import json
from copy import deepcopy
from contextlib import nullcontext
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from mcp.server.fastmcp.exceptions import ToolError

from core.canvas_changes import ChangeConflict, digest
from core.ebpro_canvas_reader import _PART_CLASS
from core.data_sampling import build_data_sampling_xlsx
from core.ebpro_executor import EBProExecutor
from core.ebpro_table_import import _missing_records
from core.editor_workbook import workbook_rows
from core.hmi_backend import WeintekBackend
from core.plc_tags import PLCTagStore
from core.static_text_blob import resolve_text_widget
from core.tag_project_builder import ProjectGenerationError, generate_project_from_tags
from mcp_cli import TOOL_ROUTES
from server.api_mcp_server import create_app


class TestTagProjectBuilder(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = PLCTagStore(temp.name)
        source = self.store.inbox / "泵站.csv"
        source.write_text("名称,地址,类型,读写\n压力,LW-5,REAL,R\n温度,LW-7,INT,R\n流量,LW-30,UINT,R\n"
                          "超温报警,LB-30,BOOL,R\n启泵,LB-31,BOOL,RW\n目标压力,LW-9,INT,RW\n",
                          encoding="utf-8-sig")
        self.table = self.store.import_file(source.name)
        self.executor = EBProExecutor()
        self.executor.asset_inbox = self.store.inbox
        self.backend = WeintekBackend(self.executor)

    def _editor(self, *, pending=False, alter=None):
        class TestEditor(WeintekBackend):
            pages = {10: [{"type": "text"}], 30: [{"type": "picture"}]}
            seen = []
            def list_project_windows(self):
                assert self.executor.is_busy
                return dict(project="验收", windows=[dict(window_no=n) for n in self.pages])
            def get_window_properties(self, n):
                return dict(width=1024, height=600)
            def overwrite_stamps(self, project, numbers):
                return {n: digest(self.pages[n]) for n in numbers}
            def import_data_sampling(self, groups, **options):
                self.seen.append(("sampling", groups, options))
                return dict(ok=True, project="验收", manager_closed=True, write_status="verified",
                            indices=[1, 2], total_count=2)
            def import_event_alarms(self, alarms, **options):
                self.seen.append(("alarms", alarms, options))
                return dict(ok=True, project="验收", manager_closed=True, write_status="verified",
                            indices=[1], total_count=1)
            def create_project_window(self, n, **properties):
                self.pages[n] = []
                return dict(ok=True, project="验收", window_no=n)
            def switch_project_window(self, n):
                self.current = n
                return dict(ok=True, project="验收", window_no=n)
            def update_window_properties(self, n, **properties):
                self.seen.append(("updated", n))
            def clear_active_canvas(self, *, _approved_page):
                assert _approved_page == ("验收", self.current, digest(self.pages[self.current]))
                self.seen.append(("cleared", self.current))
                self.pages[self.current].clear()
                return dict(ok=True, project="验收", window_no=self.current)
            def place_widgets(self, widgets, *, window_no, **options):
                assert self.executor.is_busy and self.current == window_no
                # The editor may reorder objects and resize text to the glyph bounds.
                for w in reversed(widgets):
                    copy = dict(resolve_text_widget(w), width=20) if w["type"] == "text" else deepcopy(w)
                    if w["type"] in {"bit_lamp", "bit_switch", "numeric"}:
                        copy.setdefault("device", "Local HMI")
                    if w["type"] in {"trend_display", "alarm_table"}:
                        raw = self.executor._prepare_payloads(self.executor._validate_widget(w), paste_index=0,
                                                             stamp_clipboard_id=False, absolute=True)[0][1]
                        copy["record_sha256"] = hashlib.sha256(raw.split(_PART_CLASS, 1)[1]).hexdigest()
                    self.pages[window_no].append(copy)
                if pending:
                    return dict(ok=False, state="pending", count=0, confirmed_count=0, sent_count=len(widgets))
                return dict(count=len(widgets))
            def read_active_canvas(self):
                widgets = self.pages[self.current]
                canvas = dict(project="验收", window_no=self.current, count=len(widgets), widgets=widgets)
                if alter and self.current == 10:
                    rect = next(w for w in widgets if w["type"] == "rectangle")
                    text = next(w for w in widgets if w["type"] == "text")
                    alter(canvas, rect, text)
                return canvas
        return TestEditor(self.executor)

    def _generate(self, backend, **options):
        with patch("core.tag_project_builder._selected_editor", return_value=nullcontext()):
            result = generate_project_from_tags(self.store, weintek=backend, binding_mode="local_demo", **options)
            if result.get("state") == "confirmation_required":
                return generate_project_from_tags(self.store, weintek=backend, binding_mode="local_demo", **options,
                                                  confirm=True, confirmation_id=result["confirmation_id"])
            return result

    def test_preview_is_read_only_and_approval_is_bound_to_the_original_plan(self):
        backend = self._editor()
        backend.pages[12] = [{"type": "picture"}]
        def run(**opts):
            return generate_project_from_tags(self.store, weintek=backend, binding_mode="local_demo", **opts)

        with patch("core.tag_project_builder._selected_editor", return_value=nullcontext()):
            result = run()
            self.assertFalse(result["ok"])
            self.assertEqual(result["state"], "confirmation_required")
            self.assertEqual(result["widget_count"], 0)
            self.assertEqual([w["window_no"] for w in result["overwrite_windows"]], [10, 12])
            self.assertEqual([w["window_no"] for w in result["create_windows"]], [11, 13])
            approval = dict(confirm=True, confirmation_id=result["confirmation_id"])
            with self.assertRaises(ValueError):
                run(confirm=True)
            for change in (dict(configure_subsystems=False), dict(start_window_no=20)):
                with self.assertRaises(ChangeConflict):
                    run(**approval, **change)
            with patch.object(backend, "list_project_windows", return_value=dict(
                    project="另一工程", windows=[dict(window_no=n) for n in backend.pages])):
                with self.assertRaises(ChangeConflict):
                    run(**approval)
            self.assertFalse(backend.seen)
            self.assertEqual(backend.pages, {10: [{"type": "text"}], 12: [{"type": "picture"}],
                                              30: [{"type": "picture"}]})
            self.assertTrue(run(**approval)["ok"])
            seen = list(backend.seen)
            with self.assertRaises(ChangeConflict):
                run(**approval)
            self.assertEqual(backend.seen, seen)

    def test_replaced_active_tag_table_needs_a_new_preview(self):
        backend = self._editor()
        with patch("core.tag_project_builder._selected_editor", return_value=nullcontext()):
            result = generate_project_from_tags(self.store, weintek=backend, binding_mode="local_demo")
            source = self.store.inbox / "模拟点.csv"
            source.write_text("名称,地址,类型,读写\n温度,LW-15,INT,R\n", encoding="utf-8-sig")
            self.store.import_file(source.name)
            with self.assertRaises(ChangeConflict):
                generate_project_from_tags(self.store, weintek=backend, binding_mode="local_demo", confirm=True,
                                           confirmation_id=result["confirmation_id"])
        self.assertFalse(backend.seen)
        self.assertEqual(set(backend.pages), {10, 30})

    def test_all_new_pages_do_not_require_overwrite_permission(self):
        backend = self._editor()
        with patch("core.tag_project_builder._selected_editor", return_value=nullcontext()):
            result = generate_project_from_tags(self.store, weintek=backend, binding_mode="local_demo", start_window_no=20)
        self.assertTrue(result["ok"])
        self.assertEqual([w["window_no"] for w in result["windows"]], [20, 21, 22, 23])
        self.assertFalse(any(item[0] == "cleared" for item in backend.seen))

    def test_four_page_demo_never_mixes_external_controls_with_local_subsystems(self):
        source = self.store.inbox / "demo-s7.csv"
        source.write_text("name,device,address,type,comment,access\n"
                          "Run,DemoA,M0.0,BOOL,运行反馈,RO\n"
                          "Speed,DemoA,DB1.DBD4,REAL,实时转速,RO\n"
                          "MotorStart,DemoA,Q1.1,BOOL,启动,RW\n"
                          "Trip,DemoA,I2.0,BOOL,故障报警,RO\n"
                          "Target,DemoA,MW12,INT,速度设定,RW\n"
                          "Pressure,DemoA,IW8,INT,实测压力,RO\n", encoding="utf-8")
        self.store.import_file(source.name, address_mode="s7_absolute")
        by_name = {p["name"]: p["weintek_address"] for p in self.store.load()["tags"]}
        backend = self._editor()
        result = self._generate(backend)
        self.assertEqual(result["binding_mode"], "local_demo")
        self.assertTrue(any("未绑定外部设备" in w for w in result["warnings"]))
        self.assertTrue(result["tag_bindings"])
        for binding in result["tag_bindings"]:
            self.assertTrue(binding["local_mapping"])
            self.assertEqual(binding["address"], by_name[binding["tag_name"]])
            self.assertNotIn("device", binding)
        for widgets in backend.pages.values():
            for widget in widgets:
                if widget["type"] in {"numeric", "bit_lamp", "bit_switch"}:
                    self.assertEqual(widget["device"], "Local HMI")
                    self.assertEqual(widget["address"], by_name[widget["description"]])
        subsystems = {op[0]: op[1] for op in backend.seen if op[0] in {"sampling", "alarms"}}
        self.assertEqual(subsystems["sampling"][0]["address"], by_name["Speed"])
        self.assertEqual(subsystems["sampling"][1]["address"], by_name["Pressure"])
        self.assertEqual(subsystems["alarms"][0]["address"], by_name["Trip"])

    def test_manual_edit_after_preview_invalidates_four_page_approval(self):
        backend = self._editor()
        with patch("core.tag_project_builder._selected_editor", return_value=nullcontext()):
            preview = generate_project_from_tags(self.store, weintek=backend, binding_mode="local_demo")
            backend.pages[10][0]["label"] = "手工修改"
            with self.assertRaises(ChangeConflict):
                generate_project_from_tags(self.store, weintek=backend, binding_mode="local_demo", confirm=True,
                                           confirmation_id=preview["confirmation_id"])
        self.assertFalse(backend.seen)

    def test_unverified_sampling_stops_before_alarms_or_pages(self):
        backend = self._editor()
        with (patch.object(backend, "import_data_sampling", return_value=dict(
                ok=True, project="验收", manager_closed=True, write_status="written_unverified",
                indices=[1, 2], total_count=2)),
              self.assertRaisesRegex(RuntimeError, "未验证")):
            self._generate(backend)
        self.assertFalse(backend.seen)

    def test_wrong_switch_receipt_stops_before_updating_or_clearing_a_page(self):
        backend = self._editor()
        with (patch.object(backend, "switch_project_window", return_value=dict(ok=True, project="验收", window_no=30)),
              self.assertRaisesRegex(RuntimeError, "10 号.*已核对 0 页")):
            self._generate(backend, configure_subsystems=False)
        self.assertFalse(backend.seen)
        self.assertEqual(backend.pages[10], [{"type": "text"}])
        self.assertEqual(backend.pages[30], [{"type": "picture"}])

    def test_pending_window_creation_requires_readback_before_next_creation(self):
        backend = self._editor()
        backend.current = 10
        pending = dict(ok=False, state="created_pending_activation", project="验收", window_no=11)
        with patch.object(backend, "create_project_window", return_value=pending) as create:
            result = self._generate(backend, configure_subsystems=False)
        create.assert_called_once()
        self.assertEqual(result["state"], "created_pending_activation")
        self.assertFalse(result["ok"])
        self.assertFalse(backend.seen)

    def test_missing_or_wrong_creation_receipt_stops_before_any_placement(self):
        for receipt in (None, {}, dict(ok=True, project="其他", window_no=11),
                        dict(ok=True, project="验收", window_no=30)):
            backend = self._editor()
            with (self.subTest(receipt=receipt), patch.object(backend, "create_project_window", return_value=receipt),
                  self.assertRaisesRegex(ProjectGenerationError, "11 号.*新建窗口回执")):
                self._generate(backend, configure_subsystems=False)
            self.assertFalse(backend.seen)

    def test_failed_return_to_first_page_warns_without_repeating_the_write(self):
        backend = self._editor()
        switch = backend.switch_project_window

        def activate(n):
            if n == 10 and getattr(backend, "current", None) == 13:
                return dict(ok=True, project="验收", window_no=13)
            return switch(n)

        with patch.object(backend, "switch_project_window", side_effect=activate):
            result = self._generate(backend)
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["windows"]), 4)
        self.assertIn("未确认切回", result["warnings"][-1])

    def test_readback_failure_reports_verified_pages_on_rest_and_mcp(self):
        app = create_app(self.executor, "fixture-key")
        backend = self._editor()
        read = backend.read_active_canvas

        def fail_second():
            if backend.current == 11:
                raise RuntimeError("无法核对画布")
            return read()

        with (patch.object(backend, "read_active_canvas", side_effect=fail_second),
              self.assertRaises(ProjectGenerationError) as failure):
            self._generate(backend)
        details = failure.exception.details
        self.assertEqual(details["window_no"], 11)
        self.assertEqual([w["window_no"] for w in details["windows"]], [10])
        self.assertEqual(backend.pages[12], [])
        with (patch("server.api_mcp_server.build_tag_project", side_effect=failure.exception),
              TestClient(app, headers={"X-API-Key": "fixture-key"}) as client):
            result = client.post("/api/tags/generate-project", json={})
            self.assertEqual(result.status_code, 503)
            self.assertEqual(result.json()["detail"], details)
            with self.assertRaises(ToolError) as error:
                asyncio.run(app.state.mcp.call_tool("generate_project_from_tags", {}))
            self.assertIn("无法核对画布", str(error.exception))
            self.assertIn('"window_no": 10', str(error.exception))

    def test_weintek_windows_share_one_session_and_bind_exact_subsystems(self):
        backend = self._editor()
        result = self._generate(backend)
        self.assertTrue(result["ok"])
        self.assertEqual([p["window_no"] for p in result["windows"]], [10, 11, 12, 13])
        self.assertEqual(backend.current, 10)
        self.assertEqual(backend.pages[30], [{"type": "picture"}])
        self.assertEqual([item for item in backend.seen if item[0] == "cleared"], [("cleared", 10)])
        self.assertEqual([g["address"] for g in backend.seen[0][1]], ["LW-5", "LW-30"])
        self.assertEqual(backend.seen[0][1][0]["channels"], [{"name": "压力", "format": "32-bit Float"},
                                                            {"name": "温度", "format": "16-bit Signed"}])
        self.assertEqual(backend.seen[1][1][0]["address"], "LB-30")
        self.assertTrue(backend.seen[0][2]["reuse_existing"])
        self.assertGreater(result["widget_count"], 40)
        self.assertTrue(result["tag_bindings"])
        self.assertFalse(self.executor.is_busy)

        with patch.object(backend, "import_data_sampling", return_value=dict(
                ok=True, project="验收", manager_closed=True, write_status="verified", indices=[3, 4], total_count=4)):
            conflict = self._generate(backend)
        self.assertNotIn("trend_display", {w["type"] for w in backend.pages[13]})
        self.assertTrue(any("第 3 组" in w for w in conflict["warnings"]))
        with patch.object(backend, "import_data_sampling") as sampling, patch.object(backend, "import_event_alarms") as alarms:
            skipped = self._generate(backend, configure_subsystems=False)
        sampling.assert_not_called()
        alarms.assert_not_called()
        self.assertFalse(skipped["subsystems"])
        with patch.object(backend, "get_window_properties", return_value=dict(width=800, height=480)), \
             patch.object(backend, "clear_active_canvas") as clear, patch.object(backend, "import_data_sampling") as sampling:
            with self.assertRaisesRegex(ValueError, "窗口尺寸"):
                self._generate(backend)
        clear.assert_not_called()
        sampling.assert_not_called()

    def test_each_receipt_requires_matching_readback_before_touching_next_page(self):
        cases = {
            "工程": lambda canvas, rect, text: canvas.update(project="另一工程"),
            "窗口编号": lambda canvas, rect, text: canvas.update(window_no=99),
            "数量": lambda canvas, rect, text: canvas.update(count=0),
            "类型": lambda canvas, rect, text: rect.update(type="ellipse"),
            "位置": lambda canvas, rect, text: rect.update(x=rect["x"] + 1),
            "尺寸": lambda canvas, rect, text: rect.update(width=rect["width"] + 1),
            "文字": lambda canvas, rect, text: text.update(label="意外内容"),
            "无法核对": lambda canvas, rect, text: text.pop("label"),
        }
        for pending in (False, True):
            for reason, alter in cases.items():
                with self.subTest(pending=pending, reason=reason):
                    backend = self._editor(pending=pending, alter=alter)
                    backend.pages.update({n: [{"type": "picture"}] for n in (11, 12, 13)})
                    if pending:
                        result = self._generate(backend, configure_subsystems=False)
                        self.assertFalse(result["ok"])
                        self.assertEqual((result["state"], result["window_no"], result["windows"]),
                                         ("pending", 10, []))
                        self.assertIn(reason, result["message"])
                    else:
                        with self.assertRaisesRegex(RuntimeError, f"10 号.*已核对 0 页.*{reason}"):
                            self._generate(backend, configure_subsystems=False)
                    self.assertEqual(backend.seen, [("updated", 10), ("cleared", 10)])
                    for n in (11, 12, 13):
                        self.assertEqual(backend.pages[n], [{"type": "picture"}])

    def test_wrong_or_missing_binding_stops_before_next_page(self):
        for kind, field, value in [
            ("bit_lamp", "address", "LB-993"), ("numeric", "address", "LW-994"),
            ("function_key", "window_no", 99), ("function_key", "window_no", None),
            ("numeric", "input_enabled", True), ("numeric", "input_enabled", 0),
            ("numeric", "data_format", "16-bit Hex"), ("bit_lamp", "address", None),
            ("bit_lamp", "device", "PLC_A"),
        ]:
            def alter(canvas, *_):
                widget = next(w for w in canvas["widgets"] if w["type"] == kind)
                target = widget if field in ("address", "device") else widget["blob_properties"]
                if value is None:
                    target.pop(field)
                else:
                    target[field] = value

            with self.subTest(kind=kind, field=field, value=value):
                backend = self._editor(alter=alter)
                backend.pages.update({n: [{"type": "picture"}] for n in (11, 12, 13)})
                with self.assertRaises(ProjectGenerationError) as raised:
                    self._generate(backend, configure_subsystems=False)
                details = raised.exception.details
                self.assertEqual(details["window_no"], 10)
                self.assertEqual(details["windows"], [])
                self.assertEqual(details["field"], field)
                self.assertEqual(details["verification"], "unverified" if value is None else "mismatch")
                self.assertEqual(backend.seen, [("updated", 10), ("cleared", 10)])

    def test_mismatched_switch_and_history_record_report_page_progress(self):
        for n, kind, field, value in [(11, "bit_switch", "address", "LB-55"),
                                      (11, "bit_switch", "mode", "切换开关"),
                                      (13, "trend_display", "record_sha256", "changed"),
                                      (13, "alarm_table", "record_sha256", None)]:
            backend = self._editor(pending=True)
            read = backend.read_active_canvas
            def changed():
                canvas = read()
                if backend.current == n:
                    item = next(w for w in canvas["widgets"] if w["type"] == kind)
                    item[field] = value
                return canvas
            with self.subTest(field=field, kind=kind), patch.object(backend, "read_active_canvas", side_effect=changed):
                result = self._generate(backend)
                self.assertFalse(result["ok"])
                self.assertEqual(result["field"], field)
                self.assertEqual(result["window_no"], n)
                self.assertEqual(len(result["windows"]), n - 10)

    def test_pending_readback_confirms_only_completed_pages(self):
        backend = self._editor(pending=True)
        backend.pages[12] = [{"type": "picture"}]
        read = backend.read_active_canvas

        def fail_second_page():
            if backend.current == 11:
                raise OSError("无法回读画布")
            return read()

        with patch.object(backend, "read_active_canvas", side_effect=fail_second_page):
            result = self._generate(backend, configure_subsystems=False)
        self.assertFalse(result["ok"])
        self.assertEqual([w["window_no"] for w in result["windows"]], [10])
        self.assertEqual((result["window_no"], result["state"]), (11, "pending"))
        self.assertRegex(result["message"], "已核对 1 页.*无法回读画布")
        self.assertEqual(backend.pages[12], [{"type": "picture"}])

    def test_explicit_placement_failure_stops_even_if_geometry_matches(self):
        backend = self._editor()
        backend.pages[11] = [{"type": "picture"}]
        place = backend.place_widgets

        def fail(*args, **kwargs):
            return dict(place(*args, **kwargs), ok=False)

        with (patch.object(backend, "place_widgets", side_effect=fail),
              self.assertRaisesRegex(RuntimeError, "10 号.*已核对 0 页.*回执")):
            self._generate(backend, configure_subsystems=False)
        self.assertEqual(backend.pages[11], [{"type": "picture"}])

    def test_verified_configuration_is_reused_across_runs(self):
        def groups(*names):
            return [dict(description=name, interval_seconds=1, address="LW-30",
                         channel_formats=["32-bit Float"]) for name in names]
        existing = build_data_sampling_xlsx(groups("已有", "压力"), self.store.inbox / "original.xlsx")
        submitted = build_data_sampling_xlsx(groups("压力", "温度"), self.store.inbox / "request.xlsx")
        indices, count, rows = _missing_records("sampling", workbook_rows(submitted), existing)
        self.assertEqual((indices, count), ([2, 3], 1))
        self.assertEqual(rows[1], ["Data Sampling", "温度"])

    def test_request_contracts_and_closed_service(self):
        app = create_app(self.executor, "tag-test")
        path = "/api/tags/generate-project"
        self.assertEqual(TOOL_ROUTES["generate_project_from_tags"], ("POST", path, False))
        headers = {"X-API-Key": "tag-test"}
        with TestClient(app) as client:
            self.assertEqual(client.post(path, json={}).status_code, 401)
            for args in ({"start_window_no": 1997}, {"brand": "unknown"}, {"other":1}, {"output_path":"bad.MCP"}):
                self.assertEqual(client.post(path, json=args, headers=headers).status_code, 422)
            with patch("server.api_mcp_server.build_tag_project", return_value={"ok": True}) as build:
                args = dict(tag_table=self.table["table_id"], start_window_no=14)
                self.assertEqual(client.post(path, json=args, headers=headers).json(), {"ok": True})
                reply = asyncio.run(app.state.mcp.call_tool("generate_project_from_tags", args))
                self.assertEqual(json.loads(reply[0].text), {"ok": True})
                self.assertEqual(build.call_count, 2)
                self.assertEqual(build.call_args.kwargs["tag_table"], self.table["table_id"])
                app.state.accepting_requests = False
                self.assertEqual(client.post(path, json=args, headers=headers).status_code, 503)
                self.assertEqual(build.call_count, 2)
