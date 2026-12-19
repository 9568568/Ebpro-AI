"""Shared drawing attributes verified against EBPro 6.10.02.421s samples."""
from __future__ import annotations

import hashlib
import re
import struct


WIDTHS = tuple(range(1, 9))
LINE_STYLES = {"solid": 0, "dash": 1, "dot": 2, "dash_dot": 3, "dash_dot_dot": 4}
CORNER_RADII = (0, 4, 8, 12)
# Immutable portion of each 421s record after masking sampled fields. The
# property dialog changes the rectangle trailer and extends a line by four
# bytes. Keep the entire trailer under the digest for each observed layout.
_BODY_HASHES = {
    (0x02, 190): {"db6a93aed8dfcb8393f0f1483ea9e3d7da6484ee0fa39f423ff72ef5f702b696"},
    (0x02, 194): {"bbae15bc41f1e9f5f6b04577a10a41e9b3ef519261b08f49aa556e4d0646a8d2"},
    (0x04, 190): {
        "9a78b5c3cb75a52aa57688cf6850071388a9bbf9e8952c49c57949921339b135",
        "95f63d4804dccdf7055c3d7e87dcd43b35fce41f3d33f41f09107af65cd08184",
    },
}


def read_properties(body):
    """Decode one complete CDrawObject, independent of its archive header."""
    allowed = _BODY_HASHES.get((body[0], len(body))) if body else None
    if not allowed or body[91] not in WIDTHS:
        return {}
    # Byte 0 is the type (0x78 in the single-object templates). The checked
    # rectangle and anchor have the same origin in both sampled layouts.
    kind = body[0]
    left, top, right, bottom = struct.unpack_from("<4i", body, 31)
    if left > right or top > bottom or body[113:121] != body[31:39]:
        return {}
    stroke = "#" + body[52:55].hex()
    mask = [(31, 47), (52, 55), (91, 92), (113, 121)]
    if kind == 0x02:
        if body[92] not in LINE_STYLES.values() or body[93] not in (0, 3):
            return {}
        props = dict(line_color=stroke, line_width=body[91])
        mask.append((92, 94))
    else:
        marker, radius = struct.unpack_from("<IB", body, 148)
        if body[47] not in (0, 1) or radius not in CORNER_RADII or marker != (1234 if radius else 0):
            return {}
        props = dict(fill_color="#" + body[48:51].hex(), filled=bool(body[47]),
                     border_color=stroke, border_width=body[91])
        mask.extend(((47, 51), (148, 153)))
    checked = bytearray(body)
    for start, stop in mask:
        checked[start:stop] = bytes(stop - start)
    return props if hashlib.sha256(checked).hexdigest() in allowed else {}


def rgb(value, field):
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        raise ValueError(f"{field} 须为 #RRGGBB 颜色。")
    return bytes.fromhex(value[1:])


def validate_template(raw, geometry, digest, widget, bitmap_reference, *, allow_address=False):
    if len(raw) != len(geometry) or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("控件模板指纹不匹配，请检查模板版本。")
    if (bitmap_reference is not None or (not allow_address and widget.get("address"))
            or any(widget.get(field) for field in ("mode", "label", "description"))):
        raise ValueError("此控件使用自身的显示属性，请通过 blob_properties 设置。")


def patch_drawing(raw, geometry, widget, digest, bitmap_reference, *, line=False, rounded=False):
    validate_template(raw, geometry, digest, widget, bitmap_reference)
    props = widget["blob_properties"]
    color_field, width_field = ("line_color", "line_width") if line else ("border_color", "border_width")
    allowed = {color_field, width_field}
    if line:
        allowed.update(("line_style", "direction"))
    else:
        allowed.update(("filled", "fill_color"))
        if rounded:
            allowed.add("corner_radius")
    if unknown := props.keys() - allowed:
        raise ValueError(f"控件不支持以下属性：{', '.join(sorted(unknown))}。")
    result = bytearray(geometry)
    if color_field in props:
        result[0xAC:0xAF] = rgb(props[color_field], color_field)
    if width_field in props:
        width = props[width_field]
        if type(width) is not int or width not in WIDTHS:
            raise ValueError(f"{width_field} 须为 1–8 的整数。")
        result[0xD3] = width
    if line:
        style = props.get("line_style", "solid")
        if not isinstance(style, str) or style not in LINE_STYLES:
            raise ValueError("line_style 须为 solid、dash、dot、dash_dot 或 dash_dot_dot。")
        direction = props.get("direction", "falling")
        if direction not in ("falling", "rising"):
            raise ValueError("direction 须为 falling 或 rising。")
        result[0xD4] = LINE_STYLES[style]
        result[0xD5] = 3 if direction == "rising" else 0
    else:
        if "filled" in props or "fill_color" in props:
            filled = props.get("filled", True)
            if type(filled) is not bool:
                raise ValueError("filled 须为布尔值。")
            result[0xA7] = int(filled)
        if "fill_color" in props:
            result[0xA8:0xAB] = rgb(props["fill_color"], "fill_color")
        if "corner_radius" in props:
            radius = props["corner_radius"]
            if type(radius) is not int or radius not in CORNER_RADII:
                raise ValueError("corner_radius 须为 0、4、8 或 12。")
            struct.pack_into("<I", result, 0x10C, 1234 if radius else 0)
            result[0x110] = radius
    return bytes(result)


def shape_capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "blob_properties": {
            "fill_color": "#RRGGBB，提供时默认启用填充",
            "border_color": "#RRGGBB",
            "border_width": list(WIDTHS),
            "filled": "boolean，默认 false",
        },
    }
