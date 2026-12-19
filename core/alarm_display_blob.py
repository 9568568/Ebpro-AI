"""Encode the independently sampled native EBPro Alarm Bar (报警条) clipboard layout."""
from __future__ import annotations

import hashlib

if __package__:
    from .bit_switch_blob import _enum
    from .numeric_blob import FONT_SIZES
else:
    from bit_switch_blob import _enum
    from numeric_blob import FONT_SIZES


TEMPLATE_HASH = "5737a7402cdfc3b20c5c41c96b39efc973174f647fc4890be328459661519756"
DATE_FORMATS = {"MM/DD/YY": 0, "DD/MM/YY": 1, "DD.MM.YY": 2, "YY/MM/DD": 3}
TIME_FORMATS = {"HH:MM:SS": 0, "HH:MM": 1, "DD:HH:MM": 2, "HH": 3}
SORT_ORDERS = {"时间顺序": 0, "时间逆序": 0x20}


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "widget_fields": {},
        "blob_properties": {
            "speed": "滚动速度 1–9（默认 5）",
            "smooth_scroll": "boolean，文字平滑移动，默认 false",
            "transparent": "boolean，背景透明，默认 false",
            "date_format": list(DATE_FORMATS),
            "time_format": list(TIME_FORMATS),
            "sort_order": list(SORT_ORDERS),
            "use_vector": "boolean，默认 true；false 关闭模板向量图",
            "draw_interior": "boolean，默认 false",
            "font_size": "EBPro 原生字号",
            "italic": "boolean",
            "keep_aspect": "boolean",
        },
        "limitations": [
            "报警条展示工程中已配置的事件/报警登录内容。",
        ],
    }


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_HASH or len(geometry) != len(raw):
        raise ValueError("alarm_display 模板指纹与属性布局不符。")
    if bitmap_reference is not None or widget.get("mode") or widget.get("label") or widget.get("address") or widget.get("description"):
        raise ValueError("alarm_display 不使用 address/mode/label/description；属性请通过 blob_properties 指定。")
    props = widget["blob_properties"]
    allowed = {
        "speed", "smooth_scroll", "transparent",
        "date_format", "time_format", "sort_order",
        "use_vector", "draw_interior", "font_size", "italic", "keep_aspect",
    }
    if unknown := props.keys() - allowed:
        raise ValueError(f"alarm_display 尚无 Blob 写入规则：{', '.join(sorted(unknown))}。")

    buf = bytearray(geometry)
    for key in ("smooth_scroll", "transparent", "use_vector", "draw_interior", "italic", "keep_aspect"):
        if key in props and type(props[key]) is not bool:
            raise ValueError(f"{key} 须为布尔值。")

    if "speed" in props:
        sp = props["speed"]
        if type(sp) is not int or not 1 <= sp <= 9:
            raise ValueError("speed 须为 1–9 的整数。")
        buf[0x18B] = (buf[0x18B] & 0xF0) | sp
    if "smooth_scroll" in props:
        buf[0x18B] = (buf[0x18B] & ~0x80) | (0x80 if props["smooth_scroll"] else 0)
    if "transparent" in props:
        val = 0xFF if props["transparent"] else 0x00
        buf[0x240] = val
        buf[0x25C] = val
    if "date_format" in props:
        buf[0xFD] = _enum(DATE_FORMATS, props["date_format"], "date_format")
    if "time_format" in props:
        buf[0xFC] = _enum(TIME_FORMATS, props["time_format"], "time_format")
    if "sort_order" in props:
        buf[0xFB] = (buf[0xFB] & ~0x20) | _enum(SORT_ORDERS, props["sort_order"], "sort_order")
    if props.get("use_vector") is False:
        buf[0xCB:0xDB] = bytes(16)
    if "draw_interior" in props:
        buf[0x153] = 1 if props["draw_interior"] else 0
    if "font_size" in props:
        sz = props["font_size"]
        if type(sz) is not int or sz not in FONT_SIZES:
            raise ValueError("font_size 须使用 EBPro 原生字号。")
        buf[0x234] = sz
    if "italic" in props:
        buf[0x242] = (buf[0x242] & ~0x02) | (0x02 if props["italic"] else 0)
    if "keep_aspect" in props:
        buf[0x1F9] = (buf[0x1F9] & ~0x20) | (0x20 if props["keep_aspect"] else 0)
    return bytes(buf)
