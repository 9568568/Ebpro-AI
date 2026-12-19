import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
import win32con

from core.hmi_blocks import expand_hmi_blocks
from core.ebpro_preview import _png_path, _post_click, _target_point
from core.image_detector import Box
from core.layout_validator import validate_layout
from core.static_text_blob import resolve_text_widget, text_lines
from server.api_mcp_server import create_app


def box(kind, x, y, width, height, **fields):
    return dict(type=kind, x=x, y=y, width=width, height=height, **fields)


class HmiBlocksTests(unittest.TestCase):
    def test_published_examples_expand_and_validate_at_both_resolutions(self):
        from core.layout_errors import LayoutInputError
        root = Path(__file__).resolve().parents[1] / "knowledge/easybuilder-pro-agent/examples/blocks"
        from core.ebpro_knowledge import query_docs
        def load(name):
            example = query_docs(doc_name=f"examples/blocks/{name}.json")
            self.assertEqual(example["content"], (root / (name + ".json")).read_text(encoding="utf-8"))
            return json.loads(example["content"])
        pages = load("four_pages")
        numbers = {page["window_no"] for page in pages}
        self.assertEqual(numbers, {10, 11, 12, 13})
        for page in pages + [load(name) for name in ("header_bar", "nav_bar", "metric_card", "form_card",
                                                      "button_bar", "pipe_connector")]:
            width, height = page["canvas_width"], page["canvas_height"]
            widgets = expand_hmi_blocks(page["blocks"], canvas_width=width, canvas_height=height)
            result = validate_layout(widgets, width, height, window_numbers=numbers)
            self.assertTrue(result["ok"], result)
        nav = load("nav_bar")["blocks"]
        nav[0]["items"][1]["window_no"] = 999
        missing = next(w for w in validate_layout(expand_hmi_blocks(nav), 800, 480, window_numbers=numbers)["warnings"]
                       if w["code"] == "missing_navigation_target")
        self.assertEqual((missing["code"], missing["window_no"]), ("missing_navigation_target", 999))
        self.assertGreater(missing["widget_index"], 1)
        del nav[0]["items"][1]["window_no"]
        with self.assertRaises(LayoutInputError) as error:
            expand_hmi_blocks(nav)
        self.assertEqual(error.exception.issues[0]["field"], "blocks[0].items[1].window_no")

    def test_factory_expands_only_native_controls_and_keeps_initial_values_exact(self):
        blocks = [
            box("header_bar", 0, 0, 1024, 64, title="温区控制", subtitle="实时监视"),
            box("form_card", 20, 80, 450, 150, title="设定值", columns=2,
                rows=[["温度", "LW-1", 3, 1, "℃", 72.5], ["流量", "LW-2", 3, 2, "m³/h", 10.25]]),
            box("metric_card", 490, 80, 230, 85, label="运行温度", address="LW-3", unit="℃",
                integer_digits=3, decimal_places=1, demo_value=61.2),
            box("button_bar", 20, 440, 440, 55, mode_address="LW-4",
                items=[{"label": "自动", "value": 1}, {"label": "手动", "value": 2},
                       {"label": "启动", "address": "LB-1"}]),
            box("pipe_connector", 490, 210, 460, 115, points=[[10, 10], [60, 10], [60, 60]],
                dash=True, arrow=True, nodes=True),
            box("nav_bar", 20, 535, 980, 52, items=[{"label": "首页", "window_no": 10},
                                                      {"label": "趋势", "window_no": 11}]),
        ]
        widgets = expand_hmi_blocks(blocks)
        result = validate_layout(widgets)
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["warnings"], result)
        self.assertEqual([item["blob_properties"]["value"] for item in widgets
                          if item.get("mode") == "当窗口打开时设置"], [725, 1025, 612])
        self.assertEqual([item["address"] for item in widgets if item.get("mode") == "写入常数"],
                         ["LW-4", "LW-4"])
        self.assertEqual(next(item for item in widgets if item["type"] == "polygon")
                         ["blob_properties"]["direction"], "down")
        self.assertEqual(next(item for item in widgets if item.get("label") == "m³/h")
                         ["blob_properties"]["font"], "Arial")

    def test_invalid_or_unrepresentable_blocks_fail_before_generation(self):
        base = box("metric_card", 0, 0, 210, 85, label="温度", address="LW-1",
                   integer_digits=2, decimal_places=1)
        for bad in ({**base, "demo_value": 100.1}, {**base, "demo_value": 0.12},
                    {**base, "width": True}, {**base, "x": 900}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "第 1 个组件"):
                expand_hmi_blocks([bad])

    def test_negative_demo_and_jog_buttons_share_format_precision_and_limits(self):
        bounds = box("form_card", 0, 0, 420, 188, title="参数", rows=[
            dict(label="速度", address="LW-20", integer_digits=4, demo_value=-1100,
                 device_min=-1200, device_max=100, step=1),
            dict(label="偏差", address="LW-21", integer_digits=4, decimal_places=1, demo_value=-4000.1,
                 device_min=-5000.2, device_max=100.3, step=.2),
        ])
        widgets = expand_hmi_blocks([bounds])
        for address, fmt, lower, upper, initial, increment in (
            ("LW-20", "16-bit Signed", -1200, 100, -1100, 1),
            ("LW-21", "32-bit Signed", -50002, 1003, -40001, 2),
        ):
            number, start, down, up = [w for w in widgets if w.get("address") == address]
            n, s, d, u = [w["blob_properties"] for w in (number, start, down, up)]
            self.assertEqual([p["data_format"] for p in (n, s, d, u)], [fmt] * 4)
            self.assertEqual((n["device_min"], n["device_max"], n["integer_digits"]), (lower, upper, 5))
            self.assertEqual((s["value"], d["min_value"], u["max_value"], d["value"], u["value"]),
                             (initial, lower, upper, increment, increment))
            self.assertTrue(all(w["x"] >= number["x"] + number["width"]
                                and w["width"] >= 40 and w["height"] >= 36 for w in (down, up)))
        result = validate_layout(widgets)
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["warnings"], result)

    def test_sparse_mode_values_share_address_and_highlight_only_the_middle_state(self):
        widgets = expand_hmi_blocks([box("button_bar", 0, 0, 300, 60, mode_address="LW-31",
                                         items=[{"label": "手动", "value": 0},
                                                {"label": "自动", "value": 65535}])])
        lamps = [w for w in widgets if w["type"] == "word_lamp"]
        self.assertEqual([w["address"] for w in lamps], ["LW-31"] * 2)
        self.assertEqual([w["blob_properties"]["value_offset"] for w in lamps], [-1, 65534])
        for lamp in lamps:
            props = lamp["blob_properties"]
            self.assertEqual(props["state_count"], 3)
            self.assertEqual(props["label_state_0"], props["label_state_2"])
            self.assertNotEqual(props["label_color_0"], props["label_color_1"])
        switches = [w for w in widgets if w["type"] == "set_word"]
        self.assertEqual([w["blob_properties"]["value"] for w in switches], [0, 65535])
        self.assertTrue(all(not w["blob_properties"]["label_enabled"] for w in switches))

    def test_text_uses_measured_placement_and_ink_overlap(self):
        text = box("text", 0, 0, 180, 45, label="1234",
                   blob_properties={"font": "Arial", "font_size": 16, "align_in_box": True,
                                    "alignment": "右对齐", "vertical_alignment": "bottom"})
        width, height = text_lines("1234", "Arial", 16)[0]
        placed = resolve_text_widget(text)
        self.assertEqual((placed["x"], placed["y"]), (180 - width, 45 - height))
        near_left = box("text", 5, 0, 60, 45, label="5678",
                        blob_properties={"font": "Arial", "font_size": 16})
        self.assertFalse(any(w["code"] == "control_overlap" for w in validate_layout([text, near_left])["warnings"]))
        near_left.update(x=placed["x"] + 8, y=placed["y"])
        overlap = validate_layout([text, near_left])["warnings"]
        self.assertEqual([(w["widget_index"], w["other_widget_index"]) for w in overlap], [(1, 2)])
        unit = box("text", 0, 0, 100, 45, label="m³/h", blob_properties={"font": "黑体", "auto_font": True})
        self.assertEqual(resolve_text_widget(unit)["blob_properties"]["font"], "Arial")

    def test_rest_and_mcp_use_shared_factory_and_project_tools(self):
        runner = Mock()
        runner.place_widgets.return_value = {"count": 4, "paste_index": 4}
        app = create_app(runner, "blocks-key")
        client = TestClient(app, base_url="http://127.0.0.1", headers={"X-API-Key": "blocks-key"})
        params = {"blocks": [box("metric_card", 0, 0, 220, 100, label="流量", address="LW-1", unit="m³/h")]}
        preview = client.post("/api/layout/validate", json=params)
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(len(preview.json()["expanded_widgets"]), 4)
        self.assertEqual(client.post("/api/generate", json=params).json()["count"], 4)
        self.assertEqual(client.post("/api/generate", json={}).status_code, 422)
        result = asyncio.run(app.state.mcp.call_tool("generate_hmi_widgets", params))
        self.assertEqual(json.loads(result[0].text)["count"], 4)
        with patch("core.ebpro_preview.save_project", return_value={"ok": True}) as save:
            self.assertEqual(client.post("/api/project/save").json(), {"ok": True})
            save.assert_called_once_with(runner)
        with patch("core.ebpro_preview.capture_simulation_preview", return_value={"ok": True}) as capture:
            self.assertEqual(client.post("/api/project/simulation-preview", json={"window_no": 10}).json(),
                             {"ok": True})
            capture.assert_called_once_with(runner, output_name=None, window_no=10, navigation=None, timeout_seconds=90)
        app.state.accepting_requests = False
        self.assertEqual(client.post("/api/project/save").status_code, 503)

    def test_preview_names_are_scoped_and_offline_caption_must_match(self):
        with TemporaryDirectory() as folder:
            runner = Mock(asset_inbox=Path(folder))
            self.assertEqual(_png_path(runner, "page.png"), Path(folder).resolve() / "page.png")
            (Path(folder) / "page.png").touch()
            for name in ("../page.png", "page.png", "page.jpg"):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    _png_path(runner, name)
        row = Box(2, 8, 40, 14)
        self.assertEqual(_target_point([(row, "离线模拟", .9)], {"离线模拟"}, 20, 30), (42, 45))
        self.assertIsNone(_target_point([(row, "在线模拟", .9)], {"离线模拟"}, 20, 30))

    def test_preview_dispatches_only_inside_the_owned_window_even_without_focus(self):
        with patch("core.ebpro_preview.win32gui") as gui, patch("core.ebpro_preview._send") as send:
            gui.GetClientRect.return_value = (0, 0, 300, 200)
            gui.ClientToScreen.return_value = (1000, 900)
            gui.ScreenToClient.side_effect = [(30, 20), (10, 8), (10, 8)]
            gui.ChildWindowFromPointEx.side_effect = (12, 12)
            gui.GetAncestor.return_value = 11
            _post_click(11, (30, 20))
            self.assertEqual([c.args[:2] for c in send.call_args_list],
                             [(12, win32con.WM_MOUSEMOVE), (12, win32con.WM_LBUTTONDOWN),
                              (12, win32con.WM_LBUTTONUP)])
            gui.GetForegroundWindow.assert_not_called()
            with self.assertRaises(ValueError):
                _post_click(11, (300, 20))
            self.assertEqual(send.call_count, 3)
