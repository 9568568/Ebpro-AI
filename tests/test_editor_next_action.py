"""Stop guidance survives REST, MCP and both command-line error envelopes."""
import asyncio
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
from mcp.shared.memory import create_connected_server_and_client_session

from core import ebpro_canvas_reader, ebpro_preview
from core.canvas_changes import ChangeConflict
from core.ebpro_executor import EBProExecutor, _choose_instance
from core.editor_windows import modal_blocked
from core.public_messages import editor_receipt
from core.tool_catalog import TOOL_ROUTES
import mcp_cli
from server.api_mcp_server import create_app


class EditorActionTests(TestCase):
    def setUp(self):
        self.key = secrets.token_urlsafe(24)
        self.executor = EBProExecutor()
        self.executor.list_available_templates = lambda: []
        self.app = create_app(self.executor, self.key)
        self.client = self.enterContext(TestClient(self.app, headers={"X-API-Key": self.key}))

    def pair(self, name, args, status, phrase):
        async def call():
            async with create_connected_server_and_client_session(self.app.state.mcp) as session:
                return await session.call_tool(name, args)

        method, route, query = TOOL_ROUTES[name]
        reply = self.client.request(method, route, **({"params": args} if query else {"json": args}))
        self.assertEqual(reply.status_code, status)
        mcp = asyncio.run(call())
        self.assertEqual(mcp.isError, status >= 400)
        self.assertNotIn(self.key, reply.text)
        self.assertNotIn(self.key, mcp.content[0].text)
        data, mcp_data = reply.json(), json.loads(mcp.content[0].text)
        self.assertIn(phrase, data["next_action"])
        self.assertEqual(data["next_action"], mcp_data["next_action"])
        return data, mcp_data

    def test_modal_or_busy_keeps_error_flags_and_original_details(self):
        for failure, phrase in ((modal_blocked(0, "RunFlag"), "前台弹窗"),
                                (RuntimeError("点击确定后属性窗口未关闭，请检查输入校验提示。"), "前台弹窗"),
                                (ebpro_canvas_reader.EditorBusy("Busy"), "空闲")):
            with (self.subTest(failure=failure),
                  patch.object(ebpro_canvas_reader, "read_active_canvas", side_effect=failure) as read):
                data, _ = self.pair("read_active_canvas", {}, 503, phrase)
                self.assertEqual(data["detail"], getattr(failure, "details", str(failure)))
                self.assertEqual(read.call_count, 2)
        with patch.object(ebpro_preview, "capture_simulation_preview", side_effect=ebpro_preview.PreviewBusy()):
            response = self.client.post("/api/project/simulation-preview", json={})
            self.assertEqual(response.headers["Retry-After"], "2")
            self.assertIn("停止重试", response.json()["next_action"])

    def test_review_error_and_status_keep_confirmed_count_without_leaking_credentials(self):
        key = secrets.token_hex(16)
        state = dict(state="needs_review", confirmed=1, plan_id=key)
        with patch.object(self.executor, "apply_batch_update", side_effect=ChangeConflict(self.key, **state)):
            data, mcp = self.pair("apply_batch_update", {"plan_id": key, "confirm": True}, 409, "勿重复写入")
            self.assertEqual(data["detail"]["confirmed"], mcp["confirmed"])
        with patch.object(self.executor, "get_batch_update_status", return_value=state):
            data, mcp = self.pair("get_batch_update_status", {"plan_id": key}, 200, "停止重试")
            self.assertEqual(data, mcp)
            self.assertNotIn("next_action", state)

    def test_overwrite_requires_explicit_consent_in_same_session_with_real_argument(self):
        preview = dict(ok=False, state="confirmation_required", confirmation_id=secrets.token_urlsafe(24))
        with patch.object(ebpro_canvas_reader, "clear_active_canvas", return_value=preview):
            data, mcp = self.pair("clear_active_canvas", {}, 200, "明确同意")
            self.assertEqual(data, mcp)
            for phrase in ("原会话", "confirm=true", "confirmation_id", "一次"):
                self.assertIn(phrase, data["next_action"])
            self.assertNotIn(preview["confirmation_id"], data["next_action"])

    def test_ambiguous_object_requires_a_new_read_not_an_automatic_retry(self):
        for message in ("无法唯一识别目标控件，请重新核对画布。", "目标控件重名",
                        "目标位置存在相同类型和尺寸的控件，请人工核对。", "目标上边框与其他控件重叠，请人工核对。"):
            with self.subTest(message=message), patch.object(
                    self.executor, "plan_hmi_change", side_effect=ChangeConflict(message)):
                self.pair("plan_hmi_change", dict(action="update_object"), 409, "read_active_canvas")

    def test_partial_inventory_keeps_results_and_stops_on_blocked_property_probe(self):
        args = dict(project="Bench", window_no=49, canvas_index=1)
        for reason, phrase in (("目标中心被遮挡或重叠", "read_active_canvas"), ("属性窗口未关闭", "前台弹窗")):
            result = dict(read_only=True, objects=[{"canvas_index": 1, "address": "D-100"}],
                          panel_issue=dict(canvas_index=1, reason=reason))
            with self.subTest(reason=reason), patch.object(self.executor, "inspect_plc_bindings", return_value=result):
                data, mcp = self.pair("inspect_plc_bindings", args, 200, phrase)
                self.assertEqual(data, mcp)
                self.assertEqual(data["objects"], result["objects"])
                self.assertEqual(data["panel_issue"], result["panel_issue"])

    def test_multiple_instances_affect_environment_and_layout_without_changing_issue_list(self):
        rows = [dict(hwnd=i, pid=i + 1, project="RunFlag", title="RunFlag") for i in (100, 200)]
        with (patch("core.ebpro_executor.editor_instances", return_value=rows),
              patch("core.ebpro_preview.editor_status", return_value={"has_modal_dialog": False}),
              patch.object(self.executor, "check_ebpro_running", return_value=True),
              patch("core.hmi_backend.BackendManager._remember_foreground")):
            self.pair("get_ebpro_environment", {}, 200, "select_ebpro_instance")
            invalid = self.client.get("/api/windows", headers={"X-Maii-Editor-Hwnd": "333"})
            self.assertIn("select_ebpro_instance", invalid.json()["next_action"])
        with patch.object(self.executor, "place_widgets", side_effect=lambda *a, **k: _choose_instance(rows)):
            request = dict(widgets=[dict(type="rectangle", x=5, y=5, width=70, height=30)])
            data, _ = self.pair("generate_hmi_layout", request, 422, "select_ebpro_instance")
            self.assertIsInstance(data["detail"], list)

    def test_unrelated_failures_success_text_and_checkpoint_protocol_are_not_reclassified(self):
        for failure in (RuntimeError("服务正在关闭。"), ValueError("点表中的本机地址范围重叠。"),
                        ChangeConflict("记录边界有歧义"), ebpro_preview.PreviewIssue(
                            "compile_failed", "编译失败。", compiler_output="目标控件重名")):
            with self.subTest(failure=failure), patch.object(
                    ebpro_canvas_reader, "read_active_canvas", side_effect=failure):
                self.assertNotIn("next_action", self.client.get("/api/canvas").json())
        for data in (dict(ok=True, message="编辑器正忙", widgets=[{"label": "目标控件重名"}]),
                     dict(ebpro_running=True, has_modal_dialog=None, modal_check_error={"stage": "modal_check"}),
                     dict(ebpro_running=True, instances=[1, 2], selected_instance={"hwnd": 1}),
                     dict(next_action="poll", state="running")):
            self.assertIs(editor_receipt(data), data)
        checkpoint = dict(state="needs_review", reason_code="modal_dialog", next_action="review")
        result = editor_receipt(dict(ok=False, checkpoint=checkpoint))
        self.assertIn("前台弹窗", result["next_action"])
        self.assertEqual(result["checkpoint"]["next_action"], "review")

    def test_blocking_environment_avoids_secondary_cli_window_probe(self):
        for status, phrase in ((dict(busy=True), "空闲"), (dict(has_modal_dialog=True), "前台弹窗"),
                               (dict(instances=[1, 2], selected_instance=None), "select_ebpro_instance")):
            with (self.subTest(status=status), patch.object(mcp_cli, "_ensure_service_endpoint", return_value=False),
                  patch.object(mcp_cli, "_resolve_api_key", return_value=self.key),
                  patch.object(mcp_cli, "_http_json", return_value=dict(status, ebpro_running=True)) as get):
                self.assertIn(phrase, mcp_cli.ensure_service_running()["next_action"])
                get.assert_called_once()

    def test_cli_and_portable_wrapper_keep_error_action_on_both_streams_without_replay(self):
        with patch.object(ebpro_canvas_reader, "list_project_windows", side_effect=modal_blocked(0, "RunFlag")):
            failure = self.client.get("/api/windows")
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                calls.append(self.path)
                content = failure.content
                self.send_response(failure.status_code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server, TemporaryDirectory() as folder:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                dest = Path(folder) / "MCP"
                shutil.copytree(Path(__file__).resolve().parents[1] / "packaging/deepseek-folder/MCP", dest)
                env = dict(MAII_MCP_URL=f"http://127.0.0.1:{server.server_port}/mcp/", MAII_API_KEY=self.key)
                out, err = StringIO(), StringIO()
                with (patch.dict(os.environ, env), patch.object(mcp_cli, "_ensure_service_endpoint"),
                      redirect_stdout(out), redirect_stderr(err)):
                    self.assertEqual(mcp_cli.main(["--call", "list_project_windows"]), 1)
                process = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                     str(dest / "Invoke-MaiiTool.ps1"), "-Tool", "list_project_windows"],
                    env=dict(os.environ, **env), stdin=subprocess.DEVNULL, capture_output=True, timeout=45)
                self.assertEqual(process.returncode, 1)
                for stdout, stderr in ((out.getvalue(), err.getvalue()), (process.stdout, process.stderr)):
                    result = json.loads(stdout)
                    self.assertEqual(result, json.loads(stderr))
                    self.assertEqual(result["next_action"], failure.json()["next_action"])
                self.assertEqual(calls, ["/api/windows", "/api/windows"])
            finally:
                server.shutdown()
                thread.join()
