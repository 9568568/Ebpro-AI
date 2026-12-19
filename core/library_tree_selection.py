"""Move just the newly assigned directory objects when a library copy overlaps its source."""
from collections import Counter
import re
import time

from . import ebpro_canvas_reader as reader
from .library_selection import _canvas_target, _copy_selection, _geometry, _move


_OBJECT_ID = re.compile(r"^([A-Za-z][A-Za-z0-9_]*_[0-9]+)(?=[\s(（]|$)")


def _object_id(name):
    match = _OBJECT_ID.match(name.strip())
    return match[1] if match else None


def _items(auto, tree, window_no):
    # 421s exposes expanded descendants as consecutive peers of their window row.
    rows = {}
    page = None
    for node, _ in auto.WalkControl(tree, includeTop=False, maxDepth=8):
        if node.ControlTypeName != "TreeItemControl":
            continue
        name = (node.Name or "").strip()
        header = reader._TREE_PAGE.fullmatch(name)
        if header or name.isdecimal():
            if page is not None:
                break
            if header and int(header["number"]) == window_no:
                page = node
        elif page is not None:
            key = _object_id(name)
            if key is None:
                continue  # Group headings have no object ID. The total is verified against the canvas.
            if key in rows:
                raise RuntimeError("无法唯一核对目录中的元件编号，请检查当前窗口。")
            rows[key] = node
    return page, rows


def _open_directory(executor, main, view, expected_count):
    import uiautomation as auto

    _canvas_target(executor, main, view)
    tree, _ = reader._window_directory(main, executor.timeout)
    page, rows = _items(auto, tree, view["window_no"])
    if page is None:
        raise RuntimeError("请在目录树中显示当前窗口，再放置重合的收藏。")
    if expected_count and not rows:
        if page.IsOffscreen:
            scroll = page.GetScrollItemPattern()
            if scroll:
                scroll.ScrollIntoView()
            if page.IsOffscreen:
                raise RuntimeError("请在目录树中展开当前窗口，再放置重合的收藏。")
        auto.Click(*reader._checked_point(main, page, x_offset=38), waitTime=.08)
        tree.SendKeys("{Right}", waitTime=.12)
        _, rows = _items(auto, tree, view["window_no"])
    if len(rows) != expected_count:
        raise RuntimeError("目录中的元件编号数量与画布不一致，无法核对重合的副本。")
    return tree, rows


def snapshot(executor, main, view, expected_count):
    _, rows = _open_directory(executor, main, view, expected_count)
    return frozenset(rows)


def _single_geometry(executor, main, view):
    selection = reader.parse_clipboard_objects(_copy_selection(executor, main, view))
    if selection["source_window"] != view["window_no"] or selection["count"] != 1:
        raise RuntimeError("元件编号与画布单选结果不一致，请检查已粘贴的控件。")
    geometry = _geometry(selection)
    if geometry.total() != 1 or any(type(v) is not int for v in next(iter(geometry))):
        raise RuntimeError("无法核对所选元件的类型和位置。")
    return next(iter(geometry))


def _pick(executor, main, view, tree, rows, key):
    import uiautomation as auto

    _canvas_target(executor, main, view)
    row = rows[key]
    if row.IsOffscreen:
        scroll = row.GetScrollItemPattern()
        if scroll:
            scroll.ScrollIntoView()
        if row.IsOffscreen:
            raise RuntimeError("目录中的目标元件未显示，无法核对副本。")
    auto.Click(*reader._checked_point(main, row, x_offset=20), waitTime=.10)
    selection = tree.GetSelectionPattern()
    if not selection or [_object_id(n.Name) for n in selection.GetSelection()] != [key]:
        raise RuntimeError("目录选中的元件编号与预期不一致。")
    return _single_geometry(executor, main, view)


def move_new(executor, main, view, before_tree, added_geometry, dx, dy):
    import uiautomation as auto
    import win32gui

    total = len(before_tree) + added_geometry.total()
    tree, rows = _open_directory(executor, main, view, total)
    if not before_tree.issubset(rows):
        raise RuntimeError("粘贴期间原有元件编号发生变化，请检查当前窗口。")
    keys = [key for key in rows if key not in before_tree]
    selected = {key: _pick(executor, main, view, tree, rows, key) for key in keys}
    if Counter(selected.values()) != added_geometry:
        raise RuntimeError("新增元件编号与画布上的控件不一致，请核对本次粘贴。")
    if not (dx or dy):
        return
    # Clicking the same row twice too soon opens its properties.
    if len(keys) == 1:
        time.sleep(win32gui.GetDoubleClickTime() / 1000 + .02)
    for key, original in selected.items():
        _, rows = _items(auto, tree, view["window_no"])
        if rows.keys() != before_tree | selected.keys():
            raise RuntimeError("移动期间元件编号发生变化，请核对已粘贴的控件。")
        if _pick(executor, main, view, tree, rows, key) != original:
            raise RuntimeError("移动前元件位置发生变化，请核对已粘贴的控件。")
        _move(executor, main, view, dx, dy)
        kind, x, y, w, h = original
        if _single_geometry(executor, main, view) != (kind, x + dx, y + dy, w, h):
            raise RuntimeError("移动后元件位置与请求不一致，请核对已粘贴的控件。")
    if len(keys) == 1:
        time.sleep(win32gui.GetDoubleClickTime() / 1000 + .02)
    _, rows = _items(auto, tree, view["window_no"])
    if rows.keys() != before_tree | selected.keys():
        raise RuntimeError("移动后元件编号发生变化，请核对已粘贴的控件。")
    for key, (kind, x, y, w, h) in selected.items():
        if _pick(executor, main, view, tree, rows, key) != (kind, x + dx, y + dy, w, h):
            raise RuntimeError("新增元件编号与移动后位置不一致，请核对已粘贴的控件。")
