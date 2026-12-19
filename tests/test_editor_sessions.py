"""Separate client targets and prove which editor receives a write without opening EBPro."""
import asyncio
from contextlib import nullcontext
import json
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from mcp.shared.memory import create_connected_server_and_client_session as client_session

from core.ebpro_executor import EBProExecutor
from server.api_mcp_server import create_app
from server.editor_sessions import EditorClient


class EditorSessionTests(TestCase):
    def setUp(self):
        self.executor = EBProExecutor()
        self.app = create_app(self.executor, "fixture")
        self.instances = [dict(hwnd=n, pid=n+1, project=f"Demo{n}", title=f"Demo{n}") for n in (100, 200)]
        enum = patch("core.ebpro_executor.editor_instances", return_value=self.instances)
        enum.start()
        self.addCleanup(enum.stop)
        self.writes = []

        def place(*args, **kwargs):
            self.writes.append(self.executor.requested_instance)
            return {"count": 1, "paste_index": 1}

        self.layout = dict(widgets=[dict(type="rectangle", x=5, y=5, width=30, height=30)])
        self.executor.place_widgets = place
        self.executor.list_available_templates = lambda: []

    def client(self):
        return TestClient(self.app, headers={"X-API-Key": "fixture"})

    def test_rest_cookie_and_explicit_target_do_not_change_another_client(self):
        a, b, cli = self.client(), self.client(), self.client()
        selection = a.post("/api/editor/select", json={"hwnd": 100}).json()
        b.post("/api/editor/select", json={"hwnd": 200}).raise_for_status()
        a.post("/api/generate", json=self.layout).raise_for_status()
        b.post("/api/generate", json=self.layout).raise_for_status()
        self.assertEqual(self.writes, [(100, 101), (200, 201)])
        self.assertIsNone(self.executor.requested_instance)
        token = selection["editor_target"]
        cli.post("/api/generate", json=self.layout, headers={"X-Maii-Editor-Target": token}).raise_for_status()
        a.post("/api/generate", json=self.layout, headers={"X-Maii-Editor-Hwnd": "200"}).raise_for_status()
        a.post("/api/generate", json=self.layout).raise_for_status()
        self.assertEqual(self.writes[-3:], [(100, 101), (200, 201), (100, 101)])
        a.post("/api/editor/select", json={}).raise_for_status()
        self.assertIsNone(a.get("/api/status").json()["selected_instance"])
        self.assertEqual(b.get("/api/status").json()["selected_instance"]["hwnd"], 200)
        self.assertIsNone(cli.get("/api/status").json()["selected_instance"])

    def test_stale_or_ambiguous_headers_never_fall_back_to_default(self):
        client = self.client()
        for headers, code in (({"X-Maii-Editor-Target": "unknown"}, 409),
                              ({"X-Maii-Editor-Target": "unknown", "X-Maii-Editor-Hwnd": "100"}, 422)):
            self.assertEqual(client.post("/api/generate", headers=headers, json=self.layout).status_code, code)
        self.assertFalse(self.writes)

    def test_stateless_client_can_revoke_its_target_without_a_cookie(self):
        selection = self.client().post("/api/editor/select", json={"hwnd": 100}).json()
        headers = {"X-Maii-Editor-Target": selection["editor_target"]}
        self.client().post("/api/editor/select", headers=headers, json={}).raise_for_status()
        self.assertEqual(self.client().post("/api/generate", headers=headers, json=self.layout).status_code, 409)
        self.assertFalse(self.writes)

    def test_status_exposes_project_change_on_the_same_handle(self):
        client = self.client()
        client.post("/api/editor/select", json={"hwnd": 100}).raise_for_status()
        self.instances[0] = dict(self.instances[0], project="Other")
        status = client.get("/api/status").json()
        self.assertTrue(status["selection_stale"])
        self.assertIsNone(status["selected_instance"])
        self.assertIn("重新选择", status["window_access_warning"])

    def test_probe_rejects_clicks_on_other_editors_and_outside_the_canvas(self):
        auto = Mock(UIAutomationInitializerInThread=Mock(side_effect=nullcontext))
        editor = Mock(NativeWindowHandle=100)
        canvas = Mock(NativeWindowHandle=101, BoundingRectangle=SimpleNamespace(left=0, top=0))
        client = self.client()
        client.post("/api/editor/select", json={"hwnd": 100}).raise_for_status()
        with (patch.dict(sys.modules, {"uiautomation": auto}),
              patch.object(self.executor, "_main_window", return_value=editor),
              patch.object(self.executor, "_checked_editor_hwnd", return_value=100),
              patch.object(self.executor, "_focus_canvas", return_value=canvas),
              patch("win32gui.WindowFromPoint", return_value=201) as hit,
              patch("win32gui.GetAncestor", return_value=200) as owner,
              patch("win32gui.IsChild", return_value=False),
              patch("core.ebpro_uia_probe._find_dialog", return_value=None),
              patch("core.ebpro_uia_probe.double_click_screen") as double):
            def probe(action):
                return client.post("/api/probe", json=dict(action=action, params=dict(x=4, y=5, wait=0)))

            self.assertEqual(probe("screen_click").status_code, 503)
            owner.return_value = 100
            self.assertEqual(probe("canvas_dblclick").status_code, 503)
            auto.Click.assert_not_called()
            double.assert_not_called()
            hit.return_value = 101
            probe("canvas_click").raise_for_status()
            auto.Click.assert_called_once_with(4, 5)

    def test_only_saving_client_follows_save_as_and_reselection_takes_priority(self):
        executor = Mock()
        first, second = self.instances
        a, b = EditorClient(first), EditorClient(first)
        saved = dict(first, project="Saved")
        a.editor_request(executor)
        executor.editor_request.call_args.kwargs["on_saved_selection"](saved)
        b.editor_request(executor)
        self.assertIs(executor.editor_request.call_args.kwargs["selection"], first)
        a.editor_request(executor)
        self.assertIs(executor.editor_request.call_args.kwargs["selection"], saved)
        a.select(second)
        executor.editor_request.call_args.kwargs["on_saved_selection"](first)
        a.editor_request(executor)
        self.assertIs(executor.editor_request.call_args.kwargs["selection"], second)

    def _mock_clear(self):
        content = patch("core.ebpro_canvas_reader._content_digest", return_value="same-content")
        content.start()
        self.addCleanup(content.stop)
        main = SimpleNamespace(NativeWindowHandle=100, ProcessId=101)
        for name, value in (("_editor", nullcontext((None, main))),
                            ("_editor_title", "EasyBuilder Pro : Demo100 - [10 - Page]")):
            handle = patch("core.ebpro_canvas_reader." + name, return_value=value)
            handle.start()
            self.addCleanup(handle.stop)
        self.executor._clear_address_ledger = lambda *args: None
        native = patch("core.ebpro_canvas_reader._native_or_unavailable", return_value=None)
        self.addCleanup(native.stop)
        return native.start()

    def test_rest_clear_requires_a_one_use_approval_from_the_same_target(self):
        clear = self._mock_clear()
        a, b = self.client(), self.client()
        for client in (a, b):
            client.post("/api/editor/select", json={"hwnd": 100}).raise_for_status()
        path = "/api/canvas/clear"
        preview = a.post(path).json()
        self.assertEqual(preview["state"], "confirmation_required")
        self.assertEqual(preview["overwrite_windows"], [{"window_no": 10, "name": "Page"}])
        approve = dict(confirm=True, confirmation_id=preview["confirmation_id"])
        for invalid in ({"confirm": True}, {"confirm": "true"}, {"_approved_page": ["Demo100", 10]},
                        {"confirmation_id": preview["confirmation_id"]}):
            self.assertEqual(a.post(path, json=invalid).status_code, 422)
        self.assertEqual(b.post(path, json=approve).status_code, 409)
        clear.assert_not_called()
        self.assertTrue(a.post(path, json=approve).json()["ok"])
        self.assertEqual(a.post(path, json=approve).status_code, 409)
        clear.assert_called_once()

    def test_mcp_confirmation_cannot_cross_sessions_even_on_the_same_page(self):
        clear = self._mock_clear()

        async def exercise():
            server = self.app.state.mcp
            async with client_session(server) as a, client_session(server) as b:
                for client in (a, b):
                    res = await client.call_tool("select_ebpro_instance", {"hwnd": 100})
                    self.assertFalse(res.isError)
                result = await a.call_tool("clear_active_canvas", {})
                self.assertFalse(result.isError)
                preview = json.loads(result.content[0].text)
                approval = dict(confirm=True, confirmation_id=preview["confirmation_id"])
                rejected = await b.call_tool("clear_active_canvas", approval)
                self.assertTrue(rejected.isError)
                self.assertIn("重新预览", rejected.content[0].text)
                clear.assert_not_called()
                success = await a.call_tool("clear_active_canvas", approval)
                self.assertTrue(json.loads(success.content[0].text)["ok"])
                clear.assert_called_once()

        asyncio.run(exercise())

    def test_two_real_mcp_sessions_keep_independent_selections(self):
        async def call(client, name, **params):
            result = await client.call_tool(name, params)
            self.assertFalse(result.isError, result.content)
            return json.loads(result.content[0].text)

        async def exercise():
            server = self.app.state.mcp
            async with client_session(server) as a, client_session(server) as b:
                await call(a, "select_ebpro_instance", hwnd=100)
                await call(b, "select_ebpro_instance", hwnd=200)
                await call(a, "generate_hmi_layout", **self.layout)
                await call(b, "generate_hmi_widgets", **self.layout)
                self.assertEqual(self.writes, [(100, 101), (200, 201)])
                await call(b, "select_ebpro_instance")
                self.assertIsNone((await call(b, "get_ebpro_environment"))["selected_instance"])
                self.assertEqual((await call(a, "get_ebpro_environment"))["selected_instance"]["hwnd"], 100)
                await call(a, "generate_hmi_layout", **self.layout)
                self.assertEqual(self.writes[-1], (100, 101))
                self.assertIsNone(self.executor.requested_instance)

        asyncio.run(exercise())
