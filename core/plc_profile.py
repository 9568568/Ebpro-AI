"""421s single-object profiles. Only relocate a verified seed from this batch."""
from hashlib import sha256
import re
from contextlib import contextmanager
from contextvars import ContextVar

from .bit_lamp_blob import _string_record
from .ebpro_canvas_reader import _PART_CLASS, _DRAW_CLASS
from .external_plc_blob import _project_devices, _read_slots
from .numeric_blob import TEXT_ANCHOR_OFFSET
from .template_schema import load_template_schema


def digest(raw):
    return sha256(raw).hexdigest()


_cache = ContextVar("plc_profile_batch", default=None)


@contextmanager
def batch_resources():
    """A single, bounded parse or render. Never carry grants to a later request."""
    token = _cache.set({})
    try:
        yield
    finally:
        _cache.reset(token)


def validate_resources():
    """Amortize preflight within one in-memory operation only.

    Dispatch still checks the live manifest and hashes after encoding.
    """
    from .plc_driver_registry import checked_profiles
    cache = _cache.get()
    if cache is None:
        return checked_profiles()[0]
    if "profiles" not in cache:
        cache["profiles"] = checked_profiles()[0]
    return cache["profiles"]


def template(kind):
    cache = _cache.get()
    if cache is not None and kind in cache:
        return cache[kind]
    fmt, = load_template_schema(kind)["formats"]
    if cache is not None:
        cache[kind] = fmt["sha256"]
    return fmt["sha256"]


def single(raw, kind, device):
    marker = raw.find(_PART_CLASS, 40)
    entries = _project_devices(raw, marker) or ()
    drivers = [sig for name, sig in entries if name == device.encode("utf8")]
    if (len(drivers) != 1 or not device or device.casefold() in {"local hmi", "本机 触摸屏"}
            or raw[:2] != b"\xff\xff" or raw[6:10] != b"\1\0\xff\xff"
            or raw.count(_PART_CLASS) != 1 or _DRAW_CLASS in raw):
        raise ValueError("非唯一外部设备或单件归档")
    body = raw[marker + len(_PART_CLASS):]
    slots = _read_slots(body, kind, 0, len(body))
    if not slots or slots[2].text != device or slots[0].text:
        raise ValueError("主读址或描述无法验证")
    return drivers[0].hex(), body, slots


def unique(body, field):
    if not field or body.count(field) != 1:
        raise ValueError("几何或锚点字段不唯一")
    return body.index(field)


def layout(body, slots, rect, anchor):
    # Locations are relative to the end of the variable-width offset.
    base = slots[4].end
    pos = base + unique(body[base:], rect)
    anchor_pos = pos + 16 + unique(body[pos+16:], anchor) if anchor else None
    fixed = bytearray(body[base:])
    fixed[pos-base:pos-base+16] = bytes(16)
    if anchor:
        fixed[anchor_pos-base:anchor_pos-base+8] = bytes(8)
    extra = {}
    if body[0] in (23, 25):
        # Both state captions track the top left of the rectangle. Verify
        # both coordinates before normalizing any geometry for the digest.
        offsets = [pos-base+76, pos-base+104]
        for relative in offsets:
            if fixed[relative:relative+8] != rect[:8]:
                raise ValueError("位控件状态锚点与矩形不一致")
            fixed[relative:relative+8] = bytes(8)
        extra["state_anchors"] = tuple(offsets)
    protected = body[:slots[2].start] + body[slots[2].end:slots[4].start] + bytes(fixed)
    return dict(rect=pos-base, anchor=anchor_pos-base if anchor else None,
                protected=digest(protected), part=body[0], **extra, selector=body[slots[4].start-3:slots[4].start].hex())


def geometry_fields(frame, kind):
    if len(frame) < 40:
        raise ValueError("模板不完整")
    return frame[24:40], frame[TEXT_ANCHOR_OFFSET:TEXT_ANCHOR_OFFSET+8] if kind == "numeric" else b""


def describe(raw, frame, kind, device, offset):
    signature, body, slots = single(raw, kind, device)
    rect, anchor = geometry_fields(frame, kind)
    if rect != raw[24:40] or slots[4].text != offset:
        raise ValueError("首件几何或地址未匹配")
    return dict(signature=signature, template=template(kind), **layout(body, slots, rect, anchor))


def checked_offset(profile, offset):
    """Check the actual editor spelling, physical span and calibrated fast-path envelope."""
    from .plc_address import decode
    from .plc_driver_registry import rule_for
    driver, area = profile["driver"], profile["area"]
    rule = rule_for(driver)
    if not rule or area not in rule["areas"]:
        raise ValueError("未登记的驱动或地址区")
    radix = rule.get("radix_by_area", {}).get(area, 10)
    digits = {8: "[0-7]", 10: "[0-9]", 16: "[0-9A-F]"}[radix]
    if (not re.fullmatch(digits + "{1,10}", offset) or len(offset) > 1 and offset.startswith("0")
            or "offset_digits" in profile and len(offset) not in profile["offset_digits"]):
        raise ValueError("偏移位数或进制不符合标定格式")
    value = int(offset, radix)
    if area in ("DBn", "DBDn", "DBnBit"):
        block, value = divmod(value, 100000 if area == "DBnBit" else 10000)
        if block not in profile.get("blocks", (profile.get("block"),)):
            raise ValueError("未标定的 DB 块")
    if "ranges" in profile and not any(lo <= value <= hi for lo, hi in profile["ranges"]):
        raise ValueError("偏移超出标定范围")
    span = decode(driver, area + "-" + offset, words=2 if profile["bits"] == 32 else 1)
    if profile["shape"]["part"] in (25, 29) and span.read_only:
        raise ValueError("禁止写只读区")
    if span.bits != profile["bits"] or span.start % profile["alignment"]:
        raise ValueError("地址宽度或对齐不符")
    return span


def encode(profile, seed, source_frame, target_frame, device, old, new):
    if "style" in profile:
        from .plc_styled import encode as styled_encode
        return styled_encode(profile, seed, source_frame, target_frame, device, old, new)
    kind = profile["kind"]
    if describe(seed, source_frame, kind, device, old) != profile["shape"]:
        raise ValueError("首件或保护字段不匹配")
    for offset in (old, new):
        checked_offset(profile, offset)
    _, body, slots = single(seed, kind, device)
    addr = slots[4]
    rect, anchor = geometry_fields(target_frame, kind)
    buf = bytearray(body)
    for key, value in (("rect", rect), ("anchor", anchor)):
        if value:
            start = addr.end + profile["shape"][key]
            buf[start:start+len(value)] = value
    for relative in profile["shape"].get("state_anchors", ()):
        pos = addr.end + relative
        buf[pos:pos+8] = rect[:8]
    buf[addr.start:addr.end] = _string_record(new, "主偏移")
    out = seed[:24] + rect + seed[40:len(seed)-len(body)] + bytes(buf)
    if describe(out, target_frame, kind, device, new) != profile["shape"]:
        raise ValueError("编码影响了保护字段")
    return out


def frame(executor, widget):
    base = {k: widget[k] for k in ("type", "x", "y", "width", "height")}
    base["address"] = "LB-0" if widget["type"].startswith("bit_") else "LW-0"
    if widget.get("blob_properties") is not None:
        from .plc_styled import local_widget
        base = local_widget(widget)
    elif widget["type"] == "numeric":
        base["blob_properties"] = {"data_format":widget["properties"]["格式"]["1952"]}
    cache = _cache.get()
    key = "template", widget["type"]
    if cache is not None and key not in cache:
        cache[key] = executor._payload_template(widget["type"])
    payload, = executor._prepare_payloads(base, absolute=True, stamp_clipboard_id=False,
                                          template=cache[key] if cache is not None else None)
    return payload[1]


def candidates(widget, profiles):
    """Group identical requests before the first item reveals the actual driver."""
    if (not isinstance(widget.get("device"), str) or not widget["device"] or not widget["device"].isascii()
            or widget["device"].casefold() == "local hmi"
            or type(widget.get("width")) is not int or type(widget.get("height")) is not int
            or not isinstance(widget.get("address"), str)
            or widget.get("type") not in {"numeric", "bit_lamp", "bit_switch"}):
        return ()
    if widget.get("blob_properties") is not None:
        from .plc_styled import choices
        return tuple(choices(widget, profiles))
    if any(widget.get(k) is not None for k in ("description", "label", "mode", "label_tag")):
        return ()
    area, _, offset = (widget.get("address") or "").partition("-")
    matches = [p for p in profiles if p["area"] == area and p["kind"] == widget["type"]
               and (widget["width"], widget["height"]) in p["sizes"]
               and p["properties"] == (widget.get("properties") or {})
               and len(offset) in p["offset_digits"]]
    eligible = []
    for p in matches:
        try:
            checked_offset(p, offset)
        except ValueError:
            continue
        if p["kind"] == "numeric" and (widget["properties"]["一般属性"]["1206"] is not
                                      (p["shape"]["part"] == 29)):
            continue
        eligible.append(p)
    return tuple(eligible)


def match(widget, profiles, *, signature=None):
    choices = [p for p in candidates(widget, profiles)
               if signature is None or p["shape"]["signature"] == signature]
    return choices[0] if len(choices) == 1 else None


# Read evidence from paired 421s records, indexed separately from the write
# profiles. A register selector is local to its driver and part family.
# Each row lists the bit and word selectors, respectively.
_OBSERVED_REGISTERS = {
    "fx3u": ({1: "X", 2: "Y", 3: "M"}, {11: "D"}),
    "dvp": ({1: "X", 2: "Y", 3: "M"}, {11: "D"}),
    "q": ({0x9C: "X", 0x9D: "Y", 0x90: "M"}, {0xA8: "D"}),
    "h3u": ({7: "X", 8: "Y", 1: "M"}, {9: "D"}),
    "h5u": ({1: "UB"}, {11: "UW"}),
    "xc": ({1: "M", 2: "X", 3: "Y"}, {7: "D"}),
    "xd": ({1: "M", 2: "X", 3: "Y", 10: "HM"}, {15: "D", 22: "HD"}),
    "modbus_tcp": ({2: "0x"}, {9: "3x", 11: "4x"}),
    "s7": ({1: "I", 2: "Q", 3: "M", 111: "DBnBit"},
           {104: "DBn", 105: "DBDn", 106: "IW", 107: "QW", 108: "MW", 228: "MD"}),
}


def observed_address(data, start, end, kind, signature, slots):
    """Read the primary register without consulting any write grants."""
    if (not slots or len(slots) < 5
            or not 0 <= start < slots[4].start - 3 < slots[4].end <= end <= len(data)
            or data[start] not in {"numeric": (29, 30), "bit_lamp": (23,), "bit_switch": (25,)}.get(kind, ())):
        return None
    # The next two bytes belong to other bindings on potentially different
    # devices. Their values are still protected by the write profiles.
    return observed_register(signature, data[slots[4].start - 3], slots[4].text, word=kind == "numeric")


def observed_register(signature, selector, offset, *, word):
    """Use a single device's area map. A safety condition can be bit or word."""
    from .plc_devices import _SIGNATURES
    from .plc_address import s7_editor_register

    driver = _SIGNATURES.get(signature)
    if driver not in _OBSERVED_REGISTERS:
        return None
    bits, words = _OBSERVED_REGISTERS[driver]
    if word is None:
        if selector in bits and selector in words:
            return None
        area = bits.get(selector) or words.get(selector)
    else:
        area = (words if word else bits).get(selector)
    digits = "[0-9]"
    if area in ("X", "Y"):
        digits = "[0-9A-Fa-f]" if driver == "q" else "[0-7]"
    if not area or not re.fullmatch(digits + "{1,10}", offset):
        return None
    address = f"{area}-{offset}"
    if driver == "s7":
        try:
            if not s7_editor_register(address):
                return None
        except ValueError:
            return None
    if driver == "modbus_tcp" and not 1 <= int(offset) <= 65535:
        return None
    return address
