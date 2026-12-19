"""Write the measured EBClipboardObject layout of the current Bit Lamp template."""
from __future__ import annotations

import hashlib
import re
import struct
if __package__:
    from .label_layout import horizontal_codes
    from .drawing_blob import rgb
    from .label_layout import put_caption_anchor
else:
    from label_layout import horizontal_codes
    from drawing_blob import rgb
    from label_layout import put_caption_anchor

TEMPLATE_HASH = "d3ff49b61b936e98f5368f4fffd85c585b02fb0fb732c783e9e24907a789b3e7"
MODES = ("无", "状态为 0 时显示图片", "状态为 1 时显示图片", "状态为 0 时闪烁", "状态为 1 时闪烁")
IMAGES = {
    "none": (bytes(16), bytes(16)),
    "lamp_standard": (bytes.fromhex("bec3380bb1d659caa8dd2cd47e9c29c7"), bytes(16)),
    "background_crystal": (bytes.fromhex("3777ecd3477c5701aade70f09a599a32"), bytes(16)),
    "default_vector": (bytes(16), bytes.fromhex("e24f0ea5355f58ebac5eaed0817d45f3")),
}
ALIGN = horizontal_codes(0, 1, 2)
VERTICAL = {"top": 0, "center": 4, "bottom": 8}
BLINK = {"none": 0, "1s": 0x10, "0.5s": 0x20}
FONTS = ("仿宋", "宋体", "黑体")
SWITCHES = {
    "invert": (0xFB, 0x02),
    "hide_missing_image": (0x172, 0xFF),
    "keep_aspect": (0x1BD, 0x20),
    "security_enabled": (0x158, 0x01),
    "label_enabled": (0xFA, 0x01),
    "label_italic": (0x206, 0x02),
    "label_underline": (0x206, 0x04),
    "label_link_position": (0x238, 0x01),
}
ENUMS = {
    "image": tuple(IMAGES),
    "security_condition": ("ON", "OFF"),
    "label_font": FONTS,
    "label_text_align": tuple(ALIGN),
    "label_horizontal_position": tuple(ALIGN),
    "label_vertical_position": tuple(VERTICAL),
    "label_blink": tuple(BLINK),
}
# Measured by changing each state's text color independently in the editor.
LABEL_COLORS = {"label_color": 0x201, "label_color_state_1": 0x21D}
FIELDS = {*SWITCHES, *ENUMS, *LABEL_COLORS, "security_address", "label_size",
          "label_padding_left", "label_state_1", "image_asset_id"}


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "widget_fields": {"address": "本机模板用 Local HMI LB-n。外部 PLC 用顶层 device 和 address，"
                                     "例如信捷 MTX XD/XL 的 X10000、Y10000、HM0。省略 blob_properties。",
                          "description": "text",
                          "label": "state 0, single-line text", "mode": list(MODES)},
        "blob_properties": {
            **{name: "boolean" for name in SWITCHES},
            **{name: list(values) for name, values in ENUMS.items()},
            "security_address": "Local HMI LB-n",
            "label_size": [16, 18, 24],
            "label_state_1": "状态 1 单行文字",
            **dict.fromkeys(LABEL_COLORS, "#RRGGBB"),
            "label_padding_left": "图标区留白，像素整数",
            "image_asset_id": "asset_id from import_bit_lamp_asset for the current EBPro project session",
        },
        "limitations": [
            "Image presets use resource references from the tested project; they do not import files.",
            "Label anchors are estimated for new text; verify visual alignment in EBPro.",
            "label 对应状态 0，label_state_1 对应状态 1。两态字色可分别设置。",
        ],
    }


def _string_record(text, name):
    if any(ord(character) < 32 for character in text):
        raise ValueError(f"{name} 只接受不含控制字符的单行文字。")
    try:
        encoded = text.encode("utf-16-le")
    except UnicodeEncodeError as exc:
        raise ValueError(f"{name} 含无效 Unicode 字符。") from exc
    if len(encoded) // 2 >= 255:
        raise ValueError(f"{name} 最长 254 个 UTF-16 编码单元。")
    return b"\xff\xfe\xff" + bytes([len(encoded) // 2]) + encoded


def _lb(value, name):
    match = re.fullmatch(r"LB-([0-9]+)", value, re.IGNORECASE) if isinstance(value, str) else None
    if not match:
        raise ValueError(f"{name} 仅支持 Local HMI 的 LB-n 位地址。")
    return match[1]


def patch_properties(raw, geometry_patched, widget, *, bitmap_reference=None):
    """Patch the fingerprinted layout before moving variable-length fields."""
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_HASH or len(geometry_patched) != len(raw):
        raise ValueError("bit_lamp 模板指纹与当前属性布局不符，请重新标定。")
    props = widget["blob_properties"]
    if unknown := set(props) - FIELDS:
        raise ValueError(f"bit_lamp 无对应 blob 写入规则：{', '.join(sorted(unknown))}。")
    if "image_asset_id" in props:
        if "image" in props:
            raise ValueError("image_asset_id 与内置 image 预设只能选一项。")
        if not isinstance(bitmap_reference, bytes) or len(bitmap_reference) != 16 or not any(bitmap_reference):
            raise ValueError("该 asset_id 未在当前工程会话中登记。")
    for name in SWITCHES.keys() & props.keys():
        if type(props[name]) is not bool:
            raise ValueError(f"{name} 必须为布尔值。")
    for name in ENUMS.keys() & props.keys():
        if props[name] not in ENUMS[name]:
            raise ValueError(f"{name} 的可选值为 {ENUMS[name]}。")
    size = props.get("label_size", 16)
    if type(size) is not int or size not in (16, 18, 24):
        raise ValueError("label_size 支持 16、18、24。")
    mode = widget.get("mode")
    if mode is not None and mode not in MODES:
        raise ValueError(f"bit_lamp 模式不支持：{mode!r}。")
    label = widget.get("label")
    state_1 = props.get("label_state_1")
    if state_1 is not None and not isinstance(state_1, str):
        raise ValueError("label_state_1 必须是文字。")
    has_caption = bool(label or state_1 or LABEL_COLORS.keys() & props.keys())
    if has_caption and props.get("label_enabled") is False:
        raise ValueError("提供标签正文时不能同时关闭文字标签。")
    security = {"security_condition", "security_address"} & props.keys()
    if security and props.get("security_enabled") is False:
        raise ValueError("设置安全条件或地址时不能同时关闭安全寄存器。")

    buf = bytearray(geometry_patched)
    effective = dict(props)
    if has_caption:
        effective.setdefault("label_enabled", True)
    if security:
        effective.setdefault("security_enabled", True)
    for name, (offset, mask) in SWITCHES.items():
        if name in effective:
            buf[offset] = (buf[offset] & ~mask) | (mask if effective[name] else 0)
    if mode is not None:
        buf[0x102] = MODES.index(mode)
    if "security_condition" in props:
        buf[0x158] = (buf[0x158] & ~0x08) | (0x08 if props["security_condition"] == "OFF" else 0)
    if "image" in props:
        bitmap, vector = IMAGES[props["image"]]
        buf[0x224:0x234] = bitmap
        buf[0xCB:0xDB] = vector
    if bitmap_reference is not None:
        buf[0x224:0x234] = bitmap_reference
        buf[0xCB:0xDB] = bytes(16)
    for name, offset, values in (
        ("label_text_align", 0x205, ALIGN),
        ("label_horizontal_position", 0x252, ALIGN),
        ("label_vertical_position", 0x318, VERTICAL),
    ):
        if name in props:
            buf[offset] = values[props[name]]
    if "label_blink" in props:
        buf[0x206] = (buf[0x206] & ~0x30) | BLINK[props["label_blink"]]
    if "label_size" in props:
        buf[0x1F8] = size
    for key, offset in LABEL_COLORS.items():
        if key in props:
            buf[offset:offset + 3] = rgb(props[key], key)
    if label:
        put_caption_anchor(buf, 0x1F9, label, size, widget, props,
                           horizontal=ALIGN[props.get("label_horizontal_position", "center")],
                           vertical=VERTICAL[props.get("label_vertical_position", "center")])
    if state_1:
        put_caption_anchor(buf, 0x215, state_1, raw[0x214], widget,
                           {"label_font": "仿宋", "label_padding_left": props.get("label_padding_left", 0)},
                           horizontal=ALIGN["center"], vertical=VERTICAL["center"])

    strings = {}
    for name, offset, value in (
        ("description", 0x79, widget.get("description")),
        ("address", 0xE2, _lb(widget["address"], "address") if widget.get("address") else None),
        ("security_address", 0xEE, _lb(props["security_address"], "security_address")
         if "security_address" in props else None),
        ("label", 0x1EC, label),
        ("label_font", 0x1F0, props.get("label_font")),
        ("label_state_1", 0x208, state_1),
    ):
        if value is not None:
            strings[offset] = _string_record(value, name)
    # Original positions are meaningful until each earlier string is replaced.
    for offset in sorted(strings, reverse=True):
        end = offset + 4 + 2 * raw[offset + 3]
        buf[offset:end] = strings[offset]
    return bytes(buf)
