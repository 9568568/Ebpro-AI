"""Project device identity comes from the current editor, never the request hint."""
from .external_plc_blob import (
    _project_devices, _S7_LAMP_DRIVER, _H3U_LAMP_DRIVER, _MODBUS_DRIVER,
    _BECKHOFF_DRIVER, _CODESYS_V3, _OMRON_NJ_NX,
)

# Confirmed using a single settings tree and the matching selection header.
# Identification does not grant permission to create or rebind a widget.
_SIGNATURES = {
    bytes.fromhex("560200"): "h5u", bytes.fromhex("690000"): "fx3u",
    bytes.fromhex("7a0000"): "q", bytes.fromhex("170000"): "dvp",
    bytes.fromhex("420000"): "xc", bytes.fromhex("500200"): "xd",
    _S7_LAMP_DRIVER: "s7", _H3U_LAMP_DRIVER: "h3u", _MODBUS_DRIVER: "modbus_tcp",
    _BECKHOFF_DRIVER: "twincat", _CODESYS_V3: "codesys", _OMRON_NJ_NX: "omron",
}


def project_devices(raw, count):
    """Read a complete 421s selection header. None means unavailable, not empty."""
    from .clipboard_translation import _CLASSES
    if (not isinstance(raw, bytes) or len(raw) < 96 or raw[:2] != b"\xff\xff"
            or raw[8:10] != b"\xff\xff" or not count):
        return None
    marker = min((i for c in _CLASSES.values() if (i := raw.find(c, 86)) >= 0), default=-1)
    entries = _project_devices(raw, marker, selection=True)
    if (not entries or entries[0] not in ((b"Local HMI", b"\xff\0\0"), ("本机 触摸屏".encode(), b"\xff\0\0"))
            or int.from_bytes(raw[marker-2:marker], "little") != count
            or int.from_bytes(raw[6:8], "little") not in {1, count}):
        return None
    result = {}
    names = set()
    for index, (key, signature) in enumerate(entries):
        try:
            name = key.decode("utf8")
        except UnicodeError:
            return None
        if not name or name.strip() != name or not name.isprintable() or name.casefold() in names:
            return None
        names.add(name.casefold())
        if index:
            result[name] = dict(driver=_SIGNATURES.get(signature, "unknown"), signature=signature.hex())
    return result


# Match the editor's driver column exactly. An alias or a shared prefix such
# as S7-1200 cannot distinguish absolute from symbolic addressing.
_DRIVERS = {
    "inovance h5u series (ethernet)": "h5u",
    "mitsubishi fx3u (ethernet)": "fx3u",
    "mitsubishi qj71e71 (ethernet)": "q",
    "delta dvp": "dvp",
    "xinje xc series": "xc",
    "xinje mtx xd/xl series": "xd",
    "beckhoff twincat plc - free tag names (ethernet)": "twincat",
    "siemens s7-1200/s7-1500 (absolute addressing) (ethernet)": "s7",
    "siemens s7-1200/s7-1500 (absolute addressing)(ethernet)": "s7",
    "inovance h3u series (ethernet)": "h3u",
    "modbus tcp/ip": "modbus_tcp",
    "codesys v3 (ethernet)": "codesys",
    "beckhoff twincat plc (ethernet) - free tag names": "twincat",
    "omron ethernet/ip (nj/nx series)": "omron",
}


def _grid_devices(headers, rows):
    keys = {"设备名称": "name", "名称": "name", "device name": "name", "name": "name",
            "设备类型": "driver", "plc 类型": "driver", "device type": "driver",
            "plc type": "driver", "驱动": "driver", "driver": "driver",
            "ip address": "endpoint", "ip 地址": "endpoint", "站号": "station",
            "station no.": "station"}
    columns = [keys.get(k.strip().casefold()) for k in headers]
    used = [k for k in columns if k]
    if len(used) != len(set(used)) or not {"name", "driver"} <= set(used):
        return None
    result, seen = {}, set()
    for row in rows:
        if len(row) != len(columns):
            return None
        if row[columns.index("name")] != row[columns.index("name")].strip():
            return None
        fields = {k: v.strip() for k, v in zip(columns, row) if k and v.strip()}
        name = fields.pop("name", "")
        if not name or not name.isprintable() or name.casefold() in seen:
            return None
        seen.add(name.casefold())
        if name.casefold() in {"local hmi", "本机 触摸屏"}:
            continue
        if not fields.get("driver"):
            return None
        fields["driver"] = _DRIVERS.get(fields["driver"].casefold(), "unknown")
        # A seven-column list may show N/A for an Ethernet device. It
        # supplies no station evidence and must not override a declaration.
        if fields.get("station") in {"N/A", "-"}:
            fields.pop("station")
        result[name] = fields
    return result


_TREE_HEADERS = ["", "名称", "位置", "设备类型", "界面", "通讯协议", "站号"]


def _tree_devices(headers, cells):
    """Qt enumerates cells, not rows. Establish the stride from the headers."""
    width = len(headers)
    if (not 4 <= width <= len(_TREE_HEADERS) or headers != _TREE_HEADERS[:width]
            or not width <= len(cells) <= 128 * width or len(cells) % width):
        return None
    rows = [cells[i:i+width] for i in range(0, len(cells), width)]
    if (rows[0][1] not in ("Local HMI", "本机 触摸屏")
            or any(r[2] != "本机" for r in rows)
            or any(r[1].casefold() in ("local hmi", "本机 触摸屏") for r in rows[1:])):
        return None
    return _grid_devices(headers, rows)


def _read_tree(tree):
    headers, cells = [], []
    for child in tree.GetChildren():
        if child.ControlTypeName in ("HeaderControl", "HeaderItemControl") and not cells:
            headers.append((child.Name, bool(child.IsOffscreen)))
        elif child.ControlTypeName == "TreeItemControl":
            cells.append((child.Name, bool(child.IsOffscreen)))
        else:
            return None
    names = [name for name, _ in headers]
    if names != _TREE_HEADERS[:len(names)] or not cells:
        return None
    visible = sum(not hidden for _, hidden in headers)
    if visible != len(headers):
        # On a narrow dialog 421s can expose seven headers but materialize
        # only the visible cells. Never collapse a missing identity column
        # or a vertically clipped row into its neighbour.
        if (names != _TREE_HEADERS or visible < 4
                or any(hidden != (i >= visible) for i, (_, hidden) in enumerate(headers))):
            return None
        if any(hidden for _, hidden in cells):
            if (len(cells) % len(headers)
                    or any(hidden != headers[i % len(headers)][1] for i, (_, hidden) in enumerate(cells))):
                return None
            cells = [cell for cell in cells if not cell[1]]
    if any(hidden for _, hidden in cells):
        return None
    return _tree_devices(names[:visible], [value for value, _ in cells])


class DeviceListUnavailable(ValueError):
    """The device list could not be read. Never use request data as a substitute."""


def _read_grid(control):
    from comtypes import COMError
    try:
        grid = control.GetGridPattern()
        headers = [c.Name for c in control.GetTablePattern().GetColumnHeaders()]
        total = grid.RowCount
        if not 1 <= total <= 128 or grid.ColumnCount != len(headers) or not 2 <= len(headers) <= 32:
            return None
        rows = [[grid.GetItem(i, j).Name for j in range(len(headers))] for i in range(total)]
        return _grid_devices(headers, rows) if grid.RowCount == total else None
    except (COMError, AttributeError, LookupError, OSError):
        return None


def _device_table(auto, dlg):
    # Other tabs may own unrelated lists. Only an unambiguous device table
    # with its own validated column schema is evidence for this project.
    matches = []
    for control, depth in auto.WalkControl(dlg, maxDepth=10):
        kind = control.ControlTypeName
        if kind == "TreeControl":
            read = _read_tree
        elif depth <= 5 and kind in ("DataGridControl", "TableControl", "ListControl"):
            read = _read_grid
        else:
            continue
        if control.IsEnabled and not control.IsOffscreen:
            result = read(control)
            if result is not None:
                matches.append(result)
    if len(matches) > 1:
        raise DeviceListUnavailable("系统参数中有多个可识别的设备列表，无法唯一核实驱动。")
    return matches[0] if matches else None


def settings_devices(executor):
    """Read the active project's bounded device list, then cancel the owned dialog."""
    from .ebpro_change_editor import system_parameters
    from .ebpro_canvas_reader import _editor, _poll
    with _editor(executor) as (auto, main), system_parameters(
            auto, main, executor.timeout, device_lookup=executor) as dlg:
        if dlg is None:
            raise DeviceListUnavailable("未定位到系统参数设置入口。请展开编辑器的常用功能区并保持窗口可见。")
        tabs = [t for t, _ in auto.WalkControl(dlg, maxDepth=5)
                if t.ControlTypeName == "TabItemControl" and t.Name in ("设备", "设备列表", "Device", "Device List")
                and t.IsEnabled and not t.IsOffscreen]
        if len(tabs) != 1:
            raise DeviceListUnavailable("系统参数中未找到唯一可见的设备页签。请确认编辑器版本和界面语言。")
        tab = tabs[0].GetSelectionItemPattern()
        if not tab.IsSelected:
            tab.Select()
        # Switching tabs can complete before the Qt tree realizes its rows.
        # Wait for the first complete read, then require an independent match.
        def read():
            return _device_table(auto, dlg) if tab.IsSelected else None
        # Qt may expose the local HMI row before it has populated the PLCs.
        result = _poll(min(executor.timeout, 1.0), lambda: read() or None)
        if result is None:
            result = read()
        if result is None:
            raise DeviceListUnavailable("系统参数的设备列表不完整或列结构无法识别。请将列表滚动到左上角，"
                                        "确认本机、名称、位置和设备类型列可见且设备没有重名。")
        if result != read():
            raise DeviceListUnavailable("系统参数的设备列表在两次读取间发生变化，请等待列表稳定后重新预检。")
        return result


def check_xd_targets(devices, names):
    """A complete header can disprove an identity even if settings are readable."""
    if devices is None:
        return
    for name in names:
        if name not in devices:
            raise ValueError("画布设备表中没有该设备，请核对工程中的设备名称和大小写。")
        if devices[name].get("driver") not in (None, "unknown", "xd"):
            raise ValueError("画布设备驱动与信捷 XD/XL 不一致，请重新核对工程。")


def xd_settings(executor, header, names):
    """Only the exact MTX driver column may resolve these otherwise ambiguous addresses."""
    check_xd_targets(header, names)
    try:
        settings = settings_devices(executor)
    except DeviceListUnavailable as exc:
        reason = "画布设备表不可用" if header is None else "画布设备签名未知"
        raise ValueError(f"未能核实目标 PLC 驱动。{reason}。{exc}") from None
    if settings is None:
        raise ValueError("未能核实目标 PLC 驱动，请确认系统参数设置中的设备列表完整可见。")
    for name in names:
        if name not in settings:
            raise ValueError("系统参数中没有同名设备，请核对工程中的设备名称和大小写。")
        if settings[name].get("driver") != "xd":
            raise ValueError("系统参数未确认同名设备为 XINJE MTX XD/XL Series，禁止推断扩展 I/O 或保持区。")
    return settings
