"""Encode the independently sampled native EBPro Alarm Display Table (报警显示) clipboard layout."""
from __future__ import annotations

import hashlib

if __package__:
    from .bit_switch_blob import _enum, _text
    from .numeric_blob import FONT_SIZES
else:
    from bit_switch_blob import _enum, _text
    from numeric_blob import FONT_SIZES


TEMPLATE_HASH = "3596f3fd680716eea8a4363bc98f4c2ec8c7da9993611542fa95e8aa0843c58e"
DATE_FORMATS = {"MM/DD/YY": 0, "DD/MM/YY": 1, "DD.MM.YY": 2, "YY/MM/DD": 3}
TIME_FORMATS = {"HH:MM:SS": 0, "HH:MM": 1, "DD:HH:MM": 2, "HH": 3}
SORT_ORDERS = {"顺序": 0, "逆序": 0x20}
SORT_BY = {"优先等级": 0, "发生次数": 0x40}


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "widget_fields": {
            "description": "单行文字",
        },
        "blob_properties": {
            "transparent": "boolean，背景透明，默认 false",
            "date_format": list(DATE_FORMATS),
            "time_format": list(TIME_FORMATS),
            "sort_order": list(SORT_ORDERS),
            "sort_by": list(SORT_BY),
            "use_vector": "boolean，默认 true；false 关闭模板向量图",
            "draw_interior": "boolean，默认 false",
            "font_size": "EBPro 原生字号",
            "italic": "boolean",
            "keep_aspect": "boolean",
        },
        "limitations": [
            "报警显示表格展示工程中已配置的事件/报警登录内容。",
        ],
    }


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_HASH or len(geometry) != len(raw):
        raise ValueError("alarm_table 模板指纹与属性布局不符。")
    if bitmap_reference is not None or widget.get("mode") or widget.get("label") or widget.get("address"):
        raise ValueError("alarm_table 不使用 address/mode/label；属性请通过 blob_properties 指定。")
    props = widget["blob_properties"]
    allowed = {
        "transparent", "date_format", "time_format", "sort_order", "sort_by",
        "use_vector", "draw_interior", "font_size", "italic", "keep_aspect",
    }
    if unknown := props.keys() - allowed:
        raise ValueError(f"alarm_table 尚无 Blob 写入规则：{', '.join(sorted(unknown))}。")

    buf = bytearray(geometry)
    for key in ("transparent", "use_vector", "draw_interior", "italic", "keep_aspect"):
        if key in props and type(props[key]) is not bool:
            raise ValueError(f"{key} 须为布尔值。")

    if "transparent" in props:
        val = 0xFF if props["transparent"] else 0x00
        buf[0x23F] = val
        buf[0x25B] = val
    if "date_format" in props:
        buf[0xFD] = _enum(DATE_FORMATS, props["date_format"], "date_format")
    if "time_format" in props:
        buf[0xFC] = _enum(TIME_FORMATS, props["time_format"], "time_format")
    if "sort_order" in props:
        buf[0xFB] = (buf[0xFB] & ~0x20) | _enum(SORT_ORDERS, props["sort_order"], "sort_order")
    if "sort_by" in props:
        buf[0xFB] = (buf[0xFB] & ~0x40) | _enum(SORT_BY, props["sort_by"], "sort_by")
    if props.get("use_vector") is False:
        buf[0xCB:0xDB] = bytes(16)
    if "draw_interior" in props:
        buf[0x153] = 1 if props["draw_interior"] else 0
    if "font_size" in props:
        sz = props["font_size"]
        if type(sz) is not int or sz not in FONT_SIZES:
            raise ValueError("font_size 须使用 EBPro 原生字号。")
        buf[0x233] = sz
    if "italic" in props:
        buf[0x241] = (buf[0x241] & ~0x02) | (0x02 if props["italic"] else 0)
    if "keep_aspect" in props:
        buf[0x1F8] = (buf[0x1F8] & ~0x20) | (0x20 if props["keep_aspect"] else 0)

    if (description := widget.get("description")) is not None:
        buf[0x79:0x7D] = _text(description, "description")
    return bytes(buf)
