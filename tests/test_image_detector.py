import asyncio
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
import cv2
import numpy as np
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter, QPen
from PySide6.QtWidgets import QApplication

from core import image_detector
from core.image_splitter import split_reference_image
from server.api_mcp_server import create_app


class ImageDetectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])
        fonts = Path(os.environ.get("WINDIR") or os.environ.get("SystemRoot", "")) / "Fonts"
        for attr, filename, fallback in (("chinese", "msyh.ttc", "Microsoft YaHei"),
                                         ("latin", "arial.ttf", "Arial")):
            index = QFontDatabase.addApplicationFont(str(fonts / filename))
            families = QFontDatabase.applicationFontFamilies(index) if index >= 0 else []
            setattr(cls, attr, families[0] if families else fallback)

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.inbox = Path(directory.name)

    def draw_reference(self):
        image = QImage(1024, 600, QImage.Format.Format_RGB32)
        image.fill(QColor("#D6DFEA"))
        with QPainter(image) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setBrush(QColor("#FFFFFF"))
            painter.setPen(QPen(QColor("#76879B"), 2))
            painter.drawRoundedRect(QRect(32, 29, 955, 540), 12, 12)
            font = QFont(self.chinese)
            font.setPixelSize(26)
            painter.setFont(font)
            for x, color, label in [(80, "#077564", "启动"), (255, "#B52439", "停止"),
                                     (430, "#2861A4", "复位"), (826, "#FFF3D9", "确认")]:
                rect = QRect(x, 65, 145, 54)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(color))
                painter.drawRoundedRect(rect, 19, 19)
                painter.setPen(QColor("#5C492D" if label == "确认" else "#FFFFFF"))
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)
            painter.setPen(Qt.PenStyle.NoPen)
            for x, color in [(683, "#2AA546"), (765, "#ED8E16")]:
                painter.setBrush(QColor(color))
                painter.drawEllipse(QRect(x, 74, 36, 36))
            painter.setPen(QColor("#15344E"))
            font = QFont(self.latin)
            font.setPixelSize(26)
            painter.setFont(font)
            painter.drawText(QRect(90, 147, 128, 44), Qt.AlignmentFlag.AlignCenter, "128.5")
            painter.drawText(QRect(347, 147, 128, 44), Qt.AlignmentFlag.AlignCenter, "98.6%")
            painter.fillRect(QRect(561, 128, 390, 82), QColor("#EEF3F9"))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#94A5B9"), 2))
            painter.drawRect(QRect(561, 128, 390, 82))
            painter.setPen(QColor("#15344E"))
            font.setPixelSize(36)
            painter.setFont(font)
            painter.drawText(QRect(575, 138, 360, 53), Qt.AlignmentFlag.AlignCenter, "12,840")
            painter.fillRect(QRect(580, 192, 212, 8), QColor("#D2D2D2"))
            painter.fillRect(QRect(580, 192, 117, 8), QColor("#888888"))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#49677F"), 2))
            painter.drawRect(QRect(79, 217, 852, 314))
            for y in (275, 326, 377, 428, 479):
                painter.setPen(QColor("#97AABC"))
                painter.drawLine(95, y, 915, y)
            painter.setPen(QPen(QColor("#2564B8"), 3))
            for x0, y0, x1, y1 in [(111, 457, 330, 350), (330, 350, 570, 411),
                                   (570, 411, 890, 286)]:
                painter.drawLine(x0, y0, x1, y1)
        self.assertTrue(image.save(str(self.inbox / "reference.png")))

    def detect(self, source="reference.png", **kwargs):
        return image_detector.detect_reference_elements(source, asset_inbox=self.inbox, **kwargs)

    def test_classifies_clock_decorations_and_additional_native_controls(self):
        image = QImage(1024, 600, QImage.Format.Format_RGB32)
        image.fill(QColor("#F1F3F6"))
        with QPainter(image) as painter:
            painter.fillRect(24, 15, 975, 58, QColor("#253D5C"))
            painter.fillRect(37, 280, 260, 160, QColor("#CDD6E0"))
            painter.fillRect(40, 166, 145, 3, QColor("#182B43"))
            painter.fillRect(238, 140, 3, 125, QColor("#182B43"))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#444755"))
            painter.drawEllipse(QRect(310, 114, 17, 17))
            painter.fillRect(403, 168, 225, 4, QColor("#526480"))
            painter.setBrush(QColor("#293C53"))
            painter.drawEllipse(QRect(520, 157, 25, 25))
            painter.setBrush(QColor("#244F9D"))
            painter.drawEllipse(QRect(340, 250, 98, 98))
            painter.setBrush(QColor("#F1F3F6"))
            painter.drawEllipse(QRect(366, 276, 46, 46))
            painter.fillRect(520, 230, 410, 49, QColor("#9B1627"))
            painter.fillRect(510, 330, 270, 160, QColor("#8795A3"))
            for row in range(5):
                for col in range(9):
                    painter.setBrush(QColor("#172330" if (row + col) % 2 else "#D6D1C7"))
                    painter.drawEllipse(QRect(517 + 28 * col, 336 + 29 * row, 18 + col % 4, 20))
        self.assertTrue(image.save(str(self.inbox / "shapes.png")))
        blocks = [
            (image_detector.Box(752, 30, 219, 21), "2026-11-24 13:35:08", .99),
            (image_detector.Box(571, 240, 284, 25), "报警：温度超限，请检查设备", .99),
        ]
        with patch("core.image_detector._ocr_blocks", return_value=blocks):
            result = self.detect("shapes.png")
        for kind, x, y in (
            ("date_time", 748, 26), ("rectangle", 37, 280), ("line", 40, 166),
            ("line", 238, 140), ("ellipse", 310, 114), ("slider", 403, 157),
            ("pie_chart", 340, 250), ("alarm_display", 520, 230), ("picture", 510, 330),
        ):
            self.assertTrue(any(item["suggested_type"] == kind and abs(item["x"] - x) <= 5
                                and abs(item["y"] - y) <= 5 for item in result["elements"]),
                            (kind, x, y, [(e["suggested_type"], e["x"], e["y"]) for e in result["elements"]]))

    def test_detects_controls_text_and_hierarchy(self):
        self.draw_reference()
        result = self.detect()
        elements = result["elements"]
        by_id = {item["id"]: item for item in elements}
        self.assertEqual(list(by_id), [f"B{i:02d}" for i in range(1, len(elements) + 1)])
        self.assertEqual([(e["y"], e["x"]) for e in elements], sorted((e["y"], e["x"]) for e in elements))
        container = next(e for e in elements if e["width"] > 900 and e["height"] > 500)
        self.assertTrue(container["is_container"])
        self.assertGreaterEqual(len(container["child_ids"]), 7)
        for child in container["child_ids"]:
            self.assertEqual(by_id[child]["parent_id"], container["id"])
        for x, label in [(80, "启动"), (255, "停止"), (430, "复位")]:
            self.assertTrue(any(e["suggested_type"] == "bit_switch" and e["combined_text"] == label
                                and abs(e["x"] - x) <= 3 and abs(e["width"] - 145) <= 5
                                for e in elements), (label, elements))
        for x in (683, 765):
            self.assertTrue(any(e["shape"] == "circle" and e["suggested_type"] == "bit_lamp"
                                and abs(e["x"] - x) <= 3 for e in elements), elements)
        for value in ("128.5", "98.6%"):
            self.assertTrue(any(e["suggested_type"] == "numeric" and e["combined_text"] == value
                                for e in elements), result["text_blocks"])
        soft_button = next(e for e in elements if e["combined_text"] == "确认" and e["width"] >= 100)
        self.assertAlmostEqual(soft_button["x"], 826, delta=3)
        self.assertAlmostEqual(soft_button["y"], 65, delta=3)
        self.assertAlmostEqual(soft_button["width"], 145, delta=5)
        self.assertAlmostEqual(soft_button["height"], 54, delta=5)
        value = next(e for e in elements if e["combined_text"] == "12,840" and e["suggested_type"] == "numeric")
        card = by_id[value["parent_id"]]
        self.assertIn(value["id"], card["child_ids"])
        self.assertAlmostEqual(card["width"], 390, delta=5)
        self.assertLess(value["width"] * value["height"], .4 * card["width"] * card["height"])
        self.assertTrue(any(e["suggested_type"] == "bar_graph" and abs(e["x"] - 580) <= 4
                            and abs(e["y"] - 192) <= 3 and e["width"] >= 200 for e in elements), elements)
        self.assertTrue(any(e["suggested_type"] == "trend_display" and abs(e["y"] - 217) <= 3
                            for e in elements), elements)
        self.assertEqual(result["annotated_preview"], "_detected/reference_annotated.png")
        preview = QImage(result["annotated_preview_abs"])
        self.assertFalse(preview.isNull())
        self.assertEqual((preview.width(), preview.height()), (1024, 600))

    def test_table_card_titles_distinguish_history_events_and_alarms(self):
        frame = np.full((180, 400), 245, dtype=np.uint8)
        box = image_detector.Box(0, 0, 400, 180)
        for title, expected in (
            ("历史记录", "history_data_display"), ("生产报表", "history_data_display"),
            ("History", "history_data_display"), ("事件日志", "event_display"),
            ("Event log", "event_display"), ("报警日志", "alarm_table"),
        ):
            with self.subTest(title=title):
                self.assertEqual(image_detector._suggest_type(box, frame, [title, "日期", "结果"], True, False,
                                                              title=title, multicolumn=True),
                                 expected)
        self.assertEqual(image_detector._suggest_type(box, frame, ["History"], False, True), "text")

    def test_borderless_table_combines_title_header_and_rows(self):
        frame = np.full((600, 1024, 3), 246, dtype=np.uint8)
        frame[400:426, 330:990] = (70, 75, 218)
        frame[426:450, 330:990] = (220, 223, 227)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        Box = image_detector.Box
        rows = [("触发日期", "触发时间", "内容"), ("24/06/07", "11:06:51", "Sensor disconnected"),
                ("24/06/08", "11:06:53", "Manual reset")]
        cells = [(Box(x, y, 4 * len(text) + 35, 14), text, .98)
                 for y, row in zip((430, 454, 478), rows) for x, text in zip((350, 500, 660), row)]
        for title, expected in (
            ("报警信息", "alarm_table"), ("事件记录", "event_display"),
            ("操作记录", "operation_log"), ("历史数据", "history_data_display"),
        ):
            with self.subTest(title=title):
                blocks = [(Box(350, 405, 84, 14), title, .98), *cells]
                boxes, fallback, _, tables = image_detector._candidates(frame, gray, blocks, 120)
                result, _ = image_detector._describe(boxes, fallback, blocks, frame, gray, tables)
                matches = [e for e in result if e["suggested_type"] == expected]
                self.assertEqual(len(matches), 1)
                table = matches[0]
                self.assertEqual(table["semantic_role"], "data_table")
                self.assertLessEqual(table["y"], 400)
                self.assertGreaterEqual(table["y"] + table["height"], 492)
                self.assertGreaterEqual(table["width"], 655)
                self.assertNotIn("alarm_display", [e["suggested_type"] for e in result])
        self.assertFalse(image_detector._flat_tables(gray, blocks[:-3], []))

    def test_page_frame_is_a_container_even_when_table_detection_matches(self):
        frame = np.zeros((600, 1000, 3), dtype=np.uint8)
        gray = frame[:, :, 0].copy()
        box = image_detector.Box
        local_table = box(50, 50, 500, 210)
        title = box(70, 65, 90, 16)
        words = [(title, "报警日志", .99)]
        for page in (box(1, 1, 998, 598), box(0, 0, 1000, 380)):
            elements, _ = image_detector._describe([page, local_table], set(), words, frame, gray,
                                                  {page: ("alarm_table", title), local_table: ("alarm_table", title)})
            self.assertEqual(elements[0]["suggested_type"], "rectangle")
            self.assertTrue(elements[0]["is_container"])
            self.assertEqual(elements[1]["suggested_type"], "alarm_table")
            self.assertEqual(elements[1]["parent_id"], elements[0]["id"])

    def test_recipe_operation_and_xy_use_the_specialized_types(self):
        frame = np.full((180, 400), 245, dtype=np.uint8)
        box = image_detector.Box(0, 0, 400, 180)
        for title, expected in (
            ("配方参数", "recipe_view"), ("Recipe", "recipe_view"),
            ("操作日志", "operation_log"), ("操作记录", "operation_log"), ("Operation log", "operation_log"),
            ("XY曲线图", "xy_plot"), ("压力-位移趋势", "xy_plot"), ("曲线散点", "xy_plot"),
        ):
            with self.subTest(title=title):
                chart = frame.copy()
                if expected == "xy_plot":
                    for y in (43, 78, 113, 148):
                        cv2.line(chart, (20, y), (380, y), 90, 1)
                    cv2.line(chart, (30, 154), (350, 65), 25, 3)
                self.assertEqual(image_detector._suggest_type(box, chart, [title, "时间", "名称"], True, False,
                                                              title=title, multicolumn=expected != "xy_plot"),
                                 expected)
        self.assertEqual(image_detector._suggest_type(box, frame, ["配方管理"], False, True), "text")

    def test_form_dividers_and_recipe_badge_do_not_create_a_table(self):
        frame = np.full((240, 400), 245, dtype=np.uint8)
        for y in (40, 80, 120, 160, 200):
            cv2.line(frame, (12, y), (388, y), 90, 1)
        box = image_detector.Box(0, 0, 400, 240)
        result = image_detector._suggest_type(
            box, frame, ["校验结果", "当前配方 R04", "流量", "12", "速度", "80"], True, False,
            title="校验结果", multicolumn=False)
        self.assertEqual(result, "rectangle")
        chevron = np.full((35, 180), 244, dtype=np.uint8)
        cv2.polylines(chevron, [np.array([[153, 14], [157, 19], [161, 14]])], False, 20, 2)
        box = image_detector.Box(0, 0, 180, 35)
        self.assertEqual(image_detector._suggest_type(box, chevron, ["配方 A04"], False, False), "option_list")

    def test_bottom_actions_and_colored_buttons_are_not_tabs(self):
        def role(y, label, color, kind):
            elements = [{
                "suggested_type": "rectangle", "combined_text": "One Two Three",
                "is_container": True, "texts": [{}, {}, {}], "avg_color": "#FFFFFF",
            }, {
                "suggested_type": kind, "combined_text": label,
                "is_container": False, "texts": [{}], "avg_color": color,
            }]
            elements.append({**elements[1], "suggested_type": "text"})
            boxes = [
                image_detector.Box(125, y, 800, 56), image_detector.Box(240, y + 7, 100, 40),
                image_detector.Box(270, y + 13, 30, 20),
            ]
            image_detector._describe_roles(elements, boxes, [None, 0, 1], {boxes[-1]}, [], (600, 1024))
            if y > 500:
                self.assertEqual(elements[2]["suggested_type"], "text")
            return elements[1]["semantic_role"], elements[1]["suggested_type"]

        self.assertEqual(role(530, "停止", "#FAFCFE", "function_key"), ("command_button", "bit_switch"))
        self.assertEqual(role(200, "启动", "#008B43", "bit_switch"), ("command_button", "bit_switch"))
        self.assertEqual(role(530, "运行", "#00A852", "function_key"), ("command_button", "bit_switch"))
        self.assertEqual(role(530, "速度", "#EDF3F7", "function_key"), ("command_button", "function_key"))
        self.assertEqual(role(112, "运行参数", "#E1EEFF", "function_key"), ("tab_switch", "function_key"))
        self.draw_reference()
        settings = dict(canvas_width=1024, canvas_height=720, fit_mode="contain")
        result = self.detect(**settings, max_elements=2)
        self.assertEqual(result["element_count"], 2)
        self.assertGreaterEqual(result["text_count"], 5)
        self.assertTrue(result["warnings"])
        item = result["elements"][0]
        rect = {key: item[key] for key in ("x", "y", "width", "height")}
        split = split_reference_image("reference.png", "split", asset_inbox=self.inbox, **settings,
                                      components=[dict(name="first", kind="button", **rect)],
                                      snap_edges=False, strip_text=False)
        self.assertEqual(split["transform"], result["transform"])
        self.assertEqual(rect, {key: split["components"][0][key] for key in rect})

    def test_invalid_path_or_parameter(self):
        self.draw_reference()
        for source, params in [
            ("../reference.png", {}), (str(self.inbox / "reference.png"), {}),
            ("reference.png", {"output_name": "../escape"}),
            ("reference.png", {"output_name": "CON"}), ("missing.png", {}),
            ("reference.png", {"max_elements": True}), ("reference.png", {"max_elements": 501}),
            ("reference.png", {"canvas_width": 0}), ("reference.png", {"canvas_height": 4097}),
            ("reference.png", {"fit_mode": "invalid"}),
        ]:
            with self.subTest(source=source, params=params), self.assertRaises(ValueError):
                self.detect(source, **params)
        self.assertFalse((self.inbox / "_detected").exists())

    def test_detect_rest_and_mcp(self):
        self.draw_reference()
        app = create_app(Mock(asset_inbox=self.inbox), "detect-key")
        client = TestClient(app, base_url="http://127.0.0.1")
        auth = {"X-API-Key": "detect-key"}
        request = {"source_image": "reference.png", "output_name": "rest"}
        url = "/api/assets/detect"
        self.assertEqual(client.post(url, json=request).status_code, 401)
        with patch.object(image_detector, "_ocr_blocks", return_value=[]):
            reply = client.post(url, json=request, headers=auth)
            self.assertEqual(reply.status_code, 200, reply.text)
            self.assertEqual(reply.json()["annotated_preview"], "_detected/rest_annotated.png")
            asyncio.run(app.state.mcp.call_tool("detect_reference_elements",
                                                {**request, "output_name": "mcp"}))
        self.assertTrue((self.inbox / "_detected/mcp_annotated.png").is_file())
        for changes in ({"bogus": True}, {"source_image": "../escape.png"}, {"max_elements": False}):
            self.assertEqual(client.post(url, json={**request, **changes}, headers=auth).status_code, 422)
        app.state.accepting_requests = False
        self.assertEqual(client.post(url, json=request, headers=auth).status_code, 503)

    def test_generate_warns_for_fullscreen_and_large_partial_picture(self):
        executor = Mock()
        executor.place_widgets.return_value = {"count": 3, "paste_index": 3}
        client = TestClient(create_app(executor, "detect-key"), base_url="http://127.0.0.1")
        full = dict(type="picture", x=0, y=0, width=1024, height=600, blob_properties={"image_asset_id": "demo"})
        large_partial = dict(full, width=650, height=320)
        at_threshold = dict(full, width=600, height=300)
        result = client.post("/api/generate", headers={"X-API-Key": "detect-key"},
                             json={"widgets": [full, large_partial, at_threshold]})
        self.assertEqual(result.status_code, 200, result.text)
        warnings = result.json()["warnings"]
        self.assertEqual(len(warnings), 3)
        self.assertIn("trend_display", warnings[0])
        self.assertIn("60%", warnings[1])
        self.assertIn("70%", warnings[2])
        executor.place_widgets.assert_called_once()
