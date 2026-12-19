"""Read Chinese 421s numeric and bit property sheets. No setters or implicit defaults."""
import ctypes
import time

from .canvas_changes import ChangeConflict, NON_BLOCKING_SHAPES
from .ebpro_change_editor import ChangeEditor, _selected_widget, _verify_property_point
from .ebpro_canvas_reader import _DRAW_TYPES, _editor, _object_scope

_NUMERIC = "数值的属性"
_TITLES = {23: "位状态指示灯/位状态切换开关的属性", 25: "位状态设置的属性", 29: _NUMERIC, 30: _NUMERIC}


def _get(hwnd, message=13):
    buf = ctypes.create_unicode_buffer(1024)
    result = ctypes.c_size_t()
    if message not in (13, 0x147, 0xf0):
        raise ValueError("非只读消息")
    ok = ctypes.windll.user32.SendMessageTimeoutW(
        ctypes.c_void_p(hwnd), message, len(buf) if message == 13 else 0,
        ctypes.byref(buf) if message == 13 else 0, 2, 250, ctypes.byref(result))
    if not ok or message == 13 and result.value >= len(buf)-1:
        raise ChangeConflict("属性字段超时或被截断")
    return buf.value if message == 13 else result.value


def unique(items, **criteria):
    matches = [item for item in items if all(item.get(k) == v for k, v in criteria.items())]
    if len(matches) != 1:
        raise ChangeConflict(f"属性字段缺失或不唯一 {criteria}")
    return matches[0]["hwnd"]


def guard(root, dlg, title=_NUMERIC):
    import win32gui as g
    import win32process
    d = dlg.NativeWindowHandle
    if (g.GetForegroundWindow() != d or g.GetAncestor(d, 3) != root
            or win32process.GetWindowThreadProcessId(d)[1] != win32process.GetWindowThreadProcessId(root)[1]
            or g.GetClassName(d) != "#32770" or g.GetWindowText(d) != title
            or not g.IsWindowEnabled(d) or not g.IsWindowVisible(d)):
        raise ChangeConflict("属性窗口属主、类型或前台状态不符")
    return d


def _visible_page(d):
    import win32gui as g
    import win32process
    pid = win32process.GetWindowThreadProcessId(d)[1]
    rows = []

    def visit(w, _):
        if g.IsWindowVisible(w) and win32process.GetWindowThreadProcessId(w)[1] == pid:
            rows.append(dict(hwnd=w, cls=g.GetClassName(w), cid=g.GetDlgCtrlID(w),
                             parent=g.GetParent(w), enabled=bool(g.IsWindowEnabled(w))))
        return True

    g.EnumChildWindows(d, visit, None)
    page = unique(rows, cls="#32770", parent=d, enabled=True)
    return page, [item for item in rows if g.IsChild(page, item["hwnd"])]


def _page(root, dlg, name, title=_NUMERIC):
    import win32gui as g
    d = guard(root, dlg, title)
    tab = dlg.TabItemControl(Name=name, searchDepth=3)
    if not tab.Exists(.4, .02):
        raise ChangeConflict("无法定位属性页")
    expected = "Do not change size of this dialog" if name == "安全" else name
    for _ in range(2):
        _verify_property_point(dlg, tab)
        if title == _NUMERIC:
            # Verified on the 421s numeric property sheet. The hit-test above
            # and the owned visible page below still have to agree.
            selection = tab.GetSelectionItemPattern()
            if selection is None:
                raise ChangeConflict("无法切换属性页")
            selection.Select()
            time.sleep(.22)
        else:
            tab.Click(waitTime=.18)
        for _ in range(6):
            guard(root, dlg, title)
            page, rows = _visible_page(d)
            if g.GetWindowText(page) == expected:
                return page, rows
            time.sleep(.05)
    raise ChangeConflict("属性页未切换或页签不匹配")


def _value(rows, cid, cls="Edit", **group):
    w = unique(rows, cid=cid, cls=cls, enabled=True, **group)
    if cls == "Button":
        state = _get(w, 0xf0)
        if state not in (0, 1):
            raise ChangeConflict("勾选状态不确定")
        return bool(state)
    if cls == "ComboBox" and _get(w, 0x147) > 65535:
        raise ChangeConflict("没有唯一的下拉选项")
    return _get(w)


_GROUP_TITLES = {1870: ("读取/写入", "读取"), 1871: ("通知",), 1872: ("输入无效通知",), 1873: ("写入",)}


def _address_rows(rows, group_id=None):
    """The 421s read, separate write and two notification panels reuse all field IDs."""
    import win32gui as g
    markers = [r for r in rows if r["cls"] == "Button" and r["cid"] in _GROUP_TITLES]
    if group_id is None:
        if not markers:
            return rows
        group_id = 1870
    marker = unique(markers, cid=group_id)
    if _get(marker).strip(" :：") not in _GROUP_TITLES[group_id]:
        raise ChangeConflict("地址分组标题未识别")
    page = g.GetParent(marker)
    left, top, right, bottom = g.GetWindowRect(marker)
    matches = []
    for row in rows:
        if row["cls"] == "#32770" and row["cid"] == 0 and row["parent"] == page and row["enabled"]:
            x, y, end_x, end_y = g.GetWindowRect(row["hwnd"])
            if left < x < end_x < right and top < y < end_y < bottom:
                matches.append(row)
    panel = unique(matches)
    return [r for r in rows if g.IsChild(panel, r["hwnd"])]


def _device(rows):
    import win32gui as g
    label = unique(rows, cid=2138, cls="Static")
    group = g.GetParent(label)
    device = _value(rows, 1646, "ComboBox", parent=group)
    if not device:
        raise ChangeConflict("设备字段为空")
    return label, group, device


def _echo(control):
    pattern = control.GetValuePattern()
    if pattern is None:
        raise ChangeConflict("属性值无法读取")
    return pattern.Value


def _address(rows, *, group_id=None):
    import uiautomation as auto
    rows = _address_rows(rows, group_id)
    label, group, device = _device(rows)
    caption = _get(label).strip(" :：").casefold()
    if caption in ("标签", "標籤", "tag"):
        # The Qt selector is only an echo. Never open its picker or infer a PLC type.
        panel = auto.ControlFromHandle(group)
        combo = panel.ComboBoxControl(Name=" Down", searchDepth=5)
        if not combo.Exists(.35, .02) or not combo.IsEnabled:
            raise ChangeConflict("符号选择器不可读")
        path = _echo(combo)
        if not path:
            raise ChangeConflict("符号地址为空")
        return device, None, path
    if caption != "地址":
        raise ChangeConflict("地址面板未识别")
    edit, combo = _register_controls(rows, group)
    area, offset = _echo(combo), _get(edit)
    if not area or not offset:
        raise ChangeConflict("地址字段为空")
    return device, area, offset


def _register_controls(rows, group):
    import uiautomation as auto
    import win32gui as g
    edit = unique(rows, cid=2510, cls="Edit", enabled=True)
    if g.GetParent(edit) != group:
        raise ChangeConflict("地址字段不在设备分组内")
    x, y, _, bottom = g.GetWindowRect(edit)
    hosts = []
    for row in rows:
        if row["cls"] == "Qt5QWindowIcon" and row["enabled"]:
            _, top, right, end = g.GetWindowRect(row["hwnd"])
            if abs(x-right) < 20 and top < (y+bottom)/2 < end:
                hosts.append(row)
    combo = auto.ControlFromHandle(unique(hosts)).ComboBoxControl(Name=" Down", searchDepth=4)
    if not combo.Exists(.35, .02) or not combo.IsEnabled:
        raise ChangeConflict("无法确认地址区")
    return edit, combo


def general_register_control(root, dlg, kind, identifier):
    """Locate a fresh field on a verified 421s general page without walking the whole UIA tree."""
    import uiautomation as auto
    import win32gui as g
    title = _TITLES[{"bit_lamp": 23, "bit_switch": 25, "numeric": 29}[kind]]
    if g.GetWindowText(dlg.NativeWindowHandle) != title:
        return None
    d = guard(root, dlg, title)
    page, rows = _visible_page(d)
    if g.GetWindowText(page) != "一般属性":
        return None
    rows = _address_rows(rows)
    label = unique(rows, cid=2138, cls="Static")
    group = g.GetParent(label)
    if identifier == "1646":
        control = auto.ControlFromHandle(unique(rows, cid=1646, cls="ComboBox", enabled=True, parent=group))
    else:
        if _get(label).strip(" :：") != "地址":
            return None
        edit, combo = _register_controls(rows, group)
        control = combo if identifier == " Down" else auto.ControlFromHandle(edit)
    guard(root, dlg, title)
    return control


class _Sheet:
    """Only an inventory request may keep fields from an incomplete sheet."""
    def __init__(self, root, dlg, title, partial):
        self.root, self.dlg, self.title = root, dlg, title
        self.partial = partial
        self.missing = set()

    def read(self, key, getter, *args, **kwargs):
        if not self.partial:
            return getter(*args, **kwargs)
        from comtypes import COMError
        import win32gui
        try:
            return getter(*args, **kwargs)
        except (ChangeConflict, LookupError, RuntimeError, OSError, COMError, win32gui.error):
            # A lost owner, focus or dialog is fatal even for read-only probes.
            guard(self.root, self.dlg, self.title)
            self.missing.add(key)
            return None

    def page(self, name):
        return self.read(name, _page, self.root, self.dlg, name, self.title)

    def finish(self, general, result):
        safety = self.read("安全", _safety, self.root, self.dlg, self.title)
        if safety:
            result.update(safety)
        again = general(self)
        if any(result[key] != again[key] for key in result.keys() & again.keys()):
            raise ChangeConflict("属性回读不稳定")
        if self.partial:
            result.update(again)
        guard(self.root, self.dlg, self.title)
        if self.missing:
            result["unverified_fields"] = sorted(self.missing)
        return result


def _primary(sheet, page, rows, role):
    result = {}
    description = sheet.read("description", _value, rows, 1174, parent=page)
    if description is not None:
        result["description"] = description
    address = sheet.read(role, _address, rows)
    if address:
        device, area, offset = address
        result.update(device=device, area=area, offset=offset)
        result[role] = "confirmed" if area else "display_only"
        result[role + "_address"] = f"{area}-{offset}" if area else offset
    elif sheet.partial:
        source = sheet.read("device", lambda: _device(_address_rows(rows)))
        if source:
            result["device"] = source[2]
    return result


def _general(sheet):
    tab = sheet.page("一般属性")
    if not tab:
        return {}
    page, rows = tab
    result = _primary(sheet, page, rows, "primary_read")
    enabled = sheet.read("input_enabled", _value, rows, 1206, "Button", parent=page)
    if enabled is None:
        return result
    result.update(input_enabled=enabled, primary_write="unknown" if enabled else "absent",
                  notification="unknown" if enabled else "absent")
    if enabled:
        separate = sheet.read("separate_write", _value, rows, 1205, "Button", parent=page)
        if separate is not None:
            result["separate_write"] = separate
        if separate is False and "primary_read_address" in result:
            result.update(primary_write=result["primary_read"], primary_write_address=result["primary_read_address"])
        if separate and sheet.partial:
            write = sheet.read("primary_write", _address, rows, group_id=1873)
            if write:
                device, area, offset = write
                result.update(primary_write_device=device, primary_write="confirmed" if area else "display_only",
                              primary_write_address=f"{area}-{offset}" if area else offset)
        alerts = [sheet.read("notification", _value, rows, i, "Button", parent=page) for i in (1856, 1857)]
        if any(alerts):
            result["notification"] = "present"
            if sheet.partial:
                for active, group_id, key in zip(alerts, (1871, 1872), ("notification", "invalid_notification")):
                    if active:
                        address = sheet.read(key, _address, rows, group_id=group_id)
                        if address:
                            device, area, offset = address
                            result[key + "_device"] = device
                            result[key + "_address"] = f"{area}-{offset}" if area else offset
        elif None not in alerts:
            result["notification"] = "absent"
    return result


def _format(sheet):
    tab = sheet.page("格式")
    if not tab:
        return {}
    page, rows = tab
    result = {}
    for key, cid, cls in [
        ("data_format", 1952, "ComboBox"), ("integer_digits", 1196, "Edit"), ("decimals", 1197, "Edit"),
        ("password", 1204, "Button"), ("constant", 1875, "Button"), ("dynamic", 1876, "Button"),
        ("conversion", 2899, "ComboBox"), ("alarm", 1895, "Button"),
    ]:
        value = sheet.read(key, _value, rows, cid, cls, parent=page)
        if value is not None:
            result[key] = value
    limits = result.get("constant"), result.get("dynamic")
    if limits == (True, False):
        result.update(dynamic_lower="absent", dynamic_upper="absent")
        for key, cid in (("lower", 1200), ("upper", 1203)):
            value = sheet.read(key, _value, rows, cid, parent=page)
            if value is not None:
                result[key] = value
    elif limits == (False, True):
        for role, cid in (("dynamic_lower", 1358), ("dynamic_upper", 1359)):
            value = sheet.read(role, _value, rows, cid, parent=page)
            if value:
                result[role] = "display_only"
                result[role + "_address"] = value
    elif sheet.partial:
        sheet.missing.add("limits")
    else:
        raise ChangeConflict("常数和动态限制的勾选状态冲突")
    return result


def read_numeric(root, dlg, *, partial=False):
    sheet = _Sheet(root, dlg, _NUMERIC, partial)
    result = _general(sheet)
    result.update(_format(sheet))
    return sheet.finish(_general, result)


def _safety(root, dlg, title):
    import uiautomation as auto
    page, rows = _page(root, dlg, "安全", title)
    result = {}
    host = auto.ControlFromHandle(unique(rows, cls="Qt5QWindowIcon", parent=page, enabled=True))
    lock = host.GroupControl(Name="开启/关闭", searchDepth=4).CheckBoxControl(Name="使用寄存器状态/数值", searchDepth=4)
    access = host.GroupControl(Name="用户限制", searchDepth=4).ComboBoxControl(Name="用户限制 Down", searchDepth=4)
    if not all(c.Exists(.35, .02) and c.IsEnabled for c in (lock, access)):
        raise ChangeConflict("安全状态未知")
    toggle = lock.GetTogglePattern()
    if toggle is None:
        raise ChangeConflict("安全状态未知")
    state = toggle.ToggleState
    result["safety"] = {0: "absent", 1: "present"}.get(state, "unknown")
    if state == 1:
        device, area, value = _address(rows)
        result.update(safety_device=device, safety_address=f"{area}-{value}" if area else value)
    elif any(r["cid"] == 2510 for r in rows):
        raise ChangeConflict("安全勾选与可见地址状态冲突")
    result["restriction"] = _echo(access)
    return result


def _bit_general(sheet):
    tab = sheet.page("一般属性")
    if not tab:
        return {}
    page, rows = tab
    if sheet.title == _TITLES[23]:
        if not _value(rows, 1037, "Button") or _value(rows, 1038, "Button"):
            raise ChangeConflict("位灯与切换开关模式不符")
        result = _primary(sheet, page, rows, "primary_read")
        result["primary_write"] = "absent"
    else:
        result = _primary(sheet, page, rows, "primary_write")
        action = sheet.read("action", _value, rows, 1151, "ComboBox")
        if action is not None:
            result["action"] = action
    return result


def read_bit(root, dlg, type_id, *, partial=False):
    sheet = _Sheet(root, dlg, _TITLES[type_id], partial)
    return sheet.finish(_bit_general, _bit_general(sheet))


def cancel(root, dlg, title=_NUMERIC):
    import win32gui as g
    d = guard(root, dlg, title)
    button = g.GetDlgItem(d, 2)
    if g.GetWindowText(button) != "取消" or not g.IsWindowEnabled(button):
        raise ChangeConflict("无法确认取消按钮")
    g.PostMessage(button, 0xf5, 0, 0)
    for _ in range(30):
        if not g.IsWindow(d):
            return
        time.sleep(.04)
    raise ChangeConflict("属性窗口未关闭")


def _panel_target(canvas, index, *, allow_decoration):
    if type(index) is not int or not 1 <= index <= len(canvas["widgets"]):
        raise ChangeConflict("控件序号越界")
    for v in canvas["widgets"]:
        if (any(type(v.get(k)) is not int for k in ("x", "y", "width", "height"))
                or min(v["width"], v["height"]) < 1):
            raise ChangeConflict("无法核对控件中心或遮挡关系")
    w = canvas["widgets"][index-1]
    x, y = (w[k]+w[size]//2 for k, size in (("x", "width"), ("y", "height")))
    overlap = False
    for i, v in enumerate(canvas["widgets"], 1):
        if i == index or not (v["x"] <= x < v["x"]+v["width"] and v["y"] <= y < v["y"]+v["height"]):
            continue
        if (not allow_decoration or v.get("class_name") != "CDrawObject"
                or v.get("type") not in NON_BLOCKING_SHAPES or _DRAW_TYPES.get(v.get("type_id")) != v["type"]):
            raise ChangeConflict("目标中心被遮挡或重叠")
        overlap = True
    return w, overlap


def unobstructed(canvas, index):
    # The dedicated PLC mutation paths retain their no-overlap requirement.
    return _panel_target(canvas, index, allow_decoration=False)[0]


def inspect_panel(executor, canvas, index, *, prove_selection=False, partial=False):
    import win32gui as g
    w, decorated = _panel_target(canvas, index, allow_decoration=True)
    if w["type_id"] not in _TITLES:
        raise ChangeConflict("控件族暂无可核实的属性面板")
    with _editor(executor) as (auto, main):
        editor = ChangeEditor(executor)
        view, point = editor.click_target(canvas, w, auto, main)
        if decorated or prove_selection or partial:
            # Native enumeration does not establish z-order. A single copied
            # part must prove that we selected the control and not its card.
            payload, sequence = editor.copy_selection(auto, main, view)
            _selected_widget(payload, canvas, w)
            if _object_scope(main, canvas["project"]) != canvas["scope"]:
                raise ChangeConflict("属性核对期间工程或窗口已变化")
            editor.check_selection(main, view, point, sequence)
        if g.WindowFromPoint(point) != view["hwnd"] or g.GetForegroundWindow() != view["root"]:
            raise ChangeConflict("目标中心不可见")
        dlg = executor._open_widget_dialog(main, selected_view=view["hwnd"])
        try:
            if w["type_id"] in (23, 25):
                return read_bit(view["root"], dlg, w["type_id"], partial=partial)
            result = read_numeric(view["root"], dlg, partial=partial)
            if ("input_enabled" in result or not partial) and result["input_enabled"] != (w["type_id"] == 29):
                raise ChangeConflict("输入权限与原生枚举冲突")
            return result
        finally:
            cancel(view["root"], dlg, _TITLES[w["type_id"]])
