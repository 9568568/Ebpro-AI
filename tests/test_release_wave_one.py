import asyncio
import json
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np
from fastapi.testclient import TestClient
from PySide6.QtGui import QImage

import mcp_cli
from core import ebpro_preview as preview
from core.ebpro_executor import EBProExecutor
from core.public_messages import public_text
from server.api_mcp_server import create_app


class ReleaseWaveOneTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.executor = Mock(asset_inbox=self.root)
        self.app = create_app(self.executor, "private-test-key")
        with patch("server.request_log.runtime_dir", return_value=self.root):
            self.client = self.enterContext(TestClient(self.app, headers={"X-API-Key": "private-test-key"}))

    def test_layout_errors_identify_widget_and_block_on_both_routes(self):
        widget = dict(type="numeric", x=2, y=2, width=80, height=35)
        block = dict(type="header_bar", x=0, y=0, width=800, height=60, title="设备")
        for route in ("/api/generate", "/api/layout/validate"):
            for body, field, actual in (
                ({"widgets": [widget, {**widget, "address": "CEBDoc"}]}, "widgets[1].address", "高速通道"),
                ({"blocks": [block, {k:v for k,v in block.items() if k != "title"}]},
                 "blocks[1].title", None),
                ({"blocks": [block, dict(type="form_card", x=5, y=65, width=400, height=180, title="设置",
                                         rows=[dict(label="输入", address="无效")])]},
                 "blocks[1].rows[0].address", "无效"),
            ):
                with self.subTest(route=route, field=field):
                    response = self.client.post(route, json=body)
                    self.assertEqual(response.status_code, 422, response.text)
                    issue = response.json()["detail"][0]
                    self.assertEqual((issue["index"], issue["field"], issue["actual"]), (1, field, actual))
                    self.assertTrue(issue["expected"] and issue["message"])
                    self.assertEqual(public_text(response.text), response.text)
        self.executor.place_widgets.assert_not_called()

    def test_encoder_reports_same_field_in_preflight_and_batch_before_editor_use(self):
        ex = EBProExecutor()
        client = self.enterContext(TestClient(create_app(ex, "test"), headers={"X-API-Key": "test"}))
        rectangle = dict(type="rectangle", x=3, y=3, width=40, height=20)
        body = {"widgets": [rectangle, {**rectangle, "blob_properties": {"corner_radius": 7}}]}
        with patch.object(ex, "_main_window") as editor:
            issues = []
            for route in ("/api/layout/validate", "/api/generate"):
                response = client.post(route, json=body)
                self.assertEqual(response.status_code, 422, response.text)
                issues.append(response.json()["detail"][0])
            editor.assert_not_called()
            self.assertEqual(issues[0], issues[1])
            self.assertEqual((issues[0]["field"], issues[0]["actual"]), ("widgets[1].blob_properties.corner_radius", 7))

    def test_image_widgets_validate_fields_without_resolving_project_assets(self):
        picture = dict(type="picture", x=0, y=0, width=64, height=64,
                       blob_properties={"image_asset_id": "any_project_token"})
        button = dict(type="function_key", x=80, y=0, width=100, height=40,
                      blob_properties={"image_asset_id": "any_project_token", "use_picture": False})
        for bad, field, message in [
            *(({**picture, key: value}, key, f"picture 控件不支持顶层字段 {key}")
              for key, value in (("description", "水质流程图"), ("address", "LB-1"),
                                 ("label", "流程"), ("mode", "切换"))),
            ({**picture, "blob_properties": {**picture["blob_properties"], "frame": 3}},
             "blob_properties.frame", "frame 支持 0、1"),
            (button, "blob_properties.image_asset_id", "不能同时指定 image_asset_id"),
        ]:
            body = {"widgets": [picture, bad]}
            with self.subTest(field=field):
                for route in ("/api/layout/validate", "/api/generate"):
                    response = self.client.post(route, json=body)
                    self.assertEqual(response.status_code, 422, response.text)
                    issue, = response.json()["detail"]
                    self.assertEqual(issue["field"], f"widgets[1].{field}")
                    self.assertIn(message, issue["message"])
        self.executor.place_widgets.assert_not_called()
        self.assertEqual(self.client.post("/api/layout/validate", json={"widgets": [picture]}).status_code, 200)
        with self.assertRaisesRegex(Exception, r"widgets\[0\]\.description"):
            asyncio.run(self.app.state.mcp.call_tool("validate_hmi_layout", {
                "widgets": [{**picture, "description": "流程图"}]}))

    def test_preview_retries_busy_probes_before_any_launch(self):
        busy = OSError(-2146233083, None)
        reader = Mock(side_effect=[busy, busy, 7])
        with patch.object(preview.time, "sleep") as delay:
            self.assertEqual(preview._read_ready(reader), 7)
            self.assertEqual(delay.call_count, 2)
        with (patch.object(preview.reader, "_editor", side_effect=busy),
              patch.object(preview.time, "sleep"), patch.object(preview, "_start_simulation") as start):
            response = self.client.post("/api/project/simulation-preview", json={})
            self.assertEqual(response.status_code, 503)
            self.assertEqual(int(response.headers["retry-after"]), response.json()["detail"]["retry_after"])
            self.assertNotIn("2146233083", response.text)
            start.assert_not_called()

    def test_preview_ignores_blank_and_changing_frames(self):
        blank = np.zeros((64, 96, 3), dtype=np.uint8)
        first = blank.copy()
        first[:, :48] = 255
        final = np.flip(first, axis=1).copy()
        frames = [blank, blank + 255, first, final, final, final]
        with (patch.object(preview, "_capture_client", side_effect=frames) as capture,
              patch.object(preview.time, "sleep")):
            self.assertIs(preview._stable_frame(10), final)
            self.assertEqual(capture.call_count, 6)
        with patch.object(preview, "_capture_client", return_value=blank):
            with self.assertRaises(preview.RenderPending):
                preview._stable_frame(10, timeout=0)
        with patch.object(preview, "capture_simulation_preview", side_effect=preview.RenderPending()):
            response = self.client.post("/api/project/simulation-preview", json={})
            self.assertEqual(response.status_code, 503)
            self.assertFalse(response.json()["detail"]["render_stable"])
            self.assertFalse(list(self.root.glob("*.png")))

    def test_successful_preview_publishes_stable_frame_once(self):
        editor = Mock(NativeWindowHandle=10)
        frame = np.zeros((60, 100, 3), dtype=np.uint8)
        frame[15:45, 20:80] = [0, 128, 255]
        with (patch.object(preview.reader, "_editor", return_value=nullcontext((None, editor))),
              patch.object(preview.reader, "_editor_title", return_value="EasyBuilder Pro V6.10 : demo.emtp - [10 - Main ]"),
              patch.object(preview.win32process, "GetWindowThreadProcessId", return_value=(1, 2)),
              patch.object(preview, "_simulator_children", return_value=set()),
              patch.object(preview, "_save", return_value={"project": "demo.emtp"}),
              patch.object(preview, "_start_simulation") as launch,
              patch.object(preview, "_wait_for_simulation", return_value=20),
              patch.object(preview, "_simulation_window", return_value=21),
              patch.object(preview.win32gui, "IsWindow", return_value=True),
              patch.object(preview.win32gui, "GetClientRect", return_value=(0, 0, 100, 60)),
              patch.object(preview, "_capture_client", side_effect=[frame * 0, frame, frame, frame]),
              patch.object(preview.time, "sleep"), patch.object(preview, "_finish_simulation") as close):
            response = self.client.post("/api/project/simulation-preview", json={"output_name": "verified.png"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIs(response.json()["render_stable"], True)
        image = QImage(str(self.root / "verified.png"))
        self.assertEqual((image.width(), image.height()), (100, 60))
        self.assertEqual(image.pixelColor(50, 30).getRgb(), (255, 128, 0, 255))
        launch.assert_called_once_with(10)
        close.assert_called_once_with(2)

    def test_explicit_overwrite_checks_destination_and_writes(self):
        target = self.root / "demo.emtp"
        target.write_bytes(b"old")
        for path, overwrite in (("demo.emtp", False), ("../demo.emtp", True)):
            with self.assertRaises(ValueError):
                preview._project_target(self.executor, path, overwrite=overwrite)
        titles = ["EasyBuilder Pro V6.10 : EBProject1 - [10 - Main ]",
                  "EasyBuilder Pro V6.10 : demo.emtp - [10 - Main ]"]
        with (patch.object(preview.reader, "_editor_title", side_effect=titles),
              patch.object(preview.win32gui, "PostMessage"),
              patch("core.ebpro_table_import._dialog", return_value=101),
              patch("core.ebpro_table_import._file_dialog"),
              patch.object(preview.win32gui, "IsWindow", side_effect=[True, False]),
              patch.object(preview.win32gui, "IsWindowEnabled", return_value=True),
              patch.object(preview, "_confirm_replace", side_effect=lambda *args: target.write_bytes(b"new project")) as confirm):
            result = preview._save(self.executor, Mock(NativeWindowHandle=20), target.name, overwrite=True)
            self.assertEqual(result["output_path"], str(target))
            confirm.assert_called_once_with(20, 101, target)
            self.assertEqual(target.read_bytes(), b"new project")

    def test_replace_confirmation_is_scoped_to_owner_filename_and_action(self):
        target = self.root / "demo.emtp"
        text = Mock(ControlTypeName="TextControl", Name="old-demo.emtp 已存在。要替换它吗？")
        yes = Mock(ControlTypeName="ButtonControl", Name="是(&Y)", IsEnabled=True)
        with (patch("core.ebpro_table_import._dialog", return_value=30),
              patch.object(preview, "get_related_window", return_value=20) as owner,
              patch.object(preview.win32gui, "EnumChildWindows"),
              patch("uiautomation.ControlFromHandle"), patch("uiautomation.WalkControl", return_value=[(text, 2), (yes, 2)])):
            self.assertFalse(preview._confirm_replace(10, 20, target))
            text.Name = "demo.emtp 已存在。要替换它吗？"
            owner.return_value = 99
            self.assertFalse(preview._confirm_replace(10, 20, target))
            yes.GetInvokePattern.assert_not_called()
            owner.return_value = 20
            self.assertTrue(preview._confirm_replace(10, 20, target))
            yes.GetInvokePattern.return_value.Invoke.assert_called_once_with()

    def test_overwrite_rest_mcp_and_cli(self):
        options = dict(output_path="demo.emtp", overwrite=True)
        with patch.object(preview, "save_project", return_value={"ok": True}) as save:
            self.assertEqual(self.client.post("/api/project/save", json=options).status_code, 200)
            asyncio.run(self.app.state.mcp.call_tool("save_project", options))
            self.assertEqual(save.call_count, 2)
            for call in save.call_args_list:
                self.assertEqual(call.kwargs, options)
        with (patch.object(mcp_cli, "_ensure_service_endpoint"), patch.object(mcp_cli, "_resolve_api_key"),
              patch.object(mcp_cli, "_http_json", return_value={"ok": True}) as send):
            mcp_cli.invoke_tool("save_project", options)
            self.assertEqual(options, send.call_args.kwargs["body"])

    def test_access_log_is_flushed_and_excludes_credentials_and_queries(self):
        path = self.root / "maii_ui.log"
        self.assertEqual(json.loads(path.read_text("utf-8"))["event"], "lifespan.startup.complete")
        self.client.get("/?q=private-query")
        failure = self.client.post("/api/generate", json={"widgets":[dict(x="DLL", y=0, width=2, height=2)]})
        self.assertEqual(failure.status_code, 422)
        self.client.get("/api/status", headers={"X-API-Key":"wrong-key"})
        text = path.read_text("utf-8")
        entries = [json.loads(line) for line in text.splitlines()[1:]]
        self.assertEqual([(e["endpoint"], e["status"]) for e in entries],
                         [("/", 200), ("/api/generate", 422), ("/api/status", 401)])
        self.assertTrue(entries[1]["error"])
        self.assertTrue(all(e["elapsed_ms"] >= 0 and e["time"] for e in entries))
        for secret in ("private-query", "wrong-key", "private-test-key", "DLL"):
            self.assertNotIn(secret, text)
