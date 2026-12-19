"""The same batch request and checkpoint receipt cross REST, MCP and direct CLI."""
import asyncio
import json
import secrets
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from mcp.server.fastmcp.exceptions import ToolError

from core.canvas_changes import ChangeConflict
from core.tool_catalog import TOOL_ROUTES
import mcp_cli
from server.api_mcp_server import create_app


PLAN = "plan_batch_update"
APPLY = "apply_batch_update"
STATUS = "get_batch_update_status"
PLAN_ID = "1a" * 16
ITEM = {"object_ref": {"window_no": 10, "fingerprint": "demo"},
        "changes": {"properties": {"文字/批注": {"color": "#123456"}}}}


class BatchUpdateAPITests(unittest.TestCase):
    def setUp(self):
        self.key = secrets.token_urlsafe(24)
        self.executor = Mock(spec=[PLAN, APPLY, STATUS])
        self.executor.plan_batch_update.return_value = {"plan_id": PLAN_ID, "state": "planned"}
        self.executor.apply_batch_update.return_value = {"state": "paused", "confirmed": 1, "total": 2}
        self.executor.get_batch_update_status.return_value = {"state": "applied", "confirmed": 2, "total": 2}
        self.app = create_app(self.executor, self.key)
        self.client = TestClient(self.app, base_url="http://127.0.0.1")
        self.addCleanup(self.client.close)

    def post(self, name, args, *, auth=True):
        method, route, query = TOOL_ROUTES[name]
        self.assertEqual((method, query), ("POST", False))
        return self.client.post(route, headers={"X-API-Key": self.key} if auth else {}, json=args)

    def call(self, name, args):
        return json.loads(asyncio.run(self.app.state.mcp.call_tool(name, args))[0].text)

    def test_auth_and_matching_receipts(self):
        for name, args in ((PLAN, {"items": [ITEM]}),
                           (APPLY, {"plan_id": PLAN_ID, "confirm": True, "limit": 1, "resume": True}),
                           (STATUS, {"plan_id": PLAN_ID})):
            method = getattr(self.executor, name)
            self.assertEqual(self.post(name, args, auth=False).status_code, 401)
            method.assert_not_called()
            response = self.post(name, args)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), method.return_value)
            self.assertEqual(self.call(name, args), method.return_value)
            self.assertEqual(method.call_count, 2)
            self.assertEqual(method.call_args_list[0], method.call_args_list[1])
        self.executor.plan_batch_update.assert_called_with(items=[ITEM])
        self.executor.apply_batch_update.assert_called_with(plan_id=PLAN_ID, confirm=True, limit=1,
                                                           cancel=False, resume=True, restore=False)
        self.executor.get_batch_update_status.assert_called_with(PLAN_ID)

    def test_strict_arguments_fail_before_executor_or_cli_connection(self):
        invalid = [(PLAN, {"items": items}) for items in (
            [], [ITEM] * 101, json.dumps([ITEM]), [dict(ITEM, extra=True)],
            [{"object_ref": {}}], [dict(ITEM, changes={})], [dict(ITEM, object_ref=[])])]
        invalid += [(APPLY, {"plan_id": PLAN_ID, key: value}) for key, value in (
            ("confirm", "true"), ("resume", 1), ("restore", "false"), ("cancel", None),
            ("limit", 0), ("limit", -1), ("limit", True), ("limit", 101), ("limit", "3"),
            ("unknown", True))]
        invalid += [(STATUS, {"plan_id": 5}), (STATUS, {"plan_id": "x" * 32}),
                    (STATUS, {"plan_id": PLAN_ID, "confirm": True})]
        with patch.object(mcp_cli, "_ensure_service_endpoint") as startup:
            for name, args in invalid:
                with self.subTest(name=name, fields=list(args)):
                    self.assertEqual(self.post(name, args).status_code, 422)
                    with self.assertRaises(ToolError):
                        self.call(name, args)
                    with self.assertRaises(ValueError):
                        mcp_cli.invoke_tool(name, args)
            startup.assert_not_called()
        self.assertFalse(self.executor.method_calls)

    def test_conflict_keeps_checkpoint_and_redacts_sensitive_values(self):
        self.executor.apply_batch_update.side_effect = ChangeConflict(
            self.key, state="needs_review", confirmed=1, plan_id=PLAN_ID)
        args = {"plan_id": PLAN_ID, "restore": True, "confirm": True}
        response = self.post(APPLY, args)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"]["confirmed"], 1)
        self.assertNotIn(self.key, response.text)
        with self.assertRaisesRegex(ToolError, "needs_review") as error:
            self.call(APPLY, args)
        self.assertNotIn(self.key, str(error.exception))
        self.assertNotIn(self.key, self.post(PLAN, {"items": [dict(ITEM, changes=self.key)]}).text)

    def test_cli_uses_shared_routes_and_passes_editor_selection(self):
        def send(method, url, key, *, body, timeout, editor_headers):
            self.assertTrue(url.endswith(TOOL_ROUTES[tool][1]))
            self.assertEqual(method, "POST")
            self.assertEqual(body, payload)
            self.assertEqual(editor_headers, {"X-Maii-Editor-Hwnd": "102"})
            return self.client.post(url, json=body, headers={"X-API-Key": key, **editor_headers}).json()

        with (patch.object(mcp_cli, "_ensure_service_endpoint"),
              patch.object(mcp_cli, "_resolve_api_key", return_value=self.key),
              patch.object(mcp_cli, "_http_json", side_effect=send)):
            for tool, payload in ((PLAN, {"items": [ITEM] * 100}),
                                  (APPLY, {"plan_id": PLAN_ID, "cancel": True}),
                                  (STATUS, {"plan_id": PLAN_ID})):
                result = mcp_cli.invoke_tool(tool, payload, editor_hwnd=102)
                self.assertEqual(result, getattr(self.executor, tool).return_value)
