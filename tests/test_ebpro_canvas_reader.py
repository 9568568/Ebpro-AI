import asyncio
from contextlib import ExitStack, nullcontext
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock, call, patch

from fastapi.testclient import TestClient

from core import ebpro_canvas_reader as reader
from server.api_mcp_server import create_app


ROOT = Path(__file__).resolve().parents[1]
TITLE = "EasyBuilder Pro V6.10.02.421s : EBProject1.emtp - [10 - WINDOW_010 ]"
OTHER_PAGE = TITLE.replace("10 - WINDOW_010", "12 - 操作画面")


class ClipboardParserTests(unittest.TestCase):
    def test_history_table_reads_sampling_index_and_style_in_mixed_selection(self):
        from core.ebpro_executor import EBProExecutor
        from core.local_selection import selection
        executor = EBProExecutor()
        style = dict(sampling_index=2, font="黑体", font_size=18, show_grid=False, show_header=False,
                     grid_color="#3a5c72", date_color="#0a1920", time_color="#213243", background_color="#c2d3e4")
        blobs = []
        for x, kind, props in [(0, "rectangle", {}), (20, "history_data_display", style),
                               (510, "history_data_display", {})]:
            widget = dict(type=kind, x=x, y=10, width=480, height=240, blob_properties=props)
            blobs.append(executor._prepare_payloads(executor._validate_widget(widget),
                                                    stamp_clipboard_id=False)[0][1])
        raw = selection(blobs)
        widgets = reader.parse_clipboard_objects(raw)["widgets"]
        self.assertTrue(all("blob_properties" not in w for w in widgets))
        reader._add_archive_fields(widgets, raw)
        self.assertEqual(widgets[1]["blob_properties"], style)
        self.assertEqual(widgets[2]["blob_properties"]["sampling_index"], 1)
        self.assertNotIn("address", widgets[2])

    def test_history_fields_require_known_layout_and_complete_record(self):
        raw = (ROOT / "templates/history_data_display_50273.bin").read_bytes()
        sample = (ROOT / "tests/fixtures/template_geometry/history_data_display_a_50273.bin").read_bytes()
        for data in (sample, raw):
            item, = reader.parse_clipboard_objects(data, fields=True)["widgets"]
            self.assertEqual(item["blob_properties"]["sampling_index"], 2)
        for offset in (0xFE, 0xFF, 0x100, 0x150, 0xC19, 0xC1D, len(raw) - 1):
            changed = bytearray(raw)
            changed[offset] ^= 0x80
            with self.subTest(offset=offset):
                item, = reader.parse_clipboard_objects(bytes(changed), fields=True)["widgets"]
                self.assertNotIn("blob_properties", item)
        for data in (raw[:-1], raw + b"!", raw[:420]):
            item, = reader.parse_clipboard_objects(data, fields=True)["widgets"]
            self.assertNotIn("blob_properties", item)

    def test_read_generated_fields_from_archive_without_address_ledger(self):
        from core.ebpro_executor import EBProExecutor
        executor = EBProExecutor()
        for kind, fields, props in [
            ("bit_lamp", dict(address="LB-225"), {"image": "none"}),
            ("bit_switch", dict(address="LB-32", mode="复归型"), {}),
            ("numeric", dict(address="LW-107"), dict(input_enabled=False, data_format="16-bit Signed")),
            ("numeric", dict(address="LW-5"), dict(input_enabled=True, data_format="32-bit Float")),
            ("function_key", dict(mode="切换基本窗口"), dict(window_no=113)),
        ]:
            with self.subTest(kind=kind, props=props):
                w = dict(type=kind, x=10, y=14, width=192, height=45, description="模拟点",
                         blob_properties=props, **fields)
                raw = executor._prepare_payloads(executor._validate_widget(w), absolute=True,
                                                 stamp_clipboard_id=False)[0][1]
                item, = reader.parse_clipboard_objects(raw, fields=True)["widgets"]
                for key, value in fields.items():
                    self.assertEqual(item[key], value)
                if "address" in fields:
                    self.assertEqual(item["device"], "Local HMI")
                if kind == "numeric":
                    self.assertEqual(item["blob_properties"], dict(
                        props, font_family="Arial", font_size=16, font_color="#000000",
                        draw_interior=True, draw_frame=True, interior_color="#f0f0f0", frame_color="#7cc2ff"))
                elif kind == "function_key":
                    self.assertEqual(item["blob_properties"], props)

    def test_ambiguous_geometry_cannot_supply_an_address(self):
        raw = (ROOT / "templates/bit_switch_50300.bin").read_bytes()
        item, = reader.parse_clipboard_objects(raw)["widgets"]
        widgets = [item, item.copy()]
        reader._add_archive_fields(widgets, raw)
        self.assertTrue(all("address" not in widget for widget in widgets))

    def test_clock_copy_noise_does_not_hide_an_edit(self):
        data = bytearray((ROOT / "templates/date_time_50273.bin").read_bytes())
        original = reader._archive_digest(bytes(data))
        data[2:6] = bytes(4)
        data[0x130:0x132] = b"\x41\x02"
        self.assertEqual(reader._archive_digest(bytes(data)), original)
        data[0x147] ^= 1
        self.assertNotEqual(reader._archive_digest(bytes(data)), original)

    def test_real_set_bit_template(self):
        result = reader.parse_clipboard_objects((ROOT / "templates/bit_switch_50300.bin").read_bytes())
        self.assertEqual(result["envelope"], dict(left=260, top=310, right=469, bottom=404))
        self.assertEqual((result["object_count"], result["source_window"], result["count"]), (1, 10, 1))
        self.assertEqual(result["widgets"], [dict(type="bit_switch", type_id=0x19, class_name="CPartObject",
                                                description="", x=260, y=310, width=210, height=95)])

    def test_real_picture_archive_with_picture_table(self):
        result = reader.parse_clipboard_objects((ROOT / "templates/picture_50280.bin").read_bytes())
        widget = result["widgets"][0]
        self.assertEqual(widget["type"], "picture")
        self.assertEqual([widget[k] for k in ("x", "y", "width", "height")], [300, 135, 267, 207])

    def test_real_description_record(self):
        result = reader.parse_clipboard_objects((ROOT / "templates/word_lamp_50280.bin").read_bytes())
        self.assertEqual(result["widgets"][0]["description"], "WLP01")

    def test_real_drawing_and_clock_selection(self):
        sample = Path(__file__).with_name("fixtures") / "p0_mixed_canvas.bin"
        result = reader.parse_clipboard_objects(sample.read_bytes())
        self.assertEqual((result["source_window"], result["count"]), (12, 4))
        self.assertEqual(
            [tuple(widget[key] for key in ("type", "x", "y", "width", "height"))
             for widget in result["widgets"]],
            [("rectangle", 32, 39, 909, 90), ("ellipse", 62, 161, 34, 38),
             ("line", 42, 153, 889, 1), ("date_time", 667, 55, 243, 34)],
        )

    def test_real_polygon_tables_and_flow_selection(self):
        sample = Path(__file__).with_name("fixtures") / "p0_batch2_canvas.bin"
        result = reader.parse_clipboard_objects(sample.read_bytes())
        self.assertEqual((result["source_window"], result["count"]), (14, 5))
        self.assertEqual(
            [tuple(widget[key] for key in ("type", "x", "y", "width", "height"))
             for widget in result["widgets"]],
            [("polygon", 41, 45, 255, 106), ("history_data_display", 48, 193, 360, 200),
             ("event_display", 548, 193, 310, 205), ("flow_block", 595, 46, 225, 114),
             ("flow_block", 510, 430, 300, 143)],
        )

    def test_real_recipe_operation_xy_and_table_selection(self):
        sample = Path(__file__).with_name("fixtures") / "p0_batch3_canvas.bin"
        result = reader.parse_clipboard_objects(sample.read_bytes())
        self.assertEqual((result["source_window"], result["count"]), (17, 4))
        self.assertEqual(
            [tuple(widget[key] for key in ("type", "x", "y", "width", "height"))
             for widget in result["widgets"]],
            [("table", 44, 49, 418, 201), ("xy_plot", 525, 49, 338, 201),
             ("recipe_view", 65, 324, 367, 213), ("operation_log", 522, 326, 364, 211)],
        )

    def test_invalid_header_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "EBClipboardObject"):
            reader.parse_clipboard_objects(b"\x00" * 40)


class CanvasOperationsTests(unittest.TestCase):
    def test_paste_receipt_never_copies_an_unavailable_canvas(self):
        with patch.object(reader, "read_canvas_native") as archive:
            self.assertIsNone(reader.read_active_canvas(self.executor, geometry_only=True))
        archive.assert_not_called()
        self.canvas.SendKeys.assert_not_called()

    def test_text_paste_receipt_does_not_export_the_populated_canvas(self):
        with (patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "enumerate_canvas_native", return_value=[(0x15, 24, 18, 137, 46)]),
              patch.object(reader, "read_canvas_native") as archive):
            widget, = reader.read_active_canvas(self.executor, geometry_only=True)["widgets"]
        self.assertEqual((widget["type"], widget["x"], widget["y"], widget["width"], widget["height"]),
                         ("text", 24, 18, 114, 29))
        archive.assert_not_called()
        self.canvas.SendKeys.assert_not_called()

    def test_floating_mdi_canvas_reads_native_geometry_without_title_suffix(self):
        self.window.Name = "EasyBuilder Pro V6.10.02.421s : Demo.emtp"
        listing = {"active_window": 10, "windows": [{"window_no": 10, "name": "流程"}]}
        with (patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "list_windows_native", return_value=listing),
              patch.object(reader, "enumerate_canvas_native", return_value=[(0x17, 3, 4, 12, 13)]) as read):
            result = reader.read_active_canvas(self.executor)
        self.assertEqual((result["project"], result["window_no"], result["window_name"], result["count"]),
                         ("Demo.emtp", 10, "流程", 1))
        self.assertEqual(read.call_args.args[-1], 10)
        self.canvas.SendKeys.assert_not_called()

    def test_floating_mdi_canvas_uses_active_child_in_compatible_editor(self):
        self.window.Name = "EasyBuilder Pro V6.10.02.421 : EBProject1.emtp"
        self.window.NativeWindowHandle = 100
        with (patch.object(reader, "can_use_native_bridge", return_value=False),
              patch("win32gui.IsWindow", return_value=True),
              patch("win32gui.FindWindowEx", return_value=101),
              patch("win32gui.SendMessageTimeout", return_value=(1, 102)),
              patch("win32gui.IsChild", return_value=True),
              patch("win32gui.IsWindowVisible", return_value=True),
              patch("win32gui.GetWindowText", side_effect=lambda hwnd: self.window.Name if hwnd == 100
                    else "[10] WINDOW_010")):
            result = reader.read_active_canvas(self.executor)
        self.assertEqual((result["window_no"], result["window_name"]), (10, "WINDOW_010"))
        self.canvas.SendKeys.assert_any_call("{Ctrl}c", waitTime=0.15)

    def setUp(self):
        self.canvas = Mock()
        self.window = Mock(Name=TITLE)
        self.executor = Mock(timeout=0, _lock=threading.Lock(), _overwrite_confirmations={})
        self.executor._main_window.return_value = self.window
        self.executor._blob_paste_target.return_value = self.canvas
        self.executor._clipboard_sequence.return_value = 511
        self.auto = Mock(UIAutomationInitializerInThread=Mock(side_effect=nullcontext))
        patches = ExitStack()
        self.addCleanup(patches.close)
        patches.enter_context(patch.object(reader, "can_use_native_bridge", return_value=False))
        patches.enter_context(patch.dict(sys.modules, {"uiautomation": self.auto}))
        patches.enter_context(patch.object(reader, "_activate_editor", side_effect=self.executor._activate))
        patches.enter_context(patch.object(reader, "_open_window_node", side_effect=lambda _, node: node.DoubleClick()))

    def test_empty_canvas_reports_zero_and_does_not_read_old_clipboard(self):
        def send_keys(*args, **kwargs):
            self.assertTrue(self.executor._lock.locked())
        self.canvas.SendKeys.side_effect = send_keys
        with patch.object(reader, "capture_custom_formats") as capture:
            result = reader.read_active_canvas(self.executor)
        self.assertEqual((result["window_no"], result["count"], result["widgets"]), (10, 0, []))
        self.assertEqual(result["project"], "EBProject1.emtp")
        self.assertEqual(self.canvas.SendKeys.call_args_list,
                         [call("{Ctrl}a", waitTime=0.15), call("{Ctrl}c", waitTime=0.15)])
        capture.assert_not_called()
        self.assertFalse(self.executor._lock.locked())
        self.auto.UIAutomationInitializerInThread.assert_called_once_with()

    def test_read_after_clipboard_sequence_changes(self):
        self.executor._clipboard_sequence.side_effect = [511, 512, 512]
        payload = (ROOT / "templates/bit_switch_50300.bin").read_bytes()
        with patch.object(reader, "capture_custom_formats", return_value=[(50000, "EBClipboardObject", payload)]):
            self.assertEqual(reader.read_active_canvas(self.executor)["widgets"][0]["type"], "bit_switch")

    def test_native_canvas_read_and_clear_hold_shared_lock_without_sending_input(self):
        payload = (ROOT / "templates/bit_switch_50300.bin").read_bytes()

        def read(_, __, window_no):
            self.assertTrue(self.executor._lock.locked())
            self.assertEqual(window_no, 10)
            return payload

        with (patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "enumerate_canvas_native", side_effect=reader.NativeOperationUnavailable),
              patch.object(reader, "read_canvas_native", side_effect=read) as read_native,
              patch.object(reader, "clear_canvas_native", return_value=None) as clear_native):
            result = reader.read_active_canvas(self.executor)
            self.assertEqual((result["mode"], result["count"], result["widgets"][0]["type"]),
                             ("native", 1, "bit_switch"))
            read_native.side_effect = None
            read_native.return_value = b""
            self.assertEqual(reader.read_active_canvas(self.executor)["count"], 0)
            self.assertEqual(self._confirmed_clear()["mode"], "native")
            clear_native.assert_called_once_with(self.window.ProcessId, self.executor.ebpro_executable, 10)
        self.executor._activate.assert_not_called()
        self.canvas.SendKeys.assert_not_called()

    def test_full_native_read_parses_each_archive_once_even_on_unknown_records(self):
        from core import clipboard_translation, canvas_changes
        from core.ebpro_executor import EBProExecutor
        ex = EBProExecutor()
        def payload(address):
            widget = dict(type="bit_lamp", x=20, y=30, width=40, height=20,
                          address=address, blob_properties={})
            return ex._prepare_payloads(widget)[0][1]

        original, edited = payload("LB-1"), payload("LB-2")
        with (patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "enumerate_canvas_native", return_value=[(23, 20, 30, 59, 49)]),
              patch.object(reader, "read_canvas_native", side_effect=[original, edited, edited+b"extra"]),
              patch.object(clipboard_translation, "exact_records", wraps=clipboard_translation.exact_records) as parse,
              patch.object(canvas_changes, "exact_records", side_effect=AssertionError("duplicate parse"))):
            first, second, unknown = [reader.read_active_canvas(self.executor) for _ in range(3)]
        self.assertEqual(parse.call_count, 3)
        self.assertEqual(first["widgets"][0]["address"], "LB-1")
        self.assertEqual(second["widgets"][0]["address"], "LB-2")
        self.assertNotEqual(first["snapshot"], second["snapshot"])
        self.assertTrue(first["verified_objects"])
        self.assertFalse(unknown["verified_objects"])

    def test_native_clear_falls_back_only_if_operation_could_not_start(self):
        with (patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "clear_canvas_native") as clear_native):
            clear_native.side_effect = OSError("清空请求的结果未知")
            with self.assertRaises(OSError):
                self._confirmed_clear()
            self.canvas.SendKeys.assert_not_called()
            clear_native.side_effect = reader.NativeOperationUnavailable("此操作需要使用界面方式。")
            self.assertTrue(self._confirmed_clear()["ok"])
            self.canvas.SendKeys.assert_has_calls([call("{Ctrl}a", waitTime=0.15), call("{Delete}", waitTime=0.15)])

    def test_large_mixed_canvas_keeps_precise_geometry_when_archive_is_incomplete(self):
        kinds = (0x02, 0x04, 0x05, 0x15, 0x16, 0x17, 0x19, 0x1A, 0x1D, 0x21, 0x4A)
        records = [(kinds[i % len(kinds)], i * 3, i, i * 3 + 20, i + (0 if i % len(kinds) == 0 else 15))
                   for i in range(121)]
        with (patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "enumerate_canvas_native", return_value=records),
              patch.object(reader, "read_canvas_native", return_value=b"unreadable legacy archive")):
            result = reader.read_active_canvas(self.executor, include_archive_fields=True)
        self.assertEqual(result["count"], 121)
        for item, (kind, x, y, right, bottom) in zip(result["widgets"], records):
            self.assertIsNotNone(item["type"])
            self.assertEqual((item["type_id"], item["x"], item["y"], item["width"], item["height"]),
                             (kind, x, y, right - x + 1, bottom - y + 1))
        self.canvas.SendKeys.assert_not_called()

    def test_modal_rejects_every_editor_operation_before_input(self):
        self.executor._require_no_modal.side_effect = RuntimeError("EBPro 有待处理的对话框")
        for operation, args in ((reader.read_active_canvas, ()), (reader.clear_active_canvas, ()),
                                (reader.list_project_windows, ()), (reader.switch_project_window, (12,)),
                                (reader.create_project_window, (12,))):
            with self.subTest(operation=operation.__name__), self.assertRaisesRegex(RuntimeError, "对话框"):
                operation(self.executor, *args)
        self.executor._activate.assert_not_called()
        self.canvas.SendKeys.assert_not_called()

    def _confirmed_clear(self):
        with patch.object(reader, "_content_digest", return_value="same-content"):
            preview = reader.clear_active_canvas(self.executor)
            self.assertEqual(preview["state"], "confirmation_required")
            return reader.clear_active_canvas(self.executor, confirm=True, confirmation_id=preview["confirmation_id"])

    def test_clear_preview_stops_on_changed_page_expiry_or_wrong_batch_page(self):
        with (patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "read_canvas_native", return_value=b""),
              patch.object(reader, "clear_canvas_native") as native,
              patch("core.overwrite_guard.monotonic", return_value=10) as clock):
            preview = reader.clear_active_canvas(self.executor)
            options = dict(confirm=True, confirmation_id=preview["confirmation_id"])
            self.window.Name = OTHER_PAGE
            with self.assertRaisesRegex(ValueError, "重新预览"):
                reader.clear_active_canvas(self.executor, **options)
            with self.assertRaisesRegex(RuntimeError, "已变化"):
                reader.clear_active_canvas(self.executor, _approved_page=("EBProject1.emtp", 10))
            self.window.Name = TITLE
            clock.return_value += preview["expires_in_seconds"]
            with self.assertRaisesRegex(ValueError, "重新预览"):
                reader.clear_active_canvas(self.executor, **options)
            native.assert_not_called()
            self.canvas.SendKeys.assert_not_called()

    def test_clear_rechecks_contents_even_when_page_number_is_unchanged(self):
        raw = (ROOT / "templates/bit_switch_50300.bin").read_bytes()
        changed = bytearray(raw)
        changed[0xE6] = ord("7")
        with (patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "read_canvas_native", side_effect=[raw, bytes(changed)]),
              patch.object(reader, "clear_canvas_native") as clear):
            preview = reader.clear_active_canvas(self.executor)
            with self.assertRaisesRegex(ValueError, "重新预览"):
                reader.clear_active_canvas(self.executor, confirm=True, confirmation_id=preview["confirmation_id"])
            clear.assert_not_called()

    def test_clipboard_timeout_cannot_authorize_clear(self):
        with self.assertRaisesRegex(RuntimeError, "未执行覆盖"):
            reader.clear_active_canvas(self.executor)
        self.canvas.SendKeys.assert_called_with("{Ctrl}c", waitTime=0.15)

    def test_clear_selects_then_deletes_and_returns_original_window(self):
        result = self._confirmed_clear()
        self.assertEqual(result, dict(ok=True, project="EBProject1.emtp", window_no=10, window_name="WINDOW_010"))
        self.assertEqual(self.canvas.SendKeys.call_args_list,
                         [call("{Ctrl}a", waitTime=0.15), call("{Delete}", waitTime=0.15)])

    def test_clear_aborts_when_page_changes_between_keys(self):
        self.canvas.SendKeys.side_effect = lambda *a, **kw: setattr(self.window, "Name", OTHER_PAGE)
        with self.assertRaisesRegex(RuntimeError, "已变化"):
            self._confirmed_clear()
        self.canvas.SendKeys.assert_called_once_with("{Ctrl}a", waitTime=0.15)

    def _mock_tree(self):
        tree = Mock(ControlTypeName="TreeControl", IsOffscreen=False)
        current = Mock(ControlTypeName="TreeItemControl", Name="10 : WINDOW_010", IsOffscreen=False)
        target = Mock(ControlTypeName="TreeItemControl", Name="12 : 操作画面", IsOffscreen=False)
        irrelevant = [
            Mock(ControlTypeName="TreeItemControl", Name="13", IsOffscreen=False),
            Mock(ControlTypeName="TreeItemControl", Name="[Example] TX_0", IsOffscreen=False),
            Mock(ControlTypeName="TreeItemControl", Name="14 : 隐藏窗口", IsOffscreen=True),
        ]
        self.auto.WalkControl.side_effect = lambda root, **kwargs: (
            [(tree, 1)] if root is self.window else [(node, 1) for node in [current, target, *irrelevant]]
        )
        return target

    def test_visible_window_list(self):
        self._mock_tree()
        result = reader.list_project_windows(self.executor)
        self.assertEqual(result["windows"], [
            {"window_no": 10, "name": "WINDOW_010", "is_active": True},
            {"window_no": 12, "name": "操作画面", "is_active": False},
        ])

    def test_native_window_list_keeps_public_fields_and_skips_directory_scan(self):
        windows = [{"window_no": 10, "name": "WINDOW_010", "is_active": True, "is_open": True}]
        with (patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "list_windows_native", return_value={"windows": windows})):
            result = reader.list_project_windows(self.executor)
        self.assertEqual(result["windows"], [{"window_no": 10, "name": "WINDOW_010", "is_active": True}])
        self.assertEqual(result["mode"], "native")
        self.auto.WalkControl.assert_not_called()

    def test_switch_requires_title_confirmation(self):
        target = self._mock_tree()
        with self.assertRaisesRegex(RuntimeError, "超时"):
            reader.switch_project_window(self.executor, 12)
        target.DoubleClick.side_effect = lambda **kwargs: setattr(self.window, "Name", OTHER_PAGE)
        result = reader.switch_project_window(self.executor, 12)
        self.assertTrue(result["ok"])
        self.assertEqual((result["window_no"], result["window_name"]), (12, "操作画面"))
        with patch.object(reader, "_filtered_directory", return_value=nullcontext(Mock())), \
                patch.object(reader, "_find_directory_row", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "未找到"):
                reader.switch_project_window(self.executor, 99)

    def test_switch_waits_for_project_name_during_title_transition(self):
        self.executor.timeout = 0.3
        target = self._mock_tree()
        transient = "EasyBuilder Pro V6.10.02.421s - [12 - 操作画面]"
        with patch.object(reader, "_editor_title", side_effect=[TITLE, TITLE, transient, OTHER_PAGE]):
            result = reader.switch_project_window(self.executor, 12)
        self.assertEqual((result["project"], result["window_no"]), ("EBProject1.emtp", 12))
        target.DoubleClick.assert_called_once()

    def test_create_rejects_invalid_parameters_before_automation(self):
        cases = [(3, {}), (9, {}), (2000, {}), (True, {}), (12.0, {}),
                 (11, {"name": " "}), (11, {"name": "a" * 65}), (11, {"name": "a\nb"}),
                 (11, {"name": "a\x1bb"}), (11, {"name": "\tTest"}), (11, {"name": 12}),
                 (11, {"width": 15}), (11, {"height": 4097}), (11, {"height": False}),
                 (11, {"width": 420.0})]
        for number, kwargs in cases:
            with self.subTest(number=number, kwargs=kwargs), self.assertRaises(ValueError):
                reader.create_project_window(self.executor, number, **kwargs)
        self.executor._main_window.assert_not_called()

    def test_create_rejects_an_existing_high_window(self):
        node = Mock(Name="1999 : 已存在")
        with patch.object(reader, "_filtered_directory", return_value=nullcontext(Mock())), \
                patch.object(reader, "_find_directory_row", return_value=node), \
                patch.object(reader, "_open_new_window_settings") as open_settings:
            with self.assertRaisesRegex(ValueError, "1999.*已存在"):
                reader.create_project_window(self.executor, 1999)
        open_settings.assert_not_called()

    def _new_window_dialog(self, number):
        fields = {}
        for ident, initial in {"1330": str(number), "1329": "窗口_1999", "1045": "1024", "1044": "600"}.items():
            pattern = Mock(Value=initial)
            pattern.SetValue.side_effect = lambda val, holder=pattern: setattr(holder, "Value", val)
            control = Mock(AutomationId=ident, IsEnabled=ident != "1330")
            control.GetValuePattern.return_value = pattern
            fields[ident] = control
        confirm, cancel = Mock(), Mock()
        dialog = Mock(Name="窗口设置")
        dialog.EditControl.side_effect = lambda AutomationId: fields[AutomationId]
        dialog.ButtonControl.side_effect = lambda AutomationId: {"1": confirm, "2": cancel}[AutomationId]
        return dialog, fields, confirm, cancel

    def test_create_writes_verified_fields_and_reads_title(self):
        dialog, fields, confirm, cancel = self._new_window_dialog(1999)

        def commit(**_):
            self.assertTrue(self.executor._lock.locked())
            self.window.Name = TITLE.replace("10 - WINDOW_010 ", "1999 - 报警 [A]")

        confirm.Click.side_effect = commit
        with patch.object(reader, "_filtered_directory", return_value=nullcontext(Mock())), \
                patch.object(reader, "_find_directory_row", return_value=Mock(Name="1999")), \
                patch.object(reader, "_open_new_window_settings", return_value=dialog):
            result = reader.create_project_window(self.executor, 1999, name=" 报警 [A] ", width=420, height=240)
        self.assertEqual(result, dict(project="EBProject1.emtp", window_no=1999,
                                     window_name="报警 [A]", ok=True, created=True, active_confirmed=True, mode="editor"))
        fields["1330"].GetValuePattern().SetValue.assert_not_called()
        for ident, value in (("1329", "报警 [A]"), ("1045", "420"), ("1044", "240")):
            fields[ident].GetValuePattern().SetValue.assert_called_once_with(value)
        confirm.Click.assert_called_once()
        cancel.Click.assert_not_called()

    def test_default_creation_leaves_fields_and_switches_when_needed(self):
        dialog, fields, confirm, _ = self._new_window_dialog(1999)
        opened = Mock(Name="1999 : 窗口_1999")
        opened.DoubleClick.side_effect = lambda: setattr(
            self.window, "Name", TITLE.replace("10 - WINDOW_010", "1999 - 窗口_1999"))
        with patch.object(reader, "_filtered_directory", return_value=nullcontext(Mock())), \
                patch.object(reader, "_find_directory_row", side_effect=[Mock(Name="1999"), opened]), \
                patch.object(reader, "_open_new_window_settings", return_value=dialog):
            result = reader.create_project_window(self.executor, 1999)
        self.assertEqual(result["window_name"], "窗口_1999")
        self.assertEqual(dialog.EditControl.call_args_list, [call(AutomationId="1330")])
        confirm.Click.assert_called_once()

    def test_cancel_when_dialog_number_is_wrong(self):
        dialog, _, confirm, cancel = self._new_window_dialog(150)
        with patch.object(reader, "_filtered_directory", return_value=nullcontext(Mock())), \
                patch.object(reader, "_find_directory_row", return_value=Mock(Name="1999")), \
                patch.object(reader, "_open_new_window_settings", return_value=dialog):
            with self.assertRaisesRegex(RuntimeError, "编号.*不一致"):
                reader.create_project_window(self.executor, 1999)
        confirm.Click.assert_not_called()
        cancel.Click.assert_called_once()


class CanvasServiceTests(unittest.TestCase):
    def test_create_window_rest_and_mcp(self):
        executor = Mock()
        app = create_app(executor, "canvas-key")
        client = TestClient(app, base_url="http://127.0.0.1")
        headers = {"X-API-Key": "canvas-key"}
        url = "/api/windows/create"
        params = {"window_no": 1999, "name": "报警", "width": 420, "height": 240}
        answer = dict(ok=True, project="EBProject1.emtp", window_no=1999, window_name="报警")
        with patch.object(reader, "create_project_window", return_value=answer) as run:
            self.assertEqual(client.post(url, json=params).status_code, 401)
            self.assertEqual(client.post(url, json=params, headers=headers).json(), answer)
            asyncio.run(app.state.mcp.call_tool("create_project_window", params))
            self.assertEqual(run.call_args_list, [call(executor, **params),
                                                  call(executor, 1999, name="报警", width=420, height=240)])
            self.assertEqual(client.post(url, json={**params, "window_no": True}, headers=headers).status_code, 422)
            self.assertEqual(client.post(url, json={**params, "extra": True}, headers=headers).status_code, 422)
            run.side_effect = ValueError("窗口已存在")
            self.assertEqual(client.post(url, json=params, headers=headers).status_code, 422)
            run.side_effect = RuntimeError("有模态对话框")
            self.assertEqual(client.post(url, json=params, headers=headers).status_code, 503)
            app.state.accepting_requests = False
            run.reset_mock()
            self.assertEqual(client.post(url, json=params, headers=headers).status_code, 503)
            with self.assertRaisesRegex(Exception, "服务正在关闭"):
                asyncio.run(app.state.mcp.call_tool("create_project_window", params))
            run.assert_not_called()

    def test_rest_and_mcp_share_executor_and_reject_shutdown(self):
        executor = Mock()
        app = create_app(executor, "canvas-key")
        client = TestClient(app, base_url="http://127.0.0.1")
        headers = {"X-API-Key": "canvas-key"}
        routes = [("GET", "/api/canvas", "read_active_canvas", ()),
                  ("POST", "/api/canvas/clear", "clear_active_canvas", ()),
                  ("GET", "/api/windows", "list_project_windows", ()),
                  ("POST", "/api/windows/switch", "switch_project_window", (12,))]
        for method, url, tool_name, args in routes:
            params = {"window_no": args[0]} if args else {}
            request = {"json": params} if args else {}
            with self.subTest(tool=tool_name), patch.object(reader, tool_name, return_value={"ok": True}) as run:
                self.assertEqual(client.request(method, url, **request).status_code, 401)
                self.assertEqual(client.request(method, url, headers=headers, **request).json(), {"ok": True})
                asyncio.run(app.state.mcp.call_tool(tool_name, params))
                self.assertEqual(run.call_args_list, [call(executor, *args), call(executor, *args)])
                app.state.accepting_requests = False
                try:
                    self.assertEqual(client.request(method, url, headers=headers, **request).status_code, 503)
                    with self.assertRaisesRegex(Exception, "服务正在关闭"):
                        asyncio.run(app.state.mcp.call_tool(tool_name, params))
                    self.assertEqual(run.call_count, 2)
                finally:
                    app.state.accepting_requests = True


if __name__ == "__main__":
    unittest.main()
