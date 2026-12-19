import asyncio
import json
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from core.layout_validator import validate_layout
from core.numeric_blob import _windows_font_extent
from mcp_cli import TOOL_ROUTES, invoke_tool
from server.api_mcp_server import create_app


def widget(kind, x, y, width, height, **fields):
    return dict(type=kind, x=x, y=y, width=width, height=height, **fields)


class LayoutValidatorTests(unittest.TestCase):
    def test_checkpoint_rejects_auto_expanding_clock_before_writing(self):
        clock = widget("date_time", 801, 10, 213, 44, blob_properties=dict(
            font="Tahoma", font_size=18, show_weekday=False, date_format="YYYY-MM-DD", time_format="HH:MM:SS"))
        with patch("core.layout_validator.clock_extent", return_value=(226, 22)):
            self.assertTrue(validate_layout([clock])["ok"])
            result = validate_layout([clock], checkpointed=True)
            self.assertEqual([e["code"] for e in result["errors"]],
                             ["clock_auto_resize", "effective_out_of_bounds"])
            self.assertEqual(result["errors"][0]["suggested_width"], 226)
            self.assertFalse(validate_layout([dict(clock, x=10)], checkpointed=True)["ok"])
            self.assertTrue(validate_layout([dict(clock, x=778, width=236)], checkpointed=True)["ok"])
            executor = Mock()
            executor.check_ebpro_running.return_value = False
            client = TestClient(create_app(executor, "test"), base_url="http://127.0.0.1",
                                headers={"X-API-Key": "test"})
            body = dict(window_no=10, checkpoint_id="Demo10", widgets=[clock])
            self.assertFalse(client.post("/api/layout/validate", json=body).json()["ok"])
            result = client.post("/api/generate", json=body)
            self.assertIn(result.status_code, (400, 422))
            executor.place_widgets.assert_not_called()

    def test_numbered_rows_with_real_indicators_are_not_sidebar_buttons(self):
        labels = [widget("text", 35, y, 100, 38, label=f"Unit {i}") for i, y in enumerate((125, 219, 313))]
        cells = [widget("bit_lamp", x, y, 32, 32) for x in (250, 560) for y in (126, 220, 314)]
        def warnings(items):
            return {w["code"] for w in validate_layout(items)["warnings"]}
        self.assertIn("static_nav_downgrade", warnings(labels))
        self.assertNotIn("static_nav_downgrade", warnings(labels + cells))
        self.assertIn("static_nav_downgrade", warnings([dict(w, label="Settings") for w in labels] + cells))

    def test_lamp_caption_does_not_create_an_artificial_menu_between_headings(self):
        widgets = [widget("text", 30, y, 120, 30, label=label)
                   for y, label in ((84, "Unit 01"), (141, "Run"), (184, "Speed"), (275, "0 ~ 9999"))]
        widgets.append(widget("bit_lamp", 4, 145, 20, 20, address="LB-4"))
        self.assertNotIn("static_nav_downgrade", [w["code"] for w in validate_layout(widgets)["warnings"]])

    def test_device_tags_use_same_preflight_in_rest_mcp_and_generate(self):
        executor = Mock()
        executor.place_widgets.return_value = {"count": 1, "paste_index": 1}
        app = create_app(executor, "layout-key")
        with TestClient(app, base_url="http://127.0.0.1", headers={"X-API-Key":"layout-key"}) as client:
            obj = widget("bit_switch", 10, 10, 100, 60, device="Beckhoff", address="TrainingRack.Permission")
            payload = {"widgets": [obj]}
            response = client.post("/api/layout/validate", json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            content = asyncio.run(app.state.mcp.call_tool("validate_hmi_layout", payload))
            self.assertTrue(json.loads(content[0].text)["ok"])
            generated = client.post("/api/generate", json=payload)
            self.assertEqual(generated.status_code, 200, generated.text)
            self.assertEqual(executor.place_widgets.call_args.args[0][0]["device"], "Beckhoff")
            for route in ("/api/layout/validate", "/api/generate"):
                allowed = client.post(route, json={"widgets": [{**obj, "blob_properties": {}}]})
                self.assertEqual(allowed.status_code, 200, allowed.text)
                for extra, message in (({"blob_properties": {"plc_device": "Other"}}, "不一致"),
                                       ({"type":"picture"}, "address")):
                    failed = client.post(route, json={"widgets":[{**obj, **extra}]})
                    self.assertEqual(failed.status_code, 422)
                    self.assertIn(message, failed.text)

    def test_project_pixel_bounds_at_three_display_scales(self):
        import win32gui
        from core.numeric_blob import _windows_font_dc
        for dpi in (96, 120, 144):
            for size in (14, 24):
                for font, label in (("黑体", "温区"), ("Arial", "m³/h"), ("Arial Bold", "m³/h")):
                    with (self.subTest(dpi=dpi, size=size, font=font),
                          patch("win32gui.GetDeviceCaps", return_value=dpi, create=True)):
                        with _windows_font_dc(font, size) as dc:
                            raw_w, raw_h = win32gui.GetTextExtentPoint32(dc, label)
                            self.assertEqual(win32gui.GetTextMetrics(dc)["Weight"] >= 700, font.endswith(" Bold"))
                        w = widget("text", 800 - raw_w - 2, 480 - raw_h - 2, 1, 1, label=label,
                                   blob_properties={"font": font, "font_size": size})
                        self.assertTrue(validate_layout([w], 800, 480)["ok"])
                        for axis in ("x", "y"):
                            warnings = validate_layout([{**w, axis: w[axis]+1}], 800, 480)["warnings"]
                            overflow = [item for item in warnings if item["code"] == "effective_out_of_bounds"]
                            self.assertEqual(len(overflow), 1)
                            self.assertEqual((overflow[0]["width"], overflow[0]["height"]), (raw_w+2, raw_h+2))

    def test_signed_numeric_counts_minus_sign_and_decimal_scale(self):
        specs = [(4, 0, -1123, 9999), (5, 0, -1123, 9999), (4, 1, -1123, 9999),
                 (4, 1, -10000, 9999), (3, 0, -10, 1000)]
        widgets = [widget("numeric", 10, row * 45, 170, 38, blob_properties={
            "data_format": "16-bit Signed", "integer_digits": digits, "decimal_places": decimals,
            "device_min": low, "device_max": high,
        }) for row, (digits, decimals, low, high) in enumerate(specs)]
        warnings = validate_layout(widgets)["warnings"]
        self.assertEqual([(w["widget_index"], w["min_integer_digits"]) for w in warnings
                          if w["code"] == "numeric_display_overflow"], [(1, 5), (4, 5), (5, 4)])

    def test_missing_glyph_reports_character_and_verified_font_displays_it(self):
        widgets = [
            widget("text", 0, 0, 100, 55, label="m³/h\r\nNTU", blob_properties={"font": "黑体"}),
            widget("text", 120, 0, 100, 55, label="m³/h", blob_properties={"font": "Arial"}),
            widget("option_list", 240, 0, 120, 48, blob_properties={"font_family": "黑体", "options": ["m³/h"]}),
        ]
        result = validate_layout(widgets)
        issues = [warning for warning in result["warnings"] if warning["code"] == "missing_font_glyph"]
        self.assertEqual([(warning["widget_index"], warning["missing_chars"]) for warning in issues],
                         [(1, ["³"]), (3, ["³"])])
        self.assertIn("rasterize", issues[0]["message"])

    def test_layout_drift_and_static_buttons_are_detected(self):
        widgets = [
            widget("rectangle", 30, 300, 110, 36),
            widget("text", 63, 307, 54, 24, label="说明"),
            widget("numeric", 80, 40, 100, 45),
            *[widget("text", x, 553, 76, 30, label=label)
              for x, label in zip((40, 240, 440), ("主页", "配置", "诊断"))],
        ]
        detected = [
            dict(id="B01", semantic_role="readonly_metric", x=80, y=440, width=100, height=45),
            dict(id="B02", semantic_role="icon", x=200, y=100, width=75, height=60),
            dict(id="B03", semantic_role="page_nav", x=30, y=539, width=120, height=54),
        ]
        warnings = validate_layout(widgets, detected_elements=detected)["warnings"]
        self.assertEqual({w["element_id"] for w in warnings if w["code"] == "reference_layout_drift"},
                         {"B01", "B02", "B03"})
        self.assertTrue({"static_button_downgrade", "static_nav_downgrade"} <= {w["code"] for w in warnings})
        widgets[2]["y"] = 440
        widgets.extend([widget("picture", 200, 100, 75, 60), widget("function_key", 30, 300, 110, 36),
                        widget("function_key", 30, 539, 120, 54)])
        warnings = validate_layout(widgets, detected_elements=detected)["warnings"]
        self.assertFalse({"reference_layout_drift", "static_button_downgrade",
                          "static_nav_downgrade"} & {w["code"] for w in warnings})

    def test_geometry_overlap_and_text_fit(self):
        widgets = [
            widget("picture", 0, 0, 200, 90),
            widget("numeric", 20, 20, 32, 24, blob_properties={
                "integer_digits": 6, "decimal_places": 2, "font_size": 24,
            }),
            widget("text", 45, 20, 80, 50, label="千瓦", blob_properties={"font_size": 16}),
            widget("bit_switch", 195, 80, 20, 10, label="启动"),
            widget("function_key", 195, 90, 50, 20, label="返回"),
        ]
        result = validate_layout(widgets, 240, 100)
        self.assertFalse(result["ok"])
        self.assertEqual([(issue["code"], issue["widget_index"]) for issue in result["errors"]],
                         [("out_of_bounds", 5)])
        issues = result["warnings"]
        clip = next(issue for issue in issues if issue["code"] == "text_clip" and issue["widget_index"] == 2)
        self.assertEqual((clip["min_width"], clip["min_height"]), _windows_font_extent("Arial", 24, "######.##"))
        overlaps = [(issue["widget_index"], issue["other_widget_index"])
                    for issue in issues if issue["code"] == "control_overlap"]
        self.assertEqual(overlaps, [(2, 3)])
        self.assertGreaterEqual(sum(issue["code"] == "text_clip" for issue in issues), 3)
        self.assertEqual(result["summary"]["widget_count"], 5)

    def test_bitmap_coverage_and_missing_native_label(self):
        widgets = [
            widget("picture", 0, 0, 60, 100),
            widget("bit_lamp", 20, 0, 60, 100),
            widget("picture", 0, 0, 59, 100),
            widget("bit_switch", 60, 0, 40, 50, blob_properties={"image_asset_id": "sample"}),
        ]
        issues = validate_layout(widgets, 100, 100)["warnings"]
        self.assertEqual([(issue["code"], issue.get("widget_index")) for issue in issues], [
            ("fullscreen_bitmap_warning", 1), ("fullscreen_bitmap_warning", 2), ("unbaked_chinese_check", 4),
            ("cumulative_bitmap_warning", None),
        ])

    def test_cumulative_bitmap_guard_catches_split_backgrounds(self):
        top = widget("picture", 0, 0, 100, 35)
        bottom = widget("picture", 0, 65, 100, 35)
        result = validate_layout([top, bottom, widget("bit_lamp", 0, 40, 8, 8)], 100, 100)
        self.assertTrue(result["ok"])
        self.assertEqual([item["code"] for item in result["warnings"]], ["cumulative_bitmap_warning"])
        below = validate_layout([top, {**bottom, "y": 66}], 100, 100)
        self.assertNotIn("cumulative_bitmap_warning", [item["code"] for item in below["warnings"]])

    def test_native_decorations_can_overlap_content_and_clock_obeys_bounds(self):
        result = validate_layout([
            widget("rectangle", 0, 0, 100, 100),
            widget("ellipse", 2, 2, 55, 44),
            widget("line", 0, 15, 100, 1),
            widget("numeric", 5, 5, 80, 30),
            widget("date_time", 60, 50, 50, 30),
        ], 100, 100)
        self.assertEqual([(error["code"], error["widget_index"]) for error in result["errors"]],
                         [("out_of_bounds", 5)])
        self.assertNotIn("control_overlap", [item["code"] for item in result["warnings"]])

    def test_contrast_uses_the_visible_background_and_each_lamp_state(self):
        controls = [
            widget("rectangle", 0, 0, 300, 60, blob_properties={"fill_color": "#112233"}),
            widget("date_time", 160, 10, 110, 32, blob_properties={"transparent": True, "color": "#233344"}),
            widget("rectangle", 0, 0, 100, 60, blob_properties={"fill_color": "#FFFFFF"}),
            widget("bit_lamp", 10, 8, 70, 40, label="待机", blob_properties={
                "image": "none", "label_color": "#112233", "label_color_state_1": "#EEEEEE", "label_state_1": "在线",
            }),
            widget("date_time", 160, 10, 110, 32, blob_properties={"transparent": True, "color": "#FFFFFF"}),
            widget("rectangle", 160, 0, 140, 60, blob_properties={"filled": False, "fill_color": "#FFFFFF"}),
            widget("picture", 160, 0, 140, 60),
            widget("date_time", 160, 10, 110, 32, blob_properties={"transparent": True, "color": "#000000"}),
        ]
        result = validate_layout(controls)
        self.assertTrue(result["ok"])
        warnings = [entry for entry in result["warnings"] if entry["code"] == "low_foreground_contrast"]
        self.assertEqual([(entry["widget_index"], entry["background_widget_index"]) for entry in warnings],
                         [(2, 1), (4, 3)])
        self.assertTrue(all(entry["contrast_ratio"] < 4.5 for entry in warnings))

    def test_value_control_contrast_and_dropdown_arrow_space(self):
        controls = [widget("rectangle", 0, 0, 450, 120, blob_properties={"fill_color": "#0F172A"})]
        for i, kind in enumerate(("numeric", "ascii", "option_list")):
            controls.append(widget(kind, 150 * i, 0, 140, 40, blob_properties={
                "use_vector": False, "draw_interior": False, "font_color": "#111827",
            }))
        options = ["A", "P003 - production batch"]
        controls.append(widget("option_list", 0, 60, 90, 40, blob_properties={
            "draw_interior": True, "interior_color": "#222222", "font_color": "#333333",
            "font_family": "Arial", "font_size": 16, "options": options,
        }))
        result = validate_layout(controls)
        self.assertTrue(result["ok"])
        self.assertEqual([(issue["widget_index"], issue["background_widget_index"]) for issue in result["warnings"]
                          if issue["code"] == "low_foreground_contrast"], [(2, 1), (3, 1), (4, 1), (5, 5)])
        clip = next(issue for issue in result["warnings"] if issue["code"] == "text_clip")
        self.assertEqual(clip["min_width"], _windows_font_extent("Arial", 16, options[1])[0] + 24)

    def test_ascii_clip_uses_configured_word_capacity(self):
        widgets = [widget("ascii", x, 20, 50, 40, blob_properties={"word_count": count, "font_family": "Arial"})
                   for x, count in ((0, 1), (100, 6))]
        issues = [issue for issue in validate_layout(widgets)["warnings"] if issue["code"] == "text_clip"]
        self.assertEqual([(issue["widget_index"], issue["min_width"]) for issue in issues],
                         [(2, _windows_font_extent("Arial", 16, "A" * 12)[0])])

    def test_small_touch_targets_are_warned_without_blocking(self):
        buttons = ("bit_switch", "function_key", "set_word", "combo_button")
        widgets = [widget(kind, 50 * i, 0, 39, 36) for i, kind in enumerate(buttons)]
        widgets += [widget(kind, 50 * i, 50, 40, 35) for i, kind in enumerate(buttons)]
        widgets += [widget("bit_switch", 250, 0, 40, 36), widget("bit_lamp", 300, 0, 20, 20)]
        result = validate_layout(widgets)
        self.assertTrue(result["ok"])
        warnings = result["warnings"]
        self.assertEqual([warning["widget_index"] for warning in warnings], list(range(1, 9)))
        for warning in warnings:
            self.assertEqual(warning["code"], "small_touch_target")
            self.assertEqual((warning["min_width"], warning["min_height"]), (40, 36))

    def test_automatic_modes_are_not_touch_targets(self):
        widgets = [dict(widget("set_word", 20, 20, 8, 8), mode="当窗口打开时设置"),
                   dict(widget("bit_switch", 40, 20, 8, 8), mode="当背光灯关闭时设 OFF"),
                   dict(widget("bit_switch", 60, 20, 8, 8), mode="复归型")]
        self.assertEqual([issue["widget_index"] for issue in validate_layout(widgets)["warnings"]
                          if issue["code"] == "small_touch_target"], [3])

    def test_contrast_uses_top_visible_layer_even_with_a_small_edge_difference(self):
        widgets = [widget("rectangle", 0, 0, 400, 100, blob_properties={"fill_color": "#FFFFFF"}),
                   widget("picture", 10, 10, 300, 32),
                   widget("text", 20, 10, 130, 33, label="Alarm", blob_properties={"color": "#FFFFFF"}),
                   widget("picture", 10, 50, 300, 20),
                   widget("text", 20, 50, 130, 36, label="Alarm", blob_properties={"color": "#FFFFFF"})]
        self.assertEqual([issue["widget_index"] for issue in validate_layout(widgets)["warnings"]
                          if issue["code"] == "low_foreground_contrast"], [5])

    def test_table_cells_and_timestamps_are_not_navigation_items(self):
        labels = [widget("text", x, 550, 90, 32, label=label)
                  for x, label in zip((320, 490, 660), ("批次", "时间", "内容"))]
        for native in (True, False):
            box = widget("table", 290, 500, 650, 100)
            detected = None if native else [dict(box, semantic_role="data_table")]
            warnings = validate_layout([box, *labels] if native else labels,
                                       detected_elements=detected)["warnings"]
            self.assertNotIn("static_nav_downgrade", [issue["code"] for issue in warnings])
        stamps = [dict(labels[0], y=y, x=30, label=stamp)
                  for y, stamp in zip((420, 460, 500), ("24/06/07", "11:06:51", "24/06/08"))]
        self.assertNotIn("static_nav_downgrade", [issue["code"] for issue in validate_layout(stamps)["warnings"]])

    def test_tables_participate_in_overlap_checks_and_polygons_do_not(self):
        result = validate_layout([
            widget("polygon", 0, 0, 100, 100),
            widget("history_data_display", 0, 0, 55, 70),
            widget("event_display", 45, 8, 65, 70),
        ], 100, 100)
        self.assertEqual([(item["code"], item["widget_index"]) for item in result["errors"]],
                         [("out_of_bounds", 3)])
        self.assertEqual([(item["widget_index"], item["other_widget_index"]) for item in result["warnings"]],
                         [(2, 3)])

    def test_final_batch_tables_and_charts_participate_in_geometry_checks(self):
        result = validate_layout([
            widget("table", 0, 0, 55, 60), widget("xy_plot", 50, 0, 50, 50),
            widget("recipe_view", 0, 70, 48, 28), widget("operation_log", 45, 70, 65, 30),
        ], 100, 100)
        self.assertEqual([(item["code"], item["widget_index"]) for item in result["errors"]],
                         [("out_of_bounds", 4)])
        self.assertEqual([(item["widget_index"], item["other_widget_index"]) for item in result["warnings"]],
                         [(1, 2), (3, 4)])

    def test_rest_mcp_and_cli(self):
        executor = Mock()
        app = create_app(executor, "layout-key")
        client = TestClient(app, base_url="http://127.0.0.1")
        path = "/api/layout/validate"
        headers = {"X-API-Key": "layout-key"}
        args = dict(widgets=[widget("text", -1, 0, 80, 50, label="压力")])
        self.assertEqual(client.post(path, json=args).status_code, 401)
        response = client.post(path, json=args, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["errors"][0]["code"], "out_of_bounds")
        self.assertEqual(client.post(path, json={**args, "canvas_width": True}, headers=headers).status_code, 422)
        content = asyncio.run(app.state.mcp.call_tool("validate_hmi_layout", args))
        self.assertEqual(json.loads(content[0].text), response.json())
        self.assertEqual(TOOL_ROUTES["validate_hmi_layout"], ("POST", path, False))
        app.state.accepting_requests = False
        self.assertEqual(client.post(path, json=args, headers=headers).status_code, 503)
        with self.assertRaisesRegex(Exception, "服务正在关闭"):
            asyncio.run(app.state.mcp.call_tool("validate_hmi_layout", args))
        self.assertEqual(executor.method_calls, [])

    def test_generation_reports_layout_issues_without_blocking(self):
        executor = Mock()
        executor.place_widgets.return_value = {"count": 1, "paste_index": 1}
        app = create_app(executor, "layout-key")
        client = TestClient(app, base_url="http://127.0.0.1")
        args = dict(widgets=[widget("numeric", 1019, 0, 20, 16)])
        response = client.post("/api/generate", json=args, headers={"X-API-Key": "layout-key"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(any("超出" in msg for msg in response.json()["warnings"]))
        self.assertTrue(any("裁切" in msg for msg in response.json()["warnings"]))
        executor.place_widgets.assert_called_once()

    def test_validate_generation_payload_checks_only_requested_window(self):
        executor = Mock()
        executor.check_ebpro_running.return_value = True
        app = create_app(executor, "layout-key")
        client = TestClient(app, base_url="http://127.0.0.1", headers={"X-API-Key": "layout-key"})
        self.addCleanup(client.close)
        body = {"widgets": [widget("rectangle", 20, 30, 80, 50)], "window_no": 135, "reset_cascade": True}
        path = TOOL_ROUTES["validate_hmi_layout"][1]
        actual = {"window_no": 135, "width": 1280, "height": 720}
        with patch("core.ebpro_canvas_reader.get_window_properties", return_value=actual) as read:
            for sizes in ({}, {"canvas_width": 800, "canvas_height": 480},
                          {"canvas_width": 1280, "canvas_height": 720}):
                args = {**body, **sizes}
                response = client.post(path, json=args)
                self.assertEqual(response.status_code, 200, response.text)
                report = response.json()
                self.assertEqual(report["target_window"], {**actual, "verified": True})
                warnings = [issue["code"] for issue in report["warnings"]]
                self.assertEqual(report["summary"]["warning_count"], len(warnings))
                self.assertEqual("target_window_size_mismatch" in warnings, sizes.get("canvas_width") != 1280)
                content = asyncio.run(app.state.mcp.call_tool("validate_hmi_layout", args))
                self.assertEqual(json.loads(content[0].text), report)
            self.assertEqual(read.call_count, 6)
            read.assert_called_with(executor, 135)
        self.assertEqual({call[0] for call in executor.method_calls}, {"check_ebpro_running"})

    def test_validate_reports_when_target_size_cannot_be_checked(self):
        executor = Mock()
        app = create_app(executor, "layout-key")
        client = TestClient(app, base_url="http://127.0.0.1", headers={"X-API-Key": "layout-key"})
        self.addCleanup(client.close)
        args = {"window_no": 135, "widgets": [widget("rectangle", 5, 5, 40, 40)]}
        with patch("core.ebpro_canvas_reader.get_window_properties") as read:
            for online, reply in ((False, None), (True, ValueError("未找到已创建的 135 号窗口。")),
                                  (True, {"window_no": 10, "width": 800, "height": 480})):
                executor.check_ebpro_running.return_value = online
                read.side_effect = reply if isinstance(reply, ValueError) else None
                read.return_value = reply
                report = client.post("/api/layout/validate", json=args).json()
                self.assertTrue(report["ok"])
                self.assertEqual(report["target_window"], {"window_no": 135, "verified": False})
                self.assertIn("target_window_size_unverified", [w["code"] for w in report["warnings"]])
                if not online:
                    read.assert_not_called()

    def test_validate_window_and_reset_use_strict_types_for_rest_and_mcp(self):
        executor = Mock()
        app = create_app(executor, "layout-key")
        client = TestClient(app, base_url="http://127.0.0.1", headers={"X-API-Key": "layout-key"})
        self.addCleanup(client.close)
        for args in ({"window_no": True}, {"window_no": "135"}, {"window_no": -1},
                     {"window_no": 65536}, {"reset_cascade": "false"}, {"reset_cascade": 1}):
            with self.subTest(args=args):
                response = client.post("/api/layout/validate", json=args)
                self.assertEqual(response.status_code, 422)
                with self.assertRaisesRegex(Exception, next(iter(args))):
                    asyncio.run(app.state.mcp.call_tool("validate_hmi_layout", args))
        self.assertEqual(executor.method_calls, [])

    def test_cli_plan_b_batch_import_reaches_shared_api(self):
        executor = Mock()
        executor.import_picture_assets_batch.return_value = [{"asset_id": "demo"}]
        app = create_app(executor, "layout-key")
        client = TestClient(app, base_url="http://127.0.0.1")
        method, path, query_mode = TOOL_ROUTES["import_picture_assets_batch"]
        self.assertFalse(query_mode)
        pairs = [dict(off_png="assets/machine_off.png", on_png="assets/machine_off.png")]
        response = client.request(method, path, json={"pairs": pairs}, headers={"X-API-Key": "layout-key"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["assets"], [{"asset_id": "demo"}])
        self.assertEqual(executor.import_picture_assets_batch.call_args.args, (pairs,))

    def test_cli_tool_call_only_checks_endpoint_readiness(self):
        base = "http://127.0.0.1:18888"
        args = {"widgets": [], "window_no": 135, "reset_cascade": True}
        result = {"ok": True}
        with (
            patch("mcp_cli._base_url", return_value=base),
            patch("mcp_cli._resolve_api_key", return_value="layout-key"),
            patch("mcp_cli._http_json", side_effect=[{}, result]) as http,
        ):
            self.assertEqual(invoke_tool("validate_hmi_layout", args), result)
        self.assertEqual([(call.args[0], call.args[1]) for call in http.call_args_list],
                         [("GET", base + "/"), ("POST", base + "/api/layout/validate")])
        self.assertEqual(http.call_args.kwargs["body"], args)

    def test_semantic_reopen_and_icon_area_checks(self):
        controls = [
            widget("rectangle", 10, 21, 100, 1),
            widget("rectangle", 0, 40, 100, 40),
            widget("text", 5, 47, 30, 22, label="165", blob_properties={"font": "Microsoft YaHei UI"}),
            widget("bit_switch", 110, 40, 66, 40, label="自动", address="LB-1", mode="复归型",
                   blob_properties={"label_padding_left": 42}),
            widget("bit_switch", 181, 40, 80, 40, label="手动", address="LB-2", mode="复归型"),
        ]
        found = [dict(x=120, y=100, width=100, height=30, semantic_role="dropdown_select")]
        result = validate_layout(controls, detected_elements=found)
        self.assertEqual(result["errors"][0]["code"], "thin_rectangle_divider")
        issues = [issue["code"] for issue in result["warnings"]]
        self.assertIn("unverified_font_family", issues)
        self.assertIn("non_exclusive_mode_pair", issues)
        self.assertIn("text_clip", issues)
        self.assertEqual(issues.count("static_input_downgrade"), 2)

    def test_generate_blocks_a_one_pixel_rectangle_before_editing(self):
        executor = Mock()
        app = create_app(executor, "layout-key")
        with TestClient(app) as client:
            result = client.post("/api/generate", json={"widgets": [widget("rectangle", 10, 21, 100, 1)]},
                                 headers={"X-API-Key": "layout-key"})
        self.assertEqual(result.status_code, 422)
        executor.place_widgets.assert_not_called()


if __name__ == "__main__":
    unittest.main()
