"""Encode the independently sampled native EBPro Trend Display (趋势图) clipboard layout."""
from __future__ import annotations

import hashlib
import math
import struct

if __package__:
    from .bit_switch_blob import _enum, _text
else:
    from bit_switch_blob import _enum, _text


TEMPLATE_HASH = "129afd2dde30261fc78bdcd4d0f981b5e1565e4b3c6251d5d7cf2afd09451d56"
X_AXIS_MODES = {"pixel": 0, "time": 1}
DATE_FORMATS = {"MM/DD/YY": 0, "DD/MM/YY": 2, "DD.MM.YY": 4, "YY/MM/DD": 6}


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "widget_fields": {
            "description": "单行文字",
        },
        "blob_properties": {
            "sampling_index": [1],
            "x_axis_mode": list(X_AXIS_MODES),
            "distance": "绘点距离/像素数 1–65535（默认 100）",
            "transparent": "boolean，默认 false",
            "show_scroll_buttons": "boolean，使用画面滚动控制按钮，默认 true",
            "show_grid": "boolean，显示网格，默认 false",
            "relative_time": "boolean，相对时间模式，默认 false",
            "show_time": "boolean，显示时间，默认 false",
            "show_date": "boolean，显示日期，默认 true",
            "date_format": list(DATE_FORMATS),
            "channel_1_width": "通道 1 线宽 1–8（默认 2）",
            "channel_1_min": "通道 1 最小值（有限实数，默认 0）",
            "channel_1_max": "通道 1 最大值（有限实数，默认 100）",
            "channel_1_dynamic_range": "boolean，通道 1 上下限取自寄存器，默认 false",
            "use_vector": "boolean，默认 true；false 关闭模板向量图",
            "draw_interior": "boolean，默认 false",
            "keep_aspect": "boolean",
        },
        "limitations": [
            "工程中须先配置第 1 组资料取样，趋势图读取该组的通道 1。",
        ],
    }


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_HASH or len(geometry) != len(raw):
        raise ValueError("trend_display 模板指纹与属性布局不符。")
    if bitmap_reference is not None or widget.get("mode") or widget.get("label") or widget.get("address"):
        raise ValueError("trend_display 绑定资料取样索引，不使用 address/mode/label；属性请通过 blob_properties 指定。")
    props = widget["blob_properties"]
    allowed = {
        "sampling_index", "x_axis_mode", "distance", "transparent", "show_scroll_buttons",
        "show_grid", "relative_time", "show_time", "show_date", "date_format",
        "channel_1_width", "channel_1_min", "channel_1_max", "channel_1_dynamic_range",
        "use_vector", "draw_interior", "keep_aspect",
    }
    if unknown := props.keys() - allowed:
        raise ValueError(f"trend_display 尚无 Blob 写入规则：{', '.join(sorted(unknown))}。")
    sampling_index = props.get("sampling_index", 1)
    if type(sampling_index) is not int or sampling_index != 1:
        raise ValueError("趋势图目前仅支持已验证的资料取样编号 1。")

    buf = bytearray(geometry)
    for key in ("transparent", "show_scroll_buttons", "show_grid", "relative_time",
                "show_time", "show_date", "channel_1_dynamic_range",
                "use_vector", "draw_interior", "keep_aspect"):
        if key in props and type(props[key]) is not bool:
            raise ValueError(f"{key} 须为布尔值。")

    if "x_axis_mode" in props:
        buf[0xA5D] = _enum(X_AXIS_MODES, props["x_axis_mode"], "x_axis_mode")
    if "distance" in props:
        d = props["distance"]
        if type(d) is not int or not 1 <= d <= 65535:
            raise ValueError("distance 须为 1–65535 的整数。")
        struct.pack_into("<H", buf, 0xFA, d)
    if "transparent" in props:
        buf[0xF5] = 0xFE if props["transparent"] else 0x00
    if "show_scroll_buttons" in props:
        buf[0x195:0x197] = b"\x22\x02" if props["show_scroll_buttons"] else b"\x11\x01"
    if "show_grid" in props:
        buf[0xF3] = (buf[0xF3] & ~0x80) | (0x80 if props["show_grid"] else 0)
    if "relative_time" in props:
        buf[0x162] = (buf[0x162] & ~0x04) | (0x04 if props["relative_time"] else 0)

    if "show_time" in props:
        buf[0xA5E] = (buf[0xA5E] & ~0x10) | (0x10 if props["show_time"] else 0)
    if "show_date" in props:
        buf[0xA5E] = (buf[0xA5E] & ~0x01) | (0x01 if props["show_date"] else 0)
    if "date_format" in props:
        fmt = _enum(DATE_FORMATS, props["date_format"], "date_format")
        buf[0xA5E] = (buf[0xA5E] & ~0x06) | fmt

    if "channel_1_width" in props:
        w = props["channel_1_width"]
        if type(w) is not int or not 1 <= w <= 8:
            raise ValueError("channel_1_width 须为 1–8 的整数。")
        buf[0x19C] = w
    for key, off in (("channel_1_min", 0x1AF), ("channel_1_max", 0x1B7)):
        if key in props:
            val = props[key]
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
                raise ValueError(f"{key} 须为有限数值。")
            struct.pack_into("<d", buf, off, float(val))
    if "channel_1_dynamic_range" in props:
        buf[0x1271] = 1 if props["channel_1_dynamic_range"] else 0

    if props.get("use_vector") is False:
        buf[0xC3:0xD3] = bytes(16)
    if "draw_interior" in props:
        buf[0x14B] = 1 if props["draw_interior"] else 0
    if "keep_aspect" in props:
        buf[0xAB7] = (buf[0xAB7] & ~0x20) | (0x20 if props["keep_aspect"] else 0)

    if (description := widget.get("description")) is not None:
        buf[0x79:0x7D] = _text(description, "description")
    return bytes(buf)
