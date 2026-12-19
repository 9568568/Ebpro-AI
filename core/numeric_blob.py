"""Encode the replay-tested portion of the native EBPro Numeric object."""

import hashlib
from contextlib import contextmanager
from decimal import Decimal
import math
import re
import struct
import sys

if __package__:
    from .label_layout import horizontal_codes
    from .drawing_blob import rgb
else:
    from label_layout import horizontal_codes
    from drawing_blob import rgb


TEMPLATE_HASH = "159bba4de748dabc32656d13d13eea4f6738b4fabbe81c786fd5242f439bbe7d"
TEXT_ANCHOR_OFFSET = 0x2B7
DATA_FORMAT_OFFSET = 0x18B
# Register width, EBPro format code, preview glyph and measured preview width at Arial 16.
DATA_FORMATS = {
    "16-bit BCD": (1, 0, "#", 49),
    "32-bit BCD": (2, 1, "#", 49),
    "16-bit Hex": (1, 2, "F", 53),
    "32-bit Hex": (2, 3, "F", 53),
    "16-bit Binary": (1, 4, "1", 49),
    "32-bit Binary": (2, 5, "1", 49),
    "16-bit Unsigned": (1, 6, "#", 49),
    "16-bit Signed": (1, 7, "#", 49),
    "32-bit Unsigned": (2, 8, "#", 49),
    "32-bit Signed": (2, 9, "#", 49),
    "32-bit Float": (2, 10, "#", 49),
}
LOCAL_WORD_AREAS = {"LW": 8, "RW": 0x8D, "RW_A": 0x8E, "RWI": 0x79,
                    **{f"EM{i}": 9 + i for i in range(16)}}
WORD_CONDITIONS = ("<", ">", "==", "<>", ">=", "<=")
TOLERANCE_CONDITIONS = {"==", "<>"}
# Word comparison thresholds are doubles even when the register is an integer.
MAX_EXACT_WORD_THRESHOLD = (1 << 53) - 1
FLOAT32_MAX = float.fromhex("0x1.fffffep+127")
WORD_DATA_FORMATS = {
    "16-bit BCD": (0, 0, 9999, False),
    "32-bit BCD": (1, 0, 99999999, False),
    "16-bit Unsigned": (2, 0, 65535, False),
    "16-bit Signed": (3, -32768, 32767, False),
    "32-bit Unsigned": (4, 0, (1 << 32) - 1, False),
    "32-bit Signed": (5, -(1 << 31), (1 << 31) - 1, False),
    "32-bit Float": (6, -FLOAT32_MAX, FLOAT32_MAX, True),
    "64-bit Unsigned": (8, 0, MAX_EXACT_WORD_THRESHOLD, False),
    "64-bit Signed": (9, -MAX_EXACT_WORD_THRESHOLD, MAX_EXACT_WORD_THRESHOLD, False),
    "64-bit Double": (10, -sys.float_info.max, sys.float_info.max, True),
}
SECURITY_ACTIONS = {"none": 0, "hide": 2, "grayscale": 4}
USER_CATEGORIES = {"none": 0, **dict(zip("ABCDEFGHIJKL", range(1, 13))), "Administrator": 15}
TEXT_ALIGNMENTS = horizontal_codes(0, 3, 2)
HORIZONTAL_POSITIONS = {"left": 0, "center": 1, "right": 2}
VERTICAL_POSITIONS = {"top": 0, "center": 4, "bottom": 8}
INTEGER_DIGITS = tuple(range(1, 9))
DECIMAL_PLACES = tuple(range(5))
DECIMAL_DISPLAY_FORMATS = {
    "16-bit Unsigned": (0, 65535),
    "16-bit Signed": (-32768, 32767),
    "32-bit Unsigned": (0, (1 << 32) - 1),
    "32-bit Signed": (-(1 << 31), (1 << 31) - 1),
    "32-bit Float": (-FLOAT32_MAX, FLOAT32_MAX),
}
SIGNED_INTEGER_FORMATS = ("16-bit Signed", "32-bit Signed")
ARIAL_16_WIDTHS = {(5, 0): 62, (4, 2): 80, (5, 2): 92}
FONT_SIZES = (*range(5, 37), *range(38, 201, 2), 210, 220, 230, 240, 255)
FONT_METRICS = {("Arial", 18): (53, 27), ("Arial", 24): (74, 38),
                ("黑体", 16): (45, 22), ("宋体", 16): (45, 22)}
VECTOR_PRESETS = {
    "system_frame_0": bytes.fromhex("e24f0ea5355f58ebac5eaed0817d45f3"),
    "system_frame_3": bytes.fromhex("b3802dbc3dcf59028504e6f4d9c28f21"),
}
INPUT_MODES = {"touch": 0, "bit": 0x08}
MAX_INPUT_ORDER = 99
KEYPAD_WINDOWS = (50, 51, 56, 57)
SCALING_MODES = {"none": 0, "interpolation": 1}
CUSTOM_FORMAT_WIDTHS = {"****": 49, "**.**": 55, "**** rpm": 90, "***": 38}
WRITE_BIT_FIELDS = {"write_bit_address", "write_bit_state", "write_bit_timing"}
SECONDARY_BIT_FIELDS = {"secondary_bit_address", "secondary_bit_state"}
WARNING_COLOR_OFFSETS = {"warning_color_low": 0x155, "warning_color_high": 0x1C3}
COLOR_OFFSETS = {"font_color": 0x2BF, "interior_color": 0x26E, "frame_color": 0x272}
FLAGS = {
    "use_popup_keypad": (0xFE, 0x60, True),
    "hide_window_controls": (0x100, 0x02, False),
    "retry_out_of_range": (0x100, 0x01, False),
    "input_sequence_enabled": (0xFC, 0x02, False),
    "stop_after_input": (0x29B, 0xF0, False),
    "input_group": (0xF5, 0x01, False),
    "warning_colors": (0x158, 0x01, True),
    "warning_blink_low": (0x1C0, 0x01, False),
    "warning_blink_high": (0x1C1, 0x01, False),
    "sound_enabled": (0x152, 0x01, False),
    "draw_interior": (0x153, 0x01, False),
    "draw_frame": (0x154, 0x01, False),
}


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "widget_fields": {"address": "本机模板用 Local HMI LW、RW、RW_A、RWI、EM0–EM15（例如 RW-120）。"
                                     "外部 PLC 用顶层 device 和 address，例如信捷 MTX XD/XL 的 D0、HD0。"
                                     "只读显示用 properties.一般属性.1206=false，省略 blob_properties。",
                          "description": "单行文字"},
        "blob_properties": {
            **dict.fromkeys(FLAGS, "boolean"),
            **dict.fromkeys(WARNING_COLOR_OFFSETS, "#RRGGBB 颜色"),
            **dict.fromkeys(COLOR_OFFSETS, "#RRGGBB 颜色"),
            "data_format": list(DATA_FORMATS),
            "device_min": "默认 0–9999；32-bit Signed 可用负整数，32-bit Float 可用小数",
            "device_max": "默认 0–9999；32-bit Signed 可用负整数，32-bit Float 可用小数",
            "password": "boolean",
            "write_address": "独立写入地址，Local HMI LW、RW、RW_A、RWI、EM0–EM15",
            "security_address": "Local HMI LB-n 或字比较用 LW-n",
            "security_condition": ["ON", "OFF", *WORD_CONDITIONS],
            "security_value": "字比较阈值，取值范围由 security_data_format 决定",
            "security_data_format": list(WORD_DATA_FORMATS),
            "security_tolerance": "字比较等于或不等于时的非负容差，默认 0.1",
            "security_action": list(SECURITY_ACTIONS),
            "confirm_before_operation": "boolean，使用 EBPro 默认确认提示",
            "user_category": list(USER_CATEGORIES),
            "text_alignment": list(TEXT_ALIGNMENTS),
            "horizontal_position": list(HORIZONTAL_POSITIONS),
            "vertical_position": list(VERTICAL_POSITIONS),
            "integer_digits": list(INTEGER_DIGITS),
            "decimal_places": list(DECIMAL_PLACES),
            "font_family": "Windows 已安装字体在 EBPro 字体列表中的名称",
            "font_size": list(FONT_SIZES),
            "input_mode": list(INPUT_MODES),
            "input_enabled": "boolean，默认 true；false 生成只读数值控件",
            "input_trigger_address": "位控制模式必填，Local HMI LB-n",
            "input_order": f"1–{MAX_INPUT_ORDER} 的整数",
            "keypad_window": list(KEYPAD_WINDOWS),
            "scaling_mode": list(SCALING_MODES),
            "scale_min": "内插比例最小值，0–9999，默认 0；32-bit Float 可用小数",
            "scale_max": "内插比例最大值，0–9999，默认 9999；32-bit Float 可用小数",
            "dynamic_scale_address": "动态内插比例地址，Local HMI LW-n",
            "custom_format": list(CUSTOM_FORMAT_WIDTHS),
            "custom_omitted_digits": [0, 1],
            "dynamic_limit_address": "动态下限 Local HMI LW-n，上限取下一字",
            "write_bit_address": "Local HMI LB-n",
            "write_bit_state": ["ON", "OFF"],
            "write_bit_timing": ["before", "after"],
            "secondary_bit_address": "Local HMI LB-n",
            "secondary_bit_state": ["ON", "OFF"],
            "use_vector": "boolean，开启模板向量图或关闭向量图",
            "vector_preset": list(VECTOR_PRESETS),
        },
        "limitations": [
            "当前模板默认启用输入并使用预设显示格式。",
            "改变显示位数支持 " + "、".join(DECIMAL_DISPLAY_FORMATS) + "。",
            "密码遮挡使用四位整数显示格式。",
            "启用上限或下限警示闪烁需要 warning_colors=true。",
            "输入次序、输入群组和输入后停止需要启用触控输入次序。",
            "自定义格式采用 16 位无符号四位显示。与字安全条件或操作前确认的组合需要额外验证。",
        ],
    }


def _record(value):
    if not isinstance(value, str) or any(ord(char) < 32 for char in value):
        raise ValueError("数值控件的描述必须为单行文字。")
    encoded = value.encode("utf-16-le")
    count = len(encoded) // 2
    if count >= 255:
        raise ValueError("数值控件的文字最多可用 254 个 UTF-16 编码单元。")
    return b"\xff\xfe\xff" + bytes([count]) + encoded


def _address(value, area, field):
    match = re.fullmatch(rf"{area}-([0-9]+)", value, re.IGNORECASE) if isinstance(value, str) else None
    if not match:
        raise ValueError(f"{field} 暂支持 Local HMI 的 {area}-n。")
    return _record(match[1])


def _word_address(value, field):
    match = re.fullmatch(r"([A-Za-z][A-Za-z0-9_]*)-([0-9]+)", value) if isinstance(value, str) else None
    area = match[1].upper() if match else ""
    if area not in LOCAL_WORD_AREAS:
        raise ValueError(f"{field} 支持本机 LW、RW、RW_A、RWI 和 EM0–EM15。")
    return LOCAL_WORD_AREAS[area], _record(match[2])


def _option(props, name, options, default):
    value = props.get(name, default)
    if not isinstance(value, str) or value not in options:
        raise ValueError(f"{name} 支持 {'、'.join(options)}。")
    return options[value]


def _supports_limit(value, fractional):
    return type(value) is int or (type(value) is float and (fractional or value.is_integer()))


@contextmanager
def _windows_font_dc(font, size, *, allow_substitute=False):
    try:
        import win32gui
    except ImportError as exc:
        raise ValueError("扩展字体和字号需要 Windows 字体度量。") from exc
    spec = win32gui.LOGFONT()
    # Project coordinates use 96 logical DPI independently of desktop scaling.
    bold = font.casefold().endswith(" bold")
    family = font[:-5] if bold else font
    spec.lfFaceName = family
    spec.lfHeight = -((size * 96 + 36) // 72)
    spec.lfWeight = 700 if bold else 400
    spec.lfCharSet = 1
    dc = win32gui.CreateCompatibleDC(0)
    try:
        handle = win32gui.CreateFontIndirect(spec)
        try:
            previous = win32gui.SelectObject(dc, handle)
            try:
                if not allow_substitute and win32gui.GetTextFace(dc).casefold() != family.casefold():
                    raise ValueError(f"未找到字体 {font!r}，请使用 EBPro 字体列表中的名称。")
                yield dc
            finally:
                win32gui.SelectObject(dc, previous)
        finally:
            win32gui.DeleteObject(handle)
    finally:
        win32gui.DeleteDC(dc)


def measure_text_lines(font, size, text, *, static=False, allow_substitute=False):
    """Project-pixel line boxes; the final line includes the bottom edge."""
    import win32gui

    if not isinstance(text, str) or not isinstance(font, str) or type(size) is not int or not 1 <= size <= 255:
        raise ValueError("请检查文字、字体和字号。")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    with _windows_font_dc(font, size, allow_substitute=allow_substitute) as dc:
        measured = []
        for index, line in enumerate(lines):
            width, height = win32gui.GetTextExtentPoint32(dc, line or " ")
            # Closed-rectangle conversion and the static object's outer margin.
            measured.append(((width if line else 0) + (2 if static else 1),
                             height + (2 if static and index == len(lines) - 1 else 1)))
    return measured


def _windows_font_extent(font, size, preview, *, allow_substitute=False, static=False):
    lines = measure_text_lines(font, size, preview, static=static, allow_substitute=allow_substitute)
    return max(w for w, _ in lines), sum(h for _, h in lines)


def _display(props):
    digits = props.get("integer_digits", 4)
    decimals = props.get("decimal_places", 0)
    size = props.get("font_size", 16)
    font = props.get("font_family", "Arial")
    for name, value, choices in (
        ("integer_digits", digits, INTEGER_DIGITS), ("decimal_places", decimals, DECIMAL_PLACES),
    ):
        if type(value) is not int or value not in choices:
            raise ValueError(f"{name} 支持 {choices}。")
    if type(size) is not int or size not in FONT_SIZES:
        raise ValueError("font_size 须为 EBPro 字号：5–36、38–200 的偶数、210、220、230、240 或 255。")
    if not isinstance(font, str) or not font.strip() or len(font.encode("utf-16-le")) > 62:
        raise ValueError("font_family 须为不超过 31 个 UTF-16 编码单元的 Windows 字体名称。")
    if props.get("password") and (digits, decimals) != (4, 0):
        raise ValueError("密码遮挡使用四位整数显示格式。")
    if (digits, decimals) != (4, 0):
        _option(props, "data_format", DECIMAL_DISPLAY_FORMATS, "16-bit Unsigned")
    return digits, decimals, size, font


def _preview(glyph, digits, decimals, password):
    integer = ("*" if password else glyph) * digits
    return integer + "." + "#" * decimals if decimals else integer


def numeric_preview(props):
    """Return the text and font used for a Numeric layout estimate."""
    digits, decimals, size, font = _display(props)
    _, _, glyph, _ = _option(props, "data_format", DATA_FORMATS, "16-bit Unsigned")
    custom = props.get("custom_format")
    if custom is not None:
        _option(props, "custom_format", CUSTOM_FORMAT_WIDTHS, "****")
    preview = (_preview(glyph, digits, decimals, props.get("password"))
               if custom is None else custom.replace("*", "#"))
    return preview, font, size


def numeric_extent(props):
    """Use the same measured preset or GDI extent for anchors and preflight."""
    preview, font, size = numeric_preview(props)
    digits, decimals = props.get("integer_digits", 4), props.get("decimal_places", 0)
    custom = props.get("custom_format")
    if custom is None and preview == "####" and (font, size) in FONT_METRICS:
        return FONT_METRICS[font, size]
    if (font, size) != ("Arial", 16) or (digits, decimals) not in ARIAL_16_WIDTHS.keys() | {(4, 0)}:
        return _windows_font_extent(font, size, preview)
    if props.get("password"):
        return 34, 25
    default_width = (CUSTOM_FORMAT_WIDTHS[custom] if custom is not None else
                     DATA_FORMATS[props.get("data_format", "16-bit Unsigned")][3])
    return ARIAL_16_WIDTHS.get((digits, decimals), default_width), 25


def integer_display_slots(value, decimal_places):
    """Native signed integer displays count the minus sign in integer_digits."""
    whole = int(abs(Decimal(str(value))) / 10 ** decimal_places)
    return len(str(whole)) + (value < 0)


def required_signed_integer_slots(props):
    name = props.get("data_format")
    if name not in SIGNED_INTEGER_FORMATS or props.get("password"):
        return None
    _, decimals, _, _ = _display(props)
    low, high = DECIMAL_DISPLAY_FORMATS[name]
    limits = (props.get("device_min", low), props.get("device_max", high))
    if not all(type(value) in (int, float) and math.isfinite(value) and low <= value <= high for value in limits):
        return None
    return max(integer_display_slots(value, decimals) for value in limits)


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_HASH or len(raw) != len(geometry):
        raise ValueError("数值控件模板与原生采样指纹不符。")
    if bitmap_reference is not None or widget.get("mode") or widget.get("label"):
        raise ValueError("数值控件 Blob 不接受 image_asset_id、mode 或 label。")

    props = widget["blob_properties"]
    word_only = {"security_value", "security_tolerance", "security_data_format"}
    security_fields = {"security_address", "security_condition", *word_only}
    if extra := props.keys() - {*FLAGS, *security_fields, *WRITE_BIT_FIELDS, *SECONDARY_BIT_FIELDS,
                               *WARNING_COLOR_OFFSETS, *COLOR_OFFSETS,
                               "data_format", "device_min",
                               "device_max", "password", "write_address",
                               "confirm_before_operation", "user_category", "text_alignment",
                               "horizontal_position", "vertical_position", "integer_digits",
                               "decimal_places", "font_family", "font_size", "input_mode",
                               "input_trigger_address", "scaling_mode", "scale_min", "scale_max",
                               "custom_format", "custom_omitted_digits", "dynamic_limit_address", "input_order", "input_enabled",
                               "dynamic_scale_address", "keypad_window", "security_action", "use_vector",
                               "vector_preset"}:
        raise ValueError(f"数值控件尚无 Blob 写入规则：{', '.join(sorted(extra))}。")
    for name in props.keys() & (FLAGS.keys() | {"password", "confirm_before_operation", "input_enabled", "use_vector"}):
        if type(props[name]) is not bool:
            raise ValueError(f"{name} 必须为布尔值。")
    uses_warning_options = props.get("warning_blink_low") or props.get("warning_blink_high") or (
        WARNING_COLOR_OFFSETS.keys() & props.keys()
    )
    if uses_warning_options and not props.get("warning_colors"):
        raise ValueError("设置警示闪烁或颜色需要 warning_colors=true。")
    input_mode = _option(props, "input_mode", INPUT_MODES, "touch")
    sequence_options = {"input_order", "stop_after_input", "input_group"}
    input_enabled = props.get("input_enabled", True)
    if not input_enabled:
        input_only = {*sequence_options, "input_mode", "input_trigger_address", "input_sequence_enabled",
                      "write_address", "use_popup_keypad", "hide_window_controls", "retry_out_of_range",
                      "confirm_before_operation", "user_category", "sound_enabled", "keypad_window",
                      *WRITE_BIT_FIELDS, *SECONDARY_BIT_FIELDS}
        if incompatible := input_only & props.keys():
            raise ValueError(f"只读数值控件不能设置输入属性：{', '.join(sorted(incompatible))}。")
    if sequence_options & props.keys() and not props.get("input_sequence_enabled"):
        raise ValueError("设置输入次序、群组或停止需要 input_sequence_enabled=true。")
    if input_mode and props.get("input_sequence_enabled"):
        raise ValueError("此输入次序设置当前适用于触控模式。")
    keypad = props.get("keypad_window", 50)
    if "keypad_window" in props:
        if input_mode or props.get("use_popup_keypad") is False:
            raise ValueError("选择键盘窗口需要使用触控弹出键盘。")
        if type(keypad) is not int or keypad not in KEYPAD_WINDOWS:
            raise ValueError(f"keypad_window 支持 {KEYPAD_WINDOWS}。")
    order = props.get("input_order", 1)
    if type(order) is not int or not 1 <= order <= MAX_INPUT_ORDER:
        raise ValueError(f"input_order 须为 1–{MAX_INPUT_ORDER} 的整数。")

    buf = bytearray(geometry)
    if "vector_preset" in props:
        if props.get("use_vector") is False:
            raise ValueError("使用向量预设时请启用向量图。")
        buf[0xCB:0xDB] = _option(props, "vector_preset", VECTOR_PRESETS, None)
    elif props.get("use_vector") is False:
        buf[0xCB:0xDB] = bytes(16)
    buf[0xF9] = order
    buf[0x102] = keypad
    buf[0x151] |= _option(props, "user_category", USER_CATEGORIES, "none")
    buf[0x2C3] = _option(props, "text_alignment", TEXT_ALIGNMENTS, "center")
    buf[0x35C] = horizontal = _option(props, "horizontal_position", HORIZONTAL_POSITIONS, "center")
    buf[0x3C2] = vertical = _option(props, "vertical_position", VERTICAL_POSITIONS, "center")
    for name, (offset, mask, inverted) in FLAGS.items():
        if name in props:
            bits = mask if props[name] != inverted else 0
            buf[offset] = (buf[offset] & ~mask) | bits
    for name, offset in (WARNING_COLOR_OFFSETS | COLOR_OFFSETS).items():
        if name in props:
            buf[offset:offset + 3] = rgb(props[name], name)
    registers, format_code, glyph, _ = _option(
        props, "data_format", DATA_FORMATS, "16-bit Unsigned"
    )
    buf[0xF7], buf[DATA_FORMAT_OFFSET] = registers, format_code

    digits, decimals, size, font = _display(props)
    custom_format = None
    omitted_digits = props.get("custom_omitted_digits", 0)
    if type(omitted_digits) is not int or omitted_digits not in (0, 1):
        raise ValueError("custom_omitted_digits 支持 0、1。")
    if "custom_format" in props:
        _option(props, "custom_format", CUSTOM_FORMAT_WIDTHS, "****")
        custom_format = props["custom_format"]
        if (format_code, digits, decimals) != (6, 4, 0) or props.get("password"):
            raise ValueError("自定义格式使用 16 位无符号四位显示。")
        if props.get("confirm_before_operation") or props.get("security_condition") in WORD_CONDITIONS:
            raise ValueError("自定义格式与操作前确认或字安全条件的组合尚未验证。")
        if custom_format.count("*") != digits - omitted_digits:
            raise ValueError("自定义格式中的星号数须等于整数位数减去省略位数。")
    elif "custom_omitted_digits" in props:
        raise ValueError("省略位数需要同时设置 custom_format。")
    if glyph != "#" and props.get("password"):
        raise ValueError("十六进制和二进制格式不使用密码遮挡。")
    limit = 65535 if (digits, decimals) != (4, 0) else 9999
    min_value = -9999 if format_code == 9 else 0
    if (digits, decimals) != (4, 0):
        format_min, format_max = DECIMAL_DISPLAY_FORMATS[props.get("data_format", "16-bit Unsigned")]
        if format_code != 6:
            display_limit = 10 ** digits - 1
            if decimals and ("device_min" in props or "device_max" in props):
                if format_code == 8:  # Fixed-point DWORD limits store the unscaled register value.
                    display_limit = 10 ** (digits + decimals) - 1
                elif format_code == 10:  # Float limits store the engineering value directly.
                    display_limit = 10 ** digits - 10 ** -decimals
            limit = min(format_max, display_limit)
            min_value = max(format_min, -display_limit)
    fractional = format_code == 10
    lower, upper = props.get("device_min", 0), props.get("device_max", limit)
    numeric_kind = "数值" if fractional else "整数"
    if fractional:
        min_value = -limit
    if props.get("data_format") in SIGNED_INTEGER_FORMATS:
        # Keep the existing default input bounds while accepting explicit register limits.
        min_value, limit = DECIMAL_DISPLAY_FORMATS[props["data_format"]]
    if "device_min" not in props and _supports_limit(upper, fractional) and upper < 0:
        lower = min_value
    if (
        not all(_supports_limit(value, fractional) for value in (lower, upper))
        or not min_value <= lower <= upper <= limit
    ):
        raise ValueError(f"device_min 和 device_max 须为 {min_value} 到 {limit} 的有序{numeric_kind}。")
    buf[0x18D], buf[0x18E], buf[0x2B6] = digits, decimals, size
    struct.pack_into("<2d", buf, 0x18F, lower, upper)
    scaling = _option(props, "scaling_mode", SCALING_MODES, "none")
    if scaling:
        scale_min, scale_max = props.get("scale_min", 0), props.get("scale_max", 9999)
        if (
            not all(_supports_limit(value, fractional) for value in (scale_min, scale_max))
            or not 0 <= scale_min <= scale_max <= 9999
        ):
            raise ValueError(f"scale_min 和 scale_max 须为 0–9999 的有序{numeric_kind}。")
        buf[0x18C] = scaling
        struct.pack_into("<2d", buf, 0x19F, scale_min, scale_max)
    elif {"scale_min", "scale_max"} & props.keys():
        raise ValueError("比例上下限需要 scaling_mode=interpolation。")
    if "dynamic_scale_address" in props:
        if not scaling or {"scale_min", "scale_max"} & props.keys():
            raise ValueError("动态比例需要内插模式，并使用寄存器地址替代固定比例上下限。")
        buf[0x204] |= 1

    x, y, right, bottom = struct.unpack_from("<4i", buf, 0x18)
    preview = _preview(glyph, digits, decimals, props.get("password"))
    text_width, text_height = numeric_extent(props)
    spare_width = max(0, right - x + 1 - text_width)
    spare_height = max(0, bottom - y + 1 - text_height)
    struct.pack_into("<2i", buf, TEXT_ANCHOR_OFFSET, x + spare_width * horizontal // 2,
                     y + spare_height * vertical // 8)
    if props.get("password"):
        buf[0x1C2] |= 1

    if not input_enabled:
        # The display object's native body omits the input address records.
        buf[0x78] = buf[0x23E] = 0x1E
        buf[0x243] = 1
        buf[0x150] |= 2
        buf[0x151] |= 0x40
        del buf[0x2C4:0x32C]
    if "write_address" in props:
        write_area, write_record = _word_address(props["write_address"], "write_address")
        buf[0xFB] |= 0x20
        buf[0x30D] = write_area
        buf[0x2FA:0x300] = write_record
    if SECONDARY_BIT_FIELDS & props.keys():
        second_record = _address(props.get("secondary_bit_address"), "LB", "secondary_bit_address")
        state = _option(props, "secondary_bit_state", {"ON": 1, "OFF": 0}, "ON")
        buf[0x16D] |= 1
        buf[0x171] = state
        buf[0x2C6:0x2CC] = second_record
    buf[0x2A8:0x2B6] = _record(font)
    buf[0x29C:0x2A8] = _record(preview)
    security_record_end = 0x23A
    has_security = bool(security_fields & props.keys())
    if "security_action" in props:
        if not has_security:
            raise ValueError("security_action 需要同时设置安全条件。")
        action = _option(props, "security_action", SECURITY_ACTIONS, "none")
        buf[0x150] = (buf[0x150] & ~6) | action
    if has_security:
        condition = props.get("security_condition", "ON")
        if condition in WORD_CONDITIONS:
            word_format, minimum, maximum, allow_fraction = _option(
                props, "security_data_format", WORD_DATA_FORMATS, "16-bit Unsigned"
            )
            threshold = props.get("security_value")
            if not _supports_limit(threshold, allow_fraction) or not minimum <= threshold <= maximum:
                raise ValueError("security_value 超出所选字比较资料格式的可表示范围。")
            address_record = _address(props.get("security_address"), "LW", "security_address")
            address_bytes = address_record[4:].decode("utf-16-le").encode("ascii")
            tolerance = props.get("security_tolerance", 0.1)
            if "security_tolerance" in props and condition not in TOLERANCE_CONDITIONS:
                raise ValueError("仅字比较的 == 和 <> 支持设置 security_tolerance。")
            if type(tolerance) not in (int, float) or not 0 <= tolerance <= sys.float_info.max:
                raise ValueError("security_tolerance 须为有限的非负数。")
            # The word record repeats the address as counted ASCII and stores
            # the comparison format, operator, threshold, and tolerance.
            word_record = (
                b"\x04\x00\x09\x00Local HMI\x08" + struct.pack("<H", len(address_bytes))
                + address_bytes + bytes(5)
                + struct.pack("<2B2d", word_format, WORD_CONDITIONS.index(condition), threshold, tolerance)
            )
            buf[0x238:0x23A] = word_record
            security_record_end = 0x238 + len(word_record)
            buf[0xE1] = 8
        elif condition in ("ON", "OFF") and not word_only.intersection(props):
            address_record = _address(props.get("security_address", "LB-0"), "LB", "security_address")
        else:
            raise ValueError("位安全条件用 ON/OFF，字安全条件用比较符和 security_value。")
        buf[0x150] = (buf[0x150] & ~0x08) | 1 | (0x08 if condition == "OFF" else 0)
    if props.get("confirm_before_operation"):
        # The header precedes the word comparison; the confirmation payload follows it.
        buf[0x14F] |= 1
        buf[0x239] |= 2
        buf[security_record_end:security_record_end] = struct.pack("<I", 10)
    if custom_format is not None:
        pattern = custom_format.encode("ascii")
        header = bytes((1, 0, omitted_digits, 2, 0, 0))
        buf[0x238:0x238] = header + struct.pack("<H", len(pattern)) + pattern
    if "dynamic_scale_address" in props:
        buf[0x21C:0x222] = _address(props["dynamic_scale_address"], "LW", "dynamic_scale_address")
    if input_mode:
        if {"use_popup_keypad", "hide_window_controls", "retry_out_of_range"} & props.keys():
            raise ValueError("位控制模式不使用触控键盘设置。")
        buf[0xFB] |= input_mode
        buf[0x1F4:0x1FA] = _address(props.get("input_trigger_address"), "LB", "input_trigger_address")
    elif "input_trigger_address" in props:
        raise ValueError("input_trigger_address 需要 input_mode=bit。")
    if "dynamic_limit_address" in props:
        if {"device_min", "device_max"} & props.keys():
            raise ValueError("动态上下限使用寄存器地址，不能同时指定静态 device_min 或 device_max。")
        buf[0xFD] &= ~1
        buf[0x1B0:0x1B6] = _address(props["dynamic_limit_address"], "LW", "dynamic_limit_address")
    if has_security:
        buf[0xEE:0xF4] = address_record
    if WRITE_BIT_FIELDS & props.keys():
        action_record = _address(props.get("write_bit_address"), "LB", "write_bit_address")
        state = _option(props, "write_bit_state", {"ON": 1, "OFF": 0}, "OFF")
        timing = _option(props, "write_bit_timing", {"before": 1, "after": 0}, "before")
        buf[0xFB] = (buf[0xFB] & ~2) | 1 | (state << 1)
        buf[0xFC] = (buf[0xFC] & ~1) | timing
        buf[0xE8:0xEE] = action_record
    if address := widget.get("address"):
        read_area, read_record = _word_address(address, "address")
        buf[0xDF] = read_area
        buf[0xE2:0xE8] = read_record
    if (description := widget.get("description")) is not None:
        buf[0x79:0x7D] = _record(description)
    return bytes(buf)
