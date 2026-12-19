"""Property sheet identity, state selection and the standard lamp palette."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core import part_dialog as dialog, style_dialog as ui, windows_input
from core.canvas_changes import ChangeConflict


class PartDialogTests(unittest.TestCase):
    def test_same_geometry_needs_same_device_style_and_record_evidence(self):
        w = dict(type="numeric", type_id=29, device="BenchS7", address="DBn-10020",
                 style_guard_sha256="1" * 64, blob_properties=dict(input_enabled=True))
        dialog.verify_selection(w, w.copy())
        for key, value in (("device", "BenchOther"), ("address", "DBn-10022"), ("type_id", 30),
                           ("style_guard_sha256", "2" * 64), ("security_address", "LB-0"),
                           ("blob_properties", dict(input_enabled=False))):
            with self.subTest(key=key), self.assertRaises(ChangeConflict):
                dialog.verify_selection(w, {**w, key: value})

    def test_wrong_address_never_opens_the_style_tab_or_confirms(self):
        ex = Mock(timeout=1)
        ex.dialog_address.return_value = ("BenchS7", "M", "10")
        with (patch("core.ebpro_native_bridge.can_use_native_bridge", return_value=True),
              patch.object(dialog, "_page", return_value=(4, [])) as page,
              patch.object(dialog, "_address", return_value=("BenchS7", "M", "11")),
              patch.object(ui, "_confirm") as ok, patch.object(ui, "_color") as color):
            with self.assertRaisesRegex(ChangeConflict, "地址"):
                dialog.write(ex, Mock(), Mock(), dict(type="bit_switch", type_id=25), {"label_color": "#ABCDEF"})
            self.assertEqual(page.call_count, 1)
            color.assert_not_called()
            ok.assert_not_called()

    def test_numeric_format_mismatch_stops_before_touching_the_font_tab(self):
        ex = Mock(timeout=1)
        ex.dialog_address.return_value = ("BenchFX", "D", "20")
        picked = dict(type="numeric", type_id=29, description="TempPV",
                      blob_properties=dict(input_enabled=True, data_format="16-bit Unsigned"))
        general = [dict(cls="Edit", cid=1174, parent=4, hwnd=11),
                   dict(cls="Button", cid=1206, parent=4, hwnd=12)]
        formats = [dict(cls="ComboBox", cid=1952, parent=5, hwnd=13)]
        with (patch("core.ebpro_native_bridge.can_use_native_bridge", return_value=True),
              patch.object(dialog, "_page", side_effect=[(4, general), (5, formats)]) as page,
              patch.object(dialog, "_address", return_value=ex.dialog_address.return_value),
              patch.object(dialog, "_get", side_effect=["TempPV", 1, "16-bit Signed"]),
              patch.object(ui, "_confirm") as ok, patch.object(dialog, "_caption") as caption):
            with self.assertRaisesRegex(ChangeConflict, "资料格式"):
                dialog.write(ex, Mock(), Mock(), picked, {"font_color": "#ABCDEF"})
            self.assertEqual(page.call_count, 2)
            caption.assert_not_called()
            ok.assert_not_called()

    def test_unrelated_or_inactive_caption_cannot_be_modified(self):
        w = dict(type="bit_switch", label="RunFlag", blob_properties=dict(label_state_1="AlarmBit"))
        rows = [dict(cid=cid, cls="Button", parent=6, hwnd=cid) for cid in (1272, 1545)]
        rows.append(dict(cid=1283, cls="RichEdit20W", parent=6, hwnd=1283, enabled=True))
        for values in ((0,), (1, 1), (1, 0, "RunFlag")):
            with (self.subTest(values=values), patch.object(dialog, "_state", return_value=rows),
                  patch.object(dialog, "_get", side_effect=values),
                  patch.object(ui, "_send") as send, patch.object(ui, "_color") as color):
                with self.assertRaises(ChangeConflict):
                    dialog._caption(Mock(), Mock(), 6, rows, w, {"label_color_state_1": "#123456"}, 1, 1)
                send.assert_not_called()
                color.assert_not_called()

    def test_two_state_selector_rejects_unexpected_number_of_states(self):
        rows = [dict(cid=1208, cls="ComboBox", parent=2, hwnd=10, enabled=True)]
        with (patch.object(dialog, "_get", return_value="0"),
              patch.object(ui, "_send", return_value=3), patch.object(dialog, "_combo") as change):
            with self.assertRaises(ChangeConflict):
                dialog._state(1, 2, rows, 1)
            change.assert_not_called()

    def test_default_preset_requires_full_visible_and_matching_grid(self):
        bounds = SimpleNamespace(left=30, top=21, right=354, bottom=267)
        rgb = [v for row in dialog._PRESETS for v in row]
        screen = Mock()
        screen.GetDC.return_value = 5
        screen.GetAncestor.return_value = 6
        with patch.object(dialog, "gui", screen):
            screen.GetPixel.side_effect = rgb
            self.assertEqual(dialog._preset_point(6, bounds), (57, 48))
            screen.GetPixel.side_effect = rgb[:-1] + [0]
            self.assertIsNone(dialog._preset_point(6, bounds))
            screen.GetAncestor.return_value = 9
            self.assertIsNone(dialog._preset_point(6, bounds))
            self.assertEqual(screen.ReleaseDC.call_count, 3)

    def test_pointer_interference_and_changed_window_prevent_click(self):
        with (patch("win32api.SetCursorPos"), patch("win32api.GetCursorPos", return_value=(81, 41)) as pos,
              patch("win32gui.WindowFromPoint", return_value=3) as hit, patch("win32gui.GetAncestor", return_value=5),
              patch("win32gui.GetForegroundWindow", return_value=5), patch.object(windows_input, "_mouse_click") as send):
            with self.assertRaises(RuntimeError):
                windows_input.checked_click((80, 41), owner=5)
            pos.return_value = (80, 41)
            hit.side_effect = [3, 9]
            with self.assertRaises(RuntimeError):
                windows_input.checked_click((80, 41), owner=5)
            send.assert_not_called()
            hit.side_effect = None
            windows_input.checked_click((80, 41), owner=5)
            send.assert_called_once()

    def test_transient_popup_waits_only_on_the_read_side(self):
        with (patch.object(ui.reader, "_checked_point", side_effect=[RuntimeError(), (15, 25)]),
              patch.object(ui, "checked_click") as click):
            self.assertEqual(ui._ready_point(Mock(), Mock(), 10), (15, 25))
            click.assert_not_called()
