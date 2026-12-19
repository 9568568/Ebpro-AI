"""Explicit, request-local editor targets for direct CLI and portable clients."""
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

import mcp_cli


class EditorTargetTests(TestCase):
    def test_target_only_on_designated_request(self):
        for tool, args, header, value in (
            ("list_project_windows", ["--editor-hwnd", "101"], "X-Maii-Editor-Hwnd", "101"),
            ("generate_project_from_tags", ["--editor-target", "demo-A"], "X-Maii-Editor-Target", "demo-A"),
            ("list_project_windows", [], None, None),
        ):
            receipt = {"ok": False, "state": "confirmation_required", "confirmation_id": "sample",
                       "overwrite_windows": [10, 11]}
            out = StringIO()
            with (self.subTest(tool=tool, header=header), patch.object(mcp_cli, "_ensure_service_endpoint"),
                  patch.object(mcp_cli, "_configured_api_key", return_value="test-key"),
                  patch("urllib.request.urlopen", return_value=BytesIO(json.dumps(receipt).encode())) as http,
                  redirect_stdout(out)):
                self.assertEqual(mcp_cli.main(["--call", tool, *args]), 0)
                self.assertEqual(json.loads(out.getvalue()), receipt)
                http.assert_called_once()
                request = http.call_args.args[0]
                targets = {k.lower(): v for k, v in request.header_items() if k.lower().startswith("x-maii-editor-")}
                self.assertEqual(targets, {header.lower(): value} if header else {})
                self.assertIn(request.data, (None, b"{}"))
                if value:
                    self.assertNotIn(value, request.selector)

    def test_stale_target_is_not_retried_against_default_editor(self):
        detail = {"stage": "editor_target", "message": "Target changed. test-key"}
        failure = HTTPError("http://127.0.0.1/api/generate", 409, "Conflict", {},
                            BytesIO(json.dumps({"detail": detail}).encode()))
        out, err = StringIO(), StringIO()
        with (patch.object(mcp_cli, "_ensure_service_endpoint"),
              patch.object(mcp_cli, "_configured_api_key", return_value="test-key"),
              patch("urllib.request.urlopen", side_effect=failure) as http,
              redirect_stdout(out), redirect_stderr(err)):
            code = mcp_cli.main(["--call", "generate_hmi_layout", "--editor-target=demo-A"])
        self.assertNotEqual(code, 0)
        http.assert_called_once()
        self.assertEqual(json.loads(out.getvalue()), json.loads(err.getvalue()))
        self.assertNotIn("test-key", out.getvalue())
        self.assertEqual(json.loads(out.getvalue())["detail"]["stage"], "editor_target")

    def test_invalid_or_conflicting_target_rejected_before_service_start(self):
        for args in (["--editor-hwnd", "0"], ["--editor-hwnd", "-1"],
                     ["--editor-hwnd", "1", "--editor-target", "demo"],
                     ["--editor-target", ""], ["--editor-target", "bad\r\nheader"],
                     ["--editor-target", "a" * 4097]):
            out, err = StringIO(), StringIO()
            with (self.subTest(args=args[:1]), patch.object(mcp_cli, "_ensure_service_endpoint") as start,
                  patch.object(mcp_cli, "_configured_api_key", return_value="test-key"),
                  redirect_stdout(out), redirect_stderr(err)):
                self.assertNotEqual(mcp_cli.main(["--call", "list_project_windows", *args]), 0)
                start.assert_not_called()
                self.assertEqual(json.loads(out.getvalue()), json.loads(err.getvalue()))
                self.assertFalse(json.loads(out.getvalue())["ok"])

    def test_portable_selection_and_explicit_target_are_not_replayed_or_cached(self):
        calls = []
        selected = {"selected_instance": {"hwnd": 101, "pid": 9}, "editor_target": "demo-A"}
        pending = {"ok": False, "state": "confirmation_required", "confirmation_id": "sample",
                   "overwrite_windows": [10]}

        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                calls.append((self.headers.get("X-Maii-Editor-Hwnd"), self.headers.get("X-Maii-Editor-Target")))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                data = json.dumps(selected if self.path == "/api/editor/select" else pending).encode()
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = answer

            def log_message(self, *args):
                pass

        with TemporaryDirectory() as folder, ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            root = Path(folder)
            shutil.copytree(Path(__file__).resolve().parents[1] / "packaging/deepseek-folder/MCP", root / "MCP")
            env = dict(os.environ, MAII_API_KEY="test-key", MAII_MCP_URL=f"http://127.0.0.1:{server.server_port}/mcp/")

            def invoke(tool, *args):
                return subprocess.run(
                    ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                     str(root / "MCP/Invoke-MaiiTool.ps1"), "-Tool", tool, *args],
                    env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=45,
                )

            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                selection = root / "select.json"
                selection.write_text(json.dumps({"hwnd": 101}), encoding="utf-8")
                result = invoke("select_ebpro_instance", "-ArgsFile", str(selection))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), selected)
                self.assertFalse(list((root / "Workspace/runs").glob("*.json")))
                result = invoke("generate_project_from_tags", "-EditorTarget", selected["editor_target"])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), pending)
                self.assertFalse(list((root / "Workspace/runs").glob("*.json")))
                self.assertEqual(invoke("list_project_windows", "-EditorHwnd", "101").returncode, 0)
                result = invoke("list_project_windows", "-EditorHwnd", "101", "-EditorTarget", "demo-A")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(json.loads(result.stdout), json.loads(result.stderr))
                self.assertEqual(calls, [(None, None), (None, "demo-A"), ("101", None)])
            finally:
                server.shutdown()
                thread.join()
