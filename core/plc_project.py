"""Resolve imported rows against an editor-owned device table before making any changes."""
from collections import defaultdict
from copy import deepcopy
import re

from .plc_address import decode, s7_typed_register, vendor_register
from .plc_driver_registry import driver_key, rule_for
from .plc_registers import h3u_register
from .plc_symbolic import is_symbolic_address
from .plc_tags import station_number


def _resolve_address(point, driver, info):
    raw = point["original_address"]
    words = point["width"]
    rule = rule_for(driver)
    if rule and rule["codec"] == "symbol":
        if not is_symbolic_address(point["address"]):
            raise ValueError("缺少完整符号路径")
        symbol = point["address"]
        entry = (info.get("symbols") or {}).get(symbol)
        if not entry or entry.get("type") != (point.get("plc_data_type") or point.get("declared_type") or point["data_type"]):
            raise ValueError("符号目录缺项或类型不符")
        access = entry.get("access")
        if access not in {"RO", "RW"} or access == "RO" and point.get("access") == "read_write":
            raise ValueError("符号目录读写权限不符")
        return symbol, None
    if not rule:
        raise ValueError("未验证的工程驱动")
    if point.get("symbolic") or point["kind"] == "string":
        raise ValueError("寄存器驱动不接受符号或字符串")
    if rule["codec"] == "md_decimal":
        address = vendor_register(driver, raw, kind=point["kind"], words=words).editor
    elif driver == "modbus_tcp":
        m = re.fullmatch(r"([0134])[xX]-?([0-9]{1,5})", raw.strip())
        if not m:
            raise ValueError("MODBUS 区或地址无效")
        address = f"{m[1]}x-{int(m[2])}"
    else:
        reg = (s7_typed_register(raw, words) if driver == "s7"
               else h3u_register(raw, kind=point["kind"], words=words))
        if not reg or reg.words != words or reg.kind != point["kind"]:
            raise ValueError("寄存器类型或宽度不符")
        if reg.s7_span:
            reg.s7_span.check_type(point.get("plc_data_type"))
        address = reg.editor
    span = decode(driver, address, words=words, station=info.get("station", ""),
                  endpoint=info.get("endpoint", ""))
    if (span.bits == 1) != (point["kind"] == "bit"):
        raise ValueError("位或字类型不符")
    if span.read_only and point.get("access", "read_only") != "read_only":
        raise ValueError("输入区只读")
    return address, span


def resolve_table(table, devices, target_device=None, connections=None):
    """Only supplement a matched device. Caller settings cannot add a project device."""
    points = deepcopy(table["tags"])
    issues, spans, names, symbols = [], defaultdict(list), set(), set()
    catalog = defaultdict(list)
    for name in devices:
        if name.casefold() not in {"local hmi", "本机 触摸屏"}:
            catalog[name.casefold()].append(name)
    if target_device is not None and (not target_device.strip() or not target_device.isprintable()):
        raise ValueError("目标设备名称无效")
    default = target_device.strip() if target_device else (next(iter(catalog)) if len(catalog) == 1 else "")
    for i, point in enumerate(points, 1):
        point["row"] = i
        label = f"点位 {i}「{point['name']}」"
        if point["local"]:
            issues.append(f"{label} 是本机点位，外部画面禁止本机映射")
            continue
        wanted = point.get("device") or default
        matches = catalog.get(wanted.casefold(), ())
        if len(matches) != 1:
            issues.append(f"{label} 无法唯一匹配外部设备，请选择已配置的工程底板或目标设备")
        name = matches[0] if len(matches) == 1 else wanted
        point["device"] = name
        if target_device and name.casefold() != default.casefold():
            issues.append(f"{label} 点表设备与指定目标不符")
        key = name.casefold(), point["name"].casefold()
        if key in names:
            issues.append(f"{label} 归属后同一设备内重名")
        names.add(key)
        info = dict(devices.get(name, {})) if len(matches) == 1 else {}
        driver = driver_key(info.get("driver", ""))
        declared = (connections or {}).get(name, {})
        if any(src.get("driver") and driver_key(src["driver"]) != driver for src in (declared, point)):
            issues.append(f"{label} 驱动与工程不符")
        # Communication settings may be supplied explicitly for a matched template.
        for field in ("endpoint", "station", "symbols"):
            if field in declared and declared[field] is not None:
                if field in info and info[field] != declared[field] and str(info[field]) != str(declared[field]):
                    issues.append(f"{label} {field} 与工程不一致")
                else:
                    info[field] = declared[field]
        try:
            if not isinstance(info.get("endpoint"), str) or not info["endpoint"].strip():
                issues.append(f"{label} 缺少通信参数中的端点")
                info["endpoint"] = ""
            info["endpoint"] = info["endpoint"].strip().casefold()
            info["station"] = station_number(info.get("station", ""), driver)
            if point.get("station") and point["station"] != info["station"]:
                raise ValueError("点表站号不匹配")
        except ValueError as exc:
            issues.append(f"{label} 通信参数缺失或冲突，{exc}")
        rule = rule_for(driver) or {}
        if rule.get("preview_only"):
            issues.append(f"{label} {driver} 仅可预览，当前驱动缺少真实新建验收")
        if point.get("symbolic") and not info.get("symbols"):
            issues.append(f"{label} 缺少工程符号目录")
        if not driver:
            issues.append(f"{label} 缺少已核实的工程驱动")
            continue
        try:
            address, span = _resolve_address(point, driver, info)
            point.update(resolved_address=address, driver=driver)
            if span and span.space in rule.get("preview_areas", ()):
                issues.append(f"{label} 此驱动的 {span.space} 区仅作预览，请提供属性窗口原生地址")
            if span:
                if span.read_only:
                    point["access"] = "read_only"
                scope = span.endpoint, span.station, driver, span.space
                spans[scope].append((span.start, span.start + span.bits, i))
            else:
                identity = name, address
                if identity in symbols:
                    raise ValueError("重复符号")
                symbols.add(identity)
        except ValueError as exc:
            issues.append(f"{label} {exc}")
    for group in spans.values():
        end = previous = -1
        for start, stop, index in sorted(group):
            if start < end:
                issues.append(f"点位 {previous} 与 {index} 的物理地址跨度重叠")
            if stop > end:
                end, previous = stop, index
    return points, issues
