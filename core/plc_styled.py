"""421s S7 variants of existing register profiles. Only relocate measured fields."""
from collections.abc import Mapping
from hashlib import sha256
import re
import struct


def available_styles(types):
    """Return exact request fields, without any device, address or internal layout data."""
    from .plc_driver_registry import checked_profiles

    result = []
    for p in checked_profiles()[0]:
        if p["kind"] not in types:
            continue
        for style in p.get("styles", ()):
            fields = style["fields"]
            widget = dict(type=p["kind"], width=style["size"][0], height=style["size"][1],
                          **{k: dict(v) if isinstance(v, Mapping) else v for k, v in fields.items()})
            result.append(dict(driver=p["driver"], area=p["area"], widget=widget))
    return result


def validate(profile, style):
    base = profile["shape"]
    numeric = profile["kind"] == "numeric"
    if (profile["driver"] != "s7" or profile["area"] not in (("DBn", "DBDn") if numeric else ("M",))
            or (not numeric and profile["kind"] != "bit_switch")
            or set(style) != {"size", "fields", "anchors", "protected", "samples", "errors"}
            or len(style["size"]) != 2 or any(type(v) is not int or not 1 <= v <= 4096 for v in style["size"])
            or len(style["samples"]) != 2 or len(set(style["samples"])) != 2 or style["errors"] != (0, 0)
            or any(type(error) is not int for error in style["errors"])
            or not all(re.fullmatch("[a-f0-9]{64}", v) for v in (*style["samples"], style["protected"]))):
        raise ValueError("无效的外部控件样式证据")
    anchors = style["anchors"]
    if len(anchors) != (1 if numeric else 2):
        raise ValueError("外部样式锚点数不符")
    end = base["rect"] + 16
    width, height = style["size"]
    for pos, dx, dy in anchors:
        if (any(type(v) is not int for v in (pos, dx, dy)) or not end <= pos <= 4096
                or not 0 <= dx < width or not 0 <= dy < height):
            raise ValueError("外部样式锚点不在标定范围")
        end = pos + 8
    fields = style["fields"]
    props = fields["blob_properties"]
    if numeric:
        if (set(fields) != {"blob_properties"} or props["input_enabled"] is not (base["part"] == 29)
                or props["data_format"] != profile["properties"]["格式"]["1952"]
                or any(type(props[k]) is not int for k in ("device_min", "device_max"))
                or (props["device_min"], props["device_max"]) != (0, 9999)):
            raise ValueError("数值样式与基础规则不符")
    elif (set(fields) != {"blob_properties", "label", "mode"}
          or fields["mode"] != profile["properties"]["一般属性"]["1151"]):
        raise ValueError("开关样式与基础规则不符")


def local_widget(widget):
    """Build the first template using the existing local style encoder."""
    return {**{k: v for k, v in widget.items() if k != "device"},
            "address": "LW-0" if widget["type"] == "numeric" else "LB-0"}


def _equal(left, right):
    if isinstance(left, Mapping):
        return isinstance(right, Mapping) and left.keys() == right.keys() and all(
            _equal(v, right[k]) for k, v in left.items())
    return type(left) is type(right) and left == right


def complete_s7_style(item, point, writing, profiles):
    """Fill one unambiguous variant after tag checks. Only inferred dialog tabs may be replaced."""
    from .plc_profile import match

    if (item.get("description") is not None or item.get("label_tag") is not None
            or not item["device"].isascii()):
        return False
    props = item.get("blob_properties") or {}
    mode = item.get("mode") or (item.get("properties") or {}).get("一般属性", {}).get("1151")
    area = item["address"].partition("-")[0]
    matches = []
    for profile in profiles:
        if (profile["driver"], profile["kind"], profile["area"]) != ("s7", item["type"], area):
            continue
        for style in profile.get("styles", ()):
            if (item.get("width"), item.get("height")) != style["size"]:
                continue
            fields = style["fields"]
            blob = fields["blob_properties"]
            if mode != fields.get("mode") or (item.get("label") is not None and item["label"] != fields.get("label")):
                continue
            if any(k not in blob or not _equal(v, blob[k]) for k, v in props.items()):
                continue
            if item["type"] == "numeric":
                if (blob["input_enabled"] is not writing or blob["data_format"] != point["data_type"]
                        or point.get("decimals", blob["decimal_places"]) != blob["decimal_places"]):
                    continue
                # A template must never impose new input limits on a writable point.
                if any((writing and key not in point and "device_" + key not in props)
                       or (key in point and point[key] != blob["device_" + key]) for key in ("min", "max")):
                    continue
            matches.append(fields)
    if len(matches) != 1:
        return False
    fields, = matches
    if all(_equal(item.get(k), v) for k, v in fields.items()):
        return False
    candidate = {**item, **fields, "blob_properties": dict(fields["blob_properties"])}
    candidate.pop("properties", None)
    if match(candidate, profiles) is None:
        return False
    item.pop("properties", None)
    item.update(candidate)
    return True


def choices(widget, profiles):
    from .plc_profile import checked_offset

    if any(widget.get(k) is not None for k in ("description", "label_tag", "properties")):
        return
    area, _, offset = (widget.get("address") or "").partition("-")
    fields = {k: widget[k] for k in ("blob_properties", "label", "mode") if widget.get(k) is not None}
    for p in profiles:
        if p["area"] != area or p["kind"] != widget["type"]:
            continue
        for style in ((p["style"],) if "style" in p else p.get("styles", ())):
            if (widget["width"], widget["height"]) != style["size"] or not _equal(fields, style["fields"]):
                continue
            try:
                checked_offset(p, offset)
            except ValueError:
                continue
            yield dict(p, style=style)


def protected(body, slots, shape, style, rect=None):
    """Mask only the rect and anchors measured in two independent exports."""
    addr = slots[4]
    if not body or body[0] != shape["part"] or body[addr.start-3:addr.start].hex() != shape["selector"]:
        raise ValueError("外部样式类型或寄存器区不符")
    tail = bytearray(body[addr.end:])
    pos = shape["rect"]
    if len(tail) < max(pos + 16, style["anchors"][-1][0] + 8):
        raise ValueError("外部样式归档不完整")
    if rect is not None and tail[pos:pos+16] != rect:
        raise ValueError("样式几何回读不一致")
    x, y, right, bottom = struct.unpack_from("<iiii", tail, pos)
    if (right - x + 1, bottom - y + 1) != tuple(style["size"]):
        raise ValueError("样式尺寸不符")
    tail[pos:pos+16] = bytes(16)
    for pos, dx, dy in style["anchors"]:
        if struct.unpack_from("<ii", tail, pos) != (x + dx, y + dy):
            raise ValueError("外部文字锚点不符")
        tail[pos:pos+8] = bytes(8)
    return sha256(body[:slots[2].start] + body[slots[2].end:addr.start] + tail).hexdigest()


def confirm(profile, raw, frame, device, offset):
    from .plc_profile import single, template, checked_offset
    kind, shape, style = profile["kind"], profile["shape"], profile["style"]
    sig, body, slots = single(raw, kind, device)
    checked_offset(profile, offset)
    rect = frame[24:40]
    if (sig != shape["signature"] or template(kind) != shape["template"]
            or slots[4].text != offset or raw[24:40] != rect
            or protected(body, slots, shape, style, rect) != style["protected"]):
        raise ValueError("外部控件样式、绑定或首件回读不一致")
    return body, slots[4]


def encode(profile, seed, source_frame, target_frame, device, old, new):
    from .bit_lamp_blob import _string_record
    from .plc_profile import checked_offset
    checked_offset(profile, new)
    if len(target_frame) < 40:
        raise ValueError("目标模板不完整")
    body, addr = confirm(profile, seed, source_frame, device, old)
    rect = target_frame[24:40]
    x, y = struct.unpack_from("<ii", rect)
    buf = bytearray(body)
    pos = addr.end + profile["shape"]["rect"]
    buf[pos:pos+16] = rect
    for pos, dx, dy in profile["style"]["anchors"]:
        struct.pack_into("<ii", buf, addr.end + pos, x + dx, y + dy)
    buf[addr.start:addr.end] = _string_record(new, "主偏移")
    out = seed[:24] + rect + seed[40:len(seed)-len(body)] + bytes(buf)
    confirm(profile, out, target_frame, device, new)
    return out
