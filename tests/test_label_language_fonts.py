import unittest
from unittest.mock import Mock, patch

from core import label_language_fonts as fonts


def row(index, language, face):
    item = Mock(Name=f"Row {index}", ControlTypeName="CustomControl")
    cells = []
    for column, value in enumerate((str(index), language, face), 1):
        cell = Mock(Name=f"Row {index}, Column {column}", ControlTypeName="DataItemControl")
        cell.GetValuePattern.return_value.Value = value
        cells.append(cell)
    item.GetChildren.return_value = cells
    return item


class LanguageFontTests(unittest.TestCase):
    def test_requires_the_library_column_order_and_exact_language_names(self):
        grid = Mock()
        grid.GetChildren.return_value = [Mock(ControlTypeName="ScrollBarControl"),
                                         row(1, "简体", "仿宋"), row(2, "English", "Arial")]
        self.assertEqual(fonts._fonts_in_order(grid, ["简体", "English"]), ("仿宋", "Arial"))
        self.assertIsNone(fonts._fonts_in_order(grid, ["English", "简体"]))
        self.assertIsNone(fonts._fonts_in_order(grid, ["简体"]))
        grid.GetChildren.return_value = [row(1, "简体", "")]
        self.assertIsNone(fonts._fonts_in_order(grid, ["简体"]))

    def test_read_failure_closes_own_settings_and_allows_dialog_binding(self):
        with (patch.object(fonts.tables, "_open_manager", return_value=21),
              patch.object(fonts.auto, "ControlFromHandle", side_effect=RuntimeError),
              patch.object(fonts.gui, "IsWindow", side_effect=[True, False]),
              patch.object(fonts.gui, "IsWindowEnabled", return_value=True),
              patch.object(fonts.tables, "_button") as button,
              patch.object(fonts.tables, "_await", side_effect=lambda check, *a, **kw: self.assertTrue(check()))):
            self.assertIsNone(fonts.read_language_fonts(10, ["第一语言"]))
            button.assert_called_once_with(21, 2, "取消")

    def test_unrelated_modal_is_left_to_the_user(self):
        with (patch.object(fonts.tables, "_open_manager", side_effect=RuntimeError),
              patch.object(fonts.gui, "IsWindowEnabled", return_value=False),
              patch.object(fonts.tables, "_dialog", return_value=None),
              patch.object(fonts.tables, "_button") as button):
            with self.assertRaisesRegex(RuntimeError, "当前工程"):
                fonts.read_language_fonts(10, ["第一语言"])
            button.assert_not_called()
