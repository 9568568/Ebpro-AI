"""Encode the independently sampled native EBPro Pie Chart (圆饼图) clipboard layout."""
from __future__ import annotations

import hashlib
import struct

if __package__:
    from .bar_graph_blob import (
        BIT_ADDRESS_FORMAT,
        WORD_ADDRESS_FORMAT,
        _parse_area_digits,
        _utf8_record,
    )
    from .bit_switch_blob import LOCAL_BIT_AREAS, _enum
    from .numeric_blob import FONT_SIZES, LOCAL_WORD_AREAS
else:
    from bar_graph_blob import (
        BIT_ADDRESS_FORMAT,
        WORD_ADDRESS_FORMAT,
        _parse_area_digits,
        _utf8_record,
    )
    from bit_switch_blob import LOCAL_BIT_AREAS, _enum
    from numeric_blob import FONT_SIZES, LOCAL_WORD_AREAS


TEMPLATE_HASH = "ca20a23621a2574782367ebc973b31af07ca40c8b7959a1be37c961bc36f7734"
LABEL_STYLES = {"数据": 1, "百分比": 2}


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height (须与 width 相等)"],
        "widget_fields": {
            "address": WORD_ADDRESS_FORMAT,
            "description": "单行文字",
        },
        "blob_properties": {
            "label_style": list(LABEL_STYLES),
            "font_family": "已安装字体，例如 Arial、黑体、仿宋",
            "font_size": "EBPro 原生字号（默认 20）",
            "security_enabled": "boolean",
            "security_address": BIT_ADDRESS_FORMAT,
            "keep_aspect": "boolean",
        },
        "limitations": [
            "圆饼图为正方形控件，width 与 height 须相等；默认 4 通道。",
        ],
    }


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_HASH or len(geometry) != len(raw):
        raise ValueError("pie_chart 模板指纹与属性布局不符。")
    if widget.get("width") != widget.get("height"):
        raise ValueError("pie_chart（圆饼图）为正方形控件，width 与 height 必须相等。")
    if bitmap_reference is not None or widget.get("mode") or widget.get("label"):
        raise ValueError("pie_chart 不使用 mode、label 或 image_asset_id；属性请通过 blob_properties 指定。")
    props = widget["blob_properties"]
    allowed = {"label_style", "font_family", "font_size", "security_enabled", "security_address", "keep_aspect"}
    if unknown := props.keys() - allowed:
        raise ValueError(f"pie_chart 尚无 Blob 写入规则：{', '.join(sorted(unknown))}。")

    buf = bytearray(geometry)
    l, t, r, b = struct.unpack_from("<4i", buf, 0x18)
    if any(not -32768 <= v <= 32767 for v in (l, t, r, b)):
        raise ValueError("pie_chart 坐标超出 int16 范围。")
    struct.pack_into("<4h", buf, 0xA4, l, t, r, b)

    for key in ("security_enabled", "keep_aspect"):
        if key in props and type(props[key]) is not bool:
            raise ValueError(f"{key} 须为布尔值。")

    if "label_style" in props:
        buf[0x166] = _enum(LABEL_STYLES, props["label_style"], "label_style")
    if "font_size" in props:
        sz = props["font_size"]
        if type(sz) is not int or sz not in FONT_SIZES:
            raise ValueError("font_size 须使用 EBPro 原生字号。")
        buf[0x170] = sz
    if "keep_aspect" in props:
        buf[0xAC] = (buf[0xAC] & ~0x02) | (0x02 if props["keep_aspect"] else 0)

    sec_enabled = props.get("security_enabled", False)
    if "security_address" in props:
        if props.get("security_enabled") is False:
            raise ValueError("指定 security_address 时不能关闭 security_enabled。")
        sec_enabled = True
    if sec_enabled:
        buf[0x83] |= 0x01

    # Replace variable-length records in descending offset order.
    if "font_family" in props:
        buf[0x169:0x170] = _utf8_record(props["font_family"], "font_family")
    if address := widget.get("address"):
        area, rec = _parse_area_digits(address, LOCAL_WORD_AREAS, WORD_ADDRESS_FORMAT, "address")
        buf[0x14C] = area
        buf[0x14D:0x150] = rec
    if "security_address" in props:
        area, rec = _parse_area_digits(props["security_address"], LOCAL_BIT_AREAS, BIT_ADDRESS_FORMAT, "security_address")
        buf[0x8F] = area
        buf[0x90:0x93] = rec
    if (description := widget.get("description")) is not None:
        buf[0x81:0x83] = _utf8_record(description, "description")
    return bytes(buf)
