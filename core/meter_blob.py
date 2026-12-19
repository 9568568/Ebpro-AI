"""Encode the independently sampled native EBPro Meter (表针) clipboard layout."""
from __future__ import annotations

import hashlib
import math
import re
import struct

if __package__:
    from .bit_switch_blob import (
        ADDRESS_FORMAT as BIT_ADDRESS_FORMAT,
        DEFAULT_VECTOR,
        _enum,
        _local_address as _local_bit_address,
        _text,
    )
    from .drawing_blob import rgb
    from .numeric_blob import LOCAL_WORD_AREAS, SECURITY_ACTIONS, USER_CATEGORIES
else:
    from bit_switch_blob import (
        ADDRESS_FORMAT as BIT_ADDRESS_FORMAT,
        DEFAULT_VECTOR,
        _enum,
        _local_address as _local_bit_address,
        _text,
    )
    from drawing_blob import rgb
    from numeric_blob import LOCAL_WORD_AREAS, SECURITY_ACTIONS, USER_CATEGORIES


TEMPLATE_HASH = "b00e6e6facf77e1f05c4a4099598e1bc954e8c488da76c9d234a1c2ef139662d"
WORD_ADDRESS_FORMAT = "Local HMI 字地址 AREA-数字（支持 LW、RW、RW_A、RWI、EM0–EM15）"
CENTER_SHAPES = {"circle": 2, "rectangle": 3}
BITMAP_OFFSET = 0x355
COLOR_OFFSETS = {"scale_color": 0x28A, "needle_color": 0x2A6, "needle_frame_color": 0x223}


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height (须与 width 相等)"],
        "widget_fields": {
            "address": WORD_ADDRESS_FORMAT,
            "description": "单行文字",
        },
        "blob_properties": {
            "transparent": "boolean，默认 true",
            "show_scale": "boolean，使用刻度，默认 true",
            "show_frame": "boolean，外框，默认 false",
            "major_ticks": "主标记数量（正数，默认 4）",
            "minor_ticks": "副标记数量（非负数，默认 2）",
            "tick_length": "刻度长度 1–255（默认 10）",
            "needle_width": "指针宽度 1–100（默认 4）",
            "needle_length": "指针长度 1–255（默认 49）",
            "center_radius": "中心点半径 0–255（默认 7）",
            "center_shape": list(CENTER_SHAPES),
            "min_value": "最小值（有限实数，默认 0）",
            "max_value": "最大值（有限实数，默认 100）",
            "show_range_labels": "boolean，显示数值范围标示，默认 false",
            "show_scale_symbols": "boolean，使用刻度符号，默认 false",
            "security_enabled": "boolean",
            "security_address": BIT_ADDRESS_FORMAT,
            "security_condition": ["ON", "OFF"],
            "security_action": list(SECURITY_ACTIONS),
            "user_category": list(USER_CATEGORIES),
            "use_picture": "boolean，默认 true",
            "use_vector": "boolean，默认 false",
            "image_asset_id": "自定义图片素材 ID",
            **dict.fromkeys(COLOR_OFFSETS, "#RRGGBB 颜色"),
        },
        "limitations": [
            "表针为正方形控件，width 与 height 须相等。",
        ],
    }


def _local_word_address(address, field):
    areas = "|".join(sorted(LOCAL_WORD_AREAS, key=len, reverse=True))
    m = re.fullmatch(rf"({areas})-([0-9]+)", address, re.IGNORECASE) if isinstance(address, str) else None
    if not m:
        raise ValueError(f"{field} 仅支持 {WORD_ADDRESS_FORMAT}。")
    area = next(k for k in LOCAL_WORD_AREAS if k.casefold() == m[1].casefold())
    return LOCAL_WORD_AREAS[area], _text(m[2], field)


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_HASH or len(geometry) != len(raw):
        raise ValueError("meter 模板指纹与属性布局不符。")
    if widget.get("width") != widget.get("height"):
        raise ValueError("meter（表针）为正方形控件，width 与 height 必须相等。")
    if widget.get("mode") or widget.get("label"):
        raise ValueError("meter 不使用 mode 或 label；属性请通过 blob_properties 指定。")
    props = widget["blob_properties"]
    security_fields = {"security_address", "security_condition", "security_action"}
    allowed = {
        "transparent", "show_scale", "show_frame",
        "major_ticks", "minor_ticks", "tick_length",
        "needle_width", "needle_length", "center_radius", "center_shape",
        "min_value", "max_value", "show_range_labels", "show_scale_symbols",
        "security_enabled", *security_fields, "user_category",
        "use_picture", "use_vector", "image_asset_id", *COLOR_OFFSETS,
    }
    if unknown := props.keys() - allowed:
        raise ValueError(f"meter 尚无 Blob 写入规则：{', '.join(sorted(unknown))}。")

    buf = bytearray(geometry)
    for key in ("transparent", "show_scale", "show_frame", "show_range_labels",
                "show_scale_symbols", "security_enabled", "use_picture", "use_vector"):
        if key in props and type(props[key]) is not bool:
            raise ValueError(f"{key} 须为布尔值。")

    if "transparent" in props:
        buf[0xFB] = 1 if props["transparent"] else 0
    if "center_shape" in props:
        buf[0xFC] = _enum(CENTER_SHAPES, props["center_shape"], "center_shape")
    if "show_range_labels" in props:
        buf[0xFD] = (buf[0xFD] & ~0x01) | (1 if props["show_range_labels"] else 0)
    if "show_frame" in props:
        buf[0x102] = 1 if props["show_frame"] else 0
    if "show_scale" in props:
        struct.pack_into("<d", buf, 0x1D2, 1.0 if props["show_scale"] else 0.0)
    if "show_scale_symbols" in props:
        buf[0x1DD] = 1 if props["show_scale_symbols"] else 0

    for key, off, lo, hi in (("needle_length", 0xFE, 1, 255),
                             ("center_radius", 0x100, 0, 255),
                             ("tick_length", 0x1DA, 1, 255),
                             ("needle_width", 0x23A, 1, 100)):
        if key in props:
            v = props[key]
            if type(v) is not int or not lo <= v <= hi:
                raise ValueError(f"{key} 须为 {lo}–{hi} 的整数。")
            buf[off] = v

    for key, off in (("min_value", 0x17A), ("max_value", 0x182),
                     ("major_ticks", 0x19A), ("minor_ticks", 0x1A2)):
        if key in props:
            v = props[key]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValueError(f"{key} 须为有限数值。")
            struct.pack_into("<d", buf, off, float(v))

    for name, offset in COLOR_OFFSETS.items():
        if name in props:
            buf[offset:offset + 3] = rgb(props[name], name)

    if "user_category" in props:
        buf[0x151] = (buf[0x151] & ~0x0F) | _enum(USER_CATEGORIES, props["user_category"], "user_category")

    sec_enabled = props.get("security_enabled", False)
    if security_fields & props.keys():
        if props.get("security_enabled") is False:
            raise ValueError("指定安全条件时不能关闭 security_enabled。")
        sec_enabled = True
    if sec_enabled:
        cond = props.get("security_condition", "ON")
        if cond not in ("ON", "OFF"):
            raise ValueError("security_condition 支持 ON、OFF。")
        buf[0x150] = (buf[0x150] & ~0x09) | 0x01 | (0x08 if cond == "OFF" else 0)
        if "security_action" in props:
            act = _enum(SECURITY_ACTIONS, props["security_action"], "security_action")
            buf[0x150] = (buf[0x150] & ~0x06) | act

    if props.get("use_vector") is True:
        if "image_asset_id" in props or props.get("use_picture") is True:
            raise ValueError("向量图与位图只能选一项。")
        buf[0xCB:0xDB] = DEFAULT_VECTOR
        buf[BITMAP_OFFSET:BITMAP_OFFSET + 16] = bytes(16)
    if props.get("use_picture") is False:
        if "image_asset_id" in props:
            raise ValueError("关闭图片时不能同时指定 image_asset_id。")
        buf[BITMAP_OFFSET:BITMAP_OFFSET + 16] = bytes(16)
    if "image_asset_id" in props:
        if not isinstance(bitmap_reference, bytes) or len(bitmap_reference) != 16 or not any(bitmap_reference):
            raise ValueError("该 asset_id 未在当前工程中登记。")
        buf[BITMAP_OFFSET:BITMAP_OFFSET + 16] = bitmap_reference
        buf[0xCB:0xDB] = bytes(16)

    # Replace variable-length records in descending offset order.
    if "security_address" in props:
        area, rec = _local_bit_address(props["security_address"], "security_address")
        buf[0xE1] = area
        buf[0xEE:0xF4] = rec
    if address := widget.get("address"):
        area, rec = _local_word_address(address, "address")
        buf[0xDF] = area
        buf[0xE2:0xE8] = rec
    if (description := widget.get("description")) is not None:
        buf[0x79:0x7D] = _text(description, "description")
    return bytes(buf)
