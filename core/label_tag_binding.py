"""Resolve the editor's label picker, including ambiguous formatted captions."""
from pathlib import Path
from tempfile import TemporaryDirectory

import uiautomation as auto
import win32con
import win32gui as gui

from . import ebpro_table_import as tables
from .ebpro_label_library import _cancel_manager, _read_manager
from .editor_windows import get_related_window


SEPARATOR = " : "


def _owned(owner, title):
    found = tables._windows(lambda h: get_related_window(h, win32con.GW_OWNER) == owner
                            and gui.GetClassName(h) == "#32770" and gui.GetWindowText(h) == title)
    return found[0] if len(found) == 1 else None


def _catalog(executor, dlg, *, load=False):
    root = gui.GetAncestor(dlg.NativeWindowHandle, win32con.GA_ROOTOWNER)
    scope = root, gui.GetWindowText(root)
    saved = getattr(executor._thread_state, "label_catalog", None)
    if saved and saved[0] == scope:
        return saved[1]
    if not load:
        return None
    button = executor._require_control(dlg.ButtonControl(AutomationId="1549"), "文字库按钮")
    button.Click(simulateMove=False)
    manager = tables._await(lambda: _owned(dlg.NativeWindowHandle, "文字库"), "未能从控件属性打开文字标签库。")
    try:
        with TemporaryDirectory(prefix="maii-labels-") as temp:
            _, entries = _read_manager(root, manager, Path(temp) / "labels.xlsx")
    finally:
        if gui.IsWindow(manager):
            _cancel_manager(root, manager)
    labels = {}
    for entry in entries:
        name = entry["name"]
        for state in entry["states"]:
            for text in state:
                labels.setdefault(name + SEPARATOR + text, set()).add(name)
    executor._thread_state.label_catalog = scope, labels
    return labels


def _candidate(display, tag):
    return isinstance(display, str) and (display == tag or display.startswith(tag + SEPARATOR))


def _ambiguous(display):
    first = display.find(SEPARATOR)
    return first >= 0 and display.find(SEPARATOR, first + 1) >= 0


def _matches(display, tag, catalog):
    if not _candidate(display, tag):
        return False
    if not _ambiguous(display) and SEPARATOR not in tag:
        return True
    owners = catalog.get(display, set())
    if len(owners) != 1:
        raise ValueError(f"选择窗口中的文字标签 {tag!r} 无法按名称和正文唯一识别，请在编辑器中核对。")
    return tag in owners


def verify(executor, dlg, display, tag):
    catalog = (_catalog(executor, dlg, load=True) if _candidate(display, tag)
               and (_ambiguous(display) or SEPARATOR in tag) else None)
    if not _matches(display, tag, catalog):
        raise ValueError(f"属性窗口中的文字标签与 {tag!r} 不一致，请核对当前控件。")


def pick(executor, dlg, combo, tag):
    def open_choices():
        # The combo only echoes the existing choice. Its centre opens the real list.
        combo.Click(simulateMove=False)
        hwnd = tables._await(lambda: _owned(dlg.NativeWindowHandle, "设置窗口"),
                             "未找到当前控件的文字标签选择窗口。", timeout=executor.timeout)
        picker = auto.ControlFromHandle(hwnd)
        listing = executor._require_control(picker.ListControl(), "文字标签列表")
        rows = [(row.Name, row) for row in listing.GetChildren() if row.ControlTypeName == "ListItemControl"]
        return picker, [(name, row) for name, row in rows if _candidate(name, tag)]

    picker, candidates = open_choices()
    catalog = None
    if candidates and (SEPARATOR in tag or any(_ambiguous(name) for name, _ in candidates)):
        catalog = _catalog(executor, dlg)
        if catalog is None:
            picker.SendKeys("{Esc}", waitTime=.1)
            if not picker.Disappears(maxSearchSeconds=executor.timeout, searchIntervalSeconds=.05):
                raise ValueError("未能返回控件属性以核对文字标签的完整名称。")
            catalog = _catalog(executor, dlg, load=True)
            picker, candidates = open_choices()
    matches = [row for name, row in candidates if _matches(name, tag, catalog)]
    if len(matches) != 1:
        raise ValueError(f"当前工程中未找到唯一的文字标签 {tag!r}，请核对文字标签库。")
    row, = matches
    if row.IsOffscreen:
        scroll = row.GetScrollItemPattern()
        if not scroll:
            raise ValueError(f"无法显示文字标签 {tag!r}，请在选择窗口中核对。")
        scroll.ScrollIntoView()
    row.Click(simulateMove=False)
    if not picker.Disappears(maxSearchSeconds=executor.timeout, searchIntervalSeconds=.05):
        raise ValueError(f"未能选定文字标签 {tag!r}，请核对保留的选择窗口。")
