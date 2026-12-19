"""Checked updates of a single, selected 421s control's appearance."""
import win32con as wc
import win32gui as gui

from . import style_dialog as ui
from .ebpro_change_editor import _verify_property_point
from .plc_panels import _address, _get, _TITLES, _visible_page, guard, unique
from .canvas_changes import ChangeConflict, digest


def verify_selection(widget, picked):
    """An equal rectangle alone is not proof of a PLC binding or style."""
    keys = ("type", "type_id", "class_name", "description", "device", "address", "security_device",
            "security_address", "write_device", "write_address", "mode", "label", "label_tag",
            "blob_properties", "style_guard_sha256", "style_anchors")
    if (not widget.get("address") or not widget.get("device") or not widget.get("blob_properties")
            or digest([widget.get(k) for k in keys]) != digest([picked.get(k) for k in keys])):
        raise ChangeConflict("选中控件的绑定、文字或原始外观与计划不一致。")


def _check(condition, message):
    if not condition:
        raise ChangeConflict(message)


def _page(root, dlg, title, tab, expected, timeout):
    owner = guard(root, dlg, title)

    def current():
        guard(root, dlg, title)
        panel, rows = ui._ready_page(owner, timeout)
        if gui.GetWindowText(panel) == expected:
            return panel, rows

    if found := current():
        return found
    import uiautomation as auto
    tabs = gui.FindWindowEx(owner, 0, "SysTabControl32", None)
    if tabs and not gui.FindWindowEx(owner, tabs, "SysTabControl32", None):
        field = auto.ControlFromHandle(tabs).TabItemControl(Name=tab, searchDepth=1)
    else:
        field = dlg.TabItemControl(Name=tab, searchDepth=3)
    _check(field.Exists(.5, .02), "未找到目标外观属性页。")
    _verify_property_point(dlg, field)
    ui.checked_click(ui.reader._checked_point(dlg, field), owner=owner)
    return ui._wait(timeout, current, "属性页未切换到目标外观字段。")


def _combo(owner, panel, rows, cid, expected, value):
    field = unique(rows, cls="ComboBox", cid=cid, parent=panel, enabled=True)
    _check(_get(field) == str(expected), "当前外观选项与计划原值不一致。")
    if str(value) != str(expected):
        ui._point(owner, field)
        index = ui._option(field, str(value))
        _check(ui._send(field, wc.CB_SETCURSEL, index) == index, "外观选项设置失败。")
        ui._send(panel, wc.WM_COMMAND, (wc.CBN_SELCHANGE << 16) | cid, field)
        _check(_get(field) == str(value), "外观选项回读不符。")
    return field


def _state(owner, panel, rows, which):
    field = unique(rows, cls="ComboBox", cid=1208, parent=panel, enabled=True)
    current = _get(field)
    _check(current in ("0", "1") and ui._send(field, wc.CB_GETCOUNT) == 2, "状态列表无法核实。")
    _combo(owner, panel, rows, 1208, current, which)
    page, rows = _visible_page(owner)
    _check(page == panel and _get(field) == str(which), "位控件当前状态与请求不符。")
    return rows


def _check_general(executor, root, dlg, title, picked):
    panel, rows = _page(root, dlg, title, "一般属性", "一般属性", executor.timeout)
    kind = picked["type"]
    device, area, offset = _address(rows)
    _check((device, area, offset) == executor.dialog_address(picked), "属性窗口设备或地址与计划不一致。")
    def field(cls, cid):
        return unique(rows, cls=cls, cid=cid, parent=panel)
    _check(_get(field("Edit", 1174)) == (picked.get("description") or ""), "控件描述发生变化。")
    if kind == "numeric":
        _check(_get(field("Button", 1206), wc.BM_GETCHECK) == int(picked["blob_properties"]["input_enabled"]),
               "数值读写属性不一致。")
        panel, rows = _page(root, dlg, title, "格式", "格式", executor.timeout)
        _check(_get(field("ComboBox", 1952)) == picked["blob_properties"]["data_format"],
               "数值资料格式与画布不一致。")
    else:
        is_lamp = kind == "bit_lamp"
        if is_lamp:
            _check(_get(field("Button", 1037), wc.BM_GETCHECK) == 1
                   and _get(field("Button", 1038), wc.BM_GETCHECK) == 0, "只允许修改已核实的位指示灯。")
        _check(_get(field("ComboBox", 1153 if is_lamp else 1151)) == picked["mode"], "位控件动作或模式不一致。")


def _caption(auto, dlg, panel, rows, picked, changes, state, timeout):
    owner = dlg.NativeWindowHandle
    old = picked["blob_properties"]
    if picked["type"] == "numeric":
        font, size, color = "font_family", "font_size", "font_color"
    else:
        suffix = "_state_1" if state else ""
        font, size, color = ("label_" + name + suffix for name in ("font", "size", "color"))
        if not changes.keys() & {font, size, color}:
            return
        rows = _state(owner, panel, rows, state)
        def checked(cid):
            return _get(unique(rows, cls="Button", cid=cid, parent=panel), wc.BM_GETCHECK)
        _check(checked(1272) == 1 and checked(1545) == 0, "位控件必须使用普通文字标签。")
        label = old["label_state_1"] if state else picked["label"]
        body = unique(rows, cls="RichEdit20W", cid=1283, parent=panel, enabled=True)
        _check(_get(body) == label, "该状态文字正文与计划不一致。")

    checks = []
    for key, cid in ((font, 1547), (size, 1439)):
        desired = changes.get(key, old[key])
        handle = _combo(owner, panel, rows, cid, old[key], desired)
        checks.append((handle, str(desired)))
    if color in changes and changes[color] != old[color].upper():
        ui._color(auto, dlg, ui._swatch(rows, "color"), old[color], changes[color], timeout)
    _check(all(_get(h) == v for h, v in checks), "控件字体或字号回读与请求不一致。")


def _picture(auto, dlg, panel, rows, picked, changes, timeout):
    owner = dlg.NativeWindowHandle
    for state, key in enumerate(("picture_color", "picture_color_state_1")):
        if key not in changes:
            continue
        rows = _state(owner, panel, rows, state)
        def field(cls, cid):
            return unique(rows, cls=cls, cid=cid, parent=panel)
        def standard():
            return (_get(field("Button", 1269), wc.BM_GETCHECK) == 1
                    and _get(field("Button", 1268), wc.BM_GETCHECK) == 0
                    and _get(field("Static", 1616)) == "Lamp - Standard"
                    and _get(field("Static", 1625)) == "SYSTEM")
        ui._wait(.55, standard, "位灯图片与已标定的系统标准灯不一致。")
        old = picked["blob_properties"][key]
        swatch = ui._swatch(rows, "picture_color")
        if changes[key] == "default":
            if old != "default":
                _reset_lamp(auto, dlg, swatch, timeout)
        elif old.upper() != changes[key]:
            ui._color(auto, dlg, swatch, "#80DDFF" if old == "default" else old, changes[key], timeout)


# The built-in standard lamp stores an explicit RGB override when the same
# color is entered via Custom. Only the first preset clears the override.
_PRESETS = ((0xFFDD80, 0xB8E673, 0x9980FF, 0x80B3FF, 0x80F4FF, 0xFFFFFF),
            (0xEFAE00, 0x7BCC00, 0x2F00ED, 0x0066FB, 0x00E8FF, 0x8C8C8C))


def _preset_point(menu, bounds):
    step = (bounds.right - bounds.left) / 6
    _check(step >= 12 and bounds.bottom - bounds.top >= step * 2, "位灯颜色预设区域尺寸不符。")
    dc = gui.GetDC(0)
    try:
        for y, row in enumerate(_PRESETS):
            for x, color in enumerate(row):
                point = (round(bounds.left + (x + .5) * step), round(bounds.top + (y + .5) * step))
                hit = gui.WindowFromPoint(point)
                if not hit or gui.GetAncestor(hit, wc.GA_ROOT) != menu or gui.GetPixel(dc, *point) != color:
                    return None
                if not x and not y:
                    first = point
        return first
    finally:
        gui.ReleaseDC(0, dc)


def _reset_lamp(auto, dlg, swatch, timeout):
    owner = dlg.NativeWindowHandle
    ui.checked_click(ui._point(owner, swatch), owner=owner)
    menu, more = ui._wait(timeout, lambda: ui.reader._window_menu(auto, dlg, "更多颜色..."),
                          "未能核对位灯调色板。")
    items = auto.ControlFromHandle(menu).GetChildren()
    _check(len(items) == 2 and items[0].ControlTypeName == "MenuItemControl" and not items[0].Name
           and items[1].Name == more.Name, "位灯调色板结构不符。")
    ui._ready_point(dlg, more, menu)
    pt = ui._wait(.5, lambda: _preset_point(menu, items[0].BoundingRectangle), "位灯预设色板被遮挡或颜色不符。")
    _check(gui.GetForegroundWindow() in (menu, owner), "色板失去焦点。")
    ui.checked_click(pt, owner=menu, foreground=(owner, menu))
    ui._wait(timeout, lambda: not gui.IsWindowVisible(menu) and gui.GetForegroundWindow() == owner,
             "位灯颜色预设未能确认。")


def write(executor, main, dlg, picked, changes):
    import uiautomation as auto
    from .ebpro_native_bridge import can_use_native_bridge

    root = main.NativeWindowHandle
    title = _TITLES[picked["type_id"]]
    owner = dlg.NativeWindowHandle
    _check(can_use_native_bridge(main, executor.ebpro_executable), "未核验的编辑器版本不能修改此控件外观。")
    _check_general(executor, root, dlg, title, picked)
    if any(k.startswith("picture_") for k in changes):
        panel, rows = _page(root, dlg, title, "图片", "图片", executor.timeout)
        _picture(auto, dlg, panel, rows, picked, changes, executor.timeout)
    if any(not k.startswith("picture_") for k in changes):
        numeric = picked["type"] == "numeric"
        panel, rows = _page(root, dlg, title, "字体" if numeric else "标签", "文字标签", executor.timeout)
        for state in range(1 if numeric else 2):
            _caption(auto, dlg, panel, rows, picked, changes, state, executor.timeout)
    guard(root, dlg, title)
    ui._confirm(owner, executor.timeout)
