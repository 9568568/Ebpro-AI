"""Verify binary patch boundaries and paste orchestration without UI changes."""
from contextlib import nullcontext
import struct
import json
from pathlib import Path
import tempfile
import hashlib
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from core import ebpro_executor as executor


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        for name in ("_checked_editor_hwnd", "_activate", "_focus_canvas"):
            mock = patch.object(executor.EBProExecutor, name)
            mock.start()
            self.addCleanup(mock.stop)
        self.raw = bytes((index % 251 for index in range(974)))
        self.widget = {"type": "bit_switch", "x": 50, "y": 50, "width": 120, "height": 60}
        schema = {"formats": [{"name": "EBClipboardObject", "byte_length": 974,
            "sha256": hashlib.sha256(self.raw).hexdigest(),
            "rect_groups": [dict(zip(("left", "top", "right", "bottom"), group)) for group in executor.EBProExecutor.RECT_GROUPS],
            "anchor_groups": [dict(zip(("x", "y"), group)) for group in executor.EBProExecutor.ANCHOR_GROUPS]}]}
        loader = patch.object(executor, "load_template_schema", return_value=schema)
        loader.start()
        self.addCleanup(loader.stop)

    def test_all_twelve_int32_fields_and_other_bytes_preserved(self):
        result = executor.EBProExecutor.patch_binary_rect(self.raw, 50, 60, 120, 70)
        expected = {0x18: 50, 0x1C: 60, 0x20: 169, 0x24: 129,
                    0x1A6: 50, 0x1AA: 60, 0x1AE: 169, 0x1B2: 129,
                    0x1F2: 50, 0x1F6: 60, 0x20E: 50, 0x212: 60}
        touched = set()
        for offset, value in expected.items():
            self.assertEqual(struct.unpack_from("<i", result, offset)[0], value)
            touched.update(range(offset, offset + 4))
        self.assertEqual(len(result), 974)
        self.assertIsInstance(result, bytes)
        for index in range(974):
            if index not in touched:
                self.assertEqual(result[index], self.raw[index])

    def test_inclusive_one_pixel_rectangle_and_invalid_inputs(self):
        result = executor.EBProExecutor.patch_binary_rect(self.raw, -5, 6, 1, 1)
        self.assertEqual(struct.unpack_from("<4i", result, 0x18), (-5, 6, -5, 6))
        for args in ((0, 0, 0, 10), (0, 0, 10, -1), (True, 0, 1, 1),
                     (0.5, 0, 1, 1), (2**31 - 1, 0, 2, 1)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                executor.EBProExecutor.patch_binary_rect(self.raw, *args)
        with self.assertRaisesRegex(ValueError, "974"):
            executor.EBProExecutor.patch_binary_rect(b"short", 0, 0, 1, 1)

    def test_register_by_name_preserves_auxiliary_format(self):
        clipboard = MagicMock()
        clipboard.RegisterClipboardFormat.return_value = 60000
        with patch.object(executor, "windows_clipboard", return_value=clipboard), patch.object(executor, "load_template_payloads", return_value=[(60000, self.raw), (60001, b"aux")]):
            patched = executor.EBProExecutor(base_x=0, base_y=0)._prepare_payloads(self.widget)
        self.assertEqual(patched[1], (60001, b"aux"))
        self.assertEqual(struct.unpack_from("<4i", patched[0][1], 0x18), (50, 50, 169, 109))
        clipboard.RegisterClipboardFormat.assert_called_once_with("EBClipboardObject")

    def test_three_widgets_activate_once_and_paste_exact_payloads(self):
        runner = executor.EBProExecutor(paste_mode="clipboard")
        main = MagicMock()
        main.WindowControl.return_value.BoundingRectangle = SimpleNamespace(left=100, top=200, right=900, bottom=800)
        auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext, Click=MagicMock())
        clipboard = MagicMock()
        clipboard.RegisterClipboardFormat.return_value = 60000
        raw_eb = b"\xff\xff" + self.raw[2:]
        schema = {"formats": [{"name": "EBClipboardObject", "byte_length": 974,
            "sha256": hashlib.sha256(raw_eb).hexdigest(),
            "rect_groups": [dict(zip(("left", "top", "right", "bottom"), group)) for group in executor.EBProExecutor.RECT_GROUPS],
            "anchor_groups": [dict(zip(("x", "y"), group)) for group in executor.EBProExecutor.ANCHOR_GROUPS]}]}
        widgets = [self.widget, {**self.widget, "x": 220, "width": 160, "height": 80},
                   {**self.widget, "y": 180, "width": 330, "height": 70}]
        with (patch.dict("sys.modules", {"uiautomation": auto}),
              patch.object(runner, "_require_no_modal"),
              patch("core.ebpro_canvas_reader.read_active_canvas", side_effect=[
                  dict(scope="demo", window_no=10, widgets=widgets[:n]) for n in (0, 1, 1, 2, 2, 3)]) as read,
              patch.object(executor, "load_template_schema", return_value=schema),
              patch.object(runner, "_main_window", return_value=main),
              patch.object(executor, "windows_clipboard", return_value=clipboard),
              patch.object(executor, "load_template_payloads", return_value=[(60000, raw_eb)]),
              patch.object(executor, "write_clipboard_payloads") as write,
              patch.object(executor.time, "sleep") as sleep):
            runner.place_widgets(widgets, lambda message: None)
        runner._activate.assert_called_once_with(main)
        runner._focus_canvas.assert_called_once_with(main)
        self.assertEqual(main.SendKeys.call_count, 3)
        self.assertTrue(all(call.kwargs == {"geometry_only": True} for call in read.call_args_list))
        seen_ids = set()
        for call, widget in zip(write.call_args_list, widgets):
            data = call.args[0][0][1]
            x = widget["x"]
            y = widget["y"]
            self.assertEqual(struct.unpack_from("<4i", data, 0x18),
                             (x, y, x + widget["width"] - 1, y + widget["height"] - 1))
            seen_ids.add(struct.unpack_from("<I", data, 0x02)[0])
            self.assertEqual(struct.unpack_from("<H", data, 0x0A)[0], 0)
        self.assertEqual(len(seen_ids), 3)
        self.assertTrue(all(call.args == ("{Ctrl}v",) and call.kwargs == {"waitTime": 0.15} for call in main.SendKeys.call_args_list))
        self.assertIsNone(runner._batch_main_win)
        auto.Click.assert_not_called()
        self.assertEqual(runner.paste_index, 3)

    def test_negative_compensation_preserves_dimensions_and_anchors(self):
        clipboard = MagicMock()
        clipboard.RegisterClipboardFormat.return_value = 50300
        runner = executor.EBProExecutor(base_x=380, base_y=380, cascade_step=20)
        with patch.object(executor, "windows_clipboard", return_value=clipboard), patch.object(executor, "load_template_payloads", return_value=[(50300, self.raw)]):
            result = runner._prepare_payloads(self.widget)[0][1]
            self.assertEqual(struct.unpack_from("<4i", result, 0x18), (-330, -330, -211, -271))
            runner.paste_index = 2
            result = runner._prepare_payloads({**self.widget, "x": 400, "y": 600})[0][1]
            self.assertEqual(struct.unpack_from("<4i", result, 0x18), (-20, 180, 99, 239))
            self.assertEqual(struct.unpack_from("<2i", result, 0x1F2), (-20, 180))

    def test_config_loading_and_validation(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({"base_offset_x": 0, "base_offset_y": 20}), encoding="utf-8")
            runner = executor.EBProExecutor.from_config(path)
            self.assertEqual((runner.base_x, runner.base_y), (0, 20))
            path.write_text('{"base_offset_x": true}', encoding="utf-8")
            with self.assertRaises(ValueError):
                executor.EBProExecutor.from_config(path)

    def test_optional_startup_config_recovers_without_overwriting_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "executor_config.json"
            with patch.object(executor, "_runtime_config_path", return_value=path):
                self.assertFalse(executor.EBProExecutor.from_config().config_warning)
                for data in (b"\xff\xfe\x90", b"{bad-json", b"[]", b'{"timeout":"three"}', b'{"timeout":NaN}'):
                    with self.subTest(data=data):
                        path.write_bytes(data)
                        runner = executor.EBProExecutor.from_config()
                        self.assertEqual((runner.base_x, runner.base_y, runner.timeout), (0, 0, 3.0))
                        self.assertIn("已使用默认设置", runner.config_warning)
                        self.assertEqual(path.read_bytes(), data)

    def test_copy_reset_updates_base_only_after_successful_copy(self):
        runner = executor.EBProExecutor(base_x=380, base_y=380)
        runner.paste_index = 7
        auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext)
        main, canvas, clipboard = MagicMock(), MagicMock(), MagicMock()
        clipboard.IsClipboardFormatAvailable.return_value = True
        with (patch.dict("sys.modules", {"uiautomation": auto}),
              patch.object(runner, "_main_window", return_value=main),
              patch.object(runner, "_focus_canvas", return_value=canvas),
              patch.object(executor, "windows_clipboard", return_value=clipboard),
              patch.object(runner, "_clipboard_sequence", side_effect=[1, 2])):
            runner.reset_cascade_by_copy()
        self.assertEqual((runner.base_x, runner.base_y, runner.paste_index), (20, 20, 0))
        canvas.SendKeys.assert_called_once_with("{Ctrl}c", waitTime=0.15)

    def test_failed_copy_preserves_counter_and_never_deletes(self):
        runner = executor.EBProExecutor(base_x=380, base_y=380)
        runner.paste_index = 7
        auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext)
        canvas = MagicMock()
        with (patch.dict("sys.modules", {"uiautomation": auto}),
              patch.object(runner, "_main_window", return_value=MagicMock()),
              patch.object(runner, "_focus_canvas", return_value=canvas),
              patch.object(executor, "windows_clipboard"),
              patch.object(runner, "_clipboard_sequence", return_value=1),
              patch.object(executor.time, "monotonic", side_effect=[0, 4])):
            with self.assertRaisesRegex(RuntimeError, "未更新剪贴板"):
                runner.reset_cascade_by_copy()
        self.assertEqual((runner.base_x, runner.base_y, runner.paste_index), (380, 380, 7))
        canvas.SendKeys.assert_called_once_with("{Ctrl}c", waitTime=0.15)

    def test_paste_failure_does_not_increment_counter(self):
        runner = executor.EBProExecutor()
        main = MagicMock()
        main.SendKeys.side_effect = RuntimeError("input failed")
        auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext)
        with (patch.dict("sys.modules", {"uiautomation": auto}),
              patch.object(runner, "_main_window", return_value=main),
              patch.object(runner, "_focus_canvas"),
              patch.object(runner, "_paste_snapshot", return_value=None),
              patch.object(runner, "_require_no_modal"),
              patch.object(runner, "_prepare_payloads", return_value=[]),
              patch.object(executor, "write_clipboard_payloads")):
            with self.assertRaisesRegex(RuntimeError, "input failed"):
                runner.place_single_widget(self.widget)
        self.assertEqual(runner.paste_index, 0)

    def test_future_cascade_overflow_is_checked_before_first_paste(self):
        runner = executor.EBProExecutor(base_x=20, base_y=20, cascade_step=20)
        clipboard = MagicMock()
        clipboard.RegisterClipboardFormat.return_value = 50300
        widget = {**self.widget, "x": -(2**31) + 20}
        with (patch.object(executor, "windows_clipboard", return_value=clipboard),
              patch.object(executor, "load_template_payloads", return_value=[(50300, self.raw)]),
              patch.object(executor, "write_clipboard_payloads") as write):
            with self.assertRaisesRegex(ValueError, "int32"):
                runner.place_widgets([widget, widget])
        write.assert_not_called()

    def test_invalid_later_widget_prevents_all_pastes(self):
        runner = executor.EBProExecutor()
        clipboard = MagicMock()
        clipboard.RegisterClipboardFormat.return_value = 50300
        with (patch.object(executor, "windows_clipboard", return_value=clipboard),
              patch.object(executor, "load_template_payloads", return_value=[(50300, self.raw)]),
              patch.object(executor, "write_clipboard_payloads") as write):
            with self.assertRaises(ValueError):
                runner.place_widgets([self.widget, {**self.widget, "width": 0}])
        write.assert_not_called()

    def test_failure_stops_and_clears_batch_window(self):
        runner, main = executor.EBProExecutor(paste_mode="clipboard"), MagicMock()
        auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext)
        logs = []
        with (patch.dict("sys.modules", {"uiautomation": auto}),
              patch.object(runner, "_require_no_modal"),
              patch("core.ebpro_canvas_reader.read_active_canvas", return_value=dict(project="demo", window_no=10, count=0)),
              patch.object(runner, "_main_window", return_value=main),
              patch.object(runner, "_prepare_payloads"),
              patch.object(runner, "place_single_widget", side_effect=[None, RuntimeError("paste failed")]) as place):
            with self.assertRaisesRegex(RuntimeError, "paste failed"):
                runner.place_widgets([self.widget] * 3, logs.append)
        self.assertEqual(place.call_count, 2)
        self.assertIsNone(runner._batch_main_win)
        self.assertIn("已停止", logs[-1])


class PasteReceiptTests(unittest.TestCase):
    def setUp(self):
        self.runner = executor.EBProExecutor(paste_mode="clipboard")
        self.main, self.target = MagicMock(), MagicMock()
        self.widget = dict(type="text", x=24, y=18, width=180, height=36, label="设备运行")
        for owner, name in ((self.runner, "_require_no_modal"), (self.runner, "_checked_editor_hwnd"),
                            (executor, "write_clipboard_payloads")):
            mock = patch.object(owner, name)
            mock.start()
            self.addCleanup(mock.stop)

    def canvas(self, *widgets, window_no=10):
        return dict(project="demo", window_no=window_no, scope="test", widgets=list(widgets))

    def paste(self):
        return self.runner._send_standard_paste(self.main, self.target, [], [self.widget], window_no=10)

    def test_waits_for_matching_new_widget_when_identical_widget_already_exists(self):
        initial = self.canvas(self.widget)
        with (patch.object(self.runner, "_paste_snapshot", side_effect=[
                  initial, initial, self.canvas(self.widget, self.widget)]),
              patch.object(executor.time, "sleep")):
            self.assertTrue(self.paste())
        self.target.SendKeys.assert_called_once()

    def test_same_count_or_extra_wrong_widget_cannot_confirm_paste(self):
        for after in [self.canvas(), self.canvas({**self.widget, "type": "rectangle"}),
                      self.canvas({**self.widget, "x": 25}), self.canvas({**self.widget, "label": "箱"})]:
            with (self.subTest(after=after), patch.object(self.runner, "_paste_snapshot",
                  side_effect=[self.canvas(), after]), patch.object(executor.time, "monotonic", side_effect=[0, 4])):
                with self.assertRaisesRegex(RuntimeError, "画布未确认"):
                    self.paste()
        self.assertEqual(self.target.SendKeys.call_count, 4)

    def test_editor_sized_static_text_uses_only_passive_readback(self):
        actual = {**self.widget, "width": 114, "height": 29}
        with patch("core.ebpro_canvas_reader.read_active_canvas", side_effect=[self.canvas(), self.canvas(actual)]) as reads:
            self.assertTrue(self.paste())
        self.assertTrue(all(call.kwargs == {"geometry_only": True} for call in reads.call_args_list))
        with patch.object(self.runner, "_paste_snapshot", side_effect=[self.canvas(), self.canvas({**actual, "label": None})]):
            self.assertTrue(self.paste())

    def test_new_popup_is_reported_even_if_no_object_list_is_available(self):
        self.runner._require_no_modal.side_effect = [None, RuntimeError("有待处理的对话框")]
        with patch.object(self.runner, "_paste_snapshot", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "对话框"):
                self.paste()
        self.assertEqual(self.runner.paste_index, 1)

    def test_unreadable_canvas_is_unconfirmed_and_wrong_window_is_never_sent(self):
        with patch.object(self.runner, "_paste_snapshot", return_value=None):
            self.assertFalse(self.paste())
        with patch.object(self.runner, "_paste_snapshot", return_value=self.canvas(window_no=11)):
            with self.assertRaisesRegex(RuntimeError, "目标窗口"):
                self.paste()
        self.target.SendKeys.assert_called_once()

    def test_missing_readback_capability_returns_pending_for_whole_batch(self):
        auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext)
        with (patch.dict("sys.modules", {"uiautomation": auto}),
              patch.object(self.runner, "_main_window", return_value=self.main),
              patch.object(self.runner, "_prepare_payloads"),
              patch.object(self.runner, "_activate"), patch.object(self.runner, "_focus_canvas"),
              patch.object(self.runner, "_register_addresses") as register,
              patch.object(self.runner, "place_single_widget", side_effect=[False, False]) as send):
            receipt = self.runner.place_widgets([self.widget, self.widget], lambda _: None)
        self.assertFalse(receipt["ok"])
        self.assertEqual((receipt["state"], receipt["sent_count"], receipt["confirmed_count"], receipt["count"]),
                         ("pending", 2, 0, 0))
        self.assertEqual(send.call_count, 2)
        register.assert_not_called()


class EditorActivationTests(unittest.TestCase):
    def test_win32_activates_and_focuses_mdi_without_calling_uia_activation(self):
        from comtypes import COMError

        runner = executor.EBProExecutor()
        failure = COMError(-2147220991, "事件无法调用任何订户", None)
        main = MagicMock(NativeWindowHandle=100, Name="EasyBuilder Pro V6.10.02.421 : Demo.emtp")
        mdi = MagicMock()
        main.SetActive.side_effect = main.SetFocus.side_effect = mdi.SetFocus.side_effect = failure
        auto = SimpleNamespace(ControlFromHandle=MagicMock(return_value=mdi))
        with (patch.dict("sys.modules", {"uiautomation": auto}),
              patch.object(runner, "_editor_pid", return_value=99),
              patch("win32gui.GetForegroundWindow", side_effect=[200, 100, 100, 100]),
              patch("win32gui.SetForegroundWindow") as foreground,
              patch("win32gui.IsIconic", return_value=False),
              patch("win32gui.IsWindow", return_value=True),
              patch("win32gui.FindWindowEx", return_value=101),
              patch("win32gui.SendMessageTimeout", return_value=(1, 102)),
              patch("win32gui.IsChild", return_value=True),
              patch("win32gui.IsWindowVisible", return_value=True),
              patch.object(executor, "_attached_input", return_value=nullcontext()),
              patch("win32gui.GetFocus", return_value=102),
              patch("win32gui.SetFocus") as focus):
            runner._activate(main)
            self.assertIs(runner._focus_canvas(main), mdi)
        foreground.assert_called_once_with(100)
        focus.assert_called_once_with(102)
        auto.ControlFromHandle.assert_called_once_with(102)
        main.SetActive.assert_not_called()
        mdi.SetFocus.assert_not_called()

    def test_dialog_focus_com_error_uses_win32_and_commits(self):
        from comtypes import COMError

        runner = executor.EBProExecutor()
        control = MagicMock(IsEnabled=True, NativeWindowHandle=404)
        control.SetFocus.side_effect = COMError(-2147220991, "事件无法调用任何订户", None)
        auto = SimpleNamespace(SendKeys=MagicMock())
        with (patch.dict("sys.modules", {"uiautomation": auto}),
              patch.object(executor, "_set_focus") as focus,
              patch.object(runner, "_wait_value")):
            runner._write_dialog_control(control, "EditControl", "42")
        focus.assert_called_once_with(404)
        control.GetValuePattern.return_value.SetValue.assert_called_once_with("42")
        auto.SendKeys.assert_called_once_with("{Tab}", waitTime=0.05)


if __name__ == "__main__":
    unittest.main()
