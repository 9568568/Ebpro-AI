import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, redirect_stderr, redirect_stdout
import ctypes
from io import BytesIO, StringIO
import json
import os
import secrets
import socket
import subprocess
import sys
from threading import Barrier, Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import anyio
from comtypes import COMError
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.shared.memory import create_client_server_memory_streams
import win32gui

from core import ebpro_canvas_reader, editor_windows
from core.ebpro_executor import EBProExecutor, _probe_window
from core.service_startup import service_mutex
import mcp_cli
from server.api_mcp_server import create_app
from server.stdio_client import run_stdio_bridge


class WindowDiagnosticsTests(unittest.TestCase):
    hwnd = 101
    pid = 123
    title = "EasyBuilder Pro : Demo.emtp - [10 - Home]"

    def native_get_window(self, code):
        def get_window(hwnd, relation):
            self.assertEqual(ctypes.get_last_error(), 0)
            if code:
                ctypes.set_last_error(code)
            return 0
        return SimpleNamespace(GetWindow=get_window)

    def test_getwindow_ignores_stale_error_but_surfaces_system_error_in_status(self):
        with patch.object(editor_windows, "_user32", return_value=self.native_get_window(0)):
            ctypes.set_last_error(5)
            self.assertIsNone(editor_windows.get_related_window(self.hwnd, 4))
        ctypes.set_last_error(0)

        executor = EBProExecutor()
        row = dict(hwnd=self.hwnd, pid=self.pid, title=self.title, project="Demo.emtp")
        with (patch.object(editor_windows, "_user32", return_value=self.native_get_window(5)),
              patch.object(editor_windows, "process_elevated", side_effect=lambda pid: pid == self.pid),
              patch("core.ebpro_executor.editor_instances", return_value=[row]),
              patch.object(executor, "_main_window", return_value=SimpleNamespace(NativeWindowHandle=self.hwnd)),
              patch("win32gui.IsWindow", return_value=True),
              patch("win32gui.GetWindowText", return_value=self.title),
              patch("win32process.GetWindowThreadProcessId", return_value=(1, self.pid)),
              TestClient(create_app(executor, "fixture-key"), headers={"X-API-Key": "fixture-key"}) as client):
            with self.assertRaises(win32gui.error) as failure:
                editor_windows.get_related_window(self.hwnd, 4)
            self.assertEqual(failure.exception.winerror, 5)
            status = client.get("/api/status?include_capabilities=false")
            self.assertEqual(status.status_code, 200)
            result = status.json()
            self.assertTrue(result["ebpro_running"])
            self.assertIsNone(result["has_modal_dialog"])
            self.assertFalse(result["service_elevated"])
            self.assertTrue(result["editor_elevated"])
            self.assertIn("相同权限", result["window_access_warning"])
            self.assertEqual(result["service_pid"], os.getpid())
            error = result["modal_check_error"]
            self.assertEqual((error["stage"], error["winerror"], error["api"]), ("modal_check", 5, "GetWindow"))
            self.assertEqual(error["target"], dict(hwnd=self.hwnd, pid=self.pid, title=self.title))
            windows = client.get("/api/windows")
            self.assertEqual(windows.status_code, 503)
            self.assertEqual(windows.json()["detail"], error)

    def test_responsive_editor_distinguishes_uia_access_and_modal_failures(self):
        executor = EBProExecutor()
        auto = Mock()
        hwnd, pid = self.hwnd, self.pid
        for raised, elevated, modal, reason in (
            (ctypes.WinError(5), True, (False, ""), "elevation_mismatch"),
            (ctypes.WinError(5), False, (False, ""), "access_denied"),
            (COMError(-2147467259, "synthetic tree error", None), False, (False, ""), "uia_tree_failed"),
            (COMError(-2147467259, "synthetic tree error", None), False, (True, "软件更新"), "modal_dialog"),
        ):
            with (self.subTest(reason=reason),
                  patch("core.ebpro_executor._visible_ebpro_window", return_value=hwnd),
                  patch("core.ebpro_executor._probe_window"),
                  patch.object(executor, "_editor_pid", return_value=pid),
                  patch.object(editor_windows, "is_hung_window", return_value=False),
                  patch.object(editor_windows, "modal_state", return_value=modal),
                  patch.object(editor_windows, "process_elevated", side_effect=lambda process: elevated and process == pid),
                  patch("win32gui.GetWindowText", return_value=self.title)):
                auto.ControlFromHandle.side_effect = raised
                with self.assertRaises(editor_windows.EditorWindowError) as error:
                    executor._main_window(auto)
                self.assertEqual(error.exception.details["reason"], reason)
                self.assertEqual(error.exception.details["target"]["hwnd"], hwnd)
                self.assertEqual(error.exception.details["stage"], "modal_check" if modal[0] else "uia_handle")
                self.assertNotIn("无响应", str(error.exception))

    def test_tree_read_failure_reports_the_editor_and_tree_stage(self):
        executor = EBProExecutor()
        window = SimpleNamespace(NativeWindowHandle=self.hwnd)
        with (patch("core.ebpro_executor._visible_ebpro_window", return_value=self.hwnd),
              patch("core.ebpro_executor._probe_window"),
              patch.object(executor, "_editor_pid", return_value=self.pid),
              patch.object(executor, "_require_no_modal"),
              patch("uiautomation.ControlFromHandle", return_value=window),
              patch("win32gui.GetWindowText", return_value=self.title),
              patch.object(editor_windows, "is_hung_window", return_value=False),
              patch.object(editor_windows, "modal_state", return_value=(False, "")),
              patch.object(editor_windows, "process_elevated", return_value=False),
              patch.object(ebpro_canvas_reader, "_native_or_unavailable", return_value=ebpro_canvas_reader._UNAVAILABLE),
              patch.object(ebpro_canvas_reader, "_window_nodes",
                           side_effect=COMError(-2147467259, "synthetic tree error", None))):
            with self.assertRaises(editor_windows.EditorWindowError) as caught:
                ebpro_canvas_reader.list_project_windows(executor)
        details = caught.exception.details
        self.assertEqual((details["reason"], details["stage"]), ("uia_tree_failed", "uia_tree"))
        self.assertEqual(details["target"]["pid"], self.pid)

    def test_only_confirmed_hang_or_probe_timeout_reports_unresponsive(self):
        for hung, code, expected in ((True, None, "editor_unresponsive"),
                                     (False, 1460, "editor_unresponsive"),
                                     (False, 0, "window_operation_failed")):
            with (self.subTest(hung=hung, code=code),
                  patch("core.ebpro_executor.is_hung_window", return_value=hung),
                  patch("win32gui.SendMessageTimeout", side_effect=win32gui.error(code, "SendMessageTimeout", "probe")),
                  patch("win32gui.GetWindowText", return_value=self.title)):
                with self.assertRaises(editor_windows.EditorWindowError) as caught:
                    _probe_window(self.hwnd)
                self.assertEqual(caught.exception.details["reason"], expected)


class ServiceStartupTests(unittest.TestCase):
    def test_startup_mutex_is_visible_to_another_process(self):
        script = ("import sys; from core.service_startup import service_mutex\n"
                  "with service_mutex(int(sys.argv[1]), 'startup') as owns: print(int(owns))")
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
            command = [sys.executable, "-B", "-c", script, str(port)]
            with service_mutex(port, "startup") as owns:
                self.assertTrue(owns)
                self.assertEqual(subprocess.check_output(command, stdin=subprocess.DEVNULL, timeout=10).strip(), b"0")
            self.assertEqual(subprocess.check_output(command, stdin=subprocess.DEVNULL, timeout=10).strip(), b"1")

    def test_concurrent_start_checks_launch_once_then_reuse_ready_service(self):
        entered = Barrier(2)
        launched = Event()
        listening = Event()
        process = Mock()
        process.poll.return_value = None
        # Reserve an unused port so this test never contends with the real desktop lock.
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
            url = f"http://127.0.0.1:{port}"

            def ensure():
                entered.wait(5)
                return mcp_cli._ensure_service_endpoint(url, timeout=5)

            def launch(selected_port):
                self.assertEqual(selected_port, port)
                launched.set()
                return process

            with (patch.object(mcp_cli, "_service_alive", side_effect=lambda _: listening.is_set()),
                  patch.object(mcp_cli, "_launch_ui_service", side_effect=launch) as spawn,
                  ThreadPoolExecutor(max_workers=2) as pool):
                requests = [pool.submit(ensure) for _ in range(2)]
                self.assertTrue(launched.wait(5))
                self.assertTrue(all(not job.done() for job in requests))
                listening.set()
                self.assertCountEqual([job.result(timeout=5) for job in requests], [True, False])
            spawn.assert_called_once_with(port)
            process.terminate.assert_not_called()

    def test_start_status_exposes_existing_service_pid_and_window_warning(self):
        status = dict(service_pid=812, ebpro_running=True, window_access_warning="权限级别不一致")
        with (patch.object(mcp_cli, "_ensure_service_endpoint", return_value=False),
              patch.object(mcp_cli, "_resolve_api_key", return_value="fixture-key"),
              patch.object(mcp_cli, "_http_json", side_effect=[status, RuntimeError("window probe failed")])):
            info = mcp_cli.ensure_service_running()
        self.assertEqual(info["service_pid"], 812)
        self.assertFalse(info["started_new_instance"])
        self.assertEqual(info["windows_error"], "window probe failed")
        self.assertEqual(info["window_access_warning"], "权限级别不一致")

    def test_start_receipt_preserves_unverified_state_and_skips_window_read(self):
        issue = dict(code="missing_win32timezone", message="缺少 win32timezone")
        status = dict(ebpro_running=None, environment_error=issue, fast_path_available=False,
                      editor_version=None, editor_build_verified=False, native_bridge_available=True,
                      fast_path_reason=issue["message"])
        with (patch.object(mcp_cli, "_ensure_service_endpoint", return_value=False),
              patch.object(mcp_cli, "_resolve_api_key"),
              patch.object(mcp_cli, "_http_json", return_value=status) as get):
            info = mcp_cli.ensure_service_running()
        self.assertEqual(info["status"], "degraded")
        self.assertEqual({k: info[k] for k in status}, status)
        get.assert_called_once()


class ErrorReceiptTests(unittest.TestCase):
    api_key = secrets.token_hex(16)

    def test_direct_cli_returns_same_redacted_receipt_on_both_streams(self):
        raw = json.dumps({"detail": {"stage": "modal_check", "message": f"GetWindow 演示错误 {self.api_key}"}})
        error = HTTPError("http://127.0.0.1/api/windows", 503, "Service Unavailable", {}, BytesIO(raw.encode()))
        out, err = StringIO(), StringIO()
        with (patch.object(mcp_cli, "_ensure_service_endpoint"),
              patch.object(mcp_cli, "_configured_api_key", return_value=self.api_key),
              patch("urllib.request.urlopen", side_effect=error), redirect_stdout(out), redirect_stderr(err)):
            self.assertEqual(mcp_cli.main(["--call", "list_project_windows"]), 1)
        self.assertEqual(out.getvalue(), err.getvalue())
        receipt = json.loads(out.getvalue())
        self.assertFalse(receipt["ok"])
        self.assertEqual(receipt["status_code"], 503)
        self.assertEqual(receipt["detail"]["stage"], "modal_check")
        self.assertIn("GetWindow 演示错误", receipt["error"])
        self.assertNotIn(self.api_key, out.getvalue())

    def test_stdio_bridge_forwards_mcp_error_text_and_flag(self):
        async def round_trip(server):
            async with create_client_server_memory_streams() as (upstream, backend):
                async with create_client_server_memory_streams() as (client, bridge):
                    @asynccontextmanager
                    async def sse_stream(*args, **kwargs):
                        yield upstream

                    @asynccontextmanager
                    async def stdio_stream():
                        yield bridge

                    with (patch("mcp.client.sse.sse_client", sse_stream),
                          patch("mcp.server.stdio.stdio_server", stdio_stream),
                          patch("server.stdio_client.client_env", return_value=self.api_key),
                          anyio.fail_after(5)):
                        async with anyio.create_task_group() as group:
                            group.start_soon(server.run, *backend, server.create_initialization_options())
                            group.start_soon(run_stdio_bridge)
                            async with ClientSession(*client) as session:
                                await session.initialize()
                                result = await session.call_tool("list_project_windows")
                                self.assertTrue(result.isError)
                                text = result.content[0].text
                                self.assertIn("GetWindow 演示错误，阶段 modal_check，目标 HWND=101", text)
                                self.assertNotIn(self.api_key, text)
                            group.cancel_scope.cancel()

        app = create_app(Mock(), self.api_key)
        failure = RuntimeError(f"GetWindow 演示错误，阶段 modal_check，目标 HWND=101 {self.api_key}")
        with patch.object(ebpro_canvas_reader, "list_project_windows", side_effect=failure):
            asyncio.run(round_trip(app.state.mcp._mcp_server))

    def test_stdio_startup_errors_leave_protocol_stdout_empty(self):
        out, err = StringIO(), StringIO()
        with (patch.object(mcp_cli, "_ensure_service_endpoint", side_effect=RuntimeError(f"failure {self.api_key}")),
              patch.object(mcp_cli, "_configured_api_key", return_value=self.api_key),
              redirect_stdout(out), redirect_stderr(err)):
            self.assertEqual(mcp_cli.main(["--stdio-bridge"]), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("failure", json.loads(err.getvalue())["error"])
        self.assertNotIn(self.api_key, err.getvalue())

    def test_bad_direct_arguments_also_produce_a_receipt(self):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(mcp_cli.main(["--call"]), 2)
        self.assertEqual(json.loads(out.getvalue()), json.loads(err.getvalue()))
        self.assertFalse(json.loads(out.getvalue())["ok"])
