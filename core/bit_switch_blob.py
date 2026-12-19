"""Encode the independently sampled Set Bit clipboard layout."""

import hashlib
import re
import struct
    
if __package__:
    from .label_layout import horizontal_codes
    from .label_layout import put_caption_anchor
    from .numeric_blob import FONT_SIZES
else:
    from label_layout import horizontal_codes
    from label_layout import put_caption_anchor
    from numeric_blob import FONT_SIZES



TEMPLATE_HASH = "0cb8fdd18daa0d58b12b2c6db4d56a6d4b33c77798b75f105991d74b38b3dd86"
CYCLE_MODE = "周期切换开关"
LOCAL_BIT_AREAS = {"LB": 0x00, "LW_Bit": 0x8F, "RW_Bit": 0x8C, "RW_A_Bit": 0x90, "RBI": 0x78}
ADDRESS_FORMAT = "Local HMI 位地址 AREA-数字。AREA 可用 " + "、".join(LOCAL_BIT_AREAS)
MODES = {
    "设为 ON": 0,
    "设为 OFF": 1,
    "切换开关": 2,
    "复归型": 3,
    CYCLE_MODE: 4,
    "当窗口打开时设 ON": 5,
    "当窗口打开时设 OFF": 6,
    "当窗口关闭时设 ON": 7,
    "当窗口关闭时设 OFF": 8,
    "当背光灯打开时设 ON": 9,
    "当背光灯打开时设 OFF": 10,
    "当背光灯关闭时设 ON": 11,
    "当背光灯关闭时设 OFF": 12,
}
BITMAP_OFFSET = 0x21D
DEFAULT_VECTOR = bytes.fromhex("e24f0ea5355f58ebac5eaed0817d45f3")
MIN_PRESS = {0: 0, 100: 0xF7, 200: 0xF8}
LABEL_FONTS = ("仿宋", "黑体")
SAFETY_ACTIONS = {"none": 0, "hide": 2, "grayscale": 4}
USER_RESTRICTIONS = {"none": 0, **dict(zip("ABCDEFGHIJKL", range(1, 13))), "Administrator": 15}
MACRO_TRIGGERS = {"off_to_on": 0, "on_to_off": 1, "both": 2}
HORIZONTAL = horizontal_codes(0, 1, 2)
VERTICAL = {"top": 0, "center": 4, "bottom": 8}
LABEL_ENUMS = {
    "label_text_align": (0x1FE, HORIZONTAL),
    "label_text_align_state_1": (0x21A, HORIZONTAL),
    "label_horizontal_position": (0x24B, HORIZONTAL),
    "label_vertical_position": (0x311, VERTICAL),
}
LABEL_COLORS = {"label_color": 0x1FA, "label_color_state_1": 0x216}
LABEL_FLAGS = {
    "label_italic": (0x1FF, 0x02),
    "label_underline": (0x1FF, 0x04),
}
FLAGS = {
    "send_on_release": (0x14E, 1),
    "confirm_before_operation": (0x157, 1),
    "security_enabled": (0x158, 1),
    "sound_enabled": (0x15A, 1),
    "keep_aspect": (0x1B6, 0x20),
    "label_enabled": (0xFA, 1),
    **LABEL_FLAGS,
}


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "widget_fields": {"address": ADDRESS_FORMAT + "。外部 PLC 用顶层 device 和 address，例如信捷 MTX XD/XL "
                                     "的 HM0、Y10000。X 区只读。省略 blob_properties。",
                          "description": "text",
                          "mode": list(MODES), "label": "状态 0 单行文字"},
        "blob_properties": {
            **dict.fromkeys(FLAGS, "boolean"),
            "image_asset_id": "两态图片素材 ID",
            "use_picture": "boolean",
            "use_vector": "boolean",
            "security_address": ADDRESS_FORMAT,
            "security_condition": ["ON", "OFF"],
            "security_action": list(SAFETY_ACTIONS),
            "user_restriction": list(USER_RESTRICTIONS),
            "macro_id": "当前工程已编译宏指令的数字 ID",
            "macro_trigger": list(MACRO_TRIGGERS),
            "min_press_ms": list(MIN_PRESS),
            "cycle_interval_ms": {"min": 100, "max": 25500, "step": 100, "mode": CYCLE_MODE},
            "label_size": list(FONT_SIZES),
            "label_padding_left": "图标区留白，像素整数",
            "label_font": list(LABEL_FONTS),
            "label_state_1": "状态 1 单行文字",
            **{name: list(values) for name, (_, values) in LABEL_ENUMS.items()},
            **dict.fromkeys(LABEL_COLORS, "#RRGGBB"),
        },
        "limitations": [
            "松开后发指令与操作前确认互斥。",
            "周期、窗口及背光模式暂不接受图片或标签。",
            "写入地址和安全地址使用 EBPro 地址输入框的原始数字；安全条件为位状态 ON/OFF。",
            "label 对应状态 0，label_state_1 对应状态 1。文本位置按字形和字号估算。",
            "两态文字对齐独立设置。用户类别需在目标工程中配置。",
            "宏绑定引用当前工程中已编译的宏。调用方需提供工程中的正确编号。",
        ],
    }


def _text(value, field):
    if any(ord(char) < 32 for char in value):
        raise ValueError(f"{field} 只接受单行文本。")
    data = value.encode("utf-16-le")
    if len(data) // 2 >= 255:
        raise ValueError(f"{field} 最长 254 个 UTF-16 编码单元。")
    return b"\xff\xfe\xff" + bytes([len(data) // 2]) + data


def _local_address(address, field):
    areas = "|".join(LOCAL_BIT_AREAS)
    match = re.fullmatch(rf"({areas})-([0-9]+)", address, re.IGNORECASE) if isinstance(address, str) else None
    if match is None:
        raise ValueError(f"{field} 仅支持 {ADDRESS_FORMAT}。")
    area = next(name for name in LOCAL_BIT_AREAS if name.casefold() == match[1].casefold())
    return LOCAL_BIT_AREAS[area], _text(match[2], field)


def _place_label(buf, anchor, label, size, widget, props):
    put_caption_anchor(buf, anchor, label, size, widget, props,
                       horizontal=HORIZONTAL[props.get("label_horizontal_position", "center")],
                       vertical=VERTICAL[props.get("label_vertical_position", "center")])


def _enum(values, value, name):
    if not isinstance(value, str) or value not in values:
        raise ValueError(f"{name} 支持 {', '.join(values)}。")
    return values[value]


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_HASH or len(geometry) != len(raw):
        raise ValueError("bit_switch 模板指纹与属性布局不符。")
    props = widget["blob_properties"]
    label_style = {"label_size", "label_font", "label_padding_left", *LABEL_FLAGS, *LABEL_COLORS, *LABEL_ENUMS}
    security_fields = {"security_address", "security_condition", "security_action"}
    if unknown := props.keys() - {*FLAGS, *label_style, *security_fields, "image_asset_id",
                                  "use_picture", "use_vector", "min_press_ms", "label_state_1",
                                  "user_restriction", "macro_id", "macro_trigger", "cycle_interval_ms"}:
        raise ValueError(f"bit_switch 尚无 Blob 写入规则：{', '.join(sorted(unknown))}。")
    buf = bytearray(geometry)
    effective = dict(props)
    label = widget.get("label")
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
    if "macro_trigger" in props and "macro_id" not in props:
        raise ValueError("设置 macro_trigger 时必须同时指定 macro_id。")
    if "macro_id" in props:
        macro_id = props["macro_id"]
        if type(macro_id) is not int or not 0 <= macro_id < 0xFFFF:
            raise ValueError("macro_id 必须是当前工程已编译宏的整数编号。")
        buf[0xFC] = _enum(MACRO_TRIGGERS, props.get("macro_trigger", "off_to_on"), "macro_trigger")
        buf[0x183] |= 1
        struct.pack_into("<H", buf, 0x185, macro_id)
    for name, (offset, choices) in LABEL_ENUMS.items():
        if name in props:
            buf[offset] = _enum(choices, props[name], name)
    for name, offset in LABEL_COLORS.items():
        if name in props:
            color = props[name]
            if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                raise ValueError(f"{name} 必须是 #RRGGBB 格式。")
            buf[offset:offset + 3] = bytes.fromhex(color[1:])
    if "min_press_ms" in props:
        duration = props["min_press_ms"]
        if type(duration) is not int or duration not in MIN_PRESS:
            raise ValueError("min_press_ms 支持 0、100、200 毫秒，0 表示关闭。")
        buf[0x14F] = MIN_PRESS[duration]
    if "cycle_interval_ms" in props:
        if widget.get("mode") != CYCLE_MODE:
            raise ValueError(f"cycle_interval_ms 仅用于{CYCLE_MODE}模式。")
        interval = props["cycle_interval_ms"]
        if type(interval) is not int or not 100 <= interval <= 25500 or interval % 100:
            raise ValueError("cycle_interval_ms 须为 100–25500 毫秒，步长为 100。")
        buf[0xFE] = interval // 100
    if "label_size" in props:
        if type(props["label_size"]) is not int or props["label_size"] not in FONT_SIZES:
            raise ValueError("label_size 须使用受支持的字号档位。")
        buf[0x1F1] = props["label_size"]
    if "label_font" in props and props["label_font"] not in LABEL_FONTS:
        raise ValueError("label_font 支持仿宋、黑体。")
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
            raise ValueError(f"bit_switch 不支持此 Blob 开关类型：{mode!r}。")
        mode_code = MODES[mode]
        if mode_code >= 4:
            if (effective.get("label_enabled") or effective.get("send_on_release")
                    or effective.get("use_picture") or effective.get("use_vector")
                    or "image_asset_id" in props):
                raise ValueError("高级开关类型暂不接受图片、标签或松开后发指令。")
            buf[BITMAP_OFFSET:BITMAP_OFFSET + 16] = bytes(16)
        buf[0x102] = mode_code
    if "image_asset_id" in props:
        if not isinstance(bitmap_reference, bytes) or len(bitmap_reference) != 16 or not any(bitmap_reference):
            raise ValueError("该 asset_id 未在当前工程中登记。")
        buf[BITMAP_OFFSET:BITMAP_OFFSET + 16] = bitmap_reference
        buf[0xCB:0xDB] = bytes(16)
    # Replace variable-length records in descending offset order.
    if label_state_1:
        _place_label(buf, 0x20E, label_state_1, buf[0x20D], widget, props)
        buf[0x201:0x205] = _text(label_state_1, "label_state_1")
    if "label_font" in props:
        buf[0x1E9:0x1F1] = _text(props["label_font"], "label_font")
    if label:
        _place_label(buf, 0x1F2, label, buf[0x1F1], widget, props)
        buf[0x1E5:0x1E9] = _text(label, "label")
    if "security_address" in props:
        area, record = _local_address(props["security_address"], "security_address")
        buf[0xE1] = area
        buf[0xEE:0xF4] = record
    if address := widget.get("address"):
        area, record = _local_address(address, "address")
        buf[0xDF] = area
        buf[0xE2:0xE8] = record
    if (description := widget.get("description")) is not None:
        buf[0x79:0x7D] = _text(description, "description")
    return bytes(buf)
