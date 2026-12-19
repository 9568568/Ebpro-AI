"""Read the current project's ordered language fonts without editing them."""
import uiautomation as auto
import win32gui as gui
from comtypes import COMError

from . import ebpro_table_import as tables


_TITLE = "语言 & 字体"


def _fonts_in_order(grid, languages):
    rows = [row for row in grid.GetChildren() if row.ControlTypeName == "CustomControl"]
    if not languages or len(rows) != len(languages):
        return None
    fonts = []
    for index, (row, language) in enumerate(zip(rows, languages), 1):
        prefix = f"Row {index}"
        if row.Name != prefix:
            return None
        cells = {cell.Name: cell for cell in row.GetChildren() if cell.ControlTypeName == "DataItemControl"}
        values = []
        for column in (1, 2, 3):
            cell = cells.get(f"{prefix}, Column {column}")
            pattern = cell.GetValuePattern() if cell else None
            if not pattern:
                return None
            values.append(pattern.Value)
        number, name, font = values
        if number != str(index) or name != language or not isinstance(font, str) or not font.strip():
            return None
        fonts.append(font)
    return tuple(fonts)


def read_language_fonts(main, languages):
    """Return None for an unreadable table so placement can use the property dialog."""
    if not languages:
        return None
    if not gui.IsWindowEnabled(main):
        raise RuntimeError("请先处理当前工程中打开的设置窗口。")
    manager = None
    try:
        # The second line is more legible across ribbon widths than the small ampersand.
        manager = tables._open_manager(main, _TITLE, tab="工程文件", command="字体")
        grid = auto.ControlFromHandle(manager).TableControl(Name="GridControl", searchDepth=3)
        if grid.Exists(maxSearchSeconds=1, searchIntervalSeconds=.05):
            return _fonts_in_order(grid, languages)
    except (COMError, OSError, RuntimeError, LookupError):
        # Font information is optional. An editor still occupied by a modal must be
        # returned to the canvas before the caller can use the ordinary properties.
        pass
    finally:
        if manager is None and not gui.IsWindowEnabled(main):
            manager = tables._dialog(main, {_TITLE})
        if manager and gui.IsWindow(manager):
            tables._button(manager, 2, "取消")
            tables._await(lambda: True if not gui.IsWindow(manager) and gui.IsWindowEnabled(main) else None,
                          "工程语言设置尚未关闭，请核对当前编辑器。", timeout=5)
        if not gui.IsWindowEnabled(main):
            raise RuntimeError("请先处理当前工程中打开的设置窗口。")
    return None
