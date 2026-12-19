"""Unit tests for native bridge v3 client, native window switching, and native batch paste."""
from contextlib import nullcontext
import ast
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import sys
import threading
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from fastapi.testclient import TestClient
from mcp.server.fastmcp.exceptions import ToolError

from core import ebpro_canvas_reader as reader
from core import ebpro_executor as executor
from core import ebpro_native_bridge as bridge
from server.api_mcp_server import create_app


ROOT = Path(__file__).resolve().parents[1]
SENSITIVE = re.compile(
    r"内存|直注|注入|DLL|挂载|桥接|命名管道|CEBDoc|PasteFromMemory|ebpro_bridge|ebpro_attach",
    re.IGNORECASE,
)


class NativeBridgeWireTests(unittest.TestCase):
    def test_inflight_editor_request_times_out_or_stops_when_process_exits(self):
        for outcome, fragment in ((bridge._WAIT_TIMEOUT, "响应超时"),
                                  (bridge._WAIT_SIGNALED + 1, "未找到运行中")):
            api = Mock()
            api.CreateEventW.return_value = 321
            api.WaitForSingleObject.side_effect = [bridge._WAIT_TIMEOUT, bridge._WAIT_SIGNALED]
            api.WaitForMultipleObjects.return_value = outcome
            api.ReadFile.return_value = False
            with (self.subTest(outcome=outcome),
                  patch.object(bridge.ctypes, "get_last_error", return_value=bridge._ERROR_IO_PENDING)):
                stream = bridge._EditorStream(123, 456, api)
                with self.assertRaisesRegex(RuntimeError, fragment):
                    stream.read(128)
            self.assertLessEqual(api.WaitForMultipleObjects.call_args.args[-1], 15000)
            api.CancelIo.assert_called_once_with(123)
            api.GetOverlappedResult.assert_not_called()
            api.CloseHandle.assert_called_once_with(321)

    def test_local_transport_round_trip_without_pywin32(self):
        from core.editor_transport_check import verify_editor_transport

        absent = dict.fromkeys(("pywintypes", "win32api", "win32event", "win32file", "win32pipe"))
        with patch.dict(sys.modules, absent):
            verify_editor_transport()

    def test_packaged_self_check_uses_own_process_and_requires_creation_time(self):
        import main

        with (patch.object(sys, "argv", ["main.py", "--verify-editor-transport"]),
              patch.object(executor, "_project_id", wraps=executor._project_id) as identify):
            self.assertEqual(main.main(), 0)
            identify.assert_called_once_with(os.getpid(), "Demo")
            identify.return_value = hashlib.sha256(f"{os.getpid()}|None|Demo".encode()).hexdigest()
            self.assertEqual(main.main(), 1)
            identify.side_effect = ModuleNotFoundError("win32timezone")
            self.assertEqual(main.main(), 1)

    def test_online_commands_check_running_exe_on_custom_installation_path(self):
        default = ROOT / "test-editor" / "EasyBuilder Pro.exe"
        actual = ROOT / "matched-editor" / "EasyBuilder Pro.exe"
        main = SimpleNamespace(ProcessId=1234)
        pong = (0, 19, bridge._WRITE_SAFETY_REVISION, bytes(16), bytes(16), bytes(16), "", b"")
        api = Mock()
        api.OpenProcess.return_value = 567

        def query(_process, _flags, result, _size):
            result.value = str(actual)
            return True

        api.QueryFullProcessImageNameW.side_effect = query
        with (patch.dict("os.environ", {"WEINTEK_EBPRO_EXE": ""}),
              patch.object(bridge, "is_native_bridge_available", return_value=True),
              patch.object(bridge, "_kernel32", return_value=api),
              patch.object(bridge, "_verify_editor_build") as verify,
              patch.object(bridge, "_pipe_call", return_value=pong) as call):
            self.assertTrue(bridge.can_use_native_bridge(main, default))
            self.assertEqual(bridge.read_canvas_native(main.ProcessId, default, 19), b"")
            self.assertEqual(verify.call_count, 2)
            verify.assert_called_with(actual)
            api.OpenProcess.assert_called_with(0x1000, False, main.ProcessId)
            self.assertEqual(api.CloseHandle.call_count, 2)
            call.assert_called_with(main.ProcessId, bridge.CMD_READ_CANVAS, 19)
            with patch.dict("os.environ", {"WEINTEK_EBPRO_EXE": str(default)}):
                self.assertFalse(bridge.can_use_native_bridge(main, default))
                with self.assertRaisesRegex(RuntimeError, "操作已停止"):
                    bridge.read_canvas_native(main.ProcessId, default, 19)
            self.assertEqual(verify.call_count, 2)
            self.assertEqual(call.call_count, 2)

    def test_picture_import_only_reports_pre_start_rejections_as_unavailable(self):
        path = Path("editor.exe")
        rejected = (97, 0, 0, bytes(16), bytes(16), bytes(16), "", b"")
        with (patch.object(bridge, "ensure_attached") as start,
              patch.object(bridge, "_pipe_call", return_value=rejected) as call):
            for status in (97, 98):
                call.return_value = (status, *rejected[1:])
                with self.assertRaises(bridge.NativeOperationUnavailable):
                    bridge.import_picture_pair_native(1234, path, Path("a.png"), Path("b.png"))
            call.return_value = (20, *rejected[1:])
            with self.assertRaisesRegex(RuntimeError, "导入图片失败.*20") as error:
                bridge.import_picture_pair_native(1234, path, Path("a.png"), Path("b.png"))
            self.assertNotIsInstance(error.exception, bridge.NativeOperationUnavailable)
            start.side_effect = RuntimeError("无法读取 EasyBuilder Pro 程序。")
            with self.assertRaisesRegex(RuntimeError, "操作已停止"):
                bridge.import_picture_pair_native(1234, path, Path("a.png"), Path("b.png"))
            self.assertEqual(call.call_count, 3)

    def test_switch_window_native_parses_signed_active_window(self):
        with (patch.object(bridge, "ensure_attached", return_value="pong v3"),
              patch.object(bridge, "_pipe_call", return_value=(0, 14, 0, b"\x00" * 16, b"\x00" * 16, b"\x00" * 16, "switched to window 14", b"")) as call):
            result = bridge.switch_window_native(1234, ROOT / "test-editor" / "EasyBuilder Pro.exe", 14)
        self.assertEqual(result, {"active_window": 14, "message": "已切换到窗口 14。"})
        call.assert_called_once_with(1234, bridge.CMD_SWITCH_WINDOW, 14)

    def test_switch_receipt_must_name_the_requested_page(self):
        with (patch.object(bridge, "ensure_attached"),
              patch.object(bridge, "_pipe_call", return_value=(0, 11, 0, b"", b"", b"", "", b"")) as call,
              self.assertRaisesRegex(RuntimeError, "预期 14，回读 11")):
            bridge.switch_window_native(1234, ROOT / "test-editor" / "EasyBuilder Pro.exe", 14)
        call.assert_called_once()

    def test_paste_blobs_native_packs_length_prefixed_payload(self):
        blobs = [b"AAAA", b"BBBBBB"]
        expected_payload = struct.pack("<I", 4) + b"AAAA" + struct.pack("<I", 6) + b"BBBBBB"
        with (patch.object(bridge, "ensure_attached", return_value="pong v3"),
              patch.object(bridge, "_pipe_call", return_value=(0, 2, 12, b"\x00" * 16, b"\x00" * 16, b"\x00" * 16, "pasted=2 win=12", b"")) as call):
            res = bridge.paste_blobs_native(1234, ROOT / "test-editor" / "EasyBuilder Pro.exe", blobs, window_no=12)
        self.assertEqual(res, {"pasted": 2, "active_window": 12, "message": "已写入 2 个控件。"})
        call.assert_called_once_with(1234, bridge.CMD_PASTE_BLOBS, 12, 2, expected_payload)

    def test_paste_blobs_native_partial_failure_attaches_pasted_count(self):
        with (patch.object(bridge, "ensure_attached", return_value="pong v3"),
              patch.object(bridge, "_pipe_call", return_value=(20, 3, 10, b"\x00" * 16, b"\x00" * 16, b"\x00" * 16, "PasteFromMemory failed at index 3", b""))):
            with self.assertRaises(RuntimeError) as ctx:
                bridge.paste_blobs_native(1234, ROOT / "test-editor" / "EasyBuilder Pro.exe", [b"1", b"2", b"3", b"4"])
        self.assertEqual(ctx.exception.pasted_count, 3)
        self.assertEqual(ctx.exception.active_window, 10)
        self.assertIn("状态码 20", str(ctx.exception))
        self.assertNotRegex(str(ctx.exception), SENSITIVE)

    def test_paste_reports_canvas_modal_and_protection_errors_without_retry(self):
        for status, message in ((12, "可写入的活动画布"), (31, "可写入的活动画布"),
                                (45, "待处理的对话框"), (96, "写入保护已触发")):
            response = (status, 1, 10, bytes(16), bytes(16), bytes(16), "internal 0xC0000005", b"")
            with (self.subTest(status=status),
                  patch.object(bridge, "ensure_attached"),
                  patch.object(bridge, "_pipe_call", return_value=response) as pending):
                with self.assertRaisesRegex(RuntimeError, message) as error:
                    bridge.paste_blobs_native(1234, Path("editor.exe"), [b"one", b"two"])
            self.assertEqual((error.exception.pasted_count, error.exception.active_window), (1, 10))
            self.assertNotIn("0xC0000005", str(error.exception))
            self.assertNotRegex(str(error.exception), SENSITIVE)
            pending.assert_called_once()

    def test_paste_fault_retains_private_stage_without_blocking_independent_command(self):
        fault = struct.pack("<III", 0xC0000005, 4, 0x872AE0).ljust(16, b"\0")
        empty = bytes(16)
        editor = Path("editor.exe")
        pong = (0, 10, bridge._WRITE_SAFETY_REVISION, empty, empty, empty, "", b"")
        paste = (96, 1, 10, fault, empty, empty, "", b"")
        imported = (0, 1, 0, bytes.fromhex("01000000000000000000000000000000"),
                    bytes.fromhex("02000000000000000000000000000000"),
                    bytes.fromhex("03000000000000000000000000000000"), "", b"")
        with (patch.object(bridge, "_online_editor_path", return_value=editor),
              patch.object(bridge, "_verify_editor_build"),
              patch.object(bridge, "is_native_bridge_available", return_value=True),
              patch.object(bridge, "_pipe_call", side_effect=[pong, paste, pong, imported])):
            with self.assertRaisesRegex(RuntimeError, "写入保护已触发") as error:
                bridge.paste_blobs_native(12, editor, [b"one", b"two", b"three"])
            self.assertEqual(error.exception.failed_widget_index, 1)
            self.assertEqual(error.exception._editor_diagnostics,
                             {"code": 0xC0000005, "stage": 4, "address_rva": 0x872AE0})
            self.assertNotIn("0xC0000005", str(error.exception))
            bridge.import_picture_pair_native(12, editor, Path("a.png"), Path("b.png"))

    def test_previous_fault_is_not_attributed_to_a_new_control(self):
        detail = struct.pack("<IIII", 0xC0000005, 4, 0x123, 1)
        response = (96, 0, 0xFFFFFFFF, detail, bytes(16), bytes(16), "", b"")
        with (patch.object(bridge, "ensure_attached"),
              patch.object(bridge, "_pipe_call", return_value=response),
              self.assertRaises(RuntimeError) as error):
            bridge.paste_blobs_native(1234, Path("editor.exe"), [b"one"])
        self.assertFalse(hasattr(error.exception, "failed_widget_index"))
        self.assertEqual(error.exception.pasted_count, 0)
        self.assertEqual(error.exception._editor_diagnostics["stage"], 4)

    def test_inconsistent_write_count_is_not_reported_as_success(self):
        for status, count in [(0, 0), (0, 2), (96, 2)]:
            response = (status, count, 10, bytes(16), bytes(16), bytes(16), "", b"")
            with (self.subTest(status=status, count=count), patch.object(bridge, "ensure_attached"),
                  patch.object(bridge, "_pipe_call", return_value=response),
                  self.assertRaisesRegex(RuntimeError, "无法确认")):
                bridge.paste_blobs_native(1234, Path("editor.exe"), [b"one"])

    def test_preflight_distinguishes_old_revision_from_protected_session(self):
        for status, error, message in ((0, bridge.NativeOperationUnavailable, "界面方式"),
                                       (96, bridge._EditorSessionStopped, "写入保护已触发")):
            response = (status, 10, 0, bytes(16), bytes(16), bytes(16), "internal detail", b"")
            with (self.subTest(status=status),
                  patch.object(bridge, "is_native_bridge_available", return_value=True),
                  patch.object(bridge, "_online_editor_path", return_value=Path("editor.exe")),
                  patch.object(bridge, "_verify_editor_build"),
                  patch.object(bridge, "_pipe_call", return_value=response) as pending,
                  patch.object(bridge.subprocess, "run") as restart):
                with self.assertRaisesRegex(error, message):
                    bridge.import_picture_pair_native(1234, Path("editor.exe"), Path("a.png"), Path("b.png"))
            pending.assert_called_once()
            restart.assert_not_called()

    def test_connection_and_startup_failures_hide_system_details(self):
        with patch.object(bridge, "_open_pipe", side_effect=OSError("命名管道 ebpro_bridge_v3.dll")):
            with self.assertRaisesRegex(OSError, "^高速通道连接失败。$") as ctx:
                bridge._pipe_call(1234, bridge.CMD_PING)
        self.assertTrue(ctx.exception.__suppress_context__)

        with (patch.object(bridge, "is_native_bridge_available", return_value=True),
              patch.object(bridge, "_online_editor_path", return_value=Path("editor.exe")),
              patch.object(bridge, "_verify_editor_build"),
              patch.object(bridge, "_pipe_call", side_effect=FileNotFoundError(2, "无", None, 2)),
              patch.object(bridge.subprocess, "run",
                           return_value=SimpleNamespace(returncode=3, stderr="挂载 DLL 失败"))):
            with self.assertRaisesRegex(RuntimeError, r"^高速通道启动失败（状态码 3）。$"):
                bridge.ensure_attached(1234, Path("editor.exe"))

    def test_policy_denial_during_connection_never_starts_another_action(self):
        for code in (5, 1314, 1260, 0x80070005, 0xC0000022):
            error = OSError("private")
            error.winerror = code
            with (self.subTest(code=code), patch.object(bridge, "is_native_bridge_available", return_value=True),
                  patch.object(bridge, "_online_editor_path"), patch.object(bridge, "_verify_editor_build"),
                  patch.object(bridge, "_open_pipe", side_effect=error) as request,
                  patch.object(bridge.subprocess, "run") as start):
                with self.assertRaisesRegex(bridge.NativeOperationUnavailable, "当前权限"):
                    bridge.import_picture_pair_native(1, Path("editor"), Path("a.png"), Path("b.png"))
                request.assert_called_once()
                start.assert_not_called()

    def test_helper_access_denial_marks_native_operation_unavailable(self):
        with (patch.object(bridge, "is_native_bridge_available", return_value=True),
              patch.object(bridge, "_online_editor_path"), patch.object(bridge, "_verify_editor_build"),
              patch.object(bridge, "_pipe_call", side_effect=FileNotFoundError(2, "无", None, 2)),
              patch.object(bridge.subprocess, "run", return_value=SimpleNamespace(
                  returncode=3, stderr=b"OpenProcess(12) failed: 5\n"))):
            with self.assertRaisesRegex(bridge.NativeOperationUnavailable, "当前权限") as caught:
                bridge.paste_blobs_native(12, Path("editor"), [b"example"])
            self.assertNotIn("OpenProcess", str(caught.exception))

    def test_wire_message_is_discarded(self):
        payload = struct.pack(bridge._RESP_FMT, 0, 14, 0, 0, bytes(16), bytes(16),
                              bytes(16), b"CEBDoc::PasteFromMemory")
        stream = MagicMock()
        stream.read.return_value = payload
        with patch.object(bridge, "_open_pipe", return_value=nullcontext(stream)):
            response = bridge._pipe_call(1234, bridge.CMD_PING)
        self.assertEqual(response[6], "")

    def test_list_windows_native_decodes_trailing_entries(self):
        extra = struct.pack("<2I2I", 10, 3, 12, 0)
        with (patch.object(bridge, "ensure_attached", return_value="pong v3"),
              patch.object(bridge, "_pipe_call", return_value=(0, 10, 2, b"\x00" * 16, b"\x00" * 16, b"\x00" * 16, "active=10 count=2", extra))):
            res = bridge.list_windows_native(1234, ROOT / "test-editor" / "EasyBuilder Pro.exe")
        self.assertEqual(res["active_window"], 10)
        self.assertEqual(res["windows"], [
            {"window_no": 10, "is_open": True, "is_active": True},
            {"window_no": 12, "is_open": False, "is_active": False},
        ])

    def test_list_windows_native_reads_unicode_names_and_recognizes_legacy_response(self):
        path = Path("editor.exe")
        encoded = "操作 [A]".encode("utf-16-le")
        names = struct.pack("<3I512s", 19, 3, len(encoded) // 2, encoded)
        response = (0, 19, 1, bytes(16), bytes(16), bytes(16), "", names)
        with (patch.object(bridge, "ensure_attached"),
              patch.object(bridge, "_pipe_call", return_value=response) as call):
            result = bridge.list_windows_native(1234, path, include_names=True)
            call.assert_called_once_with(1234, bridge.CMD_GET_WINDOWS, 1)
            self.assertEqual(result["windows"][0]["name"], "操作 [A]")
            call.return_value = (*response[:-1], struct.pack("<2I", 19, 3))
            with self.assertRaises(bridge.NativeOperationUnavailable):
                bridge.list_windows_native(1234, path, include_names=True)
            call.return_value = (*response[:-1], names[:-1])
            with self.assertRaisesRegex(RuntimeError, "结果不完整"):
                bridge.list_windows_native(1234, path, include_names=True)

    def test_canvas_wire_confirms_target_window_and_uses_safe_fallback_statuses(self):
        path = Path("editor.exe")
        response = (0, 19, 0, bytes(16), bytes(16), bytes(16), "", b"archive")
        with (patch.object(bridge, "ensure_attached"),
              patch.object(bridge, "_pipe_call", return_value=response) as call):
            self.assertEqual(bridge.read_canvas_native(1234, path, 19), b"archive")
            call.assert_called_once_with(1234, bridge.CMD_READ_CANVAS, 19)
            call.return_value = (*response[:-1], b"")
            self.assertIsNone(bridge.clear_canvas_native(1234, path, 19))
            call.assert_called_with(1234, bridge.CMD_CLEAR_CANVAS, 19)
            for status in (97, 98):
                call.return_value = (status, *response[1:])
                with self.assertRaises(bridge.NativeOperationUnavailable):
                    bridge.create_window_native(1234, path, 19, name="窗口", width=420, height=240)
            call.assert_called_with(1234, bridge.CMD_CREATE_WINDOW, 19, 1,
                                    struct.pack("<I4iI4H256s", 7, 420, 240, 0, 0, 0,
                                                0, 0, 0, 2, "窗口".encode("utf-16-le")))
            call.return_value = (34, *response[1:])
            with self.assertRaisesRegex(RuntimeError, "状态码 34") as exc:
                bridge.clear_canvas_native(1234, path, 19)
            self.assertNotIsInstance(exc.exception, bridge.NativeOperationUnavailable)
            call.return_value = (0, 20, *response[2:])
            with self.assertRaisesRegex(RuntimeError, "活动窗口"):
                bridge.read_canvas_native(1234, path, 19)

    def test_exact_canvas_entries_validate_count_and_active_window(self):
        path = Path("editor.exe")
        entry = (0x02, -2, 15, 50, 15)
        data = struct.pack("<I4i", *entry)
        with (patch.object(bridge, "ensure_attached"),
              patch.object(bridge, "_pipe_call") as call):
            tail = (bytes(16), bytes(16), bytes(16), "", data)
            call.return_value = (0, 19, 1, *tail)
            self.assertEqual(bridge.enumerate_canvas_native(1234, path, 19), [entry])
            call.assert_called_with(1234, bridge.CMD_ENUM_CANVAS_OBJECTS, 19)
            call.return_value = (0, 19, 2, *tail)
            with self.assertRaisesRegex(RuntimeError, "结果不完整"):
                bridge.enumerate_canvas_native(1234, path, 19)
            call.return_value = (0, 20, 1, *tail)
            with self.assertRaisesRegex(RuntimeError, "活动窗口"):
                bridge.enumerate_canvas_native(1234, path, 19)

    def test_window_settings_round_trip_and_partial_fields(self):
        path = Path("editor.exe")
        name = "温度𠀀".encode("utf-16-le")
        data = struct.pack("<I4iI4H256s", 127, 420, 240, 0, 38, 0x20140B, 91, 92, 0, 4, name)
        response = (0, 19, 0, bytes(16), bytes(16), bytes(16), "", data)
        with (patch.object(bridge, "ensure_attached"),
              patch.object(bridge, "_pipe_call", return_value=response) as call):
            expected = {"window_no": 19, "name": "温度𠀀", "width": 420, "height": 240,
                        "start_x": 0, "start_y": 38, "background_color": "#0B1420", "underlay_windows": [91, 92]}
            self.assertEqual(bridge.get_window_properties_native(1234, path), expected)
            call.assert_called_once_with(1234, bridge.CMD_GET_WINDOW_PROPS, 0xFFFFFFFF, 1, b"")
            self.assertEqual(bridge.update_window_properties_native(
                1234, path, 19, start_x=0, underlay_windows=[91, 92]), expected)
            call.assert_called_with(1234, bridge.CMD_SET_WINDOW_PROPS, 19, 1,
                                    struct.pack("<I4iI4H256s", 72, 0, 0, 0, 0, 0, 91, 92, 0, 0, b""))
            bridge.update_window_properties_native(1234, path, 19, underlay_windows=[])
            self.assertEqual(struct.unpack("<I4iI4H256s", call.call_args.args[-1])[:10],
                             (64, 0, 0, 0, 0, 0, 0, 0, 0, 0))
            call.return_value = (44, *response[1:])
            with self.assertRaisesRegex(RuntimeError, "状态码 44") as error:
                bridge.update_window_properties_native(1234, path, 19, start_y=38)
            self.assertNotIsInstance(error.exception, bridge.NativeOperationUnavailable)


class PublicMessageTests(unittest.TestCase):
    def test_shipped_guide_has_valid_change_and_preview_examples(self):
        from core.public_messages import public_text
        from server.api_mcp_server import SimulationPreviewRequest

        guide = (ROOT / "packaging/deepseek-folder/AGENTS.md").read_text(encoding="utf-8")
        self.assertEqual(public_text(guide), guide)
        for name in ("read_active_canvas", "object_ref", "plan_hmi_change", "apply_hmi_change",
                     "update_object", "delete_object", "delete_window", "confirm=true",
                     "blob_properties.window_no", "capture_simulation_preview"):
            self.assertIn(name, guide)
        change_examples = [json.loads(s) for s in re.findall(r'`changes=(\{[^\n`]+\})`', guide)]
        self.assertGreaterEqual(len(change_examples), 2)
        for example in change_examples:
            executor.EBProExecutor.validate_dialog_fields(example)
        preview = re.search(r'`(\{"window_no":135,"navigation":[^`]+\})`', guide)
        self.assertIsNotNone(preview)
        self.assertTrue(SimulationPreviewRequest.model_validate_json(preview[1]).navigation)

    def test_user_facing_literals_exclude_implementation_terms(self):
        targets = {"core/ebpro_executor.py": "log", "core/ebpro_native_bridge.py": "RuntimeError"}
        for relative, name in targets.items():
            tree = ast.parse((ROOT / relative).read_text(encoding="utf-8-sig"))
            calls = [node for node in ast.walk(tree)
                     if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name]
            self.assertTrue(calls, relative)
            for call in calls:
                for node in ast.walk(call):
                    if isinstance(node, ast.Constant) and isinstance(node.value, str):
                        with self.subTest(file=relative, line=call.lineno):
                            self.assertNotRegex(node.value, SENSITIVE)
        for relative in ("packaging/deepseek-folder/AGENTS.md", "packaging/deepseek-folder/先看这里.txt",
                         "skills/weintek-ai-studio/SKILL.md", "README.md"):
            with self.subTest(file=relative):
                self.assertNotRegex((ROOT / relative).read_text(encoding="utf-8-sig"), SENSITIVE)

    def test_api_and_mcp_remove_internal_terms_from_errors_and_logs(self):
        logs = []
        runner = Mock()
        runner.place_widgets.side_effect = RuntimeError("CEBDoc 写入失败，状态码 20")
        app = create_app(runner, "test-key", log_callback=logs.append)
        args = {"widgets": [{"x": 0, "y": 0, "width": 20, "height": 20}]}
        auth = {"X-API-Key": "test-key"}
        with TestClient(app, base_url="http://127.0.0.1") as client:
            reply = client.post("/api/generate", headers=auth, json=args)
            self.assertEqual(reply.status_code, 503)
            self.assertNotRegex(reply.text, SENSITIVE)
            self.assertIn("状态码 20", reply.json()["detail"])
            invalid = client.post("/api/windows/switch", headers=auth, json={"window_no": "ebpro_bridge_v3.dll"})
            self.assertEqual(invalid.status_code, 422)
            self.assertNotRegex(invalid.text, SENSITIVE)
            invalid = client.post("/api/windows/switch", headers=auth, json={
                "window_no": {"DLL": "CEBDoc"},
            })
            self.assertEqual(invalid.status_code, 422)
            self.assertNotRegex(invalid.text, SENSITIVE)
        with self.assertRaises(ToolError) as ctx:
            asyncio.run(app.state.mcp.call_tool("generate_hmi_widgets", args))
        self.assertNotRegex(str(ctx.exception), SENSITIVE)
        self.assertNotRegex("\n".join(logs), SENSITIVE)


class NativeExecutorAndSwitchIntegrationTests(unittest.TestCase):
    def test_foreground_permission_error_uses_switch_and_attached_input(self):
        runner = executor.EBProExecutor()
        with (patch.object(runner, "_checked_editor_hwnd", return_value=123),
              patch("win32gui.SendMessageTimeout"),
              patch("win32gui.IsIconic", return_value=False),
              patch("win32gui.GetForegroundWindow", side_effect=[99, 99, 99, 123]),
              patch("win32gui.SetForegroundWindow", side_effect=[PermissionError(), None]) as foreground,
              patch("ctypes.windll.user32.SwitchToThisWindow") as switch,
              patch.object(executor, "_attached_input", return_value=nullcontext()) as attach):
            runner._activate(Mock())
        self.assertEqual(foreground.call_count, 2)
        switch.assert_called_once_with(123, True)
        attach.assert_called_once_with(99)

    def test_denied_process_query_leaves_editor_available_to_standard_paste(self):
        api = Mock()
        api.OpenProcess.return_value = 0
        with (patch.object(bridge, "_kernel32", return_value=api),
              patch.object(bridge.ctypes, "get_last_error", return_value=5),
              patch("win32gui.IsWindow", return_value=True),
              patch("win32gui.GetClassName", return_value="EasyBuilderPro"),
              patch("win32process.GetWindowThreadProcessId", return_value=(9, 12))):
            with self.assertRaises(bridge.NativeOperationUnavailable):
                bridge.running_editor_path(12)
            self.assertEqual(executor.EBProExecutor._editor_pid(123), 12)

    def test_confirmed_groups_are_not_repeated_when_next_group_is_unavailable(self):
        runner = executor.EBProExecutor()
        widgets = [dict(type="line", x=x, y=10, width=10, height=1) for x in range(3)]
        auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext)
        win = Mock(ProcessId=4321, NativeWindowHandle=123)
        with (patch.dict(sys.modules, {"uiautomation": auto}),
              patch.object(executor, "_MAX_PASTE_GROUP", 2),
              patch.object(runner, "_main_window", return_value=win),
              patch.object(runner, "_checked_editor_hwnd", return_value=123),
              patch.object(runner, "_require_no_modal"),
              patch.object(runner, "_activate"), patch.object(runner, "_focus_canvas"),
              patch.object(runner, "_register_addresses"),
              patch.object(runner, "place_single_widget") as place,
              patch.object(reader, "read_active_canvas") as read,
              patch.object(reader, "switch_project_window") as switch,
              patch.object(bridge, "can_use_native_bridge", return_value=True),
              patch.object(bridge, "paste_blobs_native", side_effect=[
                  {"pasted": 2, "active_window": 10}, bridge.NativeOperationUnavailable()])):
            result = runner.place_widgets(widgets, lambda _: None)
        self.assertEqual(result["mode"], "clipboard")
        self.assertEqual(runner.paste_index, 2)
        self.assertEqual(place.call_args.args[0]["x"], 2)
        place.assert_called_once()
        switch.assert_called_once_with(runner, 10, prefer_native=False)
        read.assert_not_called()

    def test_standard_paste_skips_status_bar_and_canvas_copy(self):
        runner = executor.EBProExecutor()
        auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext, WalkControl=Mock())
        window = Mock(ProcessId=5432, NativeWindowHandle=123)
        widget = dict(type="line", x=10, y=10, width=80, height=1)
        with (patch.dict(sys.modules, {"uiautomation": auto}),
              patch.object(runner, "_main_window", return_value=window),
              patch.object(runner, "_checked_editor_hwnd", return_value=123),
              patch.object(runner, "_require_no_modal"), patch.object(runner, "_activate"),
              patch.object(runner, "_focus_canvas"), patch.object(runner, "_register_addresses"),
              patch.object(bridge, "can_use_native_bridge", return_value=False),
              patch.object(reader, "switch_project_window") as switch,
              patch.object(reader, "read_active_canvas") as read,
              patch.object(runner, "place_single_widget") as place,
              patch.object(bridge, "paste_blobs_native") as batch):
            self.assertEqual(runner.place_widgets([widget], lambda _: None, window_no=10)["mode"], "clipboard")
        place.assert_called_once()
        batch.assert_not_called()
        read.assert_not_called()
        auto.WalkControl.assert_not_called()
        switch.assert_called_once_with(runner, 10, prefer_native=False)

    def test_missing_editor_components_use_clipboard_and_apply_dialog_properties(self):
        runner = executor.EBProExecutor()
        auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext, WalkControl=Mock())
        window = Mock(ProcessId=5432, NativeWindowHandle=123)
        window.WindowControl.return_value.Exists.return_value = False
        widget = dict(type="bit_lamp", x=10, y=10, width=80, height=30,
                      device="DemoH3U", address="Y40")
        with (TemporaryDirectory() as directory,
              patch.object(bridge, "BRIDGE_DLL", Path(directory) / "bridge.dll"),
              patch.object(bridge, "ATTACH_EXE", Path(directory) / "helper.exe"),
              patch.dict(sys.modules, {"uiautomation": auto}),
              patch.object(runner, "_main_window", return_value=window),
              patch.object(runner, "_checked_editor_hwnd", return_value=123),
              patch.object(runner, "_require_no_modal"), patch.object(runner, "_activate"),
              patch.object(runner, "_focus_canvas"), patch.object(runner, "_register_addresses"),
              patch.object(runner, "_blob_paste_target", return_value=window),
              patch.object(runner, "_send_standard_paste", return_value=True) as paste,
              patch.object(runner, "_select_new_device_widget", return_value=("selected", None)),
              patch("core.ebpro_change_editor.ChangeEditor") as editor,
              patch.object(bridge, "paste_blobs_native") as batch):
            self.assertFalse(bridge.is_native_bridge_available())
            result = runner.place_widgets([widget], lambda _: None)
        self.assertEqual(result["mode"], "clipboard")
        self.assertEqual((result["external_fast_count"], result["external_dialog_count"]), (0, 1))
        paste.assert_called_once()
        batch.assert_not_called()
        editor.return_value.edit_selected.assert_called_once_with(
            "update_object", {"device": "DemoH3U", "address": "Y40"}, "selected")

    def test_standard_paste_skips_status_bar_and_canvas_copy(self):
        runner = executor.EBProExecutor()
        auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext, WalkControl=Mock())
        window = Mock(ProcessId=5432, NativeWindowHandle=123)
        widget = dict(type="line", x=10, y=10, width=80, height=1)
        with (patch.dict(sys.modules, {"uiautomation": auto}),
              patch.object(runner, "_main_window", return_value=window),
              patch.object(runner, "_checked_editor_hwnd", return_value=123),
              patch.object(runner, "_require_no_modal"), patch.object(runner, "_activate"),
              patch.object(runner, "_focus_canvas"), patch.object(runner, "_register_addresses"),
              patch.object(bridge, "can_use_native_bridge", return_value=False),
              patch.object(reader, "switch_project_window") as switch,
              patch.object(reader, "read_active_canvas") as read,
              patch.object(runner, "place_single_widget") as place,
              patch.object(bridge, "paste_blobs_native") as batch):
            self.assertEqual(runner.place_widgets([widget], lambda _: None, window_no=10)["mode"], "clipboard")
        place.assert_called_once()
        batch.assert_not_called()
        read.assert_not_called()
        auto.WalkControl.assert_not_called()
        switch.assert_called_once_with(runner, 10, prefer_native=False)

    def test_editor_protection_logs_code_and_registers_only_confirmed_prefix(self):
        for confirmed in (0, 2):
            runner = executor.EBProExecutor()
            widgets = [dict(type="line", x=x, y=10, width=10, height=1) for x in range(3)]
            messages = []
            auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext)
            win = Mock(ProcessId=4321, NativeWindowHandle=123)
            detail = struct.pack("<IIII", 0xC0000005, 4, 0x123, 0)
            response = (96, confirmed, 10, detail, bytes(16), bytes(16), "", b"")
            with (self.subTest(confirmed=confirmed), patch.dict(sys.modules, {"uiautomation": auto}),
                  patch.object(runner, "_main_window", return_value=win),
                  patch.object(runner, "_checked_editor_hwnd", return_value=123),
                  patch.object(runner, "_require_no_modal"),
                  patch.object(runner, "_register_addresses") as register,
                  patch.object(runner, "place_single_widget") as replay,
                  patch.object(bridge, "can_use_native_bridge", return_value=True),
                  patch.object(bridge, "ensure_attached"),
                  patch.object(bridge, "_pipe_call", return_value=response)):
                with self.assertRaisesRegex(RuntimeError, "写入保护"):
                    runner.place_widgets(widgets, messages.append)
            self.assertIn("诊断码 S4-000123-C0000005", "\n".join(messages))
            self.assertNotRegex("\n".join(messages), SENSITIVE)
            self.assertEqual(runner.paste_index, confirmed)
            self.assertFalse(runner._lock.locked())
            replay.assert_not_called()
            if confirmed:
                self.assertEqual([w["x"] for w in register.call_args.args[0]], [0, 1])
            else:
                register.assert_not_called()

    def test_native_96_falls_back_only_before_write_and_only_marks_affected_pid(self):
        widget = dict(type="line", x=10, y=10, width=80, height=1)
        for stage, confirmed in ((1, 0), (2, 0), (3, 0), (4, 0), (3, 1)):
            runner = executor.EBProExecutor()
            messages = []
            win = Mock(ProcessId=4321, NativeWindowHandle=123)
            response = (96, confirmed, 10, struct.pack("<IIII", 0xC0000005, stage, 0x123, 0),
                        bytes(16), bytes(16), "", b"")
            success = (0, 1, 10, bytes(16), bytes(16), bytes(16), "", b"")
            diagnostic = f"S{stage}-000123-C0000005"
            with (self.subTest(stage=stage, confirmed=confirmed),
                  patch.dict(sys.modules, {"uiautomation": SimpleNamespace(UIAutomationInitializerInThread=nullcontext)}),
                  patch.object(runner, "_main_window", return_value=win),
                  patch.object(runner, "_checked_editor_hwnd", return_value=123),
                  patch.object(runner, "_require_no_modal"), patch.object(runner, "_activate"),
                  patch.object(runner, "_focus_canvas"), patch.object(runner, "_register_addresses"),
                  patch.object(runner, "place_single_widget") as place,
                  patch.object(reader, "switch_project_window"),
                  patch.object(bridge, "can_use_native_bridge", return_value=True),
                  patch.object(bridge, "ensure_attached"),
                  patch.object(bridge, "_pipe_call", side_effect=[response, success]) as send):
                if stage in (1, 2, 3) and not confirmed:
                    self.assertEqual(runner.place_widgets([widget], messages.append)["mode"], "clipboard")
                    place.assert_called_once()
                else:
                    with self.assertRaisesRegex(RuntimeError, diagnostic):
                        runner.place_widgets([widget], messages.append)
                    place.assert_not_called()
                place.reset_mock()
                self.assertEqual(runner.place_widgets([widget], messages.append)["mode"], "clipboard")
                place.assert_called_once()
                send.assert_called_once()
                win.ProcessId = 4322
                self.assertEqual(runner.place_widgets([widget], messages.append)["mode"], "native")
                self.assertEqual(send.call_count, 2)
                self.assertIn(diagnostic, "\n".join(messages))
                self.assertNotRegex("\n".join(messages), SENSITIVE)

    def test_uncertain_paste_errors_keep_original_error_and_allow_next_batch(self):
        widget = dict(type="line", x=10, y=10, width=80, height=1)
        for failure in (RuntimeError("未就绪"), PermissionError("权限不足"), OSError("连接中断")):
            runner = executor.EBProExecutor()
            win = Mock(ProcessId=4321, NativeWindowHandle=123)
            messages = []
            with (self.subTest(error=type(failure)),
                  patch.dict(sys.modules, {"uiautomation": SimpleNamespace(UIAutomationInitializerInThread=nullcontext)}),
                  patch.object(runner, "_main_window", return_value=win),
                  patch.object(runner, "_checked_editor_hwnd", return_value=123),
                  patch.object(runner, "_require_no_modal"),
                  patch.object(runner, "_register_addresses"),
                  patch.object(runner, "place_single_widget") as compat,
                  patch.object(bridge, "can_use_native_bridge", return_value=True),
                  patch.object(bridge, "paste_blobs_native",
                               side_effect=[failure, {"pasted": 1, "active_window": 10}]) as paste):
                failure.failed_widget_index = 0
                with self.assertRaises(type(failure)) as caught:
                    runner.place_widgets([widget], messages.append)
                self.assertIs(caught.exception, failure)
                self.assertIn("第 1/1 个控件（line）写入失败。", messages)
                self.assertEqual(runner.place_widgets([widget], messages.append)["mode"], "native")
                self.assertEqual(paste.call_count, 2)
                compat.assert_not_called()

    def test_access_denied_preflight_uses_standard_paste(self):
        runner = executor.EBProExecutor()
        widget = dict(type="line", x=1, y=1, width=20, height=1)
        with (patch.dict(sys.modules, {"uiautomation": SimpleNamespace(UIAutomationInitializerInThread=nullcontext)}),
              patch.object(runner, "_main_window", return_value=Mock(ProcessId=1)),
              patch.object(runner, "_checked_editor_hwnd"), patch.object(runner, "_require_no_modal"),
              patch.object(runner, "_activate"), patch.object(runner, "_focus_canvas"),
              patch.object(runner, "_register_addresses"), patch.object(runner, "place_single_widget") as place,
              patch.object(bridge, "is_native_bridge_available", return_value=True),
              patch.object(bridge, "_online_editor_path", side_effect=PermissionError()),
              patch.object(bridge, "paste_blobs_native") as send):
            self.assertEqual(runner.place_widgets([widget], lambda _: None)["mode"], "clipboard")
        place.assert_called_once()
        send.assert_not_called()

    def test_two_hundred_regular_bits_encode_in_bounded_batches(self):
        runner = executor.EBProExecutor()
        window = Mock(ProcessId=4321, NativeWindowHandle=123)
        auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext)
        widgets = [
            dict(type="bit_switch" if index % 2 else "bit_lamp", x=index % 10 * 50,
                 y=index // 10 * 20, width=45, height=18, address=f"LB-{index}",
                 label="模式", mode="切换开关" if index % 2 else "无")
            for index in range(200)
        ]
        unsupported = dict(widgets[1], mode="版本专有模式")
        with (patch.dict(sys.modules, {"uiautomation": auto}),
              patch.object(runner, "_main_window", return_value=window),
              patch.object(runner, "_checked_editor_hwnd", return_value=123),
              patch.object(runner, "_require_no_modal"),
              patch.object(runner, "_activate"),
              patch.object(runner, "_focus_canvas"),
              patch.object(runner, "place_single_widget") as compat,
              patch.object(bridge, "can_use_native_bridge", return_value=True),
              patch.object(bridge, "paste_blobs_native",
                           side_effect=lambda pid, path, blobs, **_: {"pasted": len(blobs), "active_window": 10}) as paste):
            result = runner.place_widgets(widgets, lambda _: None)
            self.assertEqual(result["paste_index"], 200)
            self.assertEqual([len(call.args[2]) for call in paste.call_args_list], [40] * 5)
            self.assertEqual([call.kwargs["window_no"] for call in paste.call_args_list], [None] + [10] * 4)
            self.assertIn("模式".encode("utf-16-le"), paste.call_args_list[0].args[2][1])
            compat.assert_not_called()
            runner.place_widgets([unsupported], lambda _: None)
            self.assertNotIn("blob_properties", compat.call_args.args[0])

    def test_editor_exit_stops_next_batch_and_releases_executor_lock(self):
        runner = executor.EBProExecutor()
        win = Mock(ProcessId=4321, NativeWindowHandle=123, Name="EasyBuilder Pro : Demo.emtp - [10 - 流程]")
        auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext)
        alive = True

        def write(_pid, _path, blobs, **_):
            nonlocal alive
            alive = False
            return {"pasted": len(blobs), "active_window": 10}

        runner._thread_state.editor_window = win
        with (patch.dict(sys.modules, {"uiautomation": auto}),
              patch("win32gui.IsWindow", side_effect=lambda _: alive),
              patch("win32process.GetWindowThreadProcessId", return_value=(91, 4321)),
              patch.object(bridge, "running_editor_path", return_value=ROOT / "test-editor" / "EasyBuilder Pro.exe"),
              patch.object(runner, "_require_no_modal"),
              patch.object(runner, "_prepare_payloads"),
              patch.object(runner, "_extract_native_clipboard_blob", return_value=b"placeholder"),
              patch.object(bridge, "can_use_native_bridge", return_value=True),
              patch.object(bridge, "paste_blobs_native", side_effect=write) as paste):
            with self.assertRaisesRegex(RuntimeError, "未找到运行中的 EasyBuilder Pro"):
                runner.place_widgets([self.widget] * 41, lambda _: None)
        paste.assert_called_once()
        self.assertEqual(runner.paste_index, 40)
        self.assertIsNone(runner._thread_state.editor_window)
        self.assertIsNone(runner._batch_main_win)
        self.assertFalse(runner._lock.locked())

    def setUp(self):
        self.raw = b"\xff\xff" + bytes((index % 251 for index in range(2, 974)))
        self.schema = {"formats": [{"name": "EBClipboardObject", "byte_length": 974,
            "sha256": hashlib.sha256(self.raw).hexdigest(),
            "rect_groups": [dict(zip(("left", "top", "right", "bottom"), g)) for g in executor.EBProExecutor.RECT_GROUPS],
            "anchor_groups": [dict(zip(("x", "y"), g)) for g in executor.EBProExecutor.ANCHOR_GROUPS]}]}
        self.widget = {"type": "bit_switch", "x": 50, "y": 50, "width": 120, "height": 60}

    def test_place_widgets_uses_native_batch_and_preserves_paste_index_on_partial_failure(self):
        runner = executor.EBProExecutor(base_x=0, base_y=0)
        main = MagicMock(ProcessId=4321)
        auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext)
        clipboard = MagicMock()
        clipboard.RegisterClipboardFormat.return_value = 60000
        widgets = [self.widget, {**self.widget, "x": 200}, {**self.widget, "x": 350}]

        with (patch.dict(sys.modules, {"uiautomation": auto}),
              patch.object(executor, "load_template_schema", return_value=self.schema),
              patch.object(runner, "_main_window", return_value=main),
              patch.object(runner, "_checked_editor_hwnd", return_value=123),
              patch.object(runner, "_require_no_modal"),
              patch.object(executor, "windows_clipboard", return_value=clipboard),
              patch.object(executor, "load_template_payloads", return_value=[(60000, self.raw)]),
              patch.object(bridge, "can_use_native_bridge", return_value=True),
              patch.object(bridge, "paste_blobs_native", return_value={"pasted": 3, "active_window": 12, "message": "ok"}) as paste_mock):
            res = runner.place_widgets(widgets, lambda _m: None, window_no=12)

        self.assertEqual(res, {"count": 3, "paste_index": 3, "mode": "native"})
        self.assertEqual(runner.paste_index, 3)
        main.SetActive.assert_not_called()
        main.SendKeys.assert_not_called()
        self.assertEqual(paste_mock.call_count, 1)
        self.assertEqual(len(paste_mock.call_args.args[2]), 3)
        self.assertEqual(paste_mock.call_args.kwargs["window_no"], 12)

        # Partial failure keeps paste_index incremented for already-pasted widgets (no rollback).
        partial_err = RuntimeError("mid-batch fail")
        partial_err.pasted_count = 2
        with (patch.dict(sys.modules, {"uiautomation": auto}),
              patch.object(executor, "load_template_schema", return_value=self.schema),
              patch.object(runner, "_main_window", return_value=main),
              patch.object(runner, "_checked_editor_hwnd", return_value=123),
              patch.object(runner, "_require_no_modal"),
              patch.object(executor, "windows_clipboard", return_value=clipboard),
              patch.object(executor, "load_template_payloads", return_value=[(60000, self.raw)]),
              patch.object(bridge, "can_use_native_bridge", return_value=True),
              patch.object(bridge, "paste_blobs_native", side_effect=partial_err)):
            with self.assertRaisesRegex(RuntimeError, "mid-batch fail"):
                runner.place_widgets(widgets, lambda _m: None)
        self.assertEqual(runner.paste_index, 5)

    def test_switch_project_window_uses_native_bridge_when_available(self):
        title10 = "EasyBuilder Pro V6.10.02.421s : Demo.emtp - [10 - WINDOW_010 ]"
        title12 = "EasyBuilder Pro V6.10.02.421s : Demo.emtp - [12 - 操作画面 ]"
        win = Mock(Name=title10, ProcessId=9876)
        ex = Mock(timeout=0.1, _lock=threading.Lock(), ebpro_executable=ROOT / "test-editor" / "EasyBuilder Pro.exe")
        ex._main_window.return_value = win
        auto = Mock(UIAutomationInitializerInThread=Mock(side_effect=nullcontext))

        def do_switch(_pid, _exe, _wno):
            win.Name = title12
            return {"active_window": 12, "message": "switched"}

        with (patch.dict(sys.modules, {"uiautomation": auto}),
              patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "switch_window_native", side_effect=do_switch) as sw_mock):
            result = reader.switch_project_window(ex, 12)
        self.assertTrue(result["ok"])
        self.assertEqual(result["mode"], "native")
        self.assertEqual((result["window_no"], result["window_name"]), (12, "操作画面"))
        sw_mock.assert_called_once_with(9876, ex.ebpro_executable, 12)


if __name__ == "__main__":
    unittest.main()
