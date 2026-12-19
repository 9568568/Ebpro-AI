"""Encode the independently sampled native EBPro Option List (项目选单) clipboard layout."""
from __future__ import annotations

import hashlib
import re
import struct
import unicodedata

if __package__:
    from .bit_switch_blob import (
        ADDRESS_FORMAT as BIT_ADDRESS_FORMAT,
        SAFETY_ACTIONS,
        USER_RESTRICTIONS,
        _enum,
        _local_address as _local_bit_address,
        _text,
    )
    from .drawing_blob import rgb
    from .numeric_blob import FONT_SIZES, LOCAL_WORD_AREAS, _windows_font_extent
else:
    from bit_switch_blob import (
        ADDRESS_FORMAT as BIT_ADDRESS_FORMAT,
        SAFETY_ACTIONS,
        USER_RESTRICTIONS,
        _enum,
        _local_address as _local_bit_address,
        _text,
    )
    from drawing_blob import rgb
    from numeric_blob import FONT_SIZES, LOCAL_WORD_AREAS, _windows_font_extent


TEMPLATE_HASH = "63af5b84e78c071923e895b0b7b190cd740228450e1fe7a31302c5de5263f5a2"
WORD_ADDRESS_FORMAT = "Local HMI 字地址 AREA-数字（支持 LW、RW、RW_A、RWI、EM0–EM15）"
MODES = {"下拉式选单": 1, "清单": 0}
DIRECTIONS = {"往下": 0, "往上": 0x20}
COLOR_OFFSETS = {"font_color": 0x245, "background_color": 0x15D, "selection_color": 0x21A,
                 "interior_color": 0x202, "frame_color": 0x206}
MAX_OPTIONS = 64
MAX_OPTION_TEXT_UNITS = 254


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "widget_fields": {
            "address": WORD_ADDRESS_FORMAT,
            "description": "单行文字",
            "mode": list(MODES),
        },
        "blob_properties": {
            "direction": list(DIRECTIONS),
            "confirm_before_operation": "boolean",
            "security_enabled": "boolean",
            "security_address": BIT_ADDRESS_FORMAT,
            "security_condition": ["ON", "OFF"],
            "security_action": list(SAFETY_ACTIONS),
            "user_restriction": list(USER_RESTRICTIONS),
            "use_vector": "boolean，默认 true；false 关闭模板向量图",
            "draw_interior": "boolean，默认 true",
            "draw_frame": "boolean，默认 true",
            "font_family": "已安装字体，例如仿宋、黑体、Arial",
            "font_size": "EBPro 原生字号",
            "italic": "boolean",
            "underline": "boolean",
            "keep_aspect": "boolean",
            **dict.fromkeys(COLOR_OFFSETS, "#RRGGBB 颜色"),
            "options": f"1–{MAX_OPTIONS} 条非空单行文字，项目值从 0 起依次递增",
        },
        "limitations": [
            "options 使用预设项目资料。省略时沿用模板，错误状态不作为可选项目。",
        ],
    }


def _local_word_address(address, field):
    areas = "|".join(sorted(LOCAL_WORD_AREAS, key=len, reverse=True))
    m = re.fullmatch(rf"({areas})-([0-9]+)", address, re.IGNORECASE) if isinstance(address, str) else None
    if not m:
        raise ValueError(f"{field} 仅支持 {WORD_ADDRESS_FORMAT}。")
    area = next(k for k in LOCAL_WORD_AREAS if k.casefold() == m[1].casefold())
    return LOCAL_WORD_AREAS[area], _text(m[2], field)


def _write_options(buf, options, font):
    if not isinstance(options, list) or not 1 <= len(options) <= MAX_OPTIONS:
        raise ValueError(f"options 须为包含 1–{MAX_OPTIONS} 条文字的列表。")
    if any(not isinstance(value, str) or not value.strip() or
           any(unicodedata.category(char) in {"Cc", "Cs", "Zl", "Zp"} for char in value) for value in options):
        raise ValueError("options 每项须为非空单行文字。")

    # The archive counts the unselectable error state as the final slot.
    # Editor samples with 1, 3 and 4 options contain the same three counters.
    state_count = len(options) + 1
    buf[0x104] = buf[0x181] = buf[0x1D7] = state_count
    error_label = buf[0x24C:0x268]
    font_record = _text(font, "font_family")
    left, top, right, bottom = struct.unpack_from("<4i", buf, 0x18)
    record = bytearray(buf[0x23C:0x24C])
    labels = []
    for value in options:
        text = _text(value, "options")
        width, height = _windows_font_extent(font, record[0], value, allow_substitute=True)
        struct.pack_into("<2i", record, 1, left + max(0, right - left + 1 - width) // 2,
                         top + max(0, bottom - top + 1 - height) // 2)
        labels.append(text + font_record + record)
    buf[0x230:0x268] = b"".join(labels) + error_label

    # The first two decimal values are in the template. Further entries reuse
    # its value-record class, with an ASCII byte count and the decimal digits.
    values = []
    for number in range(2, state_count):
        text = str(number).encode("ascii")
        values.append(b"\x03\x80" + struct.pack("<I", len(text)) + text)
    buf[0x1A0:0x1A0] = b"".join(values)
    buf[0x118:0x118] = b"\x01\x00\x00\x01\x00\x02" * (state_count - 2)


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_HASH or len(geometry) != len(raw):
        raise ValueError("option_list 模板指纹与属性布局不符。")
    if bitmap_reference is not None or widget.get("label"):
        raise ValueError("option_list 不使用 label 或 image_asset_id；属性请通过 blob_properties 指定。")
    props = widget["blob_properties"]
    security_fields = {"security_address", "security_condition", "security_action"}
    allowed = {
        "direction", "confirm_before_operation",
        "security_enabled", *security_fields, "user_restriction",
        "use_vector", "draw_interior", "draw_frame",
        "font_family", "font_size", "italic", "underline", "keep_aspect", "options", *COLOR_OFFSETS,
    }
    if unknown := props.keys() - allowed:
        raise ValueError(f"option_list 尚无 Blob 写入规则：{', '.join(sorted(unknown))}。")

    buf = bytearray(geometry)
    for key in ("confirm_before_operation", "security_enabled", "use_vector",
                "draw_interior", "draw_frame", "italic", "underline", "keep_aspect"):
        if key in props and type(props[key]) is not bool:
            raise ValueError(f"{key} 须为布尔值。")

    if mode := widget.get("mode"):
        if mode not in MODES:
            raise ValueError(f"option_list 不支持此模式：{mode!r}。")
        buf[0xFB] = (buf[0xFB] & ~0x01) | MODES[mode]

    if "direction" in props:
        buf[0xFB] = (buf[0xFB] & ~0x20) | _enum(DIRECTIONS, props["direction"], "direction")

    if "confirm_before_operation" in props:
        buf[0x157] = 1 if props["confirm_before_operation"] else 0

    if "user_restriction" in props:
        buf[0x159] = _enum(USER_RESTRICTIONS, props["user_restriction"], "user_restriction")

    sec_enabled = props.get("security_enabled", False)
    if security_fields & props.keys():
        if props.get("security_enabled") is False:
            raise ValueError("指定安全条件时不能关闭 security_enabled。")
        sec_enabled = True
    if sec_enabled:
        cond = props.get("security_condition", "ON")
        if cond not in ("ON", "OFF"):
            raise ValueError("security_condition 支持 ON、OFF。")
        buf[0x158] = (buf[0x158] & ~0x09) | 0x01 | (0x08 if cond == "OFF" else 0)
        if "security_action" in props:
            act = _enum(SAFETY_ACTIONS, props["security_action"], "security_action")
            buf[0x158] = (buf[0x158] & ~0x06) | act

    if props.get("use_vector") is False:
        buf[0xCB:0xDB] = bytes(16)
    if "draw_interior" in props:
        buf[0x15B] = 1 if props["draw_interior"] else 0
    if "draw_frame" in props:
        buf[0x15C] = 1 if props["draw_frame"] else 0
    if "keep_aspect" in props:
        buf[0x201] = (buf[0x201] & ~0x20) | (0x20 if props["keep_aspect"] else 0)

    for name, offset in COLOR_OFFSETS.items():
        if name in props:
            buf[offset:offset + 3] = rgb(props[name], name)

    if "font_size" in props:
        size = props["font_size"]
        if type(size) is not int or size not in FONT_SIZES:
            raise ValueError("font_size 须使用 EBPro 原生字号。")
        buf[0x23C] = size

    style_bits = 0
    if props.get("italic"):
        style_bits |= 0x02
    if props.get("underline"):
        style_bits |= 0x04
    if "italic" in props or "underline" in props:
        buf[0x24A] = (buf[0x24A] & ~0x06) | style_bits
        buf[0x266] = (buf[0x266] & ~0x06) | style_bits

    # Replace variable-length records in descending offset order.
    font = props.get("font_family", "仿宋")
    if not isinstance(font, str) or not font.strip():
        raise ValueError("font_family 须为非空字体名。")
    if "options" in props:
        _write_options(buf, props["options"], font)
    elif "font_family" in props:
        buf[0x234:0x23C] = _text(font, "font_family")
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
