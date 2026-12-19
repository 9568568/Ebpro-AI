"""Encode the independently sampled Set Word (多状态设置) clipboard layout."""
from __future__ import annotations

import hashlib
import math
import re
import struct
    
if __package__:
    from .label_layout import put_caption_anchor
else:
    from label_layout import put_caption_anchor


if __package__:
    from .bit_switch_blob import (
        ADDRESS_FORMAT as BIT_ADDRESS_FORMAT,
        DEFAULT_VECTOR,
        HORIZONTAL,
        MIN_PRESS,
        SAFETY_ACTIONS,
        USER_RESTRICTIONS,
        VERTICAL,
        _enum,
        _local_address as _local_bit_address,
        _text,
    )
    from .numeric_blob import FONT_SIZES, LOCAL_WORD_AREAS
else:
    from bit_switch_blob import (
        ADDRESS_FORMAT as BIT_ADDRESS_FORMAT,
        DEFAULT_VECTOR,
        HORIZONTAL,
        MIN_PRESS,
        SAFETY_ACTIONS,
        USER_RESTRICTIONS,
        VERTICAL,
        _enum,
        _local_address as _local_bit_address,
        _text,
    )
    from numeric_blob import FONT_SIZES, LOCAL_WORD_AREAS


TEMPLATE_HASH = "898baff6ed5aec74901c8d2e1d20027b55e443c4b628cc9e12a58da44a705f2e"
WORD_ADDRESS_FORMAT = "Local HMI 字地址 AREA-数字（支持 LW、RW、RW_A、RWI、EM0–EM15）"
MODES = {
    "写入常数": 0,
    "递加 (JOG+)": 1,
    "递减 (JOG-)": 2,
    "按住按钮时递加 (JOG++)": 3,
    "按住按钮时递减 (JOG--)": 4,
    "周期循环 (0->最大值->0...)": 5,
    "自动递减 (减至下限值)": 6,
    "周期循环 (自定范围)": 7,
    "周期递加 (从低到高...)": 8,
    "周期递减 (从高到低...)": 9,
    "当窗口打开时设置": 10,
    "当窗口关闭时设置": 11,
    "当背光灯打开时设置": 12,
    "当背光灯关闭时设置": 13,
    "自动递增 (增至上限值)": 14,
    "循环递加 (JOG+)": 15,
    "循环递减 (JOG-)": 16,
    "按住按钮时循环递加 (JOG++)": 17,
}
NON_BUTTON_MODES = {5, 6, 7, 8, 9, 10, 11, 12, 13, 14}
# Set Word uses the address format codes, which differ from Numeric's display codes.
DATA_FORMATS = {"16-bit Unsigned": (2, 0, 65535), "16-bit Signed": (3, -32768, 32767),
                "32-bit Signed": (5, -2147483648, 2147483647)}
BITMAP_OFFSET = 0x259
LABEL_ENUMS = {
    "label_text_align": (0x23A, HORIZONTAL),
    "label_text_align_state_1": (0x256, HORIZONTAL),
}
LABEL_COLORS = {"label_color": 0x236, "label_color_state_1": 0x252}
LABEL_FLAGS = {
    "label_italic": (0x23B, 0x02),
    "label_underline": (0x23B, 0x04),
}
FLAGS = {
    "send_on_release": (0x14E, 0x01),
    "confirm_before_operation": (0x157, 0x01),
    "security_enabled": (0x158, 0x01),
    "sound_enabled": (0x15A, 0x01),
    "dynamic_limit": (0x171, 0x01),
    "keep_aspect": (0x1F2, 0x20),
    "label_enabled": (0xFA, 0x01),
    **LABEL_FLAGS,
}


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "widget_fields": {
            "address": WORD_ADDRESS_FORMAT,
            "description": "单行文字",
            "mode": list(MODES),
            "label": "状态 0 单行文字",
        },
        "blob_properties": {
            **dict.fromkeys(FLAGS, "boolean"),
            "value": "设置常数 / 递加值 / 最小值（有限实数）",
            "max_value": "最大值 / 上限值（有限实数，默认 10）",
            "min_value": "递减 (JOG-) 下限，与 max_value 的旧写法互斥",
            "data_format": list(DATA_FORMATS),
            "step_value": "周期循环递加步进值（有限实数，默认 1）",
            "min_press_ms": list(MIN_PRESS),
            "image_asset_id": "两态图片素材 ID",
            "use_picture": "boolean",
            "use_vector": "boolean",
            "security_address": BIT_ADDRESS_FORMAT,
            "security_condition": ["ON", "OFF"],
            "security_action": list(SAFETY_ACTIONS),
            "user_restriction": list(USER_RESTRICTIONS),
            "label_size": "EBPro 原生字号",
            "label_padding_left": "图标区留白，像素整数",
            "label_font": "已安装字体，例如仿宋、黑体",
            "label_state_1": "状态 1 单行文字",
            **{name: list(values) for name, (_, values) in LABEL_ENUMS.items()},
            **dict.fromkeys(LABEL_COLORS, "#RRGGBB"),
        },
        "limitations": [
            "松开后发指令与操作前确认互斥。",
            "周期循环、自动递增及当窗口打开时设置等非按钮模式暂不接受图片或标签。",
            "标签坐标按字号和字形估算，请在 EBPro 中核对视觉效果。",
        ],
    }


def _local_word_address(address, field):
    areas = "|".join(sorted(LOCAL_WORD_AREAS, key=len, reverse=True))
    match = re.fullmatch(rf"({areas})-([0-9]+)", address, re.IGNORECASE) if isinstance(address, str) else None
    if match is None:
        raise ValueError(f"{field} 仅支持 {WORD_ADDRESS_FORMAT}。")
    area = next(name for name in LOCAL_WORD_AREAS if name.casefold() == match[1].casefold())
    return LOCAL_WORD_AREAS[area], _text(match[2], field)


def _place_label(buf, anchor, label, size, widget, props):
    put_caption_anchor(buf, anchor, label, size, widget, props)


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_HASH or len(geometry) != len(raw):
        raise ValueError("set_word 模板指纹与属性布局不符。")
    props = widget["blob_properties"]
    label_style = {"label_size", "label_font", "label_padding_left", *LABEL_FLAGS, *LABEL_COLORS, *LABEL_ENUMS}
    security_fields = {"security_address", "security_condition", "security_action"}
    allowed = {
        *FLAGS, *label_style, *security_fields,
        "value", "min_value", "max_value", "step_value", "data_format", "min_press_ms",
        "image_asset_id", "use_picture", "use_vector",
        "label_state_1", "user_restriction",
    }
    if unknown := props.keys() - allowed:
        raise ValueError(f"set_word 尚无 Blob 写入规则：{', '.join(sorted(unknown))}。")

    buf = bytearray(geometry)
    effective = dict(props)
    label = widget.get("label") or ""
    label_state_1 = props.get("label_state_1", "")
    if not isinstance(label_state_1, str):
        raise ValueError("label_state_1 必须是文字。")
    if label or label_state_1 or label_style & props.keys():
        if props.get("label_enabled") is False:
            raise ValueError("设置正文或标签样式时不能关闭文字标签。")
        effective.setdefault("label_enabled", True)
    if security_fields & props.keys():
        if props.get("security_enabled") is False:
            raise ValueError("指定安全地址或条件时不能关闭安全寄存器。")
        effective.setdefault("security_enabled", True)

    mode = widget.get("mode")
    if "min_value" in props and (mode != "递减 (JOG-)" or "max_value" in props or props.get("dynamic_limit")):
        raise ValueError("min_value 仅用于采用固定下限的递减 (JOG-)，且不能同时指定 max_value。")
    native_format = None
    if "data_format" in props:
        if mode not in {"写入常数", "当窗口打开时设置", "递加 (JOG+)", "递减 (JOG-)"}:
            raise ValueError("data_format 仅用于已验证的常数写入、窗口初值和单次步进。")
        name = props["data_format"]
        if not isinstance(name, str) or name not in DATA_FORMATS:
            raise ValueError("data_format 须为支持的 16/32 位整数格式。")
        code, low, high = native_format = DATA_FORMATS[name]
        buf[0xF4] = buf[0x1B6] = code
        if mode in {"递加 (JOG+)", "递减 (JOG-)"}:
            # Use the complete native range when no fixed bound is specified.
            struct.pack_into("<d", buf, 0x189, low if mode == "递减 (JOG-)" else high)
    limit_field = "min_value" if "min_value" in props else "max_value"
    for field_name, offset in (("value", 0x181), (limit_field, 0x189), ("step_value", 0x191)):
        if field_name in props:
            val = props[field_name]
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
                raise ValueError(f"{field_name} 必须是有限数值。")
            if native_format is not None:
                minimum = 1 if field_name == "value" and mode in {"递加 (JOG+)", "递减 (JOG-)"} else low
                if not minimum <= val <= high or val != int(val):
                    raise ValueError(f"{field_name} 须为 {minimum} 到 {high} 的整数。")
            elif field_name == "min_value" and (not 0 <= val <= 65535 or val != int(val)):
                raise ValueError("负数下限需指定有符号 data_format。")
            struct.pack_into("<d", buf, offset, float(val))

    if "min_press_ms" in props:
        duration = props["min_press_ms"]
        if type(duration) is not int or duration not in MIN_PRESS:
            raise ValueError("min_press_ms 支持 0、100、200 毫秒，0 表示关闭。")
        buf[0x14F] = MIN_PRESS[duration]

    if "security_condition" in props:
        condition = props["security_condition"]
        if condition not in ("ON", "OFF"):
            raise ValueError("security_condition 支持 ON、OFF。")
        buf[0x158] = (buf[0x158] & ~0x08) | (0x08 if condition == "OFF" else 0)
    if "security_action" in props:
        action = _enum(SAFETY_ACTIONS, props["security_action"], "security_action")
        buf[0x158] = (buf[0x158] & ~0x06) | action
    if "user_restriction" in props:
        buf[0x159] = _enum(USER_RESTRICTIONS, props["user_restriction"], "user_restriction")

    for name, (offset, choices) in LABEL_ENUMS.items():
        if name in props:
            buf[offset] = _enum(choices, props[name], name)
    for name, offset in LABEL_COLORS.items():
        if name in props:
            color = props[name]
            if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                raise ValueError(f"{name} 必须是 #RRGGBB 格式。")
            buf[offset:offset + 3] = bytes.fromhex(color[1:])
    if "label_size" in props:
        size = props["label_size"]
        if type(size) is not int or size not in FONT_SIZES:
            raise ValueError("label_size 须使用 EBPro 原生字号。")
        buf[0x22D] = size
        buf[0x249] = size
    if "label_font" in props:
        font = props["label_font"]
        if not isinstance(font, str) or not font.strip():
            raise ValueError("label_font 须为非空字体名。")

    for key in effective.keys() & (FLAGS.keys() | {"use_picture", "use_vector"}):
        if type(effective[key]) is not bool:
            raise ValueError(f"{key} 必须为布尔值。")
        if key in FLAGS:
            offset, mask = FLAGS[key]
            buf[offset] = (buf[offset] & ~mask) | (mask if effective[key] else 0)

    if props.get("send_on_release") and props.get("confirm_before_operation"):
        raise ValueError("松开后发指令与操作前确认互斥。")
    if props.get("use_vector") is True:
        if "image_asset_id" in props or props.get("use_picture") is True:
            raise ValueError("向量图与位图只能选一项。")
        buf[0xCB:0xDB] = DEFAULT_VECTOR
        buf[BITMAP_OFFSET:BITMAP_OFFSET + 16] = bytes(16)
    if props.get("use_picture") is False:
        if "image_asset_id" in props:
            raise ValueError("关闭图片时不能同时指定 image_asset_id。")
        buf[BITMAP_OFFSET:BITMAP_OFFSET + 16] = bytes(16)
    if mode := widget.get("mode"):
        if mode not in MODES:
            raise ValueError(f"set_word 不支持此模式：{mode!r}。")
        mode_code = MODES[mode]
        if mode_code in NON_BUTTON_MODES:
            if (effective.get("label_enabled") or effective.get("send_on_release")
                    or effective.get("use_picture") or effective.get("use_vector")
                    or "image_asset_id" in props):
                raise ValueError("非按钮型模式暂不接受图片、标签或松开后发指令。")
            buf[BITMAP_OFFSET:BITMAP_OFFSET + 16] = bytes(16)
        buf[0x102] = mode_code
    if "image_asset_id" in props:
        if not isinstance(bitmap_reference, bytes) or len(bitmap_reference) != 16 or not any(bitmap_reference):
            raise ValueError("该 asset_id 未在当前工程中登记。")
        buf[BITMAP_OFFSET:BITMAP_OFFSET + 16] = bitmap_reference
        buf[0xCB:0xDB] = bytes(16)

    # Replace variable-length records in descending offset order.
    if "label_font" in props:
        buf[0x241:0x249] = _text(props["label_font"], "label_font")
    if label_state_1:
        _place_label(buf, 0x24A, label_state_1, buf[0x249], widget, props)
        buf[0x23D:0x241] = _text(label_state_1, "label_state_1")
    if "label_font" in props:
        buf[0x225:0x22D] = _text(props["label_font"], "label_font")
    if label:
        _place_label(buf, 0x22E, label, buf[0x22D], widget, props)
        buf[0x221:0x225] = _text(label, "label")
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
