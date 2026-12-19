"""Encode the sampled one- and two-channel EBPro XY Plot."""
from __future__ import annotations

import struct

if __package__:
    from .drawing_blob import rgb, validate_template
else:
    from drawing_blob import rgb, validate_template


TEMPLATE_HASH = "a69feb47400dd7c3ec1a95967611eac2eaa1ce2f835828d6390feb5c4cc504ab"
_AXES = {"x_min": (0x5BB, 0), "x_max": (0x5C3, 32767),
         "y_min": (0x5CB, 0), "y_max": (0x5D3, 32767)}
_COLORS = {"background_color": 0x2C4, "series_color": 0x5B7}
_CHANNEL_INSERT = 0x5EB
# The complete second channel added by the editor, with its default Local HMI settings.
_SECOND_CHANNEL = bytes.fromhex(
    "03 80 ff fe ff 09 4c 00 6f 00 63 00 61 00 6c 00 20 00 48 00 4d 00 49 00 "
    "08 ff fe ff 01 30 00 ff fe ff 00 00 00 00 00 00 02 ff fe ff 09 4c 00 6f 00 "
    "63 00 61 00 6c 00 20 00 48 00 4d 00 49 00 08 ff fe ff 01 30 00 ff fe ff "
    "00 00 00 00 00 00 02 00 01 80 80 ff 00 00 00 00 00 00 00 00 00 00 00 00 "
    "00 c0 ff df 40 00 00 00 00 00 00 00 00 00 00 00 00 c0 ff df 40 00 01 00 "
    "01 00 00 00 00 00 00 00 00 c0 ff df 40"
)


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "blob_properties": {"channels": [1, 2], "show_reference_line_1": "boolean，默认 false",
                            **dict.fromkeys(_COLORS, "#RRGGBB"),
                            **dict.fromkeys(_AXES, "0–32767 的整数，上限须大于下限")},
        "limitations": ["曲线颜色与固定轴范围用于首个通道。省略范围时沿用模板的寄存器取值设置。"],
    }


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    validate_template(raw, geometry, TEMPLATE_HASH, widget, bitmap_reference)
    props = widget["blob_properties"]
    if unknown := props.keys() - {*_AXES, *_COLORS, "channels", "show_reference_line_1"}:
        raise ValueError(f"XY 曲线图不支持以下属性：{', '.join(sorted(unknown))}。")
    channels, reference = props.get("channels", 1), props.get("show_reference_line_1", False)
    if type(channels) is not int or channels not in (1, 2):
        raise ValueError("channels 须为 1 或 2。")
    if type(reference) is not bool:
        raise ValueError("show_reference_line_1 须为布尔值。")
    out = bytearray(geometry)
    out[0x177] = int(reference)
    for key, offset in _COLORS.items():
        if key in props:
            out[offset:offset + 3] = rgb(props[key], key)
    if props.keys() & _AXES.keys():
        limits = {key: props.get(key, default) for key, (_, default) in _AXES.items()}
        if any(type(value) is not int or not 0 <= value <= 32767 for value in limits.values()):
            raise ValueError("坐标轴上下限须为 0–32767 的整数。")
        if limits["x_min"] >= limits["x_max"] or limits["y_min"] >= limits["y_max"]:
            raise ValueError("每个坐标轴的上限须大于下限。")
        for key, (offset, _) in _AXES.items():
            struct.pack_into("<d", out, offset, limits[key])
        out[0x5DC] = 0
        struct.pack_into("<d", out, 0x5E3, limits["y_max"])
    out[0x2A0:0x2A8] = geometry[0x18:0x20]
    if channels == 2:
        out[0x557] = 2
        out[_CHANNEL_INSERT:_CHANNEL_INSERT] = _SECOND_CHANNEL
    return bytes(out)
