"""API, real MCP/SSE, locking, and offscreen Qt checks; never control EBPro."""
from contextlib import nullcontext
import asyncio
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
import sys
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client
from mcp import StdioServerParameters
from PySide6.QtWidgets import QApplication
from core import ebpro_executor as core
from core.public_messages import public_text
from server.api_mcp_server import create_app, ServerThread, load_or_create_api_key
from ui.main_window import MainWindow


class FakeExecutor:
    paste_index, base_x, base_y, is_busy = 0, 20, 20, False

    def __init__(self):
        self.calls = []

    def check_ebpro_running(self):
        return True

    def list_available_templates(self):
        return ["bit_switch"]

    def reset_paste_index(self):
        self.paste_index = 0

    def place_widgets(self, widgets, progress_callback=None, reset_first=False):
        self.calls.append((widgets, reset_first))
        if reset_first:
            self.paste_index = 0
        self.paste_index += len(widgets)
        if progress_callback:
            progress_callback("fake-generation-complete")
        return {"count": len(widgets), "paste_index": self.paste_index}


WIDGET = {"x": 50, "y": 50, "width": 120, "height": 60}


class APIServiceTests(unittest.TestCase):
    def setUp(self):
        self.executor = FakeExecutor()
        self.logs = []
        self.app = create_app(self.executor, "test-key-only", self.logs.append)
        self.client = TestClient(self.app, base_url="http://127.0.0.1")
        self.headers = {"X-API-Key": "test-key-only"}

    def test_auth_protects_api_sse_and_sse_message_post(self):
        for path in ("/api/status", "/mcp", "/mcp/", "/mcp/messages/", "/docs"):
            self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.client.post("/mcp/messages/", json={}).status_code, 401)
        self.assertEqual(self.client.get("/api/status", headers={"X-API-Key": "wrong"}).status_code, 401)

    def test_rest_and_mcp_forward_label_batch_receipts(self):
        request = {"widgets": [{**WIDGET, "x": 10 + 150 * i, "type": "bit_switch", "label_tag": tag}
                               for i, tag in enumerate(("PanelReady", "PanelRun", "PanelStop"))]}
        receipt = dict(count=3, paste_index=3, label_fast_count=2, label_dialog_count=1)
        with patch.object(self.executor, "place_widgets", return_value=receipt) as place:
            rest = self.client.post("/api/generate", headers=self.headers, json=request)
            self.assertEqual(rest.status_code, 200, rest.text)
            reply = asyncio.run(self.app.state.mcp.call_tool("generate_hmi_layout", request))
        for call in place.call_args_list:
            self.assertEqual([w["label_tag"] for w in call.args[0]], ["PanelReady", "PanelRun", "PanelStop"])
        for result in (rest.json(), json.loads(reply[0].text)):
            self.assertEqual({key: result[key] for key in receipt}, receipt)

    def test_generation_preserves_explicit_empty_labels_and_does_not_add_omitted_ones(self):
        from core.local_part_batch import prepare_runs
        from tests.test_segmented_batch import splitpage

        items = splitpage(styled=True)
        items[4]["description"] = None
        request = dict(widgets=items)
        with patch.object(self.executor, "check_ebpro_running", return_value=False):
            response = self.client.post("/api/generate", headers=self.headers, json=request)
            self.assertEqual(response.status_code, 200, response.text)
            asyncio.run(self.app.state.mcp.call_tool("generate_hmi_layout", request))
        runner = core.EBProExecutor()
        expected = prepare_runs(runner, splitpage(styled=True))
        self.assertEqual(len(self.executor.calls), 2)
        for widgets, _ in self.executor.calls:
            checked = [runner._validate_widget(w) for w in widgets]
            self.assertEqual(prepare_runs(runner, checked), expected)

        # The blank label enables the state caption in this encoder.
        items = [dict(items[7], label=""), dict(items[13], blob_properties={"input_enabled": False}),
                 dict(WIDGET, x=0, description="")]
        response = self.client.post("/api/generate", headers=self.headers, json={"widgets": items})
        self.assertEqual(response.status_code, 200, response.text)
        sent, _ = self.executor.calls[-1]
        self.assertEqual(sent, [items[0], items[1], dict(items[2], type="bit_switch")])

    def test_generation_keeps_external_first_sample_and_explicit_safety_fields(self):
        from core.plc_batch import ExternalBatch, binding
        from tests.test_external_plc_batch import lamp

        items = [lamp("Station.Ready"), lamp("Station.Run", 200),
                 dict(lamp("Station.Stop", 350), label=""),
                 dict(lamp("Station.Permit", 500), properties={"安全": {"自定义": False}})]
        response = self.client.post("/api/generate", headers=self.headers, json={"widgets": items})
        self.assertEqual(response.status_code, 200, response.text)
        sent, _ = self.executor.calls[-1]
        checked = [core.EBProExecutor._validate_widget(w) for w in sent]
        batch = ExternalBatch(checked)
        self.assertEqual(list(map(len, batch.groups.values())), [2])
        self.assertIsNone(binding(checked[2]))
        self.assertIsNone(binding(checked[3]))
        batch.begin(checked[0], (1, 2, "Test", 3))
        self.assertIsNone(batch.encode(core.EBProExecutor(), checked[1], batch.scope))

    def test_sent_but_unverified_is_pending_in_rest_and_mcp(self):
        receipt = dict(ok=False, state="pending", sent_count=1, confirmed_count=0, count=0,
                       paste_index=1, mode="clipboard", message="已发送 1 个，画布待确认。")
        request = {"widgets": [{**WIDGET, "type": "bit_switch"}]}
        with patch.object(self.executor, "place_widgets", return_value=receipt):
            rest = self.client.post("/api/generate", headers=self.headers, json=request)
            self.assertEqual(rest.status_code, 200)
            reply = asyncio.run(self.app.state.mcp.call_tool("generate_hmi_layout", request))
        for result in (rest.json(), json.loads(reply[0].text)):
            self.assertEqual({key: result[key] for key in receipt}, receipt)

    def test_status_and_generate_share_executor_and_stream_logs(self):
        status = self.client.get("/api/status", headers=self.headers)
        self.assertTrue(status.json()["ebpro_running"])
        self.assertEqual(status.json()["templates"], ["bit_switch"])
        capability = status.json()["blob_capabilities"]["bit_switch"]
        self.assertIn("切换开关", capability["widget_fields"]["mode"])
        self.assertIn("image_asset_id", capability["blob_properties"])
        self.assertIn("macro_id", capability["blob_properties"])
        self.assertIn("K", capability["blob_properties"]["user_restriction"])
        self.assertIn("RW_A_Bit", capability["widget_fields"]["address"])
        self.assertEqual(capability["blob_properties"]["cycle_interval_ms"]["max"], 25500)
        response = self.client.post("/api/generate", headers=self.headers,
                                    json={"widgets": [{**WIDGET, "label": "start"}], "reset_cascade": True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 1)
        self.assertFalse(response.json()["warnings"])
        self.assertTrue(self.executor.calls[0][1])
        self.assertIn("fake-generation-complete", self.logs)

    def test_generate_rejects_missing_or_incomplete_receipt(self):
        request = {"widgets": [WIDGET, {**WIDGET, "x": 220}]}
        for receipt in ({"paste_index": 2}, {"paste_index": 2, "count": 1}):
            with self.subTest(receipt=receipt), patch.object(self.executor, "place_widgets", return_value=receipt):
                response = self.client.post("/api/generate", headers=self.headers, json=request)
                self.assertEqual(response.status_code, 503, response.text)
                self.assertIn("确认", response.json()["detail"])

    def test_mcp_environment_returns_capabilities_only_when_requested(self):
        self.executor.list_available_templates = lambda: ["bit_switch", "numeric"]

        def environment(args):
            reply = asyncio.run(self.app.state.mcp.call_tool("get_ebpro_environment", args))
            return json.loads(reply[0].text)

        with patch("server.api_mcp_server.bit_switch_blob.capabilities") as capabilities:
            light = environment({})
            capabilities.assert_not_called()
        rest = self.client.get("/api/status", headers=self.headers).json()
        self.assertEqual(light, {field: value for field, value in rest.items()
                                 if field not in {"blob_capabilities", "external_styles"}})
        self.assertEqual(len(rest["external_styles"]), 9)
        self.assertEqual(environment({"include_capabilities": True}), rest)
        selected = environment({"types": ["numeric", "unknown"], "include_capabilities": True})
        self.assertEqual(selected.pop("field_guidance")["numeric"]["defaults"]["input_enabled"], True)
        self.assertEqual(selected.pop("external_styles"),
                         [s for s in rest["external_styles"] if s["widget"]["type"] == "numeric"])
        self.assertEqual(selected, {**light, "unknown_types": ["unknown"], "unavailable_types": [], "blob_capabilities": {"numeric": rest["blob_capabilities"]["numeric"]}})
        self.assertEqual(environment({"types": []}), {**light, "blob_capabilities": {}})

    def test_misplaced_widget_fields_have_the_correct_path_and_function_key_names(self):
        widgets = [{**WIDGET, "type": "function_key", "window_no": 10, "font": "Arial", "font_size": 18},
                   {**WIDGET, "type": "text", "font_size": 18, "unrecognized": 1}]
        for route in ("/api/generate", "/api/layout/validate"):
            response = self.client.post(route, headers=self.headers, json={"widgets": widgets})
            self.assertEqual(response.status_code, 422, response.text)
            issues = {issue["field"]: issue["message"] for issue in response.json()["detail"]}
            self.assertIn("widgets[0].blob_properties.window_no", issues["widgets[0].window_no"])
            self.assertIn("widgets[0].blob_properties.label_font", issues["widgets[0].font"])
            self.assertIn("widgets[0].blob_properties.label_size", issues["widgets[0].font_size"])
            if route == "/api/generate":
                self.assertIn("widgets[1].blob_properties.font_size", issues["widgets[1].font_size"])
                self.assertNotIn("blob_properties", issues["widgets[1].unrecognized"])
        with self.assertRaisesRegex(Exception, r"widgets\[1\]\.blob_properties\.font_size"):
            asyncio.run(self.app.state.mcp.call_tool("generate_hmi_layout", {"widgets": widgets}))
        with self.assertRaisesRegex(Exception, "font 请改用 label_font.*font_size 请改用 label_size"):
            asyncio.run(self.app.state.mcp.call_tool("validate_hmi_layout", {"widgets": [
                {**WIDGET, "type": "function_key", "blob_properties": {"font": "Arial", "font_size": 18}},
            ]}))
        self.assertEqual(self.executor.calls, [])

    def test_label_tag_generation_and_preflight_share_the_widget_field(self):
        request = {"widgets": [{**WIDGET, "type": "bit_switch", "label_tag": "试验标题"}]}
        for route in ("/api/layout/validate", "/api/generate"):
            response = self.client.post(route, headers=self.headers, json=request)
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.executor.calls[-1][0][0]["label_tag"], "试验标题")
        asyncio.run(self.app.state.mcp.call_tool("generate_hmi_layout", request))
        self.assertEqual(self.executor.calls[-1][0][0]["label_tag"], "试验标题")
        request["widgets"][0]["type"] = "rectangle"
        for route in ("/api/layout/validate", "/api/generate"):
            response = self.client.post(route, headers=self.headers, json=request)
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["detail"][0]["field"], "widgets[0].label_tag")

    def test_compact_tool_discovery_keeps_legacy_routes_and_full_document_query(self):
        from core.tool_catalog import HIDDEN_TOOLS,compact_schema
        from core.ebpro_knowledge import query_docs,list_docs
        mcp=self.app.state.mcp
        tools=asyncio.run(mcp.list_tools())
        names={tool.name for tool in tools}
        self.assertTrue({"plan_hmi_change", "apply_hmi_change"} <= names)
        self.assertIn("save_clipboard_to_library", names)
        self.assertIn("inspect_plc_bindings", names)
        batch_updates = {"plan_batch_update", "apply_batch_update", "get_batch_update_status"}
        self.assertTrue(batch_updates <= names)
        self.assertEqual(len(names - batch_updates - {"inspect_plc_bindings"}), 31)
        self.assertTrue({"preview_s7_bindings", "plan_s7_rebind"} <= names)
        self.assertTrue({"configure_label_library", "read_label_library"} <= names)
        self.assertIn("generate_project_from_tags", names)
        self.assertTrue({"configure_data_sampling", "configure_event_alarms", "upsert_ebpro_macro"} <= names)
        self.assertFalse(names & HIDDEN_TOOLS)
        self.assertIn('query_ebpro_docs',names)
        self.assertIn('generate_hmi_layout',names)
        schema=compact_schema({'type':'object','title':'Root','properties':{'title':{'title':'Title','type':'string'}}})
        self.assertIn('title',schema['properties'])
        self.assertNotIn('title',schema['properties']['title'])
        def call(name,args):
            return json.loads(asyncio.run(mcp.call_tool(name,args))[0].text)
        listing=call('query_ebpro_docs',{})
        self.assertEqual(listing,call('list_ebpro_docs',{}))
        self.assertEqual(call('query_ebpro_docs',{'query':'numeric'}),call('search_ebpro_docs',{'query':'numeric'}))
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);(root/'long.md').write_text('\n'.join(str(i) for i in range(650)),encoding='utf-8')
            self.assertEqual(query_docs(doc_name='long.md',kb_root=root)['total_lines'],650)
            self.assertTrue(query_docs(doc_name='long.md',kb_root=root)['content'].endswith('649'))
        doc=listing['docs'][0]['path']
        self.assertTrue(call('query_ebpro_docs',{'doc_name':doc})['content'])
        self.assertEqual(call('read_ebpro_doc',{'path':doc})['path'],doc)
        with patch.object(self.executor,'import_bit_lamp_asset',create=True,return_value={'asset_id':'legacy'}):
            self.assertEqual(call('import_bit_lamp_asset',{'off_png':'off.png','on_png':'on.png'}),{'asset_id':'legacy'})
        from mcp_cli import TOOL_ROUTES,invoke_tool
        for name in HIDDEN_TOOLS: self.assertIn(name,TOOL_ROUTES)
        with patch('mcp_cli._ensure_service_endpoint'),patch('mcp_cli._resolve_api_key',return_value='key'), \
             patch('mcp_cli._http_json',return_value={'ok':True}) as request:
            self.assertEqual(invoke_tool('query_ebpro_docs',{'query':'numeric'}),{'ok':True})
            self.assertIn('/api/docs?query=numeric',request.call_args.args[1])

    def test_cli_routes_match_http_and_filtered_mcp(self):
        from urllib.parse import urlsplit
        from mcp_cli import TOOL_ROUTES, invoke_tool
        registered = {(method, route.path) for route in self.app.routes for method in getattr(route, "methods", [])}
        self.assertFalse({(m, p) for m, p, _ in TOOL_ROUTES.values()} - registered)
        self.executor.list_available_templates = lambda: ["numeric", "bit_lamp"]
        def request(method, url, key, body=None, **kwargs):
            target = urlsplit(url)
            reply = self.client.request(method, target.path + "?" + target.query,
                                        headers={"X-API-Key": key}, json=body)
            reply.raise_for_status()
            return reply.json()
        with (patch("mcp_cli._ensure_service_endpoint"), patch("mcp_cli._resolve_api_key", return_value="test-key-only"),
              patch("mcp_cli._http_json", side_effect=request)):
            for args in ({}, {"types": []}, {"types": ["numeric", "bit_lamp", "ascii", "unknown"]}):
                cli = invoke_tool("get_ebpro_environment", args)
                mcp = json.loads(asyncio.run(self.app.state.mcp.call_tool("get_ebpro_environment", args))[0].text)
                self.assertEqual(cli, mcp)
            self.assertEqual(cli["unavailable_types"], ["ascii"])
            self.assertEqual(cli["unknown_types"], ["unknown"])
            self.assertEqual(set(cli["blob_capabilities"]), {"numeric", "bit_lamp"})
            self.assertIn("32-bit Float", cli["blob_capabilities"]["numeric"]["blob_properties"]["data_format"])
            self.assertIn("input_trigger_address", cli["field_guidance"]["numeric"]["conditions"])
            with patch.object(self.executor, "import_bit_lamp_asset", create=True, return_value={"asset_id": "verified"}) as importer:
                args = dict(off_png="off.png", on_png="on.png", project_file="demo.emtp")
                self.assertEqual(invoke_tool("import_bit_lamp_asset", args), {"asset_id": "verified"})
                importer.assert_called_once_with(**args)
            path = TOOL_ROUTES["import_bit_lamp_asset"][1]
            self.assertEqual(self.client.post(path, json=args).status_code, 401)
            self.assertEqual(self.client.post(path, headers=self.headers, json={}).status_code, 422)
            self.app.state.accepting_requests = False
            with patch.object(self.executor, "import_bit_lamp_asset", create=True) as importer:
                self.assertEqual(self.client.post(path, headers=self.headers, json=args).status_code, 503)
                importer.assert_not_called()

    def test_invalid_widget_never_reaches_executor(self):
        for invalid in ({**WIDGET, "width": 0}, {**WIDGET, "x": True}, {**WIDGET, "unknown": 1}):
            response = self.client.post("/api/generate", headers=self.headers, json={"widgets": [invalid]})
            self.assertEqual(response.status_code, 422)
        self.assertFalse(self.executor.calls)

    def test_persistent_key(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            path = Path(directory) / "key"
            first = load_or_create_api_key(path)
            self.assertEqual(first, load_or_create_api_key(path))
            self.assertGreaterEqual(len(first), 32)


class ExecutorConcurrencyTests(unittest.TestCase):
    def test_two_batches_do_not_overlap_and_reset_first_is_atomic(self):
        runner = core.EBProExecutor(paste_mode="clipboard")
        runner.paste_index = 99
        guard, start = threading.Lock(), threading.Barrier(2)
        active = peak = 0
        observed_indices = []

        def prepare(widget, paste_index=None, *, stamp_clipboard_id=True):
            nonlocal active, peak
            with guard:
                active += 1
                peak = max(peak, active)
            time.sleep(0.02)
            with guard:
                active -= 1
            return []

        def paste(widget, *, window_no=None):
            observed_indices.append(runner.paste_index)
            runner.paste_index += 1
            return True

        def batch():
            start.wait(timeout=2)
            return runner.place_widgets([{**WIDGET, "type": "bit_switch"}], lambda _: None, reset_first=True)

        with (patch.dict("sys.modules", {"uiautomation": SimpleNamespace(UIAutomationInitializerInThread=nullcontext)}),
              patch.object(runner, "_prepare_payloads", side_effect=prepare),
              patch.object(runner, "place_single_widget", side_effect=paste),
              patch.object(runner, "_main_window", return_value=MagicMock()),
              patch.object(runner, "_checked_editor_hwnd", return_value=123),
              patch.object(runner, "_require_no_modal"),
              patch("core.ebpro_canvas_reader.read_active_canvas", side_effect=[
                  dict(project="demo", window_no=10, count=n) for n in (0, 1, 1, 2)]),
              patch.object(runner, "_activate"),
              patch.object(runner, "_focus_canvas")):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: batch(), range(2)))
        self.assertEqual(peak, 1)
        self.assertEqual(observed_indices, [0, 0])
        self.assertTrue(all(result["paste_index"] == 1 for result in results))
        self.assertFalse(runner.is_busy)

    def test_template_scan_excludes_missing_files(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            root = Path(directory)
            (root / "good.bin").write_bytes(bytes(16))
            for name, filename in (("good", "good.bin"), ("missing", "absent.bin")):
                (root / f"{name}_meta.json").write_text(json.dumps({"version": 1, "formats": [{"name": "EBClipboardObject", "file": filename}]}), encoding="utf-8")
            (root / "good_schema.json").write_text(json.dumps({"version": 1, "template": "good",
                "encoding": "<i", "rect_mode": "inclusive", "ready": True,
                "formats": [{"name": "EBClipboardObject", "byte_length": 16,
                             "rect_groups": [{"left": 0, "top": 4, "right": 8, "bottom": 12}]}]}), encoding="utf-8")
            (root / "bad_meta.json").write_text("not-json", encoding="utf-8")
            with patch.object(core, "TEMPLATE_DIR", root):
                self.assertEqual(runner_names := core.EBProExecutor.list_available_templates(), ["good"])


class DesktopIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        cls.qt.setQuitOnLastWindowClosed(False)
        cls.qt.setStyle("Fusion")

    def test_real_sse_handshake_tools_and_shutdown(self):
        fake = FakeExecutor()
        fake.import_data_sampling = MagicMock(return_value={"ok": True, "imported_count": 1})
        fake.import_event_alarms = MagicMock(return_value={"ok": True, "imported_count": 1})
        fake.upsert_ebpro_macro = MagicMock(return_value={"ok": True, "macro_id": 3})
        batch_id = "b1" * 16
        fake.plan_batch_update = MagicMock(return_value={"state": "planned", "plan_id": batch_id})
        fake.apply_batch_update = MagicMock(return_value={"state": "applied", "confirmed": 1})
        fake.get_batch_update_status = MagicMock(return_value={"state": "applied", "confirmed": 1})
        group = {"description": "炉温", "address": "LW-120", "interval_seconds": 1,
                 "channels": [{"format": "32-bit Float"}]}
        alarm = {"message": "循环泵故障", "address": "LB-10", "trigger": "ON"}
        macro = {"name": "温区演示", "code": "macro_command main()\nend macro_command", "macro_id": 3}
        thread = ServerThread(fake, "integration-test-key", port=0)
        thread.start_service()
        deadline = time.monotonic() + 10
        sse_tools = set()
        workflow = {"detect_reference_elements", "validate_hmi_layout", "generate_hmi_layout",
                    "save_project", "capture_simulation_preview"}
        args = {"widgets": [{**WIDGET, "mode": "切换开关",
                             "blob_properties": {"label_size": 24, "macro_id": 2}}],
                "reset_cascade": True}

        def assert_instructions(instructions):
            self.assertIsInstance(instructions, str)
            self.assertTrue(350 <= len(instructions) <= 500)
            for name in workflow:
                self.assertIn(name, instructions)
            self.assertEqual(public_text(instructions), instructions)

        try:
            while not thread.is_listening and time.monotonic() < deadline:
                self.qt.processEvents()
                time.sleep(0.02)
            self.assertTrue(thread.is_listening)

            async def exercise():
                async with sse_client(f"http://127.0.0.1:{thread.port}/mcp/", headers={"X-API-Key": "integration-test-key"}) as streams:
                    async with ClientSession(*streams) as session:
                        initialized = await session.initialize()
                        assert_instructions(initialized.instructions)
                        tools = await session.list_tools()
                        sse_tools.update(tool.name for tool in tools.tools)
                        self.assertTrue((workflow | {"get_ebpro_environment", "query_ebpro_docs",
                                                     "import_picture_assets_batch"}) <= sse_tools)
                        self.assertTrue({"configure_data_sampling", "configure_event_alarms", "upsert_ebpro_macro"} <= sse_tools)
                        imported = await session.call_tool("configure_data_sampling", {"groups": [group]})
                        self.assertFalse(imported.isError, imported.content)
                        self.assertIn("generate_project_from_tags", sse_tools)
                        self.assertTrue({"read_label_library", "configure_label_library"} <= sse_tools)
                        self.assertTrue({"plan_batch_update", "apply_batch_update", "get_batch_update_status"} <= sse_tools)
                        self.assertLessEqual(len(sse_tools), 35)
                        item = {"object_ref": {"fingerprint": "demo"},
                                "changes": {"properties": {"文字/批注": {"color": "#123456"}}}}
                        plan = await session.call_tool("plan_batch_update", {"items": [item]})
                        self.assertFalse(plan.isError, plan.content)
                        batch = json.loads(plan.content[0].text)["plan_id"]
                        self.assertEqual(batch, batch_id)
                        applied = await session.call_tool("apply_batch_update", {"plan_id": batch, "confirm": True})
                        self.assertFalse(applied.isError, applied.content)
                        self.assertEqual(json.loads(applied.content[0].text)["confirmed"], 1)
                        self.assertNotIn('generate_hmi_widgets',sse_tools)
                        legacy=await session.call_tool('list_ebpro_docs',{})
                        self.assertFalse(legacy.isError)
                        result = await session.call_tool("get_ebpro_environment", {})
                        self.assertFalse(result.isError)
                        result = await session.call_tool("generate_hmi_widgets", args)
                        self.assertFalse(result.isError)
                        return initialized.instructions
            sse_instructions = asyncio.run(exercise())

            async def exercise_bridge():
                params = StdioServerParameters(command=sys.executable,
                    args=["-B", str(Path(__file__).resolve().parents[1] / "server" / "api_mcp_server.py"), "--stdio-bridge"],
                    env={"WEINTEK_API_KEY": "integration-test-key",
                         "WEINTEK_MCP_URL": f"http://127.0.0.1:{thread.port}/mcp/"})
                async with stdio_client(params) as streams:
                    async with ClientSession(*streams) as session:
                        initialized = await session.initialize()
                        assert_instructions(initialized.instructions)
                        self.assertEqual(initialized.instructions, sse_instructions)
                        self.assertEqual({tool.name for tool in (await session.list_tools()).tools}, sse_tools)
                        status = await session.call_tool("get_batch_update_status", {"plan_id": batch_id})
                        self.assertFalse(status.isError, status.content)
                        self.assertEqual(json.loads(status.content[0].text)["state"], "applied")
                        imported = await session.call_tool("configure_event_alarms", {"alarms": [alarm]})
                        self.assertFalse(imported.isError, imported.content)
                        macro_result = await session.call_tool("upsert_ebpro_macro", macro)
                        self.assertFalse(macro_result.isError, macro_result.content)
                        self.assertEqual(json.loads(macro_result.content[0].text)["macro_id"], 3)
                        result = await session.call_tool("generate_hmi_layout", args)
                        self.assertFalse(result.isError)
            asyncio.run(exercise_bridge())
            fake.import_data_sampling.assert_called_once_with([group])
            fake.import_event_alarms.assert_called_once_with([alarm])
            fake.upsert_ebpro_macro.assert_called_once_with(macro["name"], macro["code"], macro_id=3,
                                                            periodic_seconds=None, run_on_startup=False)
            self.assertEqual(len(fake.calls), 2)
            self.assertEqual(fake.calls[0], fake.calls[1])
            self.assertEqual(fake.calls[0][0][0]["blob_properties"], {"label_size": 24, "macro_id": 2})
        finally:
            thread.stop_service()
            self.assertTrue(thread.wait(10000))
            self.qt.processEvents()

    def test_sidebar_status_log_and_snapshot(self):
        fake = FakeExecutor()
        thread = ServerThread(fake, "ui-test-key")
        window = MainWindow(fake, thread, "ui-test-key")
        window.show()
        deadline = time.monotonic() + 0.3
        while time.monotonic() < deadline:
            self.qt.processEvents()
            time.sleep(0.01)
        self.assertEqual(window.width(), 320)
        self.assertIn("在线", window.eb_meta.text())
        window.timer.stop()
        window.apply_environment(dict(template_count=30, backends={"weintek": dict(running=True, busy=False)}))
        self.assertIn("在线",window.eb_meta.text())
        self.assertTrue(window.orb._online)
        window.append_log("图库导入完成")
        self.assertIn("图库导入完成", window.log_view.toPlainText())
        self.assertFalse(fake.calls)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "sidebar.png"
            self.assertTrue(window.grab().save(str(output)))
        window.close()
        deadline = time.monotonic() + 3
        while window.isVisible() and time.monotonic() < deadline:
            self.qt.processEvents()
            time.sleep(0.01)
        self.assertFalse(window.isVisible())

    def test_sidebar_worker_finishes_before_close(self):
        fake = FakeExecutor()
        thread = ServerThread(fake, "ui-generation-test-key")
        window = MainWindow(fake, thread, "ui-generation-test-key")
        window.show()
        started, release = threading.Event(), threading.Event()

        def work():
            started.set()
            if not release.wait(5):
                raise RuntimeError("测试任务等待超时。")
            fake.place_widgets([WIDGET])

        window._launch(work)
        try:
            self.assertTrue(started.wait(2))
            window.close()
            self.assertTrue(window.isVisible())
        finally:
            release.set()
        deadline = time.monotonic() + 5
        while window.isVisible() and time.monotonic() < deadline:
            self.qt.processEvents()
            time.sleep(0.01)
        self.assertEqual(len(fake.calls), 1)
        self.assertFalse(window.isVisible())


if __name__ == "__main__":
    unittest.main()
