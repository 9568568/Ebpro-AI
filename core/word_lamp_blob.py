"""Encode the measured EasyBuilder Pro Word Lamp clipboard object."""

import hashlib
import re
import struct

if __package__:
    from .label_layout import horizontal_codes
    from .bit_lamp_blob import _string_record
    from .numeric_blob import FONT_SIZES, USER_CATEGORIES, VECTOR_PRESETS, _windows_font_extent
else:
    from label_layout import horizontal_codes
    from bit_lamp_blob import _string_record
    from numeric_blob import FONT_SIZES, USER_CATEGORIES, VECTOR_PRESETS, _windows_font_extent


TEMPLATE_HASH = "0130162567de5119d9c71d2a6fe420e33c658bf71a2d0945067b2b052bc2f582"
MODES = {"数据": 0, "LSB": 1, "周期转换状态": 2, "位组合": 3}
FLAGS = {
    "hide_missing_image": (0x17C, 0xFF),
    "keep_aspect": (0x1CF, 0x20),
    "security_enabled": (0x162, 0x01),
    "label_enabled": (0x104, 0x01),
    "label_raster": (0x104, 0x02),
    "label_link_position": (0x24A, 0x01),
}
LABEL_FIELDS = re.compile(
    r"label_(state|font|size|italic|underline|align|blink_ms|horizontal|vertical|color|marquee)_(0|[1-9][0-9]{0,2})"
)
TEXT_ALIGNMENT = horizontal_codes(0, 1, 2)
VERTICAL_ALIGNMENT = {"上": 0, "置中对齐": 4, "下": 8}
LABEL_BLINK = {0: 0, 1000: 0x10, 500: 0x20}
LABEL_MARQUEE = {"不移动": 0, "向左": 1, "向右": 2, "向上": 3, "向下": 4}
PICTURE_KINDS = ("bitmap", "vector", "none")
BITMAP_PRESETS = {
    "system_lamp_standard_0": bytes.fromhex("bec3380bb1d659caa8dd2cd47e9c29c7"),
    "system_lamp_standard_2": bytes.fromhex("1f0f6c54028a5a02bbe28041c98ab4cb"),
    "system_lamp_standard_3": bytes.fromhex("be03044a45335530a021690a32884dcc"),
}
VECTOR_COLOR_OFFSETS = {
    "vector_fill_color": 0x1D0,
    "vector_border_color": 0x1D4,
    "vector_pattern_color": 0x1ED,
}
_BIT_COMBINATION_RECORD = (
    b"\x00" + (b"\xff\xfe\xff\x09" + "Local HMI".encode("utf-16-le")
                + b"\x00\xff\xfe\xff\x01\x30\x00\x00\x00\x00\x00\xff\xfe\xff\x00") * 3 + b"\x00"
)
_BIT_ADDRESS_OFFSETS = {"bit_address_1": 24, "bit_address_2": 61, "bit_address_3": 98}


def _default_label(buf):
    return b"\xff\xfe\xff\x00\xff\xfe\xff\x00\x10" + buf[0x18:0x20] + bytes.fromhex("8080ff00000010")


def _resize_states(buf, count):
    """Resize native state slots and return their shift before the label records."""
    if count == 1:
        # EBPro retains the two-entry mapping tables in its one-state record.
        del buf[0x21A:0x236]
        struct.pack_into("<H", buf, 0x1A5, 1)
        del buf[0x11A:0x122]
        struct.pack_into("<H", buf, 0x10E, 1)
        return -8
    if count == 2:
        return 0

    additions = b"".join(
        struct.pack("<HBB", state, entry, 0x20)
        for state in range(2, count)
        for entry in range(24)
    )
    for size_offset, end in ((0x1525, 0x15E9), (0x145F, 0x1523)):
        struct.pack_into("<I", buf, size_offset, count * 24)
        buf[end:end] = additions

    buf[0x236:0x236] = _default_label(buf) * (count - 2)
    struct.pack_into("<H", buf, 0x1A5, count)
    buf[0x122:0x122] = bytes.fromhex("010000010002") * (count - 2)
    struct.pack_into("<H", buf, 0x10E, count)
    return 6 * (count - 2)


def _address(value, area):
    match = re.fullmatch(rf"{area}-([0-9]+)", value, re.IGNORECASE) if isinstance(value, str) else None
    if not match:
        raise ValueError(f"当前模式使用本机 {area}-n 地址。")
    return _string_record(match[1], "address")


def _rgb(value, field):
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        raise ValueError(f"{field} 须为 #RRGGBB 颜色。")
    return bytes.fromhex(value[1:])


def _label_record(record, fields, rect, horizontal, vertical):
    text_end = 4 + 2 * record[3]
    font_end = text_end + 4 + 2 * record[text_end + 3]
    label = fields.get("state", record[4:text_end].decode("utf-16-le"))
    font = fields.get("font", record[text_end + 4:font_end].decode("utf-16-le") or "仿宋")
    body = bytearray(record[font_end:])
    size = fields.get("size", body[0])
    if not isinstance(label, str) or not isinstance(font, str) or not font.strip():
        raise ValueError("状态标签和字体须为字符串，字体名称不能为空。")
    if type(size) is not int or size not in FONT_SIZES:
        raise ValueError("状态标签字号须使用 EBPro 原生字号。")
    body[0] = size
    if "color" in fields:
        body[9:12] = _rgb(fields["color"], "label_color")
    if "align" in fields:
        if fields["align"] not in TEXT_ALIGNMENT:
            raise ValueError("label_align 支持左对齐、置中对齐、右对齐。")
        body[13] = TEXT_ALIGNMENT[fields["align"]]
    if "blink_ms" in fields:
        blink = fields["blink_ms"]
        if type(blink) is not int or blink not in LABEL_BLINK:
            raise ValueError("label_blink_ms 支持 0、500、1000。")
        body[14] = (body[14] & ~0x30) | LABEL_BLINK[blink]
    if "marquee" in fields:
        direction = fields["marquee"]
        if direction not in LABEL_MARQUEE:
            raise ValueError("label_marquee 支持不移动、向左、向右、向上、向下。")
        body[15] = (body[15] & 0xF0) | LABEL_MARQUEE[direction]
    for key, mask in (("italic", 2), ("underline", 4)):
        if key in fields:
            if type(fields[key]) is not bool:
                raise ValueError(f"标签 {key} 须为布尔值。")
            body[14] = (body[14] & ~mask) | (mask if fields[key] else 0)
    if label:
        left, top, right, bottom = rect
        text_width, text_height = _windows_font_extent(font, size, label)
        x = left + max(0, right - left + 1 - text_width) * horizontal // 2
        y = top + max(0, bottom - top + 1 - text_height) * vertical // 8
        struct.pack_into("<2i", body, 1, x, y)
    return _string_record(label, "label_state") + _string_record(font, "label_font") + body


def _patch_labels(buf, count, shift, states):
    start = 0x1FE + shift
    font_end = start + 28 * min(count, 2)
    end = font_end + 24 * max(0, count - 2)
    records = [buf[i:i + 28] for i in range(start, font_end, 28)]
    records.extend(buf[i:i + 24] for i in range(font_end, end, 24))
    rect = struct.unpack_from("<4i", buf, 0x18)
    extra_states = max(0, count - 2)
    table_x = 0x1463 + shift + 24 * extra_states - (28 if count == 1 else 0)
    table_y = table_x + max(2, count) * 96 + 6
    # Enabling labels initializes separate horizontal/vertical placements and
    # the default font for all previously empty state records.
    for state in range(2, count):
        for table, center in ((table_x, 1), (table_y, 4)):
            first = table + 96 * state + 3
            buf[first:first + 32:4] = bytes([center]) * 8
        records[state] = _label_record(records[state], {}, rect, 1, 4)
    for state, fields in states.items():
        horizontal = TEXT_ALIGNMENT.get(fields.get("horizontal", "置中对齐"))
        vertical = VERTICAL_ALIGNMENT.get(fields.get("vertical", "置中对齐"))
        if horizontal is None or vertical is None:
            raise ValueError("标签水平位置支持左对齐、置中对齐、右对齐，垂直位置支持上、置中对齐、下。")
        buf[table_x + 96 * state + 3] = horizontal
        buf[table_y + 96 * state + 3] = vertical
        records[state] = _label_record(records[state], fields, rect, horizontal, vertical)
    buf[start:end] = b"".join(records)


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "widget_fields": {
            "mode": list(MODES),
            "address": "数据和 LSB 使用本机 LW；位组合的首路使用本机 LB；周期转换无需地址。",
            "description": "单行文字",
            "label": "状态 0 标签的简写",
        },
        "blob_properties": {
            **dict.fromkeys(FLAGS, "boolean"),
            "state_count": "1–256 的整数",
            "value_offset": "数据模式的整数偏移量",
            "period_ms": "周期转换模式的间隔，500–25500 毫秒，步长 100",
            "picture_kind": list(PICTURE_KINDS),
            "bitmap_preset": list(BITMAP_PRESETS),
            "bitmap_color": "首个状态的 #RRGGBB 图片颜色",
            "vector_preset": list(VECTOR_PRESETS),
            "vector_fill": "boolean",
            "vector_border": "boolean",
            **dict.fromkeys(VECTOR_COLOR_OFFSETS, "首个状态的 #RRGGBB 颜色"),
            "security_address": "本机 LB-n，启用位安全条件",
            "security_condition": ["ON", "OFF"],
            **dict.fromkeys(_BIT_ADDRESS_OFFSETS, "位组合的后续本机 LB-n 地址，按状态数开放"),
            "user_category": list(USER_CATEGORIES),
            "label_state_<n>": "状态 n 的单行标签",
            "label_font_<n>": "状态 n 的字体",
            "label_size_<n>": "状态 n 的字号",
            "label_italic_<n>": "状态 n 的斜体开关",
            "label_underline_<n>": "状态 n 的下划线开关",
            "label_align_<n>": list(TEXT_ALIGNMENT),
            "label_blink_ms_<n>": sorted(LABEL_BLINK),
            "label_horizontal_<n>": list(TEXT_ALIGNMENT),
            "label_vertical_<n>": list(VERTICAL_ALIGNMENT),
            "label_color_<n>": "#RRGGBB",
            "label_marquee_<n>": list(LABEL_MARQUEE),
        },
        "limitations": [
            "位组合最多 16 个状态；当前仅支持本机地址。",
            "图片使用内置位图或已验证的向量图预置；标签使用单行正文。",
            "宽高百分比和图钉是 EBPro 编辑操作，使用像素宽高设置最终尺寸。",
        ],
    }


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_HASH or len(raw) != len(geometry):
        raise ValueError("多状态指示灯模板指纹不匹配。")
    if bitmap_reference is not None:
        raise ValueError("多状态指示灯尚无此图片资源的写入规则。")

    props = widget["blob_properties"]
    labels = {}
    for key in props:
        if match := LABEL_FIELDS.fullmatch(key):
            field, state = match.groups()
            labels.setdefault(int(state), {})[field] = props[key]
    if extra := {key for key in props if not LABEL_FIELDS.fullmatch(key)} - {
        *FLAGS, "state_count", "value_offset", "period_ms", "picture_kind", "bitmap_color", "bitmap_preset",
        "vector_preset", "user_category",
        "vector_fill", "vector_border", "security_address", "security_condition", *_BIT_ADDRESS_OFFSETS,
        *VECTOR_COLOR_OFFSETS,
    }:
        raise ValueError(f"多状态指示灯尚无 Blob 写入规则：{', '.join(sorted(extra))}。")

    mode = widget.get("mode") or "数据"
    if mode not in MODES:
        raise ValueError("mode 支持数据、LSB、周期转换状态和位组合。")
    count = props.get("state_count", 2)
    if type(count) is not int or not 1 <= count <= 256:
        raise ValueError("state_count 须为 1–256 的整数。")
    if mode == "位组合" and count > 16:
        raise ValueError("位组合模式最多支持 16 个状态。")
    additional_bits = _BIT_ADDRESS_OFFSETS.keys() & props.keys()
    if additional_bits and (mode != "位组合" or any(int(key[-1]) >= (count - 1).bit_length()
                                                     for key in additional_bits)):
        raise ValueError("当前模式或状态数未启用指定的附加位地址。")
    if label := widget.get("label"):
        if "state" in labels.setdefault(0, {}):
            raise ValueError("请在 label 和 label_state_0 中只设置一项。")
        labels[0]["state"] = label
    use_labels = bool(labels) or props.get("label_raster") is True or props.get("label_enabled") is True
    if (labels and max(labels) >= count) or (use_labels and props.get("label_enabled") is False):
        raise ValueError("标签状态索引须小于 state_count，并且文字标签须启用。")
    category = props.get("user_category", "none")
    if category not in USER_CATEGORIES:
        raise ValueError("user_category 支持 none、A–L、Administrator。")
    preset = props.get("vector_preset", "system_frame_0")
    if preset not in VECTOR_PRESETS:
        raise ValueError("vector_preset 须是已验证的系统向量图。")
    vector_fields = {"vector_preset", "vector_fill", "vector_border", *VECTOR_COLOR_OFFSETS} & props.keys()
    picture = props.get("picture_kind", "vector" if vector_fields else "bitmap")
    if picture not in PICTURE_KINDS:
        raise ValueError("picture_kind 支持 bitmap、vector、none。")
    if vector_fields and picture != "vector":
        raise ValueError("向量图属性须搭配 picture_kind=vector。")
    bitmap_fields = {"bitmap_preset", "bitmap_color"} & props.keys()
    if bitmap_fields and picture != "bitmap":
        raise ValueError("位图属性须搭配 picture_kind=bitmap。")
    bitmap_preset = props.get("bitmap_preset", "system_lamp_standard_2")
    if bitmap_preset not in BITMAP_PRESETS:
        raise ValueError("bitmap_preset 须是已验证的系统位图。")

    buf = bytearray(geometry)
    if use_labels:
        buf[0x104] |= 1
    buf[0x108] = MODES[mode]
    buf[0x163] = (buf[0x163] & 0xF0) | USER_CATEGORIES[category]
    for name in FLAGS.keys() & props.keys():
        flag = props[name]
        if type(flag) is not bool:
            raise ValueError(f"{name} 必须为布尔值。")
        offset, mask = FLAGS[name]
        buf[offset] = (buf[offset] & ~mask) | (mask if flag else 0)
    if picture == "bitmap":
        buf[0x236:0x246] = BITMAP_PRESETS[bitmap_preset]
    else:
        buf[0x236:0x246] = bytes(16)
    if picture == "vector":
        buf[0xD5:0xE5] = VECTOR_PRESETS[preset]
        for key, offset in (("vector_fill", 0x165), ("vector_border", 0x166)):
            if key in props:
                if type(props[key]) is not bool:
                    raise ValueError(f"{key} 必须为布尔值。")
                buf[offset] = props[key]
        for key, offset in VECTOR_COLOR_OFFSETS.items():
            if key in props:
                buf[offset:offset + 3] = _rgb(props[key], key)
    safety_fields = {"security_address", "security_condition"} & props.keys()
    if safety_fields:
        if props.get("security_enabled") is False:
            raise ValueError("设置安全地址或位条件时须启用安全条件。")
        condition = props.get("security_condition", "ON")
        if condition not in ("ON", "OFF"):
            raise ValueError("security_condition 支持 ON、OFF。")
        buf[0x162] |= 0x01
        if condition == "OFF":
            buf[0x162] |= 0x08
    if "value_offset" in props:
        offset = props["value_offset"]
        if mode != "数据" or type(offset) is not int or not -(1 << 31) <= offset < (1 << 31):
            raise ValueError("value_offset 仅适用于数据模式，须为有符号 32 位整数。")
        struct.pack_into("<d", buf, 0x18B, offset)
    if "period_ms" in props:
        period = props["period_ms"]
        if mode != "周期转换状态" or type(period) is not int or not 500 <= period <= 25500 or period % 100:
            raise ValueError("period_ms 仅适用于周期转换状态，须为 500–25500 且为 100 的倍数。")
        buf[0x193] = period // 100

    state_shift = _resize_states(buf, count)
    if use_labels:
        _patch_labels(buf, count, state_shift, labels)
    if mode == "位组合":
        buf[0xEA] = 0
        # The state mapping extension at 0x122 precedes this mode record.
        bit_mode_offset = 0x19B + state_shift
        record = bytearray(_BIT_COMBINATION_RECORD)
        for key, offset in reversed(_BIT_ADDRESS_OFFSETS.items()):
            if key in additional_bits:
                record[offset:offset + 6] = _address(props[key], "LB")
        buf[bit_mode_offset:bit_mode_offset] = record
    if "bitmap_color" in props:
        # An explicit first-state color replaces the two-byte automatic record.
        buf[0x117:0x119] = b"\x01" + _rgb(props["bitmap_color"], "bitmap_color")
    if "security_address" in props:
        buf[0xF8:0xFE] = _address(props["security_address"], "LB")
    if address := widget.get("address"):
        if mode == "周期转换状态":
            raise ValueError("周期转换状态无需地址。")
        if mode == "位组合":
            buf[0xF2:0xF8] = _address(address, "LB")
        else:
            buf[0xEC:0xF2] = _address(address, "LW")
    buf[0x79:0x87] = _string_record(widget.get("description") or "", "description")
    return bytes(buf)
