import asyncio
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from fastapi.testclient import TestClient
import numpy as np

from core import ebpro_preview as preview
from core.layout_validator import validate_layout
from server.api_mcp_server import create_app


class ProjectPreviewTests(TestCase):
    def test_first_save_checks_destination_and_result(self):
        with TemporaryDirectory() as folder:
            ex = Mock(asset_inbox=Path(folder))
            win = Mock(NativeWindowHandle=100)
            target = Path(folder) / "runs" / "演示.emtp"
            titles = ["EasyBuilder Pro V6.10 : EBProject1 - [10 - Main ]",
                      "EasyBuilder Pro V6.10 : 演示.emtp - [10 - Main ]"]
            with (patch.object(preview.reader, "_editor_title", side_effect=titles),
                  patch.object(preview.win32gui, "PostMessage") as submit,
                  patch("core.ebpro_table_import._dialog", return_value=104),
                  patch("core.ebpro_table_import._file_dialog", side_effect=lambda _, __, p: p.write_bytes(b"project")),
                  patch.object(preview.win32gui, "IsWindow", return_value=False),
                  patch.object(preview.win32gui, "IsWindowEnabled", return_value=True)):
                result = preview._save(ex, win, "runs/演示.emtp")
            self.assertEqual(result["output_path"], str(target))
            submit.assert_called_once()
            ex._migrate_saved_scope.assert_called_once()
            for name in ("../escape.emtp", str(target), "runs/演示.emtp", "runs/bad.txt", "runs/AUX.emtp"):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    preview._project_target(ex, name)

    def test_capture_failure_closes_only_simulator_started_during_launch(self):
        with TemporaryDirectory() as folder:
            ex = Mock(asset_inbox=Path(folder))
            with (patch.object(preview.reader, "_editor", return_value=nullcontext((None, Mock(NativeWindowHandle=10)))),
                  patch.object(preview.reader, "_editor_title", return_value="EasyBuilder Pro V6.10 : Demo.emtp - [10 - Main ]"),
                  patch.object(preview.win32process, "GetWindowThreadProcessId", side_effect=[(1, 5), (2, 6)]),
                  patch.object(preview, "_simulator_children", side_effect=[set(), {6}, set()]),
                  patch.object(preview, "_save"), patch.object(preview, "_start_simulation"),
                  patch.object(preview, "_wait_for_simulation", side_effect=RuntimeError("等待超时")),
                  patch.object(preview, "_simulation_windows", return_value=[11]),
                  patch.object(preview.win32gui, "IsWindow", return_value=True),
                  patch.object(preview.win32gui, "PostMessage") as close):
                with self.assertRaisesRegex(RuntimeError, "等待超时"):
                    preview.capture_simulation_preview(ex, window_no=10)
                close.assert_called_once_with(11, preview.win32con.WM_CLOSE, 0, 0)
                self.assertFalse(list(Path(folder).glob("*.png")))

    def test_clock_expands_past_right_edge_by_one_pixel(self):
        clock = dict(type="date_time", x=924, y=13, width=70, height=27,
                     blob_properties=dict(font="Tahoma", font_size=18, show_date=False, show_weekday=False))
        result = validate_layout([clock])
        self.assertTrue(result["ok"])
        bounds = next(e for e in result["warnings"] if e["code"] == "effective_out_of_bounds")
        self.assertEqual(bounds["width"], 101)
        self.assertTrue(validate_layout([{**clock, "x": 923}])["ok"])

    def test_original_simulation_is_left_running(self):
        with TemporaryDirectory() as folder:
            ex = Mock(asset_inbox=Path(folder))
            with (patch.object(preview.reader, "_editor", return_value=nullcontext((None, Mock(NativeWindowHandle=10)))),
                  patch.object(preview.reader, "_editor_title", return_value="EasyBuilder Pro V6.10 : Demo.emtp - [10 - Main ]"),
                  patch.object(preview.win32process, "GetWindowThreadProcessId", return_value=(1, 5)),
                  patch.object(preview, "_simulator_children", return_value={6}),
                  patch.object(preview, "_start_simulation") as start,
                  patch.object(preview, "_finish_simulation") as close):
                with self.assertRaisesRegex(RuntimeError, "已运行模拟"):
                    preview.capture_simulation_preview(ex)
                start.assert_not_called()
                close.assert_not_called()

    def test_effective_text_and_numeric_bounds(self):
        controls = [dict(type="text", x=1000, y=100, width=20, height=16, label="EXAMPLE"),
                    dict(type="numeric", x=970, y=575, width=42, height=24,
                         blob_properties={"font_family": "Arial", "font_size": 24, "integer_digits": 3})]
        result = validate_layout(controls)
        self.assertEqual([e["widget_index"] for e in result["warnings"] if e["code"] == "effective_out_of_bounds"],
                         [1, 2])

    def test_generate_keeps_navigation_and_effective_bounds_as_warnings(self):
        ex = Mock()
        ex.check_ebpro_running.return_value = True
        ex.place_widgets.return_value = {"count": 2, "paste_index": 2}
        app = create_app(ex, "test")
        client = TestClient(app, base_url="http://127.0.0.1", headers={"X-API-Key": "test"})
        nav = dict(type="function_key", mode="切换基本窗口", x=10, y=10, width=70, height=40,
                   blob_properties={"window_no": 11})
        clock = dict(type="date_time", x=924, y=13, width=70, height=27,
                     blob_properties=dict(font="Tahoma", font_size=18, show_date=False, show_weekday=False))
        body = {"widgets": [nav, clock]}
        with patch("core.ebpro_canvas_reader.list_project_windows", return_value={"windows": [{"window_no": 10}]}):
            result = client.post("/api/layout/validate", json=body).json()
            self.assertTrue(result["ok"])
            generated = client.post("/api/generate", json=body)
            self.assertEqual(generated.status_code, 200, generated.text)
            for code in ("missing_navigation_target", "effective_out_of_bounds"):
                message = next(w["message"] for w in result["warnings"] if w["code"] == code)
                self.assertIn(message, generated.json()["warnings"])
            ex.place_widgets.assert_called_once()
            nav["blob_properties"]["window_no"] = 10
            self.assertNotIn("missing_navigation_target", [w["code"] for w in
                             client.post("/api/layout/validate", json=body).json()["warnings"]])
        with patch.object(preview, "save_project", return_value={"ok": True}) as save:
            self.assertEqual(client.post("/api/project/save", json={"output_path": "runs/A.emtp"}).status_code, 200)
            save.assert_called_once_with(ex, output_path="runs/A.emtp")
            asyncio.run(app.state.mcp.call_tool("save_project", {"output_path": "runs/B.emtp"}))
            save.assert_called_with(ex, output_path="runs/B.emtp")

    def test_preview_refreshes_simulator_handles_for_taps_and_capture(self):
        frame = np.zeros((60, 100, 3), dtype=np.uint8)
        frame[10:30, 10:30] = 255
        invalid = preview.win32gui.error(1400, "GetClientRect", "Invalid window handle")
        with (TemporaryDirectory() as folder,
              patch.object(preview.reader, "_editor", return_value=nullcontext((None, Mock(NativeWindowHandle=10)))),
              patch.object(preview.reader, "_editor_title", return_value="EasyBuilder Pro : Demo.emtp - [10 - Main ]"),
              patch.object(preview.win32process, "GetWindowThreadProcessId", return_value=(1, 5)),
              patch.object(preview, "_simulator_children", return_value=set()),
              patch.object(preview, "_save", return_value={"project": "Demo.emtp"}),
              patch.object(preview, "_start_simulation"), patch.object(preview, "_finish_simulation") as close,
              patch.object(preview, "_wait_for_simulation", return_value=20),
              patch.object(preview, "_simulation_window", side_effect=[20, 21, 22, 23, 24, 25]) as find,
              patch.object(preview.win32gui, "IsWindow", return_value=True),
              patch.object(preview.win32gui, "GetClientRect", side_effect=[invalid, (0, 0, 0, 0)] + [(0, 0, 100, 60)] * 4),
              patch.object(preview, "_simulation_tap") as click,
              patch.object(preview, "_capture_client", side_effect=[invalid, frame, frame, frame]) as capture,
              patch.object(preview.time, "sleep")):
            result = preview.capture_simulation_preview(Mock(asset_inbox=Path(folder)), navigation=[[1, 2], [3, 4]])
            self.assertTrue(result["render_stable"])
            self.assertTrue(Path(result["path"]).is_file())
        self.assertEqual(find.call_args_list, [call(5, None)] * 6)
        self.assertEqual(click.call_args_list, [call(22, (1, 2)), call(23, (3, 4))])
        self.assertEqual(capture.call_args_list, [call(24)] + [call(25)] * 3)
        close.assert_called_once_with(5)

    def test_main_simulation_window_excludes_keypads_and_prefers_canvas_size(self):
        rects = {20: (0, 0, 1024, 600), 21: (0, 0, 250, 195), 22: (0, 0, 380, 230),
                 23: (0, 0, 1200, 700), 24: (0, 0, 1024, 600)}
        with (patch.object(preview, "_simulator_children", return_value={6}),
              patch.object(preview, "_simulation_windows", return_value=[21, 22, 23, 20]) as windows,
              patch.object(preview, "get_related_window", side_effect=lambda hwnd, _: 20 if hwnd == 21 else None),
              patch.object(preview.win32process, "GetWindowThreadProcessId", return_value=(1, 6)),
              patch.object(preview.win32gui, "GetWindowLong",
                           side_effect=lambda hwnd, _: preview.win32con.WS_EX_TOOLWINDOW if hwnd == 22 else 0),
              patch.object(preview.win32gui, "GetClientRect", side_effect=rects.get) as rect):
            self.assertEqual(preview._simulation_window(5, (1024, 600)), 20)
            self.assertEqual([args[0] for args, _ in rect.call_args_list], [23, 20])
            windows.return_value = [21, 22, 20]
            self.assertEqual(preview._simulation_window(5), 20)
            windows.return_value.append(24)
            with self.assertRaisesRegex(RuntimeError, "多个模拟窗口"):
                preview._simulation_window(5, (1024, 600))

    def test_cmt_viewer_is_scoped_to_the_editor_and_excludes_the_diagnostic_window(self):
        wmi = Mock()
        wmi.ExecQuery.return_value = [SimpleNamespace(ProcessId="12"), SimpleNamespace(ProcessId="13")]
        windows = {
            20: (12, "Qt5QWindowOwnDCIcon", "cMT Viewer ( Simulation )"),
            21: (12, "Qt5QWindowIcon", "诊断器"),
            22: (13, "fltk", "demo"),
            23: (14, "Qt5QWindowOwnDCIcon", "cMT Viewer ( Simulation )"),
        }
        def enumerate_windows(callback, arg):
            for handle in windows:
                callback(handle, arg)
        with (patch("win32com.client.GetObject", return_value=wmi),
              patch.object(preview.win32gui, "EnumWindows", side_effect=enumerate_windows),
              patch.object(preview.win32process, "GetWindowThreadProcessId", side_effect=lambda h: (1, windows[h][0])),
              patch.object(preview.win32gui, "GetClassName", side_effect=lambda h: windows[h][1]),
              patch.object(preview.win32gui, "GetWindowText", side_effect=lambda h: windows[h][2]),
              patch.object(preview.win32gui, "IsWindowVisible", side_effect=lambda h: h != 22)):
            processes = preview._simulator_children(7)
            query = wmi.ExecQuery.call_args.args[0]
            self.assertIn("ParentProcessId=7 AND (", query)
            self.assertIn("'cMTViewer.exe'", query)
            self.assertIn("'gui_e30.exe'", query)
            self.assertEqual(preview._simulation_windows(processes, visible=True), [20])
            self.assertEqual(preview._simulation_windows(processes, visible=False), [20, 22])

    def test_startup_timeout_reaches_the_poll_and_both_public_interfaces(self):
        with patch.object(preview.reader, "_poll", return_value=31) as poll:
            self.assertEqual(preview._wait_for_simulation(1, 5), 31)
            self.assertEqual(poll.call_args.args[0], 90)
            self.assertEqual(preview._wait_for_simulation(1, 5, timeout_seconds=180), 31)
            self.assertEqual(poll.call_args.args[0], 180)
        app = create_app(Mock(), "test")
        capture_original = preview.capture_simulation_preview
        with (TestClient(app, base_url="http://127.0.0.1", headers={"X-API-Key": "test"}) as client,
              patch.object(preview, "capture_simulation_preview", return_value={"ok": True}) as capture):
            for body in ({}, {"timeout_seconds": 15}, {"timeout_seconds": 180}):
                result = client.post("/api/project/simulation-preview", json=body)
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(capture.call_args.kwargs["timeout_seconds"], body.get("timeout_seconds", 90))
                asyncio.run(app.state.mcp.call_tool("capture_simulation_preview", body))
                self.assertEqual(capture.call_args.kwargs["timeout_seconds"], body.get("timeout_seconds", 90))
            for invalid in (14, 181, True, 90.5, "90"):
                with self.subTest(invalid=invalid):
                    result = client.post("/api/project/simulation-preview", json={"timeout_seconds": invalid})
                    self.assertEqual(result.status_code, 422)
                    with self.assertRaises(ValueError):
                        capture_original(Mock(), timeout_seconds=invalid)

    def test_compiler_result_row_can_disappear_while_the_viewer_opens(self):
        from comtypes import COMError
        import uiautomation as auto
        gone = COMError(-2147220991, "result row unavailable", (None, None, None, 0, None))
        with (patch.object(preview, "_simulation_window", side_effect=[None, 94]),
              patch("core.ebpro_table_import._dialog", return_value=82),
              patch.object(auto, "ControlFromHandle", side_effect=gone),
              patch.object(preview.time, "sleep")):
            self.assertEqual(preview._wait_for_simulation(5, 6), 94)

    def test_compile_timeout_stops_and_closes_only_its_own_dialog(self):
        import uiautomation as auto
        dialog = Mock()
        dialog.ListItemControl.return_value.Exists.return_value = False
        def expire_after_poll(_, check):
            check()
            return None
        for current in (82, 83, None):
            with (self.subTest(current=current),
                  patch.object(preview, "_simulation_window", return_value=None),
                  patch("core.ebpro_table_import._dialog", side_effect=[82, current]),
                  patch.object(preview.reader, "_poll", side_effect=expire_after_poll),
                  patch.object(auto, "ControlFromHandle", return_value=dialog),
                  patch.object(preview.win32gui, "EnumChildWindows"),
                  patch.object(preview, "_stop_preview_compile") as stop):
                self.assertIsNone(preview._wait_for_simulation(5, 6, timeout_seconds=15))
                self.assertEqual(stop.call_args_list, [call(82)] if current == 82 else [])
        with (patch.object(preview.win32gui, "IsWindow", side_effect=[True, True, False]),
              patch.object(preview.win32gui, "GetDlgItem", side_effect=lambda _, i: i),
              patch.object(preview.win32gui, "IsWindowVisible", return_value=True),
              patch.object(preview.win32gui, "IsWindowEnabled", return_value=True),
              patch.object(preview.win32gui, "GetWindowText", side_effect=lambda h: "停止" if h == 1508 else "关闭"),
              patch.object(preview.win32gui, "PostMessage") as click,
              patch.object(preview.time, "sleep")):
            preview._stop_preview_compile(82)
            self.assertEqual(click.call_args_list, [call(h, preview.win32con.BM_CLICK, 0, 0) for h in (1508, 1)])

    def test_taps_can_reach_a_keypad_without_making_it_the_capture_target(self):
        with (patch.object(preview.win32gui, "ClientToScreen", return_value=(150, 225)),
              patch.object(preview.win32gui, "WindowFromPoint", return_value=22),
              patch.object(preview.win32gui, "GetAncestor", return_value=21),
              patch.object(preview.win32gui, "GetClassName", return_value="fltk"),
              patch.object(preview.win32process, "GetWindowThreadProcessId", return_value=(1, 6)),
              patch.object(preview.win32gui, "ScreenToClient", return_value=(7, 8)),
              patch.object(preview, "_post_click") as click):
            preview._simulation_tap(20, (50, 125))
        click.assert_called_once_with(21, (7, 8))

    def test_preview_client_allows_rendering_time_after_the_longest_compile(self):
        import mcp_cli
        body = {"timeout_seconds": 180}
        with (patch.object(mcp_cli, "_ensure_service_endpoint"),
              patch.object(mcp_cli, "_resolve_api_key", return_value="test"),
              patch.object(mcp_cli, "_http_json", return_value={"ok": True}) as http):
            mcp_cli.invoke_tool("capture_simulation_preview", body)
            self.assertEqual(http.call_args.kwargs["timeout"], 300)
            mcp_cli.invoke_tool("capture_simulation_preview", body, timeout=245)
            self.assertEqual(http.call_args.kwargs["timeout"], 245)

    def test_finishing_simulation_also_closes_keypad(self):
        with (patch.object(preview, "_simulator_children", side_effect=[{6}, set()]),
              patch.object(preview, "_simulation_windows", return_value=[20, 21]) as windows,
              patch.object(preview.win32gui, "IsWindow", return_value=True),
              patch.object(preview.win32gui, "IsWindowEnabled", side_effect=lambda hwnd: hwnd == 21),
              patch.object(preview.win32gui, "PostMessage") as close,
              patch.object(preview.reader.time, "sleep")):
            preview._finish_simulation(5)
        windows.assert_called_once_with({6}, visible=False)
        self.assertEqual(close.call_args_list, [call(hwnd, preview.win32con.WM_CLOSE, 0, 0) for hwnd in (21, 20)])

    def test_stalled_viewer_is_stopped_only_while_it_still_belongs_to_the_editor(self):
        handle = Mock()
        for recheck, should_stop in (({55}, True), (set(), False)):
            with (self.subTest(still_owned=should_stop),
                  patch.object(preview, "_simulator_children", side_effect=[{55}, recheck]),
                  patch.object(preview.reader, "_poll", side_effect=[None, True]),
                  patch.object(preview.win32api, "OpenProcess", return_value=handle) as opened,
                  patch.object(preview.win32api, "TerminateProcess") as stop):
                preview._finish_simulation(5)
                opened.assert_called_once_with(preview.win32con.PROCESS_TERMINATE, False, 55)
                self.assertEqual(stop.called, should_stop)
        self.assertEqual(handle.Close.call_count, 2)

    def test_timeout_cleanup_catches_viewer_started_after_compiler_disappears(self):
        with (patch.object(preview, "_simulator_children", side_effect=[set(), {55}, set()]),
              patch.object(preview, "_simulation_windows", return_value=[81]),
              patch.object(preview.win32gui, "IsWindow", return_value=True),
              patch.object(preview.win32gui, "IsWindowEnabled", return_value=True),
              patch.object(preview.win32gui, "PostMessage") as close,
              patch.object(preview.time, "monotonic", side_effect=range(15)),
              patch.object(preview.time, "sleep")):
            preview._finish_simulation(5, launch_grace=3)
        close.assert_called_once_with(81, preview.win32con.WM_CLOSE, 0, 0)

    def test_cleanup_failure_preserves_the_initial_preview_error(self):
        initial = preview.PreviewIssue("compile_failed", "工程编译失败。")
        with (TemporaryDirectory() as folder,
              patch.object(preview.reader, "_editor", return_value=nullcontext((None, Mock(NativeWindowHandle=10)))),
              patch.object(preview.reader, "_editor_title", return_value="EasyBuilder Pro : Demo.cmtp - [10 - Main ]"),
              patch.object(preview.win32process, "GetWindowThreadProcessId", return_value=(1, 5)),
              patch.object(preview, "_simulator_children", return_value=set()),
              patch.object(preview, "_save"), patch.object(preview, "_start_simulation"),
              patch.object(preview, "_wait_for_simulation", side_effect=initial),
              patch.object(preview, "_finish_simulation", side_effect=RuntimeError("退出失败")),
              self.assertRaises(preview.PreviewIssue) as err):
            preview.capture_simulation_preview(Mock(asset_inbox=Path(folder)), timeout_seconds=30)
        self.assertIs(err.exception, initial)
        self.assertEqual(str(err.exception.__cause__), "退出失败")

    def test_preview_reports_invalid_window_with_detail(self):
        invalid = preview.win32gui.error(1400, "GetClientRect", "Invalid window handle")
        with patch.object(preview, "_preview", side_effect=invalid), self.assertRaises(preview.PreviewIssue) as error:
            preview.capture_simulation_preview(Mock())
        self.assertEqual(error.exception.details["reason"], "window_handle_invalid")
        self.assertIn("1400", str(error.exception))
