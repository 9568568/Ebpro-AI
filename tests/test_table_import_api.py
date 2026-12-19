"""Exercise both workbook imports through the service and the portable CLI."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from mcp.server.fastmcp.exceptions import ToolError

import mcp_cli
from core.public_messages import public_text
from server.api_mcp_server import MCP_INSTRUCTIONS, create_app


IMPORTS = (
    ("configure_data_sampling", "/api/data-sampling/import", "import_data_sampling", "groups",
     {"description": "四区温度", "address": "LW-100", "interval_seconds": 1,
      "channels": [{"name": "温区一", "format": "16-bit Signed"}]}),
    ("configure_event_alarms", "/api/alarms/import", "import_event_alarms", "alarms",
     {"address": "LB-10", "trigger": "ON", "message": "温度超限"}),
)


class TableImportApiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.executor = SimpleNamespace(asset_inbox=Path(temp.name),
                                        import_data_sampling=Mock(), import_event_alarms=Mock())
        self.app = create_app(self.executor, "table-test-key")
        self.client = TestClient(self.app, base_url="http://127.0.0.1")
        self.addCleanup(self.client.close)
        self.headers = {"X-API-Key": "table-test-key"}

    def test_rest_and_mcp_use_shared_executor(self):
        for tool, path, operation, field, item in IMPORTS:
            with self.subTest(tool=tool):
                args = {field: [item]}
                call = getattr(self.executor, operation)
                call.return_value = {"ok": True, "count": 1}
                response = self.client.post(path, json=args, headers=self.headers)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json(), call.return_value)
                result = asyncio.run(self.app.state.mcp.call_tool(tool, args))
                self.assertEqual(json.loads(result[0].text), call.return_value)
                self.assertEqual(call.call_count, 2)
                self.assertTrue(all(c.args == ([item],) for c in call.call_args_list))

    def test_authentication_validation_and_shutdown(self):
        self.assertEqual(self.client.get("/mcp/").status_code, 401)
        self.assertEqual(self.client.post("/mcp/messages/", json={}).status_code, 401)
        for tool, path, operation, field, item in IMPORTS:
            with self.subTest(tool=tool):
                self.app.state.accepting_requests = True
                args = {field: [item]}
                self.assertEqual(self.client.post(path, json=args).status_code, 401)
                invalid_payloads = [{}, {field: []}, {field: [1]}, {**args, "extra": True}]
                if field == "groups":
                    invalid_payloads.append({field: [item] * 257})
                for invalid in invalid_payloads:
                    self.assertEqual(self.client.post(path, json=invalid, headers=self.headers).status_code, 422)
                with self.assertRaises(ToolError):
                    asyncio.run(self.app.state.mcp.call_tool(tool, {field: []}))
                call = getattr(self.executor, operation)
                self.app.state.accepting_requests = False
                self.assertEqual(self.client.post(path, json=args, headers=self.headers).status_code, 503)
                with self.assertRaisesRegex(ToolError, "服务正在关闭"):
                    asyncio.run(self.app.state.mcp.call_tool(tool, args))
                call.assert_not_called()

    def test_import_errors_and_handshake_are_public(self):
        for tool, path, operation, field, item in IMPORTS:
            with self.subTest(tool=tool):
                args = {field: [item]}
                getattr(self.executor, operation).side_effect = ValueError("地址无效")
                response = self.client.post(path, json=args, headers=self.headers)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["detail"], "地址无效")
                getattr(self.executor, operation).side_effect = RuntimeError("DLL 导入失败")
                response = self.client.post(path, json=args, headers=self.headers)
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()["detail"], public_text("DLL 导入失败"))
                with self.assertRaises(ToolError) as cm:
                    asyncio.run(self.app.state.mcp.call_tool(tool, args))
                self.assertEqual(str(cm.exception), public_text(str(cm.exception)))
                self.assertIn(tool, MCP_INSTRUCTIONS)
        self.assertLessEqual(len(MCP_INSTRUCTIONS), 500)
        self.assertGreaterEqual(len(MCP_INSTRUCTIONS), 350)
        self.assertEqual(MCP_INSTRUCTIONS, public_text(MCP_INSTRUCTIONS))

    def test_cli_forwards_complete_request(self):
        with patch.object(mcp_cli, "_ensure_service_endpoint"), \
                patch.object(mcp_cli, "_resolve_api_key", return_value="test-key"), \
                patch.object(mcp_cli, "_http_json", return_value={"ok": True}) as http:
            for tool, path, _, field, item in IMPORTS:
                with self.subTest(tool=tool):
                    args = {field: [item]}
                    self.assertEqual(mcp_cli.invoke_tool(tool, args), {"ok": True})
                    http.assert_called_with("POST", mcp_cli._base_url() + path, "test-key", body=args, timeout=180.0)
