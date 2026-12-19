"""Encode the independently sampled Function Key (功能键) clipboard layout."""
from __future__ import annotations

import hashlib
import re
import struct
    
if __package__:
    from .label_layout import put_caption_anchor
    from .layout_errors import FUNCTION_KEY_LABEL_FIELDS
else:
    from label_layout import put_caption_anchor
    from layout_errors import FUNCTION_KEY_LABEL_FIELDS


if __package__:
    from .bit_switch_blob import (
        ADDRESS_FORMAT,
        DEFAULT_VECTOR,
        HORIZONTAL,
        LABEL_FONTS,
        LOCAL_BIT_AREAS,
        MIN_PRESS,
        SAFETY_ACTIONS,
        USER_RESTRICTIONS,
        VERTICAL,
        _enum,
        _local_address,
        _text,
    )
    from .numeric_blob import FONT_SIZES
else:
    from bit_switch_blob import (
        ADDRESS_FORMAT,
        DEFAULT_VECTOR,
        HORIZONTAL,
        LABEL_FONTS,
        LOCAL_BIT_AREAS,
        MIN_PRESS,
        SAFETY_ACTIONS,
        USER_RESTRICTIONS,
        VERTICAL,
        _enum,
        _local_address,
        _text,
    )
    from numeric_blob import FONT_SIZES


TEMPLATE_HASH = "5efe983f882e4a8bb3757ab3285769396a41c1c777c010b3a8fa23e474966fac"
MODES = {
    "切换基本窗口": 0,
    "返回上一个窗口": 1,
    "弹出窗口": 2,
    "关闭窗口": 3,
    "切换公共窗口": 6,
    "触发宏指令": 7,
    "键盘输入": 8,
    "画面截取": 9,
    "窗口控制条": 10,
    "导入用户数据/USB安全密钥": 11,
}
KEYBOARD_KEYS = {
    "[Enter]": 0x0D,
    "[Esc]": 0x1F,
}
BITMAP_OFFSET = 0x223
LABEL_ENUMS = {
    "label_text_align": (0x204, HORIZONTAL),
    "label_text_align_state_1": (0x220, HORIZONTAL),
    "label_horizontal_position": (0x251, HORIZONTAL),
    "label_vertical_position": (0x317, VERTICAL),
}
LABEL_COLORS = {"label_color": 0x200, "label_color_state_1": 0x21C}
LABEL_FLAGS = {
    "label_italic": (0x205, 0x02),
    "label_underline": (0x205, 0x04),
}
FLAGS = {
    "send_on_release": (0x14E, 0x01),
    "confirm_before_operation": (0x157, 0x01),
    "security_enabled": (0x158, 0x01),
    "sound_enabled": (0x15A, 0x01),
    "keep_aspect": (0x1BC, 0x20),
    "label_enabled": (0xFA, 0x01),
    **LABEL_FLAGS,
}


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "widget_fields": {
            "description": "单行文字",
            "mode": list(MODES),
            "label": "状态 0 单行文字",
        },
        "blob_properties": {
            **dict.fromkeys(FLAGS, "boolean"),
            "window_no": "目标窗口编号（0–65535，例如 10、11、50）",
            "key_code": list(KEYBOARD_KEYS),
            "min_press_ms": list(MIN_PRESS),
            "image_asset_id": "两态图片素材 ID",
            "use_picture": "boolean",
            "use_vector": "boolean",
            "security_address": ADDRESS_FORMAT,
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
            "window_no 须为当前工程中对应类型已存在的窗口编号（如基本窗口 10，或弹出窗口 50/51 等）；若编号与模式不匹配，EBPro 会回退为默认窗口。",
            "标签坐标按字号和字形估算，请在 EBPro 中核对视觉效果。",
        ],
    }


def _place_label(buf, anchor, label, size, widget, props):
    put_caption_anchor(buf, anchor, label, size, widget, props,
                       horizontal=HORIZONTAL[props.get("label_horizontal_position", "center")],
                       vertical=VERTICAL[props.get("label_vertical_position", "center")])


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_HASH or len(geometry) != len(raw):
        raise ValueError("function_key 模板指纹与属性布局不符。")
    if widget.get("address"):
        raise ValueError("function_key 不使用主地址 address；安全地址请用 blob_properties.security_address。")
    props = widget["blob_properties"]
    if aliases := [f"{name} 请改用 {replacement}" for name, replacement in FUNCTION_KEY_LABEL_FIELDS.items()
                   if name in props]:
        raise ValueError("function_key 标签样式：" + "，".join(aliases) + "。")
    label_style = {"label_size", "label_font", "label_padding_left", *LABEL_FLAGS, *LABEL_COLORS, *LABEL_ENUMS}
    security_fields = {"security_address", "security_condition", "security_action"}
    allowed = {
        *FLAGS, *label_style, *security_fields,
        "window_no", "key_code", "min_press_ms", "image_asset_id",
        "use_picture", "use_vector", "label_state_1", "user_restriction",
    }
    if unknown := props.keys() - allowed:
        raise ValueError(f"function_key 尚无 Blob 写入规则：{', '.join(sorted(unknown))}。")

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

    if mode := widget.get("mode"):
        if mode not in MODES:
            raise ValueError(f"function_key 不支持此模式：{mode!r}。")
        code = MODES[mode]
        buf[0x181] = code
        if code == 8:
            buf[0xFE] = KEYBOARD_KEYS[props.get("key_code", "[Enter]")] if props.get("key_code", "[Enter]") in KEYBOARD_KEYS else 0x0D
        elif code == 11:
            buf[0x100] = 0x02

    if "key_code" in props:
        if widget.get("mode") != "键盘输入":
            raise ValueError("key_code 仅用于 键盘输入 模式。")
        key_code = props["key_code"]
        if not isinstance(key_code, str) or key_code not in KEYBOARD_KEYS:
            raise ValueError(f"key_code 支持 {', '.join(KEYBOARD_KEYS)}。")
        buf[0xFE] = KEYBOARD_KEYS[key_code]

    if "min_press_ms" in props:
        duration = props["min_press_ms"]
        if type(duration) is not int or duration not in MIN_PRESS:
            raise ValueError("min_press_ms 支持 0、100、200 毫秒，0 表示关闭。")
        buf[0x14F] = MIN_PRESS[duration]

    if "window_no" in props:
        win = props["window_no"]
        if type(win) is not int or not 0 <= win <= 0xFFFF:
            raise ValueError("window_no 必须是 0–65535 的整数窗口编号。")
        struct.pack_into("<H", buf, 0x183, win)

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
        buf[0x1F7] = size
        buf[0x213] = size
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
    if "image_asset_id" in props:
        if not isinstance(bitmap_reference, bytes) or len(bitmap_reference) != 16 or not any(bitmap_reference):
            raise ValueError("该 asset_id 未在当前工程中登记。")
        buf[BITMAP_OFFSET:BITMAP_OFFSET + 16] = bitmap_reference
        buf[0xCB:0xDB] = bytes(16)

    # Replace variable-length records in descending offset order.
    if "label_font" in props:
        buf[0x20B:0x213] = _text(props["label_font"], "label_font")
    if label_state_1:
        _place_label(buf, 0x214, label_state_1, buf[0x213], widget, props)
        buf[0x207:0x20B] = _text(label_state_1, "label_state_1")
    if "label_font" in props:
        buf[0x1EF:0x1F7] = _text(props["label_font"], "label_font")
    if label:
        _place_label(buf, 0x1F8, label, buf[0x1F7], widget, props)
        buf[0x1EB:0x1EF] = _text(label, "label")
    if "security_address" in props:
        area, record = _local_address(props["security_address"], "security_address")
        buf[0xE1] = area
        buf[0xEE:0xF4] = record
    if (description := widget.get("description")) is not None:
        buf[0x79:0x7D] = _text(description, "description")
    return bytes(buf)
