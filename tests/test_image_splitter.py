import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QApplication

from core.ebpro_assets import pair_id, read_png
from core.image_splitter import _on_image, _strip_button_text, split_reference_image
from server.api_mcp_server import BatchImportAssetsRequest, create_app


class ImageSplitterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Qt's font database needs an application only for drawing test
        # fixtures. The splitter itself uses no GUI objects or font APIs.
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])
        font_file = Path(os.environ.get("WINDIR") or os.environ.get("SystemRoot", "")) / "Fonts" / "arialbd.ttf"
        if font_file.is_file():
            QFontDatabase.addApplicationFont(str(font_file))

    def setUp(self):
        self.root = Path(self.enter_temp_dir()) / "inbox"
        self.root.mkdir()
        self.bg = QColor("#26394b")
        self.button = QColor("#6dce8b")

    def enter_temp_dir(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        return temporary.name

    def save_image(self, name, width, height, patches=()):
        image = QImage(width, height, QImage.Format.Format_RGBA8888)
        image.fill(self.bg)
        painter = QPainter(image)
        try:
            for x, y, w, h, color in patches:
                painter.fillRect(x, y, w, h, QColor(color))
        finally:
            painter.end()
        self.assertTrue(image.save(str(self.root / name)))

    def split(self, source, directory, components, **options):
        return split_reference_image(source, directory, components=components,
                                     asset_inbox=self.root, **options)

    def image(self, name):
        return QImage(str(self.root / name))

    @staticmethod
    def component(x, y, width, height, **fields):
        return {"name": "play", "kind": "bit_switch", "x": x, "y": y,
                "width": width, "height": height, **fields}

    @staticmethod
    def bounds(item):
        return tuple(item[key] for key in ("x", "y", "width", "height"))

    def assert_gradient_pixel(self, actual, baseline, x, y):
        # Qt may dither the same gradient row by one RGB level across columns.
        delta = max(abs(a - b) for a, b in zip(actual.pixelColor(x, y).getRgb(),
                                                baseline.pixelColor(x, y).getRgb()))
        self.assertLessEqual(delta, 2, (x, y))

    def test_contain_has_uniform_scale_and_extends_each_source_edge(self):
        self.save_image("wide.png", 1600, 900, [
            (400, 180, 320, 180, self.button),
            (0, 0, 1600, 4, "#344655"),
            (0, 896, 1600, 4, "#597084"),
        ])
        cases = [("source", self.component(400, 180, 320, 180)),
                 ("normalized", self.component(250, 200, 200, 200))]
        for space, component in cases:
            with self.subTest(space=space):
                result = self.split("wide.png", space, [component], canvas_width=800,
                                    canvas_height=600, coord_space=space, snap_edges=False, include_background=True)
                self.assertEqual(result["transform"], dict(source_width=1600, source_height=900,
                                      scale_x=0.5, scale_y=0.5, offset_x=0.0, offset_y=75.0))
                self.assertEqual(self.bounds(result["components"][0]), (200, 165, 160, 90))
                bg = self.image(result["background"]["off_png"])
                self.assertEqual((bg.width(), bg.height()), (800, 600))
                for y in (0, 74, 75):
                    self.assertEqual(bg.pixelColor(250, y).name(), "#344655")
                for y in (524, 525, 599):
                    self.assertEqual(bg.pixelColor(250, y).name(), "#597084")
                self.assertEqual(bg.pixelColor(240, 180), self.bg)
                off = self.image(result["components"][0]["off_png"])
                self.assertEqual(off.pixelColor(60, 50), self.button)
                self.assertEqual((off.width(), off.height()), (160, 90))

    def test_snap_corrects_rough_coordinates_and_disabled_snap_keeps_them(self):
        self.save_image("edges.png", 200, 120, [(60, 40, 72, 40, self.button)])
        for directory, component, expected in (
            ("tightened", self.component(54, 34, 84, 52), (60, 40, 72, 40)),
            ("translated", self.component(66, 46, 72, 40), (60, 40, 72, 40)),
            ("disabled", self.component(54, 34, 84, 52, snap=False), (54, 34, 84, 52)),
        ):
            with self.subTest(directory=directory):
                result = self.split("edges.png", directory, [component], canvas_width=200, canvas_height=120)
                self.assertEqual(self.bounds(result["components"][0]), expected)

    def test_snap_keeps_low_contrast_and_overly_shrunk_rectangles(self):
        self.save_image("flat.png", 100, 80, [(30, 24, 28, 24, "#273a4c")])
        self.save_image("small.png", 100, 80, [(30, 24, 12, 40, self.button)])
        for source, bounds in (("flat", (24, 18, 40, 36)), ("small", (21, 24, 30, 40))):
            rough = self.component(*bounds)
            result = self.split(source + ".png", source, [rough], canvas_width=100, canvas_height=80)
            self.assertEqual(self.bounds(result["components"][0]), bounds)

    def test_importable_skins_background_and_manifest(self):
        patches = [(22, y, 20, 14, self.button) for y in (10, 30, 50, 70)]
        self.save_image("skin.png", 100, 100, patches + [(54, 50, 10, 14, "#dfb95e")])
        components = [self.component(22, y, 20, 14, name=style, on_style=style)
                      for y, style in zip((10, 30, 50, 70), ("brighten", "pressed", "glow", "same"))]
        erased = [dict(x=54, y=50, width=10, height=14, fill="#334455"),
                  dict(x=2, y=3, width=6, height=7)]
        result = self.split("skin.png", "skins", components, erase_regions=erased,
                            canvas_width=100, canvas_height=100, snap_edges=False, include_background=True)
        self.assertEqual(json.loads((self.root / "skins/manifest.json").read_text(encoding="utf-8")), result)
        self.assertEqual(result["background"]["off_png"], "skins/bg_clean.png")
        validated = BatchImportAssetsRequest(pairs=result["import_pairs"])
        self.assertEqual(len(validated.pairs), 5)
        for item in validated.pairs:
            self.assertRegex(pair_id(read_png(self.root, item.off_png), read_png(self.root, item.on_png)), r"^bitlamp_")
        bg = self.image(result["background"]["off_png"])
        self.assertEqual(bg.pixelColor(60, 55).name(), "#334455")
        for item in result["components"]:
            off, on = (self.image(item[key]) for key in ("off_png", "on_png"))
            for image in (off, on):
                self.assertEqual((image.width(), image.height()), (item["width"], item["height"]))
            self.assertEqual(off == on, item["name"] == "same")
            self.assertEqual(bg.pixelColor(item["x"] + 4, item["y"] + 4), self.bg)

    def label_fixture(self, icon=False):
        if not QFontDatabase.families():
            self.skipTest("Qt test fixture requires an available text font")
        width, height = 160, 84
        button = QImage(width, height, QImage.Format.Format_RGBA8888)
        button.fill(self.bg)
        painter = QPainter(button)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            gradient = QLinearGradient(0, 0, 0, height)
            gradient.setColorAt(0, QColor("#5ac68b"))
            gradient.setColorAt(1, QColor("#14683b"))
            painter.setBrush(gradient)
            painter.setPen(QPen(QColor("#092b1c"), 2))
            painter.drawRoundedRect(QRectF(1, 1, width - 2, height - 2), 22, 22)
            if icon:
                painter.fillRect(19, 33, 17, 17, QColor("#ffdc40"))
        finally:
            painter.end()
        labeled = button.copy()
        painter = QPainter(labeled)
        try:
            font = QFont("Arial")
            font.setPixelSize(24 if icon else 28)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(QColor("#ffffff"))
            text_position = QRect(49, 20, 100, 44) if icon else QRect(0, 17, width, 50)
            painter.drawText(text_position, Qt.AlignmentFlag.AlignCenter, "START")
        finally:
            painter.end()
        self.assertTrue(labeled.save(str(self.root / "label.png")))
        return button, labeled

    def test_strips_gradient_button_text_before_both_states(self):
        clean, source = self.label_fixture()
        result = self.split("label.png", "stripped", [self.component(0, 0, 160, 84, text_inset=5)],
                            canvas_width=160, canvas_height=84, snap_edges=False)
        item = result["components"][0]
        self.assertTrue(item["text_stripped"])
        self.assertTrue(all(channel >= 235 for channel in QColor(item["detected_text_color"]).getRgb()[:3]))
        self.assertEqual(json.loads((self.root / "stripped/manifest.json").read_text(encoding="utf-8")), result)
        off, on = (self.image(item[key]) for key in ("off_png", "on_png"))
        white_strokes = [(x, y) for x in range(35, 125) for y in range(23, 64)
                         if source.pixelColor(x, y) == QColor("#ffffff")]
        self.assertGreater(len(white_strokes), 50)
        clean_on = _on_image(clean, "pressed")
        for x, y in white_strokes:
            self.assert_gradient_pixel(off, clean, x, y)
            self.assert_gradient_pixel(on, clean_on, x, y)
        self.assertNotEqual(on.pixel(80, 50), off.pixel(80, 50))
        self.assertGreater(off.pixelColor(80, 13).green() - off.pixelColor(80, 72).green(), 45)
        for x, y in ((0, 42), (1, 42), (7, 6), (9, 6), (11, 5), (80, 81)):
            self.assertEqual(off.pixel(x, y), clean.pixel(x, y))

    def test_local_text_box_keeps_icon_and_removes_label(self):
        clean, source = self.label_fixture(icon=True)
        box = dict(x=49, y=20, width=100, height=44)
        result = self.split("label.png", "scoped", [self.component(0, 0, 160, 84, text_box=box, strip_text=True)],
                            canvas_width=160, canvas_height=84, snap_edges=False, strip_text=False)
        item = result["components"][0]
        self.assertTrue(item["text_stripped"])
        off = self.image(item["off_png"])
        self.assertEqual(off.pixelColor(24, 40), QColor("#ffdc40"))
        self.assertEqual(off.copy(0, 0, 49, 84).convertToFormat(source.format()), source.copy(0, 0, 49, 84))
        strokes = [(x, y) for x in range(49, 149) for y in range(20, 64)
                   if source.pixelColor(x, y) == QColor("#ffffff")]
        self.assertGreater(len(strokes), 50)
        for x, y in strokes:
            self.assert_gradient_pixel(off, clean, x, y)

    def test_strip_text_false_keeps_pixels_and_reports_no_color(self):
        _, source = self.label_fixture()
        for directory, settings, options in (("global_off", {}, {"strip_text": False}),
                                              ("item_off", {"strip_text": False}, {})):
            result = self.split("label.png", directory, [self.component(0, 0, 160, 84, **settings)],
                                canvas_width=160, canvas_height=84, snap_edges=False, **options)
            item = result["components"][0]
            self.assertFalse(item["text_stripped"])
            self.assertIsNone(item["detected_text_color"])
            self.assertEqual(self.image(item["off_png"]).convertToFormat(source.format()), source)

    def test_small_roi_and_invalid_text_box(self):
        _, source = self.label_fixture()
        self.assertEqual(_strip_button_text(source, text_box=QRect(1, 1, 3, 3)), (source, False, None))
        for fields in ({"text_box": dict(x=149, y=0, width=12, height=16)},
                       {"text_box": dict(x=0, y=0, width=True, height=16)},
                       {"text_box": dict(x=-1, y=0, width=12, height=16)},
                       {"text_inset": 65}):
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, "text_box|text_inset"):
                self.split("label.png", "invalid", [self.component(0, 0, 160, 84, **fields)],
                           canvas_width=160, canvas_height=84, snap_edges=False)
        self.assertFalse((self.root / "invalid").exists())

    def test_fringe_is_removed_but_multicolor_row_is_preserved(self):
        source = QImage(30, 10, QImage.Format.Format_RGBA8888)
        source.fill(QColor("#303030"))
        for x in range(12, 18):
            source.setPixelColor(x, 3, QColor("#ffffff"))
        source.setPixelColor(12, 4, QColor("#404040"))
        source.setPixelColor(22, 4, QColor("#404040"))
        colors = [QColor(name) for name in ("#ff0000", "#00ff00", "#0000ff")]
        for x in range(30):
            source.setPixelColor(x, 7, colors[x // 10])
        cleaned, changed, color = _strip_button_text(source, text_box=source.rect())
        self.assertTrue(changed)
        self.assertEqual(color, "#FFFFFF")
        self.assertEqual(cleaned.pixelColor(12, 4).name(), "#303030")
        self.assertEqual(cleaned.pixelColor(22, 4).name(), "#404040")
        self.assertEqual(cleaned.copy(0, 7, 30, 1), source.copy(0, 7, 30, 1))

    def test_cover_and_stretch_share_coordinate_mapping_with_erase_regions(self):
        self.save_image("wide.png", 160, 80)
        for mode, expected in (("cover", (10, 20, 12, 14)), ("stretch", (25, 20, 6, 14))):
            result = self.split("wide.png", mode, [self.component(50, 20, 12, 14)],
                                canvas_width=80, canvas_height=80, fit_mode=mode, coord_space="source",
                                erase_regions=[dict(x=60, y=56, width=10, height=8, fill="#AABBCC")],
                                include_background=True)
            self.assertEqual(self.bounds(result["components"][0]), expected)
            self.assertEqual(self.image(result["background"]["off_png"]).pixelColor(
                22 if mode == "cover" else 32, 58).name(), "#aabbcc")
        with self.assertRaisesRegex(ValueError, "cover"):
            self.split("wide.png", "cropped", [self.component(0, 0, 10, 10)],
                       canvas_width=80, canvas_height=80, fit_mode="cover", coord_space="source")

    def test_invalid_inputs_fail_without_publishing_output(self):
        self.save_image("source.png", 100, 80)
        component = self.component(10, 10, 20, 15)
        cases = [
            ("../source.png", "escaped", [component], {}),
            ("source.png", "../escaped", [component], {}),
            ("source.png", "out", [self.component(99, 10, 6, 15)], {}),
            ("source.png", "out", [self.component(-1, 0, 10, 10)], {}),
            ("source.png", "out", [component, {**component, "name": "PLAY"}], {}),
            ("source.png", "out", [dict(component, name="a/b")], {}),
            ("source.png", "out", [dict(component, kind="unknown")], {}),
            ("source.png", "out", [component], {"fit_mode": "unsupported"}),
            ("source.png", "out", [component], {"coord_space": "unsupported"}),
            ("source.png", "out", [component], {"erase_regions": [dict(component, fill="orange")]}),
        ]
        for source, output, items, options in cases:
            with self.subTest(source=source, output=output, items=items, options=options):
                with self.assertRaises(ValueError):
                    self.split(source, output, items, canvas_width=100, canvas_height=80, **options)
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), ["source.png"])

    def test_missing_inpaint_plugin_reports_error_and_leaves_no_files(self):
        self.save_image("source.png", 50, 50)
        with patch("core.image_splitter.import_module", side_effect=ModuleNotFoundError):
            with self.assertRaisesRegex(ValueError, "weintek_image_inpaint"):
                self.split("source.png", "inpaint", [self.component(5, 5, 10, 15)],
                           canvas_width=50, canvas_height=50, erase_mode="inpaint", include_background=True)
        self.assertFalse((self.root / "inpaint").exists())

    def test_rest_and_mcp_split_in_shared_asset_inbox(self):
        self.save_image("source.png", 100, 80, [(18, 16, 20, 14, self.button)])
        executor = Mock(asset_inbox=self.root)
        app = create_app(executor, "split-key")
        client = TestClient(app, base_url="http://127.0.0.1")
        headers = {"X-API-Key": "split-key"}
        request = dict(source_image="source.png", output_dir="api", canvas_width=100, canvas_height=80,
                       components=[self.component(18, 16, 20, 14, kind="bit_lamp")])
        url = "/api/assets/split"
        self.assertEqual(client.post(url, json=request).status_code, 401)
        result = client.post(url, json=request, headers=headers)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIsNone(result.json()["background"])
        self.assertEqual(result.json()["import_pairs"][0]["off_png"], "api/play_off.png")
        compatibility = client.post(url, json={**request, "output_dir": "legacy", "include_background": True},
                                    headers=headers)
        self.assertEqual(compatibility.status_code, 200, compatibility.text)
        self.assertEqual(compatibility.json()["background"]["off_png"], "legacy/bg_clean.png")
        for changes in ({"output_dir": ".."}, {"fit_mode": "bad"}, {"bogus": True},
                        {"components": [dict(request["components"][0], bogus=True)]},
                        {"components": [dict(request["components"][0],
                                             text_box=dict(x=18, y=0, width=6, height=4))]}):
            response = client.post(url, json={**request, "output_dir": "bad", **changes}, headers=headers)
            self.assertEqual(response.status_code, 422)
        _, source = self.label_fixture()
        mcp_request = dict(source_image="label.png", output_dir="mcp", canvas_width=160, canvas_height=84,
                           components=[self.component(0, 0, 160, 84)], strip_text=False, snap_edges=False)
        asyncio.run(app.state.mcp.call_tool("split_reference_image", mcp_request))
        manifest = json.loads((self.root / "mcp/manifest.json").read_text(encoding="utf-8"))
        self.assertFalse(manifest["components"][0]["text_stripped"])
        self.assertEqual(self.image("mcp/play_off.png").convertToFormat(source.format()), source)
        app.state.accepting_requests = False
        self.assertEqual(client.post(url, json={**request, "output_dir": "closed"}, headers=headers).status_code, 503)
        with self.assertRaisesRegex(Exception, "服务正在关闭"):
            asyncio.run(app.state.mcp.call_tool("split_reference_image", {**request, "output_dir": "closed"}))
        self.assertFalse((self.root / "closed").exists())
        self.assertEqual(executor.method_calls, [])

    def test_picture_is_single_state_and_keeps_pixels_by_default(self):
        _, source = self.label_fixture(icon=True)
        component = self.component(0, 0, 160, 84, kind="picture")
        result = self.split("label.png", "static", [component], canvas_width=160, canvas_height=84,
                            snap_edges=False)
        item = result["components"][0]
        self.assertIsNone(result["background"])
        self.assertEqual(result["import_pairs"], [{"off_png": item["off_png"], "on_png": item["off_png"]}])
        self.assertEqual(item["off_png"], item["on_png"])
        self.assertEqual(item["stripped_text_boxes"], [])
        self.assertEqual(self.image(item["off_png"]).convertToFormat(source.format()), source)
        self.assertEqual({file.name for file in (self.root / "static").iterdir()}, {"play_off.png", "manifest.json"})

    def test_local_ocr_removes_text_and_preserves_icon(self):
        clean, source = self.label_fixture(icon=True)
        component = self.component(0, 0, 160, 84)
        result = self.split("label.png", "ocr", [component], canvas_width=160, canvas_height=84, snap_edges=False)
        item = result["components"][0]
        off = self.image(item["off_png"]).convertToFormat(source.format())
        self.assertTrue(item["text_stripped"])
        self.assertEqual(item["detected_text_color"], "#FFFFFF")
        self.assertEqual(len(item["stripped_text_boxes"]), 1)
        box = item["stripped_text_boxes"][0]
        self.assertGreaterEqual(box["x"], 37)
        self.assertEqual(off.copy(19, 33, 17, 17), source.copy(19, 33, 17, 17))
        for y in range(23, 63):
            for x in range(48, 150):
                self.assert_gradient_pixel(off, clean, x, y)
        manifest = json.loads((self.root / "ocr/manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["components"][0]["stripped_text_boxes"], [box])

    def test_jpeg_ocr_removes_dense_white_strokes_and_keeps_icon(self):
        clean, labeled = self.label_fixture(icon=True)
        self.assertTrue(clean.save(str(self.root / "clean.jpg"), "JPEG", 55))
        self.assertTrue(labeled.save(str(self.root / "labeled.jpg"), "JPEG", 55))
        baseline = self.image("clean.jpg").convertToFormat(clean.format())
        source = self.image("labeled.jpg").convertToFormat(clean.format())
        result = self.split("labeled.jpg", "jpeg", [self.component(0, 0, 160, 84)],
                            canvas_width=160, canvas_height=84, snap_edges=False)
        item = result["components"][0]
        self.assertTrue(item["text_stripped"])
        self.assertEqual(len(item["stripped_text_boxes"]), 1)
        off = self.image(item["off_png"]).convertToFormat(clean.format())
        self.assertEqual(off.copy(0, 0, 45, 84), source.copy(0, 0, 45, 84))
        text_area = ((x, y) for y in range(29, 56) for x in range(56, 143))
        for x, y in text_area:
            delta = max(abs(a - b) for a, b in zip(off.pixelColor(x, y).getRgb(),
                                                    baseline.pixelColor(x, y).getRgb()))
            self.assertLessEqual(delta, 8, (x, y))

    def test_pressed_state_has_six_pixel_top_shadow_and_preserves_alpha(self):
        off = QImage(4, 12, QImage.Format.Format_RGBA8888)
        for x, alpha in enumerate((0, 96, 200, 255)):
            for y in range(off.height()):
                off.setPixelColor(x, y, QColor(64, 84, 104, alpha))
        on = _on_image(off, "pressed")
        for x in range(off.width()):
            for y in range(off.height()):
                self.assertEqual(on.pixelColor(x, y).alpha(), off.pixelColor(x, y).alpha())
        green = [on.pixelColor(3, y).green() for y in range(off.height())]
        self.assertLess(green[6], off.pixelColor(3, 6).green())
        self.assertGreater(green[6] - green[0], 18)
        self.assertTrue(all(a < b for a, b in zip(green[:6], green[1:7])))
        self.assertEqual(green[6:], [green[6]] * (off.height() - 6))


if __name__ == "__main__":
    unittest.main()

