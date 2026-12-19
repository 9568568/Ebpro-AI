"""Public label-library contracts across REST, MCP and the portable command."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from mcp.server.fastmcp.exceptions import ToolError

import mcp_cli
from core.public_messages import public_text
from server.api_mcp_server import create_app


class LabelLibraryApiTests(unittest.TestCase):
    path = "/api/label-library"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.executor = SimpleNamespace(asset_inbox=Path(temp.name),
                                        read_label_library=Mock(), configure_label_library=Mock())
        self.app = create_app(self.executor, "label-test-key")
        self.headers = {"X-API-Key": "label-test-key"}
        self.client = TestClient(self.app, base_url="http://127.0.0.1")
        self.addCleanup(self.client.close)

    def test_read_and_upsert_share_contract_across_entry_points(self):
        entries = [{"name": "Pump", "text": "水泵", "description": "按钮标题"}, {"name": "Valve", "texts": ["阀", "Valve"]},
                   {"name": "Motor", "states": [["停", "Off"], ["开", "On"]]}]
        for method, tool, body in (("GET", "read_label_library", None),
                                   ("POST", "configure_label_library", {"entries": entries})):
            with self.subTest(tool=tool):
                call = getattr(self.executor, tool)
                result = {"ok": True, "entries": [{"name": "Pump", "states": [["水泵"]]}]}
                call.return_value = result
                self.assertEqual(self.client.request(method, self.path, json=body).status_code, 401)
                response = self.client.request(method, self.path, json=body, headers=self.headers)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json(), result)
                reply = asyncio.run(self.app.state.mcp.call_tool(tool, body or {}))
                self.assertEqual(json.loads(reply[0].text), result)
                self.assertEqual([c.args for c in call.call_args_list], [() if body is None else (entries,)] * 2)
                with (patch.object(mcp_cli, "_ensure_service_endpoint"),
                      patch.object(mcp_cli, "_resolve_api_key", return_value="test"),
                      patch.object(mcp_cli, "_http_json", return_value=result) as http):
                    self.assertEqual(mcp_cli.invoke_tool(tool, body or {}), result)
                    http.assert_called_once_with(method, mcp_cli._base_url() + self.path, "test",
                                                 body=body, timeout=180.0)

    def test_bad_requests_and_editor_errors(self):
        for args in ({"entries": []}, {"entries": [{"name": "A", "texts": [42]}]},
                     {"entries": [{"name": "A", "extra": "x"}]}):
            self.assertEqual(self.client.post(self.path, json=args, headers=self.headers).status_code, 422)
            with self.assertRaises(ToolError):
                asyncio.run(self.app.state.mcp.call_tool("configure_label_library", args))
        self.executor.configure_label_library.assert_not_called()
        self.executor.read_label_library.side_effect = RuntimeError("DLL 读取失败")
        failure = self.client.get(self.path, headers=self.headers)
        self.assertEqual(failure.status_code, 503)
        self.assertEqual(failure.json()["detail"], public_text("DLL 读取失败"))

    def test_packaged_guides_describe_read_write_and_binding(self):
        folder = Path(__file__).resolve().parents[1] / "packaging" / "deepseek-folder"
        for name in ("AGENTS.md", "快速上手与常见问题.md"):
            guide = (folder / name).read_text(encoding="utf-8")
            for term in ("read_label_library", "configure_label_library", "label_tag", "states",
                         "label_fast_count", "label_dialog_count"):
                self.assertIn(term, guide)
            self.assertEqual(guide, public_text(guide))
