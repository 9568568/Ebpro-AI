"""Physical intersections require the same known endpoint, station and memory space."""
from dataclasses import dataclass, replace
import re

from .plc_driver_registry import driver_key, rule_for
from .plc_registers import RegisterAddress, h3u_register, s7_register
from .plc_symbolic import is_symbolic_address


@dataclass(frozen=True)
class Address:
    driver: str
    raw: str
    endpoint: str
    station: str
    space: str = ""
    start: int | None = None
    bits: int | None = None
    read_only: bool | None = None
    symbol: str | None = None

    def overlaps(self, other):
        if not all((self.endpoint, other.endpoint, self.station, other.station)):
            return None
        if (self.endpoint, self.station) != (other.endpoint, other.station):
            return False
        if self.driver != other.driver or self.start is None or other.start is None:
            return None
        return (self.space == other.space and self.start < other.start + other.bits
                and other.start < self.start + self.bits)


def s7_editor_register(raw):
    # Decode the decimal EBPro display spelling before using the S7 bounds checks.
    m = re.fullmatch(r"(DBnBit|DBBn|DBn|DBDn|[IQM])-([0-9]{1,10})", raw, re.I)
    if not m:
        return s7_register(re.sub(r"^([IQM][BWD])-(?=[0-9])", r"\1", raw, flags=re.I))
    area, value = m[1].upper(), int(m[2])
    if len(area) == 1:
        return s7_register(f"{area}{value//10}.{value%10}")
    size = {"DBNBIT": "X", "DBBN": "B", "DBN": "W", "DBDN": "D"}[area]
    suffix = ""
    if size == "X":
        value, bit = divmod(value, 10)
        suffix = f".{bit}"
    return s7_register(f"DB{value//10000}.DB{size}{value%10000}{suffix}")


def decode(driver, raw, *, endpoint="", station="", words=1):
    if (type(words) is not int or words not in (1, 2) or not isinstance(raw, str)
            or not raw or not raw.isprintable() or len(raw) > 512):
        raise ValueError("非法地址或宽度")
    driver = driver_key(driver)
    args = driver, raw, endpoint, station
    rule = rule_for(driver)
    if not rule:
        return Address(*args)
    codec = rule["codec"]
    if codec == "symbol":
        if not is_symbolic_address(raw):
            raise ValueError("缺少完整符号路径")
        return Address(*args, symbol=raw)
    if codec == "modbus_one_based":
        m = re.fullmatch(r"([0134]x(?:_bit)?)-([0-9]{1,7})", raw.lower())
        if not m or m[1] not in rule["areas"]:
            raise ValueError("未知 MODBUS 地址")
        area, index = m[1], int(m[2])
        space = area.split("_")[0]
        bit = 0
        if area != space:
            index, bit = divmod(index, 100)
        width = rule["areas"][area]
        if (not 1 <= index <= 65535 or bit > rule["bit_range"][1]
                or words == 2 and (width == 1 or index == 65535)):
            raise ValueError("MODBUS 地址或位号越界")
        start, bits = (index-1)*rule["areas"][space] + bit, width*words
    elif codec == "md_decimal":
        reg = vendor_register(driver, raw, words=words)
        radix = rule.get("radix_by_area", {}).get(reg.area, 10)
        stride = rule["areas"][reg.area]
        return Address(*args, reg.area, int(reg.value, radix) * stride, stride * words, reg.read_only)
    elif codec == "s7_absolute":
        reg = s7_typed_register(raw, words)
        if not reg or words == 2 and reg.words != 2:
            raise ValueError("未知 S7 地址或宽度")
        area, span = reg.area, reg.s7_span
        space, start, bits = span.area, span.start, span.bits
        if rule["areas"][area] != bits:
            raise ValueError("S7 位宽与规则不一致")
    else:
        reg = h3u_register(raw, words=words)
        if not reg or reg.kind == "bit" and words != 1:
            raise ValueError("未知 H3U 地址或宽度")
        area = space = reg.area
        width = rule["areas"][area]
        start = int(reg.value, rule["radix_by_area"].get(area, rule["radix"])) * width
        bits = width if width != 16 else 16*words
    return Address(*args, space, start, bits, area in rule["read_only"])


def editor_spelling(driver, raw, *, words=1):
    """Validated display conversion, with no write or symbol-resolution capability."""
    address = decode(driver, raw, words=words)
    if address.driver == "s7":
        return s7_typed_register(raw, words).editor
    if address.driver == "h3u":
        return h3u_register(raw, words=words).editor
    if (rule_for(driver) or {}).get("codec") == "md_decimal":
        return vendor_register(driver, raw, words=words).editor
    return address.raw


def vendor_register(driver, raw, *, kind=None, words=1):
    """Parse the editor spelling. Calibrated intervals belong to plc_profile.checked_offset."""
    rule = rule_for(driver)
    if not rule or rule["codec"] != "md_decimal":
        raise ValueError("未核实的寄存器驱动")
    driver = driver_key(driver)
    label = "信捷 XD/XL" if driver == "xd" else driver.upper()
    match = re.fullmatch(r"(HM|HD|UB|UW|[MDXYT])-?([0-9A-F]{1,10})", raw.strip().upper())
    if not match or match[1] not in rule["areas"]:
        raise ValueError(f"{label} 未支持该寄存器地址，请核对区名和偏移。")
    area, digits = match.groups()
    radix = rule.get("radix_by_area", {}).get(area, 10)
    pattern, spec, notation = {8: ("[0-7]+", "o", "八"), 10: ("[0-9]+", "d", "十"),
                               16: ("[0-9A-F]+", "X", "十六")}[radix]
    if not re.fullmatch(pattern, digits):
        raise ValueError(f"{label} {area} 地址须使用{notation}进制。")
    index = int(digits, radix)
    actual = "bit" if rule["areas"][area] == 1 else "word"
    if (kind and kind != actual or type(words) is not int or words not in (1, 2)
            or words == 2 and (actual == "bit" or area == "T")):
        raise ValueError(f"{label} {area} 区与控件类型或数据宽度不匹配。")
    readonly = area in rule["read_only"] or driver == "fx3u" and (
        area == "M" and index in (8000, 8002, 8011, 8012) or area == "T")
    return RegisterAddress(area, format(index, spec), actual, words, readonly)


def s7_typed_register(raw, words):
    """421s requests a double-word selector for a 32-bit format at the same byte offset."""
    reg = s7_editor_register(raw)
    if reg and words == 2 and reg.area in ("MW", "DBn"):
        span = reg.s7_span
        if span.start // 8 + 4 > (10000 if reg.area == "DBn" else 65536):
            raise ValueError("西门子双字读取超出地址范围。")
        area = "MD" if reg.area == "MW" else "DBDn"
        return replace(reg, area=area, words=2, s7_span=replace(span, bits=32))
    return reg


_DRIVER_REQUIRED = re.compile(r"(?:H[MD]-?[0-9]+|[XY]-?[0-9]{5,})", re.I)


def requires_driver(address: str) -> bool:
    """Extended X/Y and holding registers need positive project driver evidence."""
    return bool(_DRIVER_REQUIRED.fullmatch(address.strip()))


def _external_binding(fields):
    raw = fields.get("address")
    if not isinstance(raw, str):
        return None
    name, sep, address = raw.partition(":")
    if not sep or raw.startswith("VAR://"):
        name, address = fields.get("device") or "", raw
    name = name.strip()
    if not name or name == "Local HMI":
        return None
    if fields.get("device") and name != fields["device"].strip():
        raise ValueError("地址与设备名称不一致。")
    return name, address.strip()


def unverified_register_devices(widget, devices):
    """Include safety bindings and inline device prefixes, even on a local widget."""
    names = set()
    for fields in (widget, (widget.get("properties") or {}).get("安全") or {}):
        binding = _external_binding(fields)
        if binding and requires_driver(binding[1]):
            driver = (devices or {}).get(binding[0], {}).get("driver")
            if not driver or driver == "unknown":
                names.add(binding[0])
    return names


def resolve_register_fields(fields, devices, widget_type, *, current_format=None, current_input=None, safety=False):
    """Use the exact selected device, never an alias substring or another family's limits."""
    from .plc_tags import _control_kind
    binding = _external_binding(fields)
    if not binding:
        return fields
    name, address = binding
    driver = (devices or {}).get(name, {}).get("driver")
    kind = "bit" if safety else _control_kind(widget_type)
    if not driver or driver == "unknown":
        if requires_driver(address):
            raise ValueError("未能核实目标 PLC 驱动，禁止推断扩展 I/O 或保持区。")
        # Short names can be valid BOOL symbols on a *verified* tag driver.
        # Don't let a raw word, uncalibrated counter, or a VAR:// prefix
        # silently turn into a tag-picker request on an unknown device.
        bare = address.removeprefix("VAR://")
        if (requires_driver(bare) or re.fullmatch(r"HSC-?[0-9]+", bare, re.I)
                or kind == "bit" and re.fullmatch(r"D-?[0-9]+", bare, re.I)):
            raise ValueError("未能核实目标 PLC 驱动，无法确认寄存器区与控件类型。"
                             "请核对设备和位／字类型，勿用 VAR:// 代替寄存器地址。")
        return fields
    driver = driver_key(driver)
    rule = rule_for(driver)
    if not rule or rule["codec"] == "symbol":
        return fields
    props = fields.get("properties") or {}
    general = props.get("一般属性", {})
    display = props.get("格式", {})
    blob = fields.get("blob_properties") or {}
    fmt = display.get("1952", display.get("资料格式", blob.get("data_format", current_format)))
    words = 2 if isinstance(fmt, str) and fmt.startswith("32-bit") else 1
    if driver == "xd" and {"1646", "2510", " Down"}.intersection(general):
        raise ValueError("信捷 XD/XL 请通过 device 和 address 指定设备及地址，禁止重复覆盖。")
    if rule["codec"] == "md_decimal":
        reg = vendor_register(driver, address, kind=kind, words=words)
    elif driver == "s7":
        reg = s7_typed_register(address, words)
    elif driver == "h3u":
        reg = h3u_register(address, kind=kind, words=words)
    else:
        span = decode(driver, address, words=words)
        area, value = address.lower().split("-")
        reg = RegisterAddress(area, value, "bit" if span.bits == 1 else "word", words, span.read_only)
    if not reg or kind and kind != reg.kind or fmt and reg.words != words:
        raise ValueError(f"{driver} 寄存器地址、控件类型或数据宽度不匹配。")
    writing = widget_type in {"bit_switch", "set_word", "multi_state_switch", "slider", "numeric_input",
                              "standard_button", "option_list", "combo"}
    if widget_type == "numeric":
        writing = general.get("1206", general.get("启用输入功能", blob.get("input_enabled", current_input)))
    if reg.read_only and not safety and writing:
        raise ValueError(f"{'信捷 XD/XL' if driver == 'xd' else driver} {reg.area} 区只读，禁止写入。")
    return dict(fields, device=name, address=reg.editor)


def resolve_widget(widget, devices, target=None):
    """Normalize both bindings before any property window is opened."""
    kind = (target or widget).get("type")
    current = (target or {}).get("blob_properties") or {}
    # A newly pasted numeric template enables input by default. An existing
    # control keeps its own observed setting when only its address changes.
    result = resolve_register_fields(widget, devices, kind, current_format=current.get("data_format"),
                                     current_input=current.get("input_enabled") if target else True)
    props = result.get("properties") or {}
    if "安全" in props:
        safety = resolve_register_fields(props["安全"], devices, kind, safety=True)
        if safety is not props["安全"]:
            result = dict(result, properties={**props, "安全": safety})
    return result
