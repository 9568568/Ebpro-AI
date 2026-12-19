"""Safety checks for the short 421s property-sheet path, without a live desktop."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core import drawing_changes, static_text_changes, style_dialog as ui
from core.canvas_changes import ChangeConflict


class StyleDialogTests(unittest.TestCase):
    def test_selector_only_accepts_one_exact_option(self):
        with patch.object(ui, "_send", side_effect=[2, 4, 2]):
            self.assertEqual(ui._option(100, "18"), 2)
        for answers in ([-1], [4, 4], [2, 4, 3]):
            with (self.subTest(answers=answers), patch.object(ui, "_send", side_effect=answers),
                  self.assertRaises(ChangeConflict)):
                ui._option(100, "18")

    def test_color_row_selects_one_enabled_dynamic_picker(self):
        rows = [dict(cls="Static", cid=1988, hwnd=1),
                dict(cls="Qt5QWindowIcon", hwnd=2, enabled=True),
                dict(cls="Qt5QWindowIcon", hwnd=3, enabled=True)]
        rects = {1: (5, 20, 35, 40), 2: (40, 17, 90, 45), 3: (40, 46, 90, 64)}
        with (patch.object(ui, "_get", return_value="颜色 :"),
              patch.object(ui.gui, "GetWindowRect", side_effect=rects.get)):
            self.assertEqual(ui._swatch(rows, "color"), 2)
            rects[3] = rects[2]
            with self.assertRaises(ChangeConflict):
                ui._swatch(rows, "color")
            rows[1]["enabled"] = rows[2]["enabled"] = False
            with self.assertRaises(ChangeConflict):
                ui._swatch(rows, "color")

    def test_reject_wrong_dialog_and_cross_page_group(self):
        mock = Mock()
        mock.GetWindowRect.return_value = (10, 12, 30, 22)
        mock.GetForegroundWindow.return_value = mock.GetAncestor.return_value = 1
        mock.WindowFromPoint.return_value = 6
        mock.GetClassName.side_effect = {4: "Qt5QWindowIcon", 6: "Button"}.get
        mock.GetWindowLong.return_value = ui.wc.BS_GROUPBOX
        mock.IsChild.return_value = False
        parents = {4: 3, 3: 2, 6: 2}
        mock.GetParent.side_effect = parents.get
        with patch.object(ui, "gui", mock):
            self.assertEqual(ui._point(1, 4), (20, 17))
            parents[6] = 7
            with self.assertRaises(ChangeConflict):
                ui._point(1, 4)
            parents[6] = 2
            mock.GetForegroundWindow.return_value = 7
            with self.assertRaises(ChangeConflict):
                ui._point(1, 4)

    def test_style_guard_precedes_every_possible_write(self):
        picked = dict(type="text", label="TempPV", blob_properties={"font_size": 16})
        dlg = SimpleNamespace(Name="文字/批注的属性")
        rows = [dict(cls="Button", cid=i, parent=5, hwnd=i) for i in (1545, 1552)]
        with (patch("core.ebpro_native_bridge.can_use_native_bridge", return_value=True) as build,
              patch.object(ui, "_visible_page", return_value=(5, rows)),
              patch.object(ui, "guard", return_value=3),
              patch.object(ui.gui, "GetWindowText", return_value="文字标签"),
              patch.object(ui, "_get", return_value=1),
              patch.object(ui, "_send") as send, patch.object(ui, "_confirm") as confirm):
            with self.assertRaisesRegex(ChangeConflict, "文字库"):
                ui.try_write(Mock(timeout=1), Mock(), dlg, picked, {"font_size": 18})
            build.return_value = False
            self.assertFalse(ui.try_write(Mock(), Mock(), dlg, picked, {"font_size": 18}))
            send.assert_not_called()
            confirm.assert_not_called()

    def test_drawing_aliases_and_unsupported_requests(self):
        original = {"type": "rectangle", "blob_properties": {
            "filled": True, "fill_color": "#123abc", "border_color": "#112233"}}
        def normalize(values):
            return drawing_changes.normalize({"properties": {"形状": values}}, original)
        normalized = normalize({"填充色": "#aabbcc", "边框色": "#abc123"})
        self.assertEqual(drawing_changes.style(normalized), {"fill_color": "#AABBCC", "border_color": "#ABC123"})
        for values in ({"线条颜色": "#ABC123"}, {"填充色": "blue"}, {"填充色": "#112233", "fill_color": "#334455"}):
            with self.assertRaises(ValueError):
                normalize(values)
        original["blob_properties"]["filled"] = False
        with self.assertRaisesRegex(ValueError, "填充"):
            normalize({"fill_color": "#223344"})
        original["blob_properties"] = {}
        with self.assertRaisesRegex(ValueError, "原始"):
            normalize({"border_color": "#223344"})

    def test_native_text_flags_require_strict_booleans(self):
        for name in ("italic", "underline", "斜体", "下划线", "1780", "1781"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                static_text_changes.normalize({"properties": {"文字/批注": {name: 1}}}, {})
