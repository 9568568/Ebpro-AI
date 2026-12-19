"""Encode the independently sampled native EBPro Combo Button (复合式多功能按钮) clipboard layout."""
from __future__ import annotations

import hashlib
import struct

if __package__:
    from .bar_graph_blob import BIT_ADDRESS_FORMAT, _parse_area_digits, _utf8_record
    from .bit_switch_blob import DEFAULT_VECTOR, LOCAL_BIT_AREAS, MIN_PRESS
else:
    from bar_graph_blob import BIT_ADDRESS_FORMAT, _parse_area_digits, _utf8_record
    from bit_switch_blob import DEFAULT_VECTOR, LOCAL_BIT_AREAS, MIN_PRESS


TEMPLATE_HASH = "36cb1452300816a6242b974d9467f489933a9bc28999cbcee533c72f6d92c7cc"
BITMAP_OFFSET = 0x10B


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "widget_fields": {
            "description": "单行文字",
        },
        "blob_properties": {
            "confirm_before_operation": "boolean",
            "min_press_ms": list(MIN_PRESS),
            "sound_enabled": "boolean",
            "security_enabled": "boolean",
            "security_address": BIT_ADDRESS_FORMAT,
            "use_picture": "boolean，默认 true",
            "use_vector": "boolean，默认 false",
            "image_asset_id": "自定义图片素材 ID",
            "keep_aspect": "boolean",
        },
        "limitations": [
            "复合动作列表可在 EBPro 属性窗口“一般属性”中继续追加具体写位/写字/换页步骤。",
            "内部同步写入 int16 矩形（0x00A4），坐标须在 -32768..32767 范围内。",
        ],
    }


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_HASH or len(geometry) != len(raw):
        raise ValueError("combo_button 模板指纹与属性布局不符。")
    if widget.get("address") or widget.get("mode") or widget.get("label"):
        raise ValueError("combo_button 不使用 address/mode/label；属性请通过 blob_properties 指定。")
    props = widget["blob_properties"]
    allowed = {
        "confirm_before_operation", "min_press_ms", "sound_enabled",
        "security_enabled", "security_address",
        "use_picture", "use_vector", "image_asset_id", "keep_aspect",
    }
    if unknown := props.keys() - allowed:
        raise ValueError(f"combo_button 尚无 Blob 写入规则：{', '.join(sorted(unknown))}。")

    buf = bytearray(geometry)
    l, t, r, b = struct.unpack_from("<4i", buf, 0x18)
    if any(not -32768 <= v <= 32767 for v in (l, t, r, b)):
        raise ValueError("combo_button 坐标超出 int16 范围。")
    struct.pack_into("<4h", buf, 0xA4, l, t, r, b)

    for key in ("confirm_before_operation", "sound_enabled", "security_enabled",
                "use_picture", "use_vector", "keep_aspect"):
        if key in props and type(props[key]) is not bool:
            raise ValueError(f"{key} 须为布尔值。")

    if "confirm_before_operation" in props:
        buf[0xB8] = 1 if props["confirm_before_operation"] else 0
    if "min_press_ms" in props:
        dur = props["min_press_ms"]
        if type(dur) is not int or dur not in MIN_PRESS:
            raise ValueError("min_press_ms 支持 0、100、200 毫秒。")
        buf[0xB9] = MIN_PRESS[dur]
    if "sound_enabled" in props:
        buf[0xBD] = 1 if props["sound_enabled"] else 0
    if "keep_aspect" in props:
        buf[0xAC] = (buf[0xAC] & ~0x02) | (0x02 if props["keep_aspect"] else 0)

    if props.get("use_vector") is True:
        if "image_asset_id" in props or props.get("use_picture") is True:
            raise ValueError("向量图与位图只能选一项。")
        buf[0xCE:0xDE] = DEFAULT_VECTOR
        buf[BITMAP_OFFSET:BITMAP_OFFSET + 16] = bytes(16)
    if props.get("use_picture") is False:
        if "image_asset_id" in props:
            raise ValueError("关闭图片时不能同时指定 image_asset_id。")
        buf[BITMAP_OFFSET:BITMAP_OFFSET + 16] = bytes(16)
    if "image_asset_id" in props:
        if not isinstance(bitmap_reference, bytes) or len(bitmap_reference) != 16 or not any(bitmap_reference):
            raise ValueError("该 asset_id 未在当前工程中登记。")
        buf[BITMAP_OFFSET:BITMAP_OFFSET + 16] = bitmap_reference
        buf[0xCE:0xDE] = bytes(16)

    sec_enabled = props.get("security_enabled", False)
    if "security_address" in props:
        if props.get("security_enabled") is False:
            raise ValueError("指定 security_address 时不能关闭 security_enabled。")
        sec_enabled = True
    if sec_enabled:
        buf[0x83] |= 0x01

    if "security_address" in props:
        area, rec = _parse_area_digits(props["security_address"], LOCAL_BIT_AREAS, BIT_ADDRESS_FORMAT, "security_address")
        buf[0x8F] = area
        buf[0x90:0x93] = rec
    if (description := widget.get("description")) is not None:
        buf[0x81:0x83] = _utf8_record(description, "description")
    return bytes(buf)
