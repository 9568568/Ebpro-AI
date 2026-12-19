import struct
import unittest
from unittest.mock import Mock, patch

from core import ebpro_canvas_reader as reader
from core import ebpro_executor as module
from core import library_selection


class PlacementStateTests(unittest.TestCase):
    def test_sample_only_skips_tab_click_after_verifying_the_visible_general_page(self):
        ex = module.EBProExecutor()
        ex._batch_main_win = Mock()
        ex._external_batch = Mock(security_page=False)
        ex._external_batch.current = Mock(kind="numeric", register_area="DBDn", profile_key="a"*64)
        dialog = Mock()
        with (patch.object(ex, "_checked_editor_hwnd", return_value=19),
              patch("core.plc_panels.general_register_control") as locate,
              patch("core.ebpro_change_editor._verify_property_point") as guard,
              patch.object(module.time, "sleep")):
            ex._select_dialog_tab(dialog, "一般属性")
            locate.assert_called_once_with(19, dialog, "numeric", "1646")
            dialog.TabItemControl.assert_not_called()
            locate.return_value = None
            ex._select_dialog_tab(dialog, "一般属性")
            guard.assert_called_once()
            dialog.TabItemControl.return_value.Click.assert_called_once()
            ex._external_batch.security_page = True
            ex._select_dialog_tab(dialog, "一般属性")
            self.assertEqual(locate.call_count, 2)
            self.assertEqual(dialog.TabItemControl.return_value.Click.call_count, 2)

    def test_fast_address_commit_still_requires_value_readback(self):
        ex = module.EBProExecutor()
        control = Mock(IsEnabled=True)
        with (patch.object(ex, "_sample_register_dialog", return_value=True),
              patch.object(ex, "_wait_value", side_effect=RuntimeError("readback")) as check,
              self.assertRaisesRegex(RuntimeError, "readback")):
            ex._write_dialog_control(control, "EditControl", "10008", option_name="地址")
        check.assert_called_once_with(control, "EditControl", "10008")
        control.GetValuePattern.return_value.SetValue.assert_called_once_with("10008", waitTime=.03)

    def test_canvas_and_library_reads_preserve_explicit_origin_and_count(self):
        for library in (True, False):
            with self.subTest(library=library):
                ex = module.EBProExecutor(base_x=2, base_y=3, cascade_step=4)
                ex.paste_index = 5
                main = Mock(ProcessId=34)
                with (patch.object(ex, "_clipboard_sequence", side_effect=[4, 6, 6]),
                      patch.object(ex, "_blob_paste_target"), patch.object(reader, "_activate_editor"),
                      patch.object(reader, "capture_custom_formats", return_value=[(1, "EBClipboardObject", b"frame")]),
                      patch.object(library_selection, "_canvas_target"), patch.object(library_selection, "_active_view"),
                      patch.object(library_selection, "_same_view", return_value=True),
                      patch("win32clipboard.GetClipboardOwner", return_value=55),
                      patch("win32process.GetWindowThreadProcessId", return_value=(1, 34))):
                    if library:
                        raw = library_selection._copy_selection(ex, main, {})
                    else:
                        raw = reader._copy_active_archive(ex, main, {}, lambda: {})
                self.assertEqual(raw, b"frame")
                self.assertEqual((ex.base_x, ex.base_y, ex.paste_index), (2, 3, 5))
                self.assertEqual(ex._compensated_position({"x": 65, "y": 40}), (43, 17))
                ex.reset_paste_index()
                self.assertEqual(ex._compensated_position({"x": 65, "y": 40}), (63, 37))

    def test_copied_canvas_then_native_placement_uses_requested_coordinates(self):
        ex = module.EBProExecutor()
        with (patch.object(ex, "_clipboard_sequence", side_effect=[4, 6, 6]),
              patch.object(ex, "_blob_paste_target"), patch.object(reader, "_activate_editor"),
              patch.object(reader, "capture_custom_formats", return_value=[(1, "EBClipboardObject", b"frame")])):
            reader._copy_active_archive(ex, Mock(), {}, lambda: {})
        widget = ex._validate_widget(dict(type="rectangle", x=65, y=40, width=31, height=27))
        raw = ex._extract_native_clipboard_blob(widget, paste_index=0)
        self.assertEqual(struct.unpack_from("<ii", raw, 24), (65, 40))

    def test_only_retry_unchanged_device_in_same_foreground_dialog_once(self):
        fields = [("1646", "ComboBoxControl", "设备", "BenchS7")]
        for observed, foreground, refreshed, attempts in (
                ("Local HMI", True, "Local HMI", 2),
                ("Local HMI", False, "Local HMI", 1),
                ("Other", True, "Local HMI", 1),
                ("Local HMI", True, "Other", 1)):
            with self.subTest(observed=observed, foreground=foreground, refreshed=refreshed):
                ex = module.EBProExecutor()
                dlg = Mock(NativeWindowHandle=123, ProcessId=12)
                control = Mock(ProcessId=12)
                failure = module._DialogValueMismatch("ComboBoxControl", "BenchS7", observed)
                with (patch.object(ex, "_dialog_field", return_value=control),
                      patch.object(module, "read_value", side_effect=[("Local HMI",), (refreshed,)]),
                      patch("win32gui.GetForegroundWindow", return_value=123 if foreground else 10),
                      patch("win32gui.IsWindowEnabled", return_value=True),
                      patch("win32gui.IsWindowVisible", return_value=True),
                      patch("win32process.GetWindowThreadProcessId", return_value=(1, 12)),
                      patch.object(ex, "_write_dialog_control", side_effect=failure) as write,
                      self.assertRaises(module._DialogValueMismatch)):
                    ex._change_dialog_address(dlg, fields)
                self.assertEqual(write.call_count, attempts)
