"""Exercise Windows PowerShell against an authenticated loopback endpoint."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from fastapi.testclient import TestClient

from core.ebpro_executor import EBProExecutor
from core.tool_catalog import TOOL_ROUTES
from server.api_mcp_server import create_app

SCRIPTS = Path(__file__).resolve().parents[1] / "packaging/deepseek-folder/MCP"
# Bound the local HTTP exchange independently of Windows PowerShell startup.
HTTP_TIMEOUT = "10"
PROCESS_TIMEOUT = 45


class FastToolScriptTests(unittest.TestCase):
    def test_portable_catalog_matches_all_aliases_and_canonical_routes(self):
        self.assertEqual(json.loads((SCRIPTS / "tool-routes.json").read_text()),
                         {name: list(route) for name, route in TOOL_ROUTES.items()})

    def test_direct_get_post_and_failed_write_are_not_replayed(self):
        calls = []
        key = "mock-api-key-do-not-echo"

        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                calls.append((self.path, self.headers.get("X-API-Key"), body))
                self.send_response(422 if self.path == "/api/generate" else 200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                message = f"演示错误 {key}" if self.path == "/api/generate" else "测试"
                data = json.dumps({"message": message}, ensure_ascii=False).encode()
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = answer

            def log_message(self, *args):
                pass

        with TemporaryDirectory() as folder, ThreadingHTTPServer(("127.0.0.1", 0), Handler) as http:
            thread = Thread(target=http.serve_forever, daemon=True)
            thread.start()
            try:
                root = Path(folder)
                shutil.copytree(SCRIPTS, root / "MCP")
                runtime = root / "Workspace/.maii-runtime"
                runtime.mkdir(parents=True)
                (runtime / "api_key.txt").write_text(key)
                env = {k: v for k, v in os.environ.items() if k not in
                       {"MAII_API_KEY", "WEINTEK_API_KEY", "MAII_MCP_URL", "WEINTEK_MCP_URL"}}
                env["MAII_PORT"] = str(http.server_port)
                out = root / "out.json"
                layout_args = {"widgets": [{"label": "温度"}], "window_no": 135, "reset_cascade": True}
                for tool, args, status in [("get_ebpro_environment", {"types": ["text", "numeric"]}, 0),
                                           ("validate_hmi_layout", layout_args, 0),
                                           ("generate_hmi_layout", {}, 1)]:
                    src = root / "args.json"
                    src.write_text(json.dumps(args, ensure_ascii=False), encoding="utf-8-sig")
                    result = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                                             "-File", str(root / "MCP/Invoke-MaiiTool.ps1"), "-Tool", tool,
                                             "-ArgsFile", str(src), "-OutFile", str(out),
                                             "-TimeoutSeconds", HTTP_TIMEOUT], env=env, stdin=subprocess.DEVNULL,
                                            capture_output=True, timeout=PROCESS_TIMEOUT)
                    self.assertEqual(result.returncode, status, result.stderr)
                    if status:
                        self.assertEqual(json.loads(result.stdout), json.loads(result.stderr))
                        error = json.loads(result.stderr)["error"]
                        self.assertIn("HTTP 422", error)
                        self.assertIn("演示错误", error)
                        self.assertNotIn(key, error)
                    else:
                        self.assertEqual(json.loads(result.stdout), json.loads(out.read_bytes()))
                self.assertEqual(len(calls), 3)
                self.assertIn("types=text&types=numeric", calls[0][0])
                self.assertIn("include_capabilities=false", calls[0][0])
                self.assertEqual(json.loads(calls[1][2]), layout_args)
                self.assertTrue(all(supplied == key for _, supplied, _ in calls))
            finally:
                http.shutdown()
                thread.join()

    def test_portable_startup_preflight_error_is_readable_on_either_stream(self):
        with TemporaryDirectory() as folder:
            scripts = Path(folder) / "MCP"
            scripts.mkdir()
            script = scripts / "Start-MaiiService.ps1"
            shutil.copyfile(SCRIPTS / script.name, script)
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=PROCESS_TIMEOUT,
            )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout), json.loads(result.stderr))
        self.assertFalse(json.loads(result.stdout)["ok"])
        self.assertIn("MaiiStudioMCP.exe", json.loads(result.stdout)["error"])

    def test_stdin_types_round_trip_through_fastapi_and_bad_json_explains_quoting(self):
        executor = EBProExecutor()
        executor.list_available_templates = lambda: ["function_key", "bit_lamp"]
        executor.check_ebpro_running = lambda: False
        client = TestClient(create_app(executor, "test"))
        paths = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                response = client.get(self.path, headers={"X-API-Key": self.headers["X-API-Key"]})
                self.send_response(response.status_code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(response.content)))
                self.end_headers()
                self.wfile.write(response.content)

            def log_message(self, *args):
                pass

        with TemporaryDirectory() as folder, ThreadingHTTPServer(("127.0.0.1", 0), Handler) as http:
            thread = Thread(target=http.serve_forever, daemon=True)
            thread.start()
            try:
                root = Path(folder)
                shutil.copytree(SCRIPTS, root / "MCP")
                env = {k: v for k, v in os.environ.items() if k not in {"MAII_MCP_URL", "WEINTEK_MCP_URL"}}
                env.update(MAII_API_KEY="test", MAII_PORT=str(http.server_port))
                script = root / "MCP/Invoke-MaiiTool.ps1"
                powershell = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass"]
                command = [*powershell, "-File", str(script), "-Tool", "get_ebpro_environment",
                           "-TimeoutSeconds", HTTP_TIMEOUT]
                for types in ([], ["function_key"], ["function_key", "bit_lamp"], "bit_lamp"):
                    with self.subTest(types=types):
                        # Exercise the redirected Console.In branch without inheriting a terminal.
                        inline = ("$env:DEMO_JSON | & powershell.exe -NoProfile -ExecutionPolicy Bypass "
                                  "-File $env:DEMO_SCRIPT -Tool get_ebpro_environment "
                                  f"-TimeoutSeconds {HTTP_TIMEOUT}")
                        result = subprocess.run([*powershell, "-Command", inline], stdin=subprocess.DEVNULL,
                                                env=dict(env, DEMO_JSON=json.dumps({"types": types}),
                                                         DEMO_SCRIPT=str(script)),
                                                capture_output=True, timeout=PROCESS_TIMEOUT)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        payload = json.loads(result.stdout)
                        keys = {types} if isinstance(types, str) else set(types)
                        self.assertEqual(set(payload["blob_capabilities"]), keys)
                        self.assertEqual(set(payload.get("field_guidance", {})), keys)
                inline = (f'''@('{{"types":[', '"function_key"]}}') | & '{script}' '''
                          f'-Tool get_ebpro_environment -TimeoutSeconds {HTTP_TIMEOUT}')
                result = subprocess.run([*powershell, "-Command", inline], env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=PROCESS_TIMEOUT)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("function_key", json.loads(result.stdout)["field_guidance"])
                self.assertIn("types=function_key&types=bit_lamp", paths[2])

                result = subprocess.run([*command, "-ArgsJson", "{types:[function_key]}"], env=env, stdin=subprocess.DEVNULL,
                                        capture_output=True, timeout=PROCESS_TIMEOUT)
                self.assertEqual(result.returncode, 1, result.stderr)
                message = json.loads(result.stderr)["error"]
                self.assertIn("JSON 解析失败", message)
                self.assertIn(r"& .\MCP\Invoke-MaiiTool.ps1", message)
                self.assertIn("-ArgsFile", message)
                self.assertEqual(len(paths), 5)
            finally:
                http.shutdown()
                thread.join()

