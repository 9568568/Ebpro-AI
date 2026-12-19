"""Encode the independently sampled native EBPro Slider (滑动开关) clipboard layout."""
from __future__ import annotations

import hashlib
import math
import struct

if __package__:
    from .bar_graph_blob import (
        BIT_ADDRESS_FORMAT,
        WORD_ADDRESS_FORMAT,
        _parse_area_digits,
        _utf8_record,
    )
    from .bit_switch_blob import LOCAL_BIT_AREAS, _enum
    from .drawing_blob import rgb
    from .numeric_blob import LOCAL_WORD_AREAS
else:
    from bar_graph_blob import (
        BIT_ADDRESS_FORMAT,
        WORD_ADDRESS_FORMAT,
        _parse_area_digits,
        _utf8_record,
    )
    from bit_switch_blob import LOCAL_BIT_AREAS, _enum
    from drawing_blob import rgb
    from numeric_blob import LOCAL_WORD_AREAS


TEMPLATE_HASH = "a8a9bbbb883da333436e259f5278a58c86f75c14b3927f23f487f5b8c839858e"
DIRECTIONS = {"往右移动": 0, "往上": 1, "往左移动": 2, "往下": 3}
COLOR_OFFSETS = {"frame_color": 0x198, "fill_color": 0x19C, "track_color": 0x1A0, "knob_color": 0x1A4}


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "widget_fields": {
            "address": WORD_ADDRESS_FORMAT,
            "description": "单行文字",
        },
        "blob_properties": {
            "direction": list(DIRECTIONS),
            "min_value": "下限值（有限实数，默认 0）",
            "max_value": "上限值（有限实数，默认 100）",
            "step_value": "最小刻度（有限正实数，默认 1）",
            "scroll_mode": "boolean，滚动模式",
            "knob_width": "滑块宽度 1–255（默认 20）",
            "track_transparent": "boolean，轨道透明",
            "knob_transparent": "boolean，滑块透明",
            "fill_transparent": "boolean，填充透明",
            "security_enabled": "boolean",
            "security_address": BIT_ADDRESS_FORMAT,
            "use_vector": "boolean，默认 true；false 关闭模板向量图",
            "draw_interior": "boolean，默认 false",
            "keep_aspect": "boolean",
            **dict.fromkeys(COLOR_OFFSETS, "#RRGGBB 颜色"),
        },
        "limitations": [
            "内部同步写入 int16 矩形（0x00A4），坐标须在 -32768..32767 范围内。",
        ],
    }


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_HASH or len(geometry) != len(raw):
        raise ValueError("slider 模板指纹与属性布局不符。")
    if bitmap_reference is not None or widget.get("mode") or widget.get("label"):
        raise ValueError("slider 不使用 mode、label 或 image_asset_id；属性请通过 blob_properties 指定。")
    props = widget["blob_properties"]
    allowed = {
        "direction", "min_value", "max_value", "step_value", "scroll_mode",
        "knob_width", "track_transparent", "knob_transparent", "fill_transparent",
        "security_enabled", "security_address", "use_vector", "draw_interior", "keep_aspect", *COLOR_OFFSETS,
    }
    if unknown := props.keys() - allowed:
        raise ValueError(f"slider 尚无 Blob 写入规则：{', '.join(sorted(unknown))}。")

    buf = bytearray(geometry)
    l, t, r, b = struct.unpack_from("<4i", buf, 0x18)
    if any(not -32768 <= v <= 32767 for v in (l, t, r, b)):
        raise ValueError("slider 坐标超出 int16 范围。")
    struct.pack_into("<4h", buf, 0xA4, l, t, r, b)

    for name, offset in COLOR_OFFSETS.items():
        if name in props:
            buf[offset:offset + 3] = rgb(props[name], name)

    if "direction" in props:
        buf[0x173] = _enum(DIRECTIONS, props["direction"], "direction")
    if "knob_width" in props:
        kw = props["knob_width"]
        if type(kw) is not int or not 1 <= kw <= 255:
            raise ValueError("knob_width 须为 1–255 的整数。")
        buf[0x176] = kw

    for key, off in (("min_value", 0x177), ("max_value", 0x17F), ("step_value", 0x187)):
        if key in props:
            val = props[key]
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
                raise ValueError(f"{key} 须为有限数值。")
            struct.pack_into("<d", buf, off, float(val))

    for key in ("scroll_mode", "track_transparent", "knob_transparent", "fill_transparent",
                "security_enabled", "use_vector", "draw_interior", "keep_aspect"):
        if key in props and type(props[key]) is not bool:
            raise ValueError(f"{key} 须为布尔值。")

    if "scroll_mode" in props:
        buf[0x174] = 1 if props["scroll_mode"] else 0
    if "track_transparent" in props:
        buf[0x19B] = 0xFF if props["track_transparent"] else 0
    if "knob_transparent" in props:
        buf[0x19F] = 0xFF if props["knob_transparent"] else 0
    if "fill_transparent" in props:
        buf[0x1A3] = 0xFF if props["fill_transparent"] else 0
    if props.get("use_vector") is False:
        buf[0xCE:0xDE] = bytes(16)
    if props.get("draw_interior"):
        buf[0x109] = 1
    if props.get("keep_aspect"):
        buf[0xAC] |= 0x02

    sec_enabled = props.get("security_enabled", False)
    if "security_address" in props:
        if props.get("security_enabled") is False:
            raise ValueError("指定 security_address 时不能关闭 security_enabled。")
        sec_enabled = True
    if sec_enabled:
        buf[0x83] |= 0x01

    # Replace variable-length records in descending offset order.
    if address := widget.get("address"):
        area, rec = _parse_area_digits(address, LOCAL_WORD_AREAS, WORD_ADDRESS_FORMAT, "address")
        buf[0x152] = area
        buf[0x153:0x156] = rec
    if "security_address" in props:
        area, rec = _parse_area_digits(props["security_address"], LOCAL_BIT_AREAS, BIT_ADDRESS_FORMAT, "security_address")
        buf[0x8F] = area
        buf[0x90:0x93] = rec
    if (description := widget.get("description")) is not None:
        buf[0x81:0x83] = _utf8_record(description, "description")
    return bytes(buf)
