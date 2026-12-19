"""Macro creation and editing via the authenticated service and portable CLI."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from fastapi.testclient import TestClient
from mcp.server.fastmcp.exceptions import ToolError

import mcp_cli
from core.public_messages import public_text
from server.api_mcp_server import MCP_INSTRUCTIONS, create_app


TOOL = "upsert_ebpro_macro"
PATH = "/api/macros/upsert"
EXAMPLE = {"name": "温区初始化", "code": "macro_command main()\n  // 温区演示\nend macro_command"}


class MacroApiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.upsert = Mock(return_value={"ok": True, "macro_id": 3})
        self.app = create_app(SimpleNamespace(asset_inbox=Path(temp.name), upsert_ebpro_macro=self.upsert), "macro-test")
        self.client = TestClient(self.app, base_url="http://127.0.0.1")
        self.addCleanup(self.client.close)
        self.headers = {"X-API-Key": "macro-test"}

    def test_shared_executor_arguments_and_defaults(self):
        response = self.client.post(PATH, json=EXAMPLE, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), self.upsert.return_value)
        opt = {"macro_id": 3, "periodic_seconds": 1.5, "run_on_startup": True}
        result = asyncio.run(self.app.state.mcp.call_tool(TOOL, {**EXAMPLE, **opt}))
        self.assertEqual(json.loads(result[0].text), self.upsert.return_value)
        args = EXAMPLE["name"], EXAMPLE["code"]
        self.assertEqual(self.upsert.call_args_list, [
            call(*args, macro_id=None, periodic_seconds=None, run_on_startup=False), call(*args, **opt),
        ])

    def test_authentication_validation_and_shutdown(self):
        self.assertEqual(self.client.post(PATH, json=EXAMPLE).status_code, 401)
        self.assertEqual(self.client.get("/mcp/").status_code, 401)
        self.assertEqual(self.client.post("/mcp/messages/", json={}).status_code, 401)
        for changes in ({"name": ""}, {"name": "A" * 65}, {"code": ""}, {"macro_id": 0}, {"macro_id": 256},
                        {"macro_id": True}, {"macro_id": "1"}, {"periodic_seconds": False},
                        {"periodic_seconds": 0}, {"periodic_seconds": 0.05}, {"periodic_seconds": 86400.1},
                        {"run_on_startup": "yes"}):
            with self.subTest(changes=changes):
                args = {**EXAMPLE, **changes}
                self.assertEqual(self.client.post(PATH, json=args, headers=self.headers).status_code, 422)
                with self.assertRaises(ToolError):
                    asyncio.run(self.app.state.mcp.call_tool(TOOL, args))
        response = self.client.post(PATH, json={**EXAMPLE, "extra": 1}, headers=self.headers)
        self.assertEqual(response.status_code, 422)
        self.app.state.accepting_requests = False
        self.assertEqual(self.client.post(PATH, json=EXAMPLE, headers=self.headers).status_code, 503)
        with self.assertRaisesRegex(ToolError, "服务正在关闭"):
            asyncio.run(self.app.state.mcp.call_tool(TOOL, EXAMPLE))
        self.upsert.assert_not_called()

    def test_compile_error_preserves_editor_line_and_public_text(self):
        diagnostic = "第 5 行，语法错误（DLL）"
        self.upsert.side_effect = ValueError(diagnostic)
        response = self.client.post(PATH, json=EXAMPLE, headers=self.headers)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"], public_text(diagnostic))
        with self.assertRaises(ToolError) as error:
            asyncio.run(self.app.state.mcp.call_tool(TOOL, EXAMPLE))
        self.assertIn(public_text(diagnostic), str(error.exception))
        self.assertEqual(public_text(error.exception), str(error.exception))

    def test_cli_and_instructions(self):
        with patch.object(mcp_cli, "_ensure_service_endpoint"), \
                patch.object(mcp_cli, "_resolve_api_key", return_value="macro-test"), \
                patch.object(mcp_cli, "_http_json", return_value=self.upsert.return_value) as http:
            self.assertEqual(mcp_cli.invoke_tool(TOOL, EXAMPLE), self.upsert.return_value)
            http.assert_called_once_with("POST", mcp_cli._base_url() + PATH, "macro-test", body=EXAMPLE, timeout=180.0)
        self.assertIn(TOOL, MCP_INSTRUCTIONS)
        self.assertTrue(350 <= len(MCP_INSTRUCTIONS) <= 500)
        self.assertEqual(public_text(MCP_INSTRUCTIONS), MCP_INSTRUCTIONS)
