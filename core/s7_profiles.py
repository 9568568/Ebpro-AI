"""421s S7 address validation shared by the reader and the rebind gate."""
from .external_plc_blob import _s7_lamp_value
from .plc_registers import s7_register


# A read signature alone must never grant permission for a transition.
NUMERIC_TARGETS = {
    (True, "16-bit Signed"): ("MW", "DBn"),
    (False, "16-bit Signed"): ("IW", "MW", "DBn", "QW"),
    (False, "16-bit Unsigned"): ("MW",),
    (False, "32-bit Float"): ("MD",),
}

# Each ordered pair needs independent edits. In particular a readable Q
# address or a valid M -> Q edit cannot authorize Q -> M.
SWITCH_TRANSITIONS = {
    "复归型": {("LB", "M"), ("M", "M"), ("M", "Q"), ("M", "DBnBit")},
    "设为 ON": {("LB", "M"), ("M", "M"), ("M", "Q"), ("M", "DBnBit")},
}


def switch_rebind_limit(current, ref, device, address):
    mode = current.get("mode")
    if (ref.get("s7_switch_verified") is not True or not ref.get("s7_other_fields")
            or mode != ref.get("s7_switch_mode") or mode not in SWITCH_TRANSITIONS):
        return "位开关的模式、样式或非地址字段未经独立换绑验证。"
    if any(current.get(k) for k in ("security_device", "security_address", "security_condition",
                                    "write_device", "write_address")):
        return "位开关不支持安全联锁或独立写入地址。"
    source, _, value = current["address"].partition("-")
    area, _, number = address.partition("-")
    if (source, area) not in SWITCH_TRANSITIONS[mode]:
        return f"位开关 {mode} 尚未标定 {source} 到 {area} 的换绑。"
    if current["device"] != ("Local HMI" if source == "LB" else device):
        return "位开关不支持跨外部设备换绑。"
    if _s7_lamp_value(area.lower(), number) != number or (
            source != "LB" and _s7_lamp_value(source.lower(), value) != value):
        return "位开关的字节偏移、位号或 DB 块号不合法。"
    return None


def numeric_register(area, value):
    """Require a canonical EBPro value and round-trip through the PLC byte range."""
    if (not isinstance(value, str) or not value.isascii() or not value.isdecimal()
            or len(value) > 9 or str(int(value)) != value):
        return None
    if area in ("DBn", "DBDn"):
        block, offset = divmod(int(value), 10000)
        address = f"DB{block}.DB{'W' if area == 'DBn' else 'D'}{offset}"
    elif area in ("IW", "MW", "QW", "MD", "ID"):
        address = area + value
    else:
        return None
    try:
        reg = s7_register(address)
    except ValueError:
        return None
    if reg and (reg.area, reg.value) == (area, value):
        return reg


def numeric_rebind_limit(current, ref, device, address):
    enabled, fmt = current.get("input_enabled"), current.get("data_format")
    if type(enabled) is not bool:
        return "未核实数值框的输入权限。"
    allowed = NUMERIC_TARGETS.get((enabled, fmt))
    if not allowed:
        return "该数值框的输入权限和资料格式组合尚未标定。"
    if current["device"] == "Local HMI" and fmt == "32-bit Float":
        return "LW 转 MD 会改变额外字段，浮点数值框仅允许同设备 MD 区内换绑。"
    if (ref.get("s7_numeric_verified") is not True or not ref.get("s7_other_fields")
            or ref.get("s7_numeric_format", "16-bit Signed") != fmt
            or ref.get("s7_input_enabled", False) is not enabled
            or not current.get("description") or current.get("security_address")
            or current.get("security_device") or current.get("security_condition")
            or current.get("write_address") or current.get("write_device")):
        return "数值框的描述、样式或非地址字段未经核实。"
    area, _, value = address.partition("-")
    target = numeric_register(area, value)
    if area not in allowed or not target or (enabled and target.read_only):
        return "该数值框仅标定了 " + "、".join(allowed) + " 目标区。"
    if target.s7_span.start % 16:
        return "数值框目标地址须为偶数字节偏移。"
    origin, _, number = current["address"].partition("-")
    if current["device"] == "Local HMI" and origin == "LW":
        return None
    source = numeric_register(origin, number)
    if (current["device"] != device or origin != area or not source
            or source.s7_span.area != target.s7_span.area or source.s7_span.start % 16):
        return "仅标定了 Local HMI LW 或同设备、同区、同 DB 块的偶数偏移数值框。"
    return None
