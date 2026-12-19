"""Encode the independently sampled native EBPro Bar Graph (棒图) clipboard layout."""
from __future__ import annotations

import hashlib
import math
import re
import struct

if __package__:
    from .bit_switch_blob import LOCAL_BIT_AREAS, _enum
    from .drawing_blob import rgb
    from .numeric_blob import LOCAL_WORD_AREAS
else:
    from bit_switch_blob import LOCAL_BIT_AREAS, _enum
    from drawing_blob import rgb
    from numeric_blob import LOCAL_WORD_AREAS


TEMPLATE_HASH = "c2e4aef43e33798a9b5161ca1fdf10be6e37b5dc237502e3aac34ce53e3246b9"
WORD_ADDRESS_FORMAT = "Local HMI 字地址 AREA-数字（支持 LW、RW、RW_A、RWI、EM0–EM15）"
BIT_ADDRESS_FORMAT = "Local HMI 位地址 AREA-数字（支持 LB、LW_Bit、RW_Bit、RW_A_Bit、RBI）"
DIRECTIONS = {"往上": 0, "往下": 1, "往左移动": 2, "往右移动": 3}
STYLES = {"一般型": 0, "偏移型": 1}
COLOR_OFFSETS = {"frame_color": 0x175, "background_color": 0x179, "foreground_color": 0x17D,
                 "warning_color_low": 0x185, "warning_color_high": 0x189}


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "widget_fields": {
            "address": WORD_ADDRESS_FORMAT,
            "description": "单行文字",
        },
        "blob_properties": {
            "direction": list(DIRECTIONS),
            "style": list(STYLES),
            "width_percent": "棒图宽度比例 1–100（默认 100）",
            "min_value": "最小值（有限实数，默认 0）",
            "max_value": "最大值（有限实数，默认 10）",
            "low_limit": "下限警示值（有限实数，默认 0）",
            "high_limit": "上限警示值（有限实数，默认 10）",
            "target_value": "目标值（有限实数，默认 5）",
            "dynamic_limits": "boolean，上下限值取自寄存器",
            "security_enabled": "boolean",
            "security_address": BIT_ADDRESS_FORMAT,
            "use_vector": "boolean，默认 true；false 关闭模板向量图",
            "draw_interior": "boolean，默认 false",
            "keep_aspect": "boolean",
            **dict.fromkeys(COLOR_OFFSETS, "#RRGGBB 颜色"),
        },
        "limitations": [
            "当前模板为直条棒图；圆形棒图需额外扩展结构，暂未开放。",
            "内部同步写入 int16 矩形（0x00A4），坐标须在 -32768..32767 范围内。",
        ],
    }


def _utf8_record(text: str, field: str) -> bytes:
    if not isinstance(text, str) or any(ord(c) < 32 for c in text):
        raise ValueError(f"{field} 须为单行字符串。")
    encoded = text.encode("utf-8")
    if len(encoded) > 0xFFFF:
        raise ValueError(f"{field} 长度超出限制。")
    return struct.pack("<H", len(encoded)) + encoded


def _parse_area_digits(address: str, areas: dict[str, int], fmt: str, field: str):
    pat = "|".join(sorted(areas, key=len, reverse=True))
    m = re.fullmatch(rf"({pat})-([0-9]+)", address, re.IGNORECASE) if isinstance(address, str) else None
    if not m:
        raise ValueError(f"{field} 仅支持 {fmt}。")
    area = next(k for k in areas if k.casefold() == m[1].casefold())
    digits = m[2].encode("ascii")
    return areas[area], struct.pack("<H", len(digits)) + digits


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_HASH or len(geometry) != len(raw):
        raise ValueError("bar_graph 模板指纹与属性布局不符。")
    if bitmap_reference is not None or widget.get("mode") or widget.get("label"):
        raise ValueError("bar_graph 不使用 mode、label 或 image_asset_id；属性请通过 blob_properties 指定。")
    props = widget["blob_properties"]
    allowed = {
        "direction", "style", "width_percent",
        "min_value", "max_value", "low_limit", "high_limit", "target_value",
        "dynamic_limits", "security_enabled", "security_address",
        "use_vector", "draw_interior", "keep_aspect", *COLOR_OFFSETS,
    }
    if unknown := props.keys() - allowed:
        raise ValueError(f"bar_graph 尚无 Blob 写入规则：{', '.join(sorted(unknown))}。")

    buf = bytearray(geometry)
    # Sync int16 internal rect at 0x00A4 with the int32 envelope rect at 0x0018.
    l, t, r, b = struct.unpack_from("<4i", buf, 0x18)
    if any(not -32768 <= v <= 32767 for v in (l, t, r, b)):
        raise ValueError("bar_graph 坐标超出 int16 范围。")
    struct.pack_into("<4h", buf, 0xA4, l, t, r, b)

    for name, offset in COLOR_OFFSETS.items():
        if name in props:
            # The editor replaces its transparent default (FFFFFFFF) with a
            # complete COLORREF. Leaving the high byte set retains transparency.
            buf[offset:offset + 4] = rgb(props[name], name) + b"\x00"

    if "direction" in props:
        buf[0x171] = _enum(DIRECTIONS, props["direction"], "direction")
    if "style" in props:
        buf[0x172] = _enum(STYLES, props["style"], "style")
    if "width_percent" in props:
        wp = props["width_percent"]
        if isinstance(wp, bool) or not isinstance(wp, (int, float)) or not 1 <= wp <= 100:
            raise ValueError("width_percent 须为 1–100 的数值。")
        struct.pack_into("<d", buf, 0x1C8, float(wp) / 100.0)

    for key, off in (("low_limit", 0x1A0), ("high_limit", 0x1A8),
                     ("min_value", 0x1B0), ("max_value", 0x1B8), ("target_value", 0x1C0)):
        if key in props:
            val = props[key]
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
                raise ValueError(f"{key} 须为有限数值。")
            struct.pack_into("<d", buf, off, float(val))

    for key in ("dynamic_limits", "security_enabled", "use_vector", "draw_interior", "keep_aspect"):
        if key in props and type(props[key]) is not bool:
            raise ValueError(f"{key} 须为布尔值。")

    if props.get("dynamic_limits"):
        buf[0x174] |= 0x01
    if props.get("use_vector") is False:
        buf[0xCE:0xDE] = bytes(16)
        buf[0x1D0:0x1E0] = bytes(16)
    if props.get("draw_interior"):
        buf[0x109] = 0x01
        buf[0x20B] = 0x01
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
