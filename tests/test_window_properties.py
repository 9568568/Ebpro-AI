import asyncio
from contextlib import nullcontext
import json
import threading
import unittest
from unittest.mock import Mock, call, patch

from fastapi.testclient import TestClient
from mcp.server.fastmcp.exceptions import ToolError

from core import ebpro_canvas_reader as reader
from mcp_cli import TOOL_ROUTES, invoke_tool
from server.api_mcp_server import create_app


BASE = dict(window_no=10, name="WINDOW_010", width=1024, height=600, start_x=0, start_y=0,
            underlay_windows=[90], background_color="#E6E6FA")
CHANGED = {**BASE, "name": "监控", "background_color": "#0B1420", "underlay_windows": []}


class WindowPropertyTests(unittest.TestCase):
    def test_validation_runs_before_opening_editor(self):
        executor = Mock()
        cases = [
            {"window_no": True}, {"window_no": 2000}, {"name": "一\n二"}, {"name": "文" * 65},
            {"background_color": "0B1420"}, {"background_color": "#12GG00"},
            {"width": 15}, {"height": 4097}, {"height": True}, {"start_x": -1}, {"start_y": 4096},
            {"underlay_windows": [90, 90]}, {"underlay_windows": [2]}, {"underlay_windows": [10]},
            {"underlay_windows": [True]}, {"underlay_windows": [90, 91, 92, 93]},
            {"underlay_windows": (91,)}, {"underlay_windows": [2000]},
        ]
        for options in cases:
            with self.subTest(options=options), self.assertRaises(ValueError):
                reader.update_window_properties(executor, **{"window_no": 10, **options})
        with self.assertRaises(ValueError):
            reader.get_window_properties(executor, 0)
        for options in ({"background_color": "#123"}, {"underlay_windows": [11]}, {"start_y": -1}):
            with self.subTest(create=options), self.assertRaises(ValueError):
                reader.create_project_window(executor, 11, **options)
        executor._main_window.assert_not_called()

    def test_update_uses_original_executor_lock_and_verifies_after_confirm(self):
        executor = Mock(_lock=threading.Lock(), timeout=.1)
        executor._main_window.return_value = main = Mock(
            NativeWindowHandle=0, Name="EasyBuilder Pro V6.10.02.421s : Test.emtp - [10 - WINDOW_010]")
        dialog, edits, combos = Mock(), {}, []

        def observe(*args):
            self.assertTrue(executor._lock.locked())
            return CHANGED

        with (patch.object(reader, "can_use_native_bridge", return_value=False),
              patch.object(reader, "_existing_window_settings", return_value=nullcontext(dialog)),
              patch.object(reader, "_window_edits", return_value=(edits, combos)),
              patch.object(reader, "_read_window_settings", return_value=BASE),
              patch.object(reader, "_apply_window_settings") as apply,
              patch.object(reader, "_wait_button") as button,
              patch.object(reader, "_read_project_window_settings", side_effect=observe)):
            self.assertEqual(reader.update_window_properties(
                executor, name=" 监控 ", background_color="#0b1420", underlay_windows=[]), CHANGED)
            button.assert_called_once_with(executor, dialog, "1")
            self.assertEqual(apply.call_args.args[-1],
                             dict(name="监控", background_color="#0B1420", underlay_windows=[]))
            self.assertIs(apply.call_args.args[2], main)
        self.assertFalse(executor._lock.locked())
        with self.assertRaisesRegex(RuntimeError, "background_color"):
            reader._verify_window_properties(BASE, CHANGED)

    def test_missing_modal_aborts_before_any_write(self):
        executor = Mock(_lock=threading.Lock())
        executor._require_no_modal.side_effect = RuntimeError("已有对话框")
        with patch.object(reader, "_existing_window_settings") as opened:
            for operation in (reader.get_window_properties, reader.update_window_properties):
                kwargs = {"name": "A"} if operation is reader.update_window_properties else {}
                with self.assertRaisesRegex(RuntimeError, "对话框"):
                    operation(executor, 10, **kwargs)
            opened.assert_not_called()

    def test_fast_window_settings_use_shared_lock_and_keep_public_shape(self):
        executor = Mock(_lock=threading.Lock(), timeout=.1)
        executor._main_window.return_value = Mock(
            ProcessId=23, NativeWindowHandle=0,
            Name="EasyBuilder Pro V6.10.02.421s : Test.emtp - [10 - WINDOW_010]")

        def read(*args, **kwargs):
            self.assertTrue(executor._lock.locked())
            self.assertEqual(args, (23, executor.ebpro_executable, 10))
            return CHANGED if kwargs else BASE

        with (patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "get_window_properties_native", side_effect=read),
              patch.object(reader, "update_window_properties_native", side_effect=read),
              patch.object(reader, "_existing_window_settings") as dialog):
            self.assertEqual(reader.get_window_properties(executor), BASE)
            self.assertEqual(reader.update_window_properties(executor, name="监控"), CHANGED)
            dialog.assert_not_called()

    def test_fast_update_does_not_open_dialog_after_a_write_error(self):
        executor = Mock(_lock=threading.Lock(), timeout=.1)
        executor._main_window.return_value = Mock(
            NativeWindowHandle=0, Name="EasyBuilder Pro V6.10.02.421s : Test.emtp - [10 - WINDOW_010]")
        with (patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "update_window_properties_native", side_effect=RuntimeError("读回失败")),
              patch.object(reader, "_existing_window_settings") as dialog):
            with self.assertRaisesRegex(RuntimeError, "读回失败"):
                reader.update_window_properties(executor, name="监控")
            dialog.assert_not_called()

    def test_underlay_reorder_clears_changed_slots_first(self):
        combos = [Mock() for _ in range(3)]
        with (patch.object(reader, "_edit_value", side_effect=["90. A", "91. B", "无"]),
              patch.object(reader, "_choose_underlay") as choose):
            reader._apply_window_settings(None, None, None, None, {}, combos, {"underlay_windows": [91, 90]})
        self.assertEqual([entry.args[-2:] for entry in choose.call_args_list], [
            (combos[0], None), (combos[1], None), (combos[0], 91), (combos[1], 90), (combos[2], None)])


class WindowPropertyServiceTests(unittest.TestCase):
    def test_routes_forward_current_or_explicit_window_and_partial_changes(self):
        executor = Mock()
        app = create_app(executor, "property-key")
        headers = {"X-API-Key": "property-key"}
        path = "/api/windows/properties"
        params = dict(window_no=10, background_color="#0B1420", underlay_windows=[])
        with (TestClient(app, base_url="http://127.0.0.1") as client,
              patch.object(reader, "get_window_properties", return_value=BASE) as get,
              patch.object(reader, "update_window_properties", return_value=CHANGED) as update,
              patch.object(reader, "create_project_window", return_value={"ok": True}) as create):
            self.assertEqual(client.get(path).status_code, 401)
            self.assertEqual(client.post(path, json=params).status_code, 401)
            self.assertEqual(client.get(path, headers=headers).json(), BASE)
            reply = asyncio.run(app.state.mcp.call_tool("get_window_properties", {"window_no": 10}))
            self.assertEqual(json.loads(reply[0].text), BASE)
            self.assertEqual(get.call_args_list, [call(executor, None), call(executor, 10)])
            self.assertEqual(client.post(path, json=params, headers=headers).json(), CHANGED)
            reply = asyncio.run(app.state.mcp.call_tool("update_window_properties", params))
            self.assertEqual(json.loads(reply[0].text), CHANGED)
            self.assertEqual(update.call_args_list, [
                call(executor, 10, background_color="#0B1420", underlay_windows=[]),
                call(executor, 10, background_color="#0B1420", underlay_windows=[]),
            ])
            extra = {**params, "window_no": 11, "start_x": 0, "start_y": 41}
            self.assertEqual(client.post("/api/windows/create", json=extra, headers=headers).status_code, 200)
            asyncio.run(app.state.mcp.call_tool("create_project_window", extra))
            self.assertEqual(create.call_count, 2)
            self.assertEqual(create.call_args.kwargs["underlay_windows"], [])
            self.assertEqual(create.call_args.kwargs["start_x"], 0)

    def test_validation_and_error_redaction_on_both_interfaces(self):
        executor = Mock()
        app = create_app(executor, "property-key")
        headers = {"X-API-Key": "property-key"}
        path = "/api/windows/properties"
        with TestClient(app, base_url="http://127.0.0.1") as client:
            self.assertEqual(client.get(path, params={"window_no": 2000}, headers=headers).status_code, 422)
            for json_data in ({"extra": 10}, {"underlay_windows": [True]}, {"start_x": "10"},
                              {"background_color": "#ABC"}, {"width": 5000}, {"underlay_windows": [90, 90]}):
                with self.subTest(json_data=json_data):
                    self.assertEqual(client.post(path, json=json_data, headers=headers).status_code, 422)
            with patch.object(reader, "update_window_properties", side_effect=RuntimeError("DLL 失败")):
                response = client.post(path, json={"name": "监控"}, headers=headers)
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()["detail"], "高速通道 失败")
                with self.assertRaisesRegex(ToolError, "高速通道"):
                    asyncio.run(app.state.mcp.call_tool("update_window_properties", {"name": "监控"}))
            app.state.accepting_requests = False
            self.assertEqual(client.get(path, headers=headers).status_code, 503)
            self.assertEqual(client.post(path, json={}, headers=headers).status_code, 503)
            with self.assertRaisesRegex(ToolError, "服务正在关闭"):
                asyncio.run(app.state.mcp.call_tool("get_window_properties", {}))

    def test_direct_cli_forwards_query_and_json(self):
        path = "/api/windows/properties"
        self.assertEqual(TOOL_ROUTES["get_window_properties"], ("GET", path, True))
        self.assertEqual(TOOL_ROUTES["update_window_properties"], ("POST", path, False))
        with (patch("mcp_cli._ensure_service_endpoint"), patch("mcp_cli._resolve_api_key", return_value="test-key"),
              patch("mcp_cli._base_url", return_value="http://127.0.0.1:18888"),
              patch("mcp_cli._http_json", return_value=BASE) as request):
            self.assertEqual(invoke_tool("get_window_properties", {"window_no": 10}), BASE)
            self.assertEqual(request.call_args.args[:2], ("GET", "http://127.0.0.1:18888" + path + "?window_no=10"))
            changes = {"underlay_windows": [], "background_color": "#0B1420"}
            invoke_tool("update_window_properties", changes)
            self.assertEqual(request.call_args.args[:2], ("POST", "http://127.0.0.1:18888" + path))
            self.assertEqual(request.call_args.kwargs["body"], changes)
