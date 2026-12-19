"""Encode the independently sampled native EBPro ASCII (字符) clipboard layout."""
from __future__ import annotations

import hashlib
import re
import struct

if __package__:
    from .bit_switch_blob import _enum, _local_address as _local_bit_address, _text
    from .drawing_blob import rgb
    from .numeric_blob import (
        FONT_SIZES,
        HORIZONTAL_POSITIONS,
        INPUT_MODES,
        LOCAL_WORD_AREAS,
        SECURITY_ACTIONS,
        TEXT_ALIGNMENTS,
        USER_CATEGORIES,
        VERTICAL_POSITIONS,
        _windows_font_extent,
    )
else:
    from bit_switch_blob import _enum, _local_address as _local_bit_address, _text
    from drawing_blob import rgb
    from numeric_blob import (
        FONT_SIZES,
        HORIZONTAL_POSITIONS,
        INPUT_MODES,
        LOCAL_WORD_AREAS,
        SECURITY_ACTIONS,
        TEXT_ALIGNMENTS,
        USER_CATEGORIES,
        VERTICAL_POSITIONS,
        _windows_font_extent,
    )


TEMPLATE_HASH = "ca0f82fcbdaec65486217e52e18ecdb7960ba5f219fde9c092c88df07d26d2d9"
# Calibrated on the single-line iP template against EBPro 6.10.02.421s.
MAX_WORD_COUNT = 64
WORD_COUNT_OFFSET = 0xF7
PREVIEW_OFFSET = 0x206
COLOR_OFFSETS = {"font_color": 0x21F, "interior_color": 0x1D8, "frame_color": 0x1DC}
WORD_ADDRESS_FORMAT = "Local HMI 字地址 AREA-数字（支持 LW、RW、RW_A、RWI、EM0–EM15）"
ENCODINGS = {
    "UTF-8 (预设)": (0x00, 0x00, "AA"),
    "Unicode": (0x35, 0x82, "U"),
    "GB code": (0x45, 0x82, "G"),
    "GB code (高低字节转换)": (0x55, 0x82, "G"),
}
BOOL_FLAGS = {
    "byte_swap": (0xFB, 0x04, False),
    "password": (0xFB, 0x10, False),
    "input_sequence_enabled": (0xFC, 0x02, False),
    "use_popup_keypad": (0xFE, 0x60, True),
    "hide_window_controls": (0x100, 0x02, False),
    "sound_enabled": (0x152, 0x01, False),
    "draw_interior": (0x153, 0x01, False),
    "draw_frame": (0x154, 0x01, False),
    "keep_aspect": (0x1D7, 0x20, False),
}


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "widget_fields": {
            "address": WORD_ADDRESS_FORMAT,
            "description": "单行文字",
        },
        "blob_properties": {
            **dict.fromkeys(BOOL_FLAGS, "boolean"),
            "encoding": list(ENCODINGS),
            "word_count": f"1–{MAX_WORD_COUNT} 字（默认 1；UTF-8 下每字容纳 2 个单字节字符）",
            "input_enabled": "boolean，默认 true；false 生成只读 ASCII 显示控件",
            "input_mode": list(INPUT_MODES),
            "keypad_window": "弹出键盘窗口号（0–65535，默认 60）",
            "use_vector": "boolean，false 关闭模板向量图",
            "security_enabled": "boolean",
            "security_address": "Local HMI 位地址（例如 LB-15）",
            "security_condition": ["ON", "OFF"],
            "security_action": list(SECURITY_ACTIONS),
            "user_category": list(USER_CATEGORIES),
            "font_family": "已安装字体，例如仿宋、黑体、Arial",
            "font_size": "EBPro 原生字号",
            **dict.fromkeys(COLOR_OFFSETS, "#RRGGBB 颜色"),
            "text_alignment": list(TEXT_ALIGNMENTS),
            "horizontal_position": list(HORIZONTAL_POSITIONS),
            "vertical_position": list(VERTICAL_POSITIONS),
        },
        "limitations": [
            "当前模板默认启用输入，编码为 UTF-8 (预设)。",
            "只读模式（input_enabled=false）不接受输入类属性（input_mode、use_popup_keypad、hide_window_controls、sound_enabled）。",
            "多行显示布局由 EBPro 额外扩展结构管理，暂未开放 multiline 字段。",
        ],
    }


def _local_word_address(address, field):
    areas = "|".join(sorted(LOCAL_WORD_AREAS, key=len, reverse=True))
    match = re.fullmatch(rf"({areas})-([0-9]+)", address, re.IGNORECASE) if isinstance(address, str) else None
    if match is None:
        raise ValueError(f"{field} 仅支持 {WORD_ADDRESS_FORMAT}。")
    area = next(name for name in LOCAL_WORD_AREAS if name.casefold() == match[1].casefold())
    return LOCAL_WORD_AREAS[area], _text(match[2], field)


def _word_count(props):
    count = props.get("word_count", 1)
    if type(count) is not int or not 1 <= count <= MAX_WORD_COUNT:
        raise ValueError(f"word_count 必须是 1–{MAX_WORD_COUNT} 的整数。")
    return count


def ascii_preview(props):
    """Return the same sample string and font used by the ASCII control."""
    count = _word_count(props)
    encoding = props.get("encoding", "UTF-8 (预设)")
    if not isinstance(encoding, str) or encoding not in ENCODINGS:
        raise ValueError(f"encoding 支持 {', '.join(ENCODINGS)}。")
    unit = ENCODINGS[encoding][2]
    preview = ("*" * len(unit) if props.get("password") else unit) * count
    return preview, props.get("font_family", "仿宋"), props.get("font_size", 16)


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_HASH or len(geometry) != len(raw):
        raise ValueError("ascii 模板指纹与属性布局不符。")
    if bitmap_reference is not None or widget.get("mode") or widget.get("label"):
        raise ValueError("ascii 控件不使用 mode、label 或 image_asset_id；属性请通过 blob_properties 指定。")
    props = widget["blob_properties"]
    security_fields = {"security_address", "security_condition", "security_action"}
    allowed = {
        *BOOL_FLAGS, *security_fields,
        "encoding", "word_count", "input_enabled", "input_mode", "keypad_window", "use_vector",
        "security_enabled", "user_category",
        "font_family", "font_size", *COLOR_OFFSETS, "text_alignment",
        "horizontal_position", "vertical_position",
    }
    if unknown := props.keys() - allowed:
        raise ValueError(f"ascii 尚无 Blob 写入规则：{', '.join(sorted(unknown))}。")

    buf = bytearray(geometry)
    count = _word_count(props)
    struct.pack_into("<H", buf, WORD_COUNT_OFFSET, count)
    preview, font, _ = ascii_preview(props)
    input_enabled = props.get("input_enabled", True)
    if type(input_enabled) is not bool:
        raise ValueError("input_enabled 必须为布尔值。")
    if not input_enabled:
        incompatible = {"input_mode", "input_sequence_enabled", "keypad_window",
                        "use_popup_keypad", "hide_window_controls", "sound_enabled"} & props.keys()
        if incompatible:
            raise ValueError(f"只读 ASCII 控件不能设置输入属性：{', '.join(sorted(incompatible))}。")

    if "encoding" in props:
        b0, b1, _ = ENCODINGS[props["encoding"]]
        buf[0x100] = (buf[0x100] & 0x02) | b0
        buf[0x101] = b1

    for key, (offset, mask, inverted) in BOOL_FLAGS.items():
        if key in props:
            val = props[key]
            if type(val) is not bool:
                raise ValueError(f"{key} 必须为布尔值。")
            set_bits = (not val) if inverted else val
            buf[offset] = (buf[offset] & ~mask) | (mask if set_bits else 0)

    if "input_mode" in props:
        mode_val = _enum(INPUT_MODES, props["input_mode"], "input_mode")
        buf[0xFB] = (buf[0xFB] & ~0x08) | mode_val

    if "keypad_window" in props:
        kw = props["keypad_window"]
        if type(kw) is not int or not 0 <= kw <= 0xFFFF:
            raise ValueError("keypad_window 必须是 0–65535 的整数窗口编号。")
        struct.pack_into("<H", buf, 0x102, kw)

    if "use_vector" in props:
        if type(props["use_vector"]) is not bool:
            raise ValueError("use_vector 必须为布尔值。")
        if not props["use_vector"]:
            buf[0xCB:0xDB] = bytes(16)

    if "user_category" in props:
        buf[0x151] = (buf[0x151] & ~0x0F) | _enum(USER_CATEGORIES, props["user_category"], "user_category")

    if security_fields & props.keys():
        if props.get("security_enabled") is False:
            raise ValueError("指定安全地址或条件时不能关闭安全寄存器。")
        sec_enabled = True
    else:
        sec_enabled = props.get("security_enabled", False)
        if type(sec_enabled) is not bool:
            raise ValueError("security_enabled 必须为布尔值。")

    if sec_enabled:
        condition = props.get("security_condition", "ON")
        if condition not in ("ON", "OFF"):
            raise ValueError("security_condition 支持 ON、OFF。")
        buf[0x150] = (buf[0x150] & ~0x09) | 0x01 | (0x08 if condition == "OFF" else 0)
        if "security_action" in props:
            action = _enum(SECURITY_ACTIONS, props["security_action"], "security_action")
            buf[0x150] = (buf[0x150] & ~0x06) | action

    if not input_enabled:
        buf[0x78] = 0x20
        buf[0x150] |= 0x02
        buf[0x151] |= 0x40
        buf[0x1A8] = 0x20

    if "font_size" in props:
        size = props["font_size"]
        if type(size) is not int or size not in FONT_SIZES:
            raise ValueError("font_size 须使用 EBPro 原生字号。")
        buf[0x216] = size

    for name, offset in COLOR_OFFSETS.items():
        if name in props:
            buf[offset:offset + 3] = rgb(props[name], name)

    if "text_alignment" in props:
        buf[0x223] = _enum(TEXT_ALIGNMENTS, props["text_alignment"], "text_alignment")
    if "horizontal_position" in props:
        buf[0x254] = _enum(HORIZONTAL_POSITIONS, props["horizontal_position"], "horizontal_position")
    if "vertical_position" in props:
        buf[0x31A] = _enum(VERTICAL_POSITIONS, props["vertical_position"], "vertical_position")

    if not isinstance(font, str) or not font.strip():
        raise ValueError("font_family 须为非空字体名。")
    # Update preview text anchor (x at 0x217, y at 0x21B) to match geometry, font size, preview length, and position.
    x, y = struct.unpack_from("<2i", buf, 0x18)
    size_val = buf[0x216]
    if count == 1:
        est_w = round(len(preview) * size_val * 0.72)
        est_h = round(size_val * 1.4)
    else:
        est_w, est_h = _windows_font_extent(font, size_val, preview, allow_substitute=True)
    hpos = HORIZONTAL_POSITIONS[props.get("horizontal_position", "center")]
    vpos = VERTICAL_POSITIONS[props.get("vertical_position", "center")]
    dx = max(0, widget["width"] - est_w) * hpos // 2
    dy = max(0, widget["height"] - est_h) * (vpos // 4) // 2
    struct.pack_into("<2i", buf, 0x217, x + dx, y + dy)

    if "font_family" in props:
        buf[0x20E:0x216] = _text(font, "font_family")

    # Replace variable-length text after patching the fields that follow it.
    if preview != "AA":
        buf[PREVIEW_OFFSET:0x20E] = _text(preview, "preview")

    if "security_address" in props:
        area, record = _local_bit_address(props["security_address"], "security_address")
        buf[0xE1] = area
        buf[0xEE:0xF4] = record

    if address := widget.get("address"):
        area, record = _local_word_address(address, "address")
        buf[0xDF] = area
        buf[0xE2:0xE8] = record

    if (description := widget.get("description")) is not None:
        buf[0x79:0x7D] = _text(description, "description")

    return bytes(buf)
