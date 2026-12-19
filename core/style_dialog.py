"""Operate on a verified 421s property sheet, without replacing the object."""
import time

import win32con as wc
import win32gui as gui

from . import ebpro_canvas_reader as reader
from .canvas_changes import ChangeConflict
from .plc_panels import _get, _visible_page, guard, unique
from .static_text_changes import _COMBOS, _FLAGS
from .windows_input import checked_click


_TITLES = {"text": "文字/批注的属性", "rectangle": "矩形元件属性", "line": "线元件属性"}
_LABELS = {"color": 1988, "fill_color": 1321, "border_color": -1, "line_color": -1, "picture_color": 2797}


def _wait(timeout, probe, reason):
    end = time.monotonic() + timeout
    while True:
        value = probe()
        if value:
            return value
        if time.monotonic() >= end:
            raise ChangeConflict(reason)
        time.sleep(.008)


def _send(hwnd, message, wp=0, lp=0):
    return gui.SendMessageTimeout(hwnd, message, wp, lp, wc.SMTO_ABORTIFHUNG | wc.SMTO_BLOCK, 500)[1]


def _ready_page(hwnd, timeout):
    # A newly opened MFC dialog can be visible before its first sheet is.
    # Retry only this read. Never replay a click or select an ambiguous page.
    def probe():
        try:
            return _visible_page(hwnd)
        except ChangeConflict:
            return None
    return _wait(min(timeout, .6), probe, "无法唯一核对当前可见属性页。")


def _ready_point(dialog, control, owner):
    """UIA can expose an item before its popup occupies the screen."""
    def probe():
        try:
            return reader._checked_point(dialog, control, owner=owner)
        except RuntimeError:
            return None
    return _wait(.45, probe, "属性字段不在前台或被遮挡，已停止点击。")


def _point(owner, hwnd):
    """Only hit a visible, enabled control of the foreground modal window."""
    l, t, r, b = gui.GetWindowRect(hwnd)
    point = (l + r) // 2, (t + b) // 2
    hit = gui.WindowFromPoint(point)
    # MFC's transparent group box can be first in the property page's Z
    # order. Only allow that specific sibling, never a different dialog.
    parent = gui.GetParent(hwnd)
    if gui.GetClassName(hwnd) == "Qt5QWindowIcon":
        parent = gui.GetParent(parent)
    group = (hit and gui.GetClassName(hit) == "Button" and gui.GetParent(hit) == parent
             and gui.GetWindowLong(hit, wc.GWL_STYLE) & 15 == wc.BS_GROUPBOX)
    if (not hit or gui.GetForegroundWindow() != owner or not gui.IsWindowEnabled(hwnd)
            or not gui.IsWindowVisible(hwnd) or gui.GetAncestor(hwnd, wc.GA_ROOT) != owner
            or (hit != hwnd and not gui.IsChild(hwnd, hit) and not group)):
        raise ChangeConflict("目标属性控件不可见或被遮挡，已停止操作。")
    return point


def _confirm(hwnd, timeout):
    button = gui.GetDlgItem(hwnd, 1)
    if gui.GetClassName(button) != "Button" or _get(button) not in ("确定", "OK"):
        raise ChangeConflict("属性窗口的确定按钮与已验证界面不一致。")
    _point(hwnd, button)
    gui.PostMessage(button, wc.BM_CLICK, 0, 0)
    _wait(timeout, lambda: not gui.IsWindow(hwnd) or not gui.IsWindowVisible(hwnd),
          "属性窗口尚未关闭，请核对编辑器提示。")


def _swatch(rows, key):
    # The Qt picker HWND and the containing Static ID both change on reopen.
    labels = [r["hwnd"] for r in rows if r["cls"] == "Static" and r["cid"] == _LABELS[key]
              and _get(r["hwnd"]).strip(" :：") == "颜色"]
    if len(labels) != 1:
        raise ChangeConflict("无法唯一定位颜色字段。")
    _, top, right, bottom = gui.GetWindowRect(labels[0])
    matches = []
    for row in rows:
        if row["cls"] == "Qt5QWindowIcon" and row["enabled"]:
            l, t, _, b = gui.GetWindowRect(row["hwnd"])
            if l >= right and t <= (top + bottom) // 2 < b:
                matches.append(row["hwnd"])
    if len(matches) != 1:
        raise ChangeConflict("颜色字段对应的色块不可用或不唯一。")
    return matches[0]


def _color(auto, dlg, swatch, old, desired, timeout):
    owner = dlg.NativeWindowHandle
    checked_click(_point(owner, swatch), owner=owner)
    menu, item = _wait(timeout, lambda: reader._window_menu(auto, dlg, "更多颜色..."), "无法核对颜色菜单。")
    checked_click(_ready_point(dlg, item, menu),
                  owner=menu, foreground=(owner, menu))
    colors = _wait(timeout, lambda: reader._owned_colors(auto, dlg), "无法核对颜色窗口归属。")
    hwnd = colors.NativeWindowHandle
    _wait(timeout, lambda: gui.GetForegroundWindow() == hwnd, "颜色窗口未就绪。")

    def custom():
        if gui.GetForegroundWindow() != hwnd:
            return None
        _, rows = _ready_page(hwnd, timeout)
        panes = [w["hwnd"] for w in rows if w["cls"] == "#32770" and _get(w["hwnd"]) == "Custom"]
        if len(panes) != 1:
            return None
        return [unique(rows, parent=panes[0], cls="Edit", cid=int(cid), enabled=True)
                for cid in reader._COLOR_CHANNELS]

    channels = custom()
    if not channels:
        tab = colors.TabControl(AutomationId="12320").TabItemControl(Name="Custom")
        if not tab.Exists(timeout, .025):
            raise ChangeConflict("未找到 Custom 颜色页。")
        checked_click(_ready_point(colors, tab, hwnd), owner=hwnd)
        channels = _wait(timeout, custom, "颜色输入框不可用。")
    if [_get(c) for c in channels] != list(map(str, bytes.fromhex(old[1:]))):
        raise ChangeConflict("色块原值与选中控件不一致。")
    for channel, value in zip(channels, bytes.fromhex(desired[1:]), strict=True):
        _point(hwnd, channel)
        _send(channel, wc.WM_SETTEXT, 0, str(value))
    if [_get(c) for c in channels] != list(map(str, bytes.fromhex(desired[1:]))):
        raise ChangeConflict("颜色输入回读与请求不一致。")
    _confirm(hwnd, timeout)
    _wait(timeout, lambda: gui.GetForegroundWindow() == owner, "修改颜色后属性窗口未恢复。")


def _option(hwnd, value):
    # CB_FINDSTRINGEXACT wraps. A second search starting after the match
    # must return that very index, otherwise the display name is ambiguous.
    index = _send(hwnd, wc.CB_FINDSTRINGEXACT, -1, value)
    if (not 0 <= index < _send(hwnd, wc.CB_GETCOUNT)
            or _send(hwnd, wc.CB_FINDSTRINGEXACT, index, value) != index):
        raise ChangeConflict("下拉框没有唯一匹配的外观选项。")
    return index


def try_write(executor, main, dlg, picked, requested):
    """False means unsupported before any writes. Never replay a partial edit."""
    from .ebpro_native_bridge import can_use_native_bridge
    import uiautomation as auto

    kind = picked["type"]
    old = picked.get("blob_properties") or {}
    if (not requested.keys() <= old.keys() or not can_use_native_bridge(main, executor.ebpro_executable)
            or dlg.Name != _TITLES[kind]):
        return False
    root = main.NativeWindowHandle
    window = guard(root, dlg, _TITLES[kind])
    panel, rows = _ready_page(window, executor.timeout)
    if gui.GetWindowText(panel).strip() != ("文字标签" if kind == "text" else "形状"):
        return False

    def field(cls, cid):
        return unique(rows, cls=cls, cid=int(cid), parent=panel)

    if kind == "text":
        if any(_get(field("Button", cid), wc.BM_GETCHECK) for cid in (1545, 1552)):
            raise ChangeConflict("引用文字库或字符串表的控件不能按普通文字修改。")
        if _get(field("RichEdit20W", 1283)).replace("\r\n", "\n") != picked["label"].replace("\r\n", "\n"):
            raise ChangeConflict("属性窗口的文字正文与目标不一致。")
    elif kind == "rectangle" and _get(field("Button", 1217), wc.BM_GETCHECK) != int(old["filled"]):
        raise ChangeConflict("矩形填充状态不一致。")
    combos = {k: field("ComboBox", v[0]) for k, v in _COMBOS.items() if k in requested}
    checks = {k: field("Button", v) for k, v in _FLAGS.items() if k in requested}
    swatches = {k: _swatch(rows, k) for k in _LABELS if k in requested}
    if set(combos) | set(checks) | set(swatches) != requested.keys():
        return False
    for k, h in combos.items():
        if _get(h) != str(old[k]):
            raise ChangeConflict("当前外观选项与原值不一致。")
        value = str(requested[k])
        if value != str(old[k]):
            _point(window, h)
            index = _option(h, value)
            if _send(h, wc.CB_SETCURSEL, index) != index:
                raise ChangeConflict("未能选择外观选项。")
            _send(panel, wc.WM_COMMAND, (wc.CBN_SELCHANGE << 16) | gui.GetDlgCtrlID(h), h)
    for k, h in checks.items():
        if _get(h, wc.BM_GETCHECK) != int(old[k]):
            raise ChangeConflict("文字样式复选框原值不一致。")
        if old[k] != requested[k]:
            _point(window, h)
            _send(h, wc.BM_CLICK)
    for key, swatch in swatches.items():
        if old[key].upper() != requested[key]:
            _color(auto, dlg, swatch, old[key], requested[key], executor.timeout)
    guard(root, dlg, _TITLES[kind])
    if (any(_get(h) != str(requested[k]) for k, h in combos.items())
            or any(_get(h, wc.BM_GETCHECK) != int(requested[k]) for k, h in checks.items())):
        raise ChangeConflict("属性窗口的样式回读与请求不一致。")
    _confirm(window, executor.timeout)
    return True
