import asyncio
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from core import ebpro_preview as preview
from core.ebpro_assets import PictureAsset
from core.ebpro_executor import EBProExecutor
from core.hmi_blocks import expand_hmi_blocks
from core.layout_validator import validate_layout
from core.static_text_blob import resolve_text_widget
from server.api_mcp_server import create_app


class WorkflowTests(TestCase):
    def test_save_as_preserves_bindings_only_in_the_same_editor(self):
        ex = EBProExecutor()
        old = (12, 45, "original")
        new = (12, 45, "delivery")
        other = (13, 45, "original")
        asset = PictureAsset("source", old, Mock(), 20, 30)
        ex._picture_assets["source"] = asset
        ex._address_ledger[(*old, 10)] = {"LW": {2, 3}}
        ex._migrate_saved_scope(old, other)
        self.assertIs(ex._picture_assets["source"], asset)
        ex._migrate_saved_scope(old, new)
        self.assertIs(ex._picture_assets["source"].picture, asset.picture)
        self.assertEqual(ex._picture_assets["source"].scope, new)
        self.assertEqual(ex._address_ledger, {(*new, 10): {"LW": {2, 3}}})

    def test_alignment_and_measured_size_suggestions(self):
        for english, chinese in (("left","左对齐"), ("center","置中对齐"), ("right","右对齐")):
            def text(align):
                return resolve_text_widget(dict(type="text", label="123", x=5, y=5, width=140, height=45,
                    blob_properties={"align_in_box":True, "alignment":align}))
            self.assertEqual(text(english)["x"], text(chinese)["x"])
            block = dict(type="metric_card", label="流量", address="LW-1", x=0, y=0, width=220, height=100)
            self.assertEqual(expand_hmi_blocks([dict(block, alignment=english)]),
                             expand_hmi_blocks([dict(block, alignment=chinese)]))
        result = validate_layout([dict(type="text", label="Temperature", x=1020, y=10, width=4, height=4)])
        for code in ("effective_out_of_bounds", "text_clip"):
            item = next(i for i in result["warnings"] if i["code"] == code)
            self.assertGreater(item["suggested_width"], 4)
            self.assertGreater(item["suggested_height"], 4)

    def test_preview_paths_and_diagnostic_contract(self):
        with TemporaryDirectory() as folder:
            ex = EBProExecutor()
            ex.asset_inbox = Path(folder)
            target = preview._png_path(ex, "demo", allow_stem=True)
            self.assertEqual(target.name, "demo.png")
            target.write_bytes(b"old")
            with self.assertRaises(ValueError):
                preview._png_path(ex, "demo", allow_stem=True)
            self.assertEqual(target, preview._png_path(ex, "demo.png", overwrite=True))
            with self.assertRaises(ValueError):
                preview._png_path(ex, "../demo", allow_stem=True, overwrite=True)
            app = create_app(ex, "key")
            with TestClient(app, headers={"X-API-Key":"key"}) as client:
                with patch.object(preview, "editor_status", return_value=dict(active_window_title="工程",
                          has_modal_dialog=True, modal_dialog_title="设置")):
                    self.assertEqual(client.get("/api/status").json()["modal_dialog_title"], "设置")
                    with self.assertRaises(preview.PreviewIssue) as caught:
                        preview._check_modal(SimpleNamespace(NativeWindowHandle=1))
                for issue in [caught.exception, preview.PreviewIssue("compile_failed", "编译失败。", compiler_output="第 2 行"),
                              preview.PreviewIssue("no_active_canvas", "请打开画布。"),
                              preview.PreviewIssue("simulator_timeout", "等待模拟窗口超时。")]:
                    with patch.object(preview, "capture_simulation_preview", side_effect=issue) as capture:
                        r = client.post("/api/project/simulation-preview",json=dict(output_name="demo",overwrite=True))
                        self.assertEqual(r.status_code, 503)
                        self.assertEqual(r.json()["detail"], issue.details)
                        self.assertTrue(capture.call_args.kwargs["overwrite"])
                for invalid in ({}, {"name":"demo","code":"test","source":"bad"}):
                    r = client.post("/api/macros/upsert",json=invalid)
                    self.assertEqual(r.status_code,422)
                    self.assertIn("name, code, macro_id, periodic_seconds, run_on_startup", str(r.json()))
                with self.assertRaisesRegex(Exception, "run_on_startup"):
                    asyncio.run(app.state.mcp.call_tool("upsert_ebpro_macro", {"source":"bad"}))

    def test_preview_overwrite_replaces_png_only_after_stable_frame(self):
        from contextlib import ExitStack
        from PySide6.QtGui import QImage
        import numpy as np

        with TemporaryDirectory() as folder, ExitStack() as stack:
            ex = Mock(asset_inbox=Path(folder))
            win = Mock(NativeWindowHandle=7)
            stack.enter_context(patch.object(preview.reader, "_editor", side_effect=lambda *a, **kw: nullcontext((None, win))))
            stack.enter_context(patch.object(preview.reader, "_editor_title", return_value="EasyBuilder Pro V6.10 : Demo.emtp - [10 - Main ]"))
            stack.enter_context(patch.object(preview.win32process, "GetWindowThreadProcessId", return_value=(1, 8)))
            stack.enter_context(patch.object(preview.win32gui, "GetClientRect", return_value=(0, 0, 32, 24)))
            stack.enter_context(patch.object(preview, "_simulator_children", return_value=set()))
            stack.enter_context(patch.object(preview, "_save", return_value={"project": "Demo.emtp"}))
            stack.enter_context(patch.object(preview, "_start_simulation"))
            stack.enter_context(patch.object(preview, "_finish_simulation"))
            stack.enter_context(patch.object(preview, "_check_modal"))
            sim = stack.enter_context(patch.object(preview, "_wait_for_simulation", return_value=None))
            stack.enter_context(patch.object(preview, "_simulation_window", return_value=19))
            stack.enter_context(patch.object(preview.win32gui, "IsWindow", return_value=True))
            stack.enter_context(patch.object(preview.time, "sleep"))
            stable = stack.enter_context(patch.object(preview, "_stable_frame", return_value=np.full((24,32,3), 90, dtype=np.uint8)))
            dest = Path(folder)/"result.png"
            dest.write_bytes(b"previous")
            with self.assertRaises(preview.PreviewIssue) as timeout:
                preview.capture_simulation_preview(ex, output_name="result", overwrite=True)
            self.assertEqual(timeout.exception.details["reason"], "simulator_timeout")
            self.assertEqual(dest.read_bytes(), b"previous")
            sim.return_value = 9
            result = preview.capture_simulation_preview(ex, output_name="result", overwrite=True)
            self.assertEqual(result["path"], str(dest))
            self.assertEqual(QImage(str(dest)).size().toTuple(), (32,24))
            stable.assert_called_once_with(19, pid=8, canvas_size=None)

    def test_compiler_failure_preserves_sanitized_hint(self):
        import uiautomation as auto
        with (patch.object(preview, "_simulation_window", return_value=None),
              patch("core.ebpro_table_import._dialog", return_value=7),
              patch.object(auto, "ControlFromHandle"),
              patch.object(auto, "WalkControl", return_value=[(SimpleNamespace(ControlTypeName="ListItemControl", Name="1: DLL 错误"), 1)]),
              patch.object(preview.win32gui, "GetDlgItem", return_value=0)):
            with self.assertRaises(preview.PreviewIssue) as failure:
                preview._wait_for_simulation(1, 2)
            self.assertEqual(failure.exception.details["reason"], "compile_failed")
            self.assertEqual(failure.exception.details["compiler_output"], "1: 高速通道 错误")

    def test_text_box_error_includes_local_coordinate_range(self):
        from core.image_splitter import _text_box_rect
        from PySide6.QtCore import QRect
        with self.assertRaisesRegex(ValueError, r"text_box.*相对坐标.*0\.\.40.*减去"):
            _text_box_rect(dict(x=100,y=20,width=10,height=10), QRect(100,20,40,30), "text_box")

    def test_closed_editor_and_missing_canvas_have_distinct_reasons(self):
        from core.ebpro_executor import _EDITOR_CLOSED
        with patch.object(preview.reader, "_editor", side_effect=RuntimeError(_EDITOR_CLOSED)):
            with self.assertRaises(preview.PreviewIssue) as closed:
                preview.capture_simulation_preview(Mock())
        self.assertEqual(closed.exception.details["reason"], "editor_not_running")
        with TemporaryDirectory() as folder, patch.object(preview.reader, "_editor", return_value=nullcontext((None, Mock()))), patch.object(preview.reader, "_editor_title"), patch.object(preview.reader, "_window_context", return_value={"window_no": None}):
            with self.assertRaises(preview.PreviewIssue) as canvas:
                preview.capture_simulation_preview(Mock(asset_inbox=Path(folder)))
            self.assertEqual(canvas.exception.details["reason"], "no_active_canvas")

