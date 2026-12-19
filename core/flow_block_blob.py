"""Encode the sampled, right-then-down EBPro Flow Block."""
from __future__ import annotations

import re
import struct

if __package__:
    from .drawing_blob import rgb, validate_template
else:
    from drawing_blob import rgb, validate_template


TEMPLATE_HASH = "4cc6cd8a3fb5eff29093f57211c67579db379996da19316546fcccb2e80844b9"
_COLORS = {"foreground_color": 0x14B, "background_color": 0x144}
_ADDRESS = re.compile(r"LW-([0-9]{1,4})", re.IGNORECASE)


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "widget_fields": {"address": "Local HMI 的 LW-0 至 LW-9999，用于动态速度"},
        "blob_properties": {"reverse": "boolean，默认 false", "speed": "0–25 的整数，默认 5",
                            **dict.fromkeys(_COLORS, "#RRGGBB")},
        "limitations": ["沿先向右再向下的管路运行。宽高至少 36 像素。动态地址和固定速度二选一。"],
    }


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    validate_template(raw, geometry, TEMPLATE_HASH, widget, bitmap_reference, allow_address=True)
    props = widget["blob_properties"]
    if unknown := props.keys() - {*_COLORS, "reverse", "speed"}:
        raise ValueError(f"流动块不支持以下属性：{', '.join(sorted(unknown))}。")
    reverse, speed = props.get("reverse", False), props.get("speed", 5)
    if type(reverse) is not bool or type(speed) is not int or not 0 <= speed <= 25:
        raise ValueError("reverse 须为布尔值，speed 须为 0–25 的整数。")
    address = widget.get("address")
    digits = None
    if address not in (None, ""):
        match = _ADDRESS.fullmatch(address) if isinstance(address, str) else None
        if match is None:
            raise ValueError("流动块的动态速度地址须为本机 LW-0 至 LW-9999。")
        if "speed" in props:
            raise ValueError("流动块的动态速度地址和固定速度只能指定一项。")
        digits = str(int(match[1])).encode("ascii")

    left, top, right, bottom = struct.unpack_from("<4i", geometry, 0x18)
    width, height = right - left + 1, bottom - top + 1
    if min(width, height) < 36 or not all(-32768 <= item <= 32767 for item in
                                          (left, top, right, bottom, width, height)):
        raise ValueError("流动块宽高至少为 36 像素，边界和尺寸须在支持的坐标范围内。")
    out = bytearray(geometry)
    struct.pack_into("<4h", out, 0xA2, left, top, right, bottom)
    # The path uses three local points and fixed insets for this pipe width.
    struct.pack_into("<6h", out, 0x182, 0, 16, width - 18, 16, width - 18, height - 2)
    out[0x13D] = (out[0x13D] & ~0x0C) | (0x04 if reverse else 0) | (0x08 if digits is not None else 0)
    out[0x14F] = speed
    for key, offset in _COLORS.items():
        if key in props:
            out[offset:offset + 3] = rgb(props[key], key)
    if digits is not None:
        out[0x15E:0x161] = struct.pack("<H", len(digits)) + digits
    return bytes(out)
