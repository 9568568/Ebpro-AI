"""Encode the sampled EBPro History Data Display table."""
from __future__ import annotations

import hashlib
import struct

if __package__:
    from .drawing_blob import rgb, validate_template
else:
    from drawing_blob import rgb, validate_template


TEMPLATE_HASH = "88ecd625212ca0bd0f3ed2d51a0ce73e6794e45bdb1601c787b8826b2c5a5861"
FONTS = ("仿宋", "黑体")
FONT_SIZES = (12, 18)
SAMPLING_INDICES = (1, 2)
_COLORS = {"background_color": 0xA2E, "grid_color": 0x9F6,
           "date_color": 0xA82, "time_color": 0xA66}
_FLAGS = {"show_grid": (0x150, 0x01), "show_header": (0x100, 0x01)}
_BODY_HASH = "e65422bb3d5c5b1a2fe61a3a21644453701015bdcab4f1acc66eaf10b76995d4"


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "blob_properties": {"font": list(FONTS), "font_size": list(FONT_SIZES),
                            "sampling_index": list(SAMPLING_INDICES),
                            **dict.fromkeys(_FLAGS, "boolean，默认 true"),
                            **dict.fromkeys(_COLORS, "#RRGGBB")},
        "limitations": ["须先为对应资料取样启用历史记录。使用导入回执中的实际索引 1 或 2，默认 1。"
                        "表格沿用模板的通道与显示格式。"],
    }


def read_properties(body):
    """Read a complete 421s record. Its index alone cannot confirm project storage."""
    if len(body) != 10348 - 120:
        return {}
    # Restore single-object offsets for the encoder's field map. Only mask the
    # two-sample geometry, text anchor and properties observed on this layout.
    data = bytearray(120)
    data.extend(body)
    index = data[0xFE] + 1
    size = data[0xC1D]
    font = next((f for f in FONTS if f.encode("utf-16-le") == data[0xC19:0xC1D]), None)
    if index not in SAMPLING_INDICES or size not in FONT_SIZES or font is None:
        return {}
    props = dict(sampling_index=index, font=font, font_size=size)
    for key, (offset, mask) in _FLAGS.items():
        props[key] = bool(data[offset] & mask)
        data[offset] &= ~mask
    for key, offset in _COLORS.items():
        props[key] = "#" + data[offset:offset + 3].hex()
        data[offset:offset + 3] = bytes(3)
    for offset, length in ((0xFE, 1), (0x1A2, 16), (0x9EE, 8), (0xC19, 13)):
        data[offset:offset + length] = bytes(length)
    return props if hashlib.sha256(memoryview(data)[120:]).hexdigest() == _BODY_HASH else {}


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    validate_template(raw, geometry, TEMPLATE_HASH, widget, bitmap_reference)
    props = widget["blob_properties"]
    if unknown := props.keys() - {*_COLORS, *_FLAGS, "font", "font_size", "sampling_index"}:
        raise ValueError(f"历史数据显示不支持以下属性：{', '.join(sorted(unknown))}。")
    out = bytearray(geometry)
    index = props.get("sampling_index", 1)
    if type(index) is not int or index not in SAMPLING_INDICES:
        raise ValueError("sampling_index 须为已验证的索引 1 或 2。")
    out[0xFE] = index - 1
    if "font" in props:
        font = props["font"]
        if font not in FONTS:
            raise ValueError("font 须为仿宋或黑体。")
        out[0xC19:0xC1D] = font.encode("utf-16-le")
    if "font_size" in props:
        size = props["font_size"]
        if type(size) is not int or size not in FONT_SIZES:
            raise ValueError("font_size 须为 12 或 18。")
        out[0xC1D] = size
    for key, (offset, mask) in _FLAGS.items():
        if key in props:
            enabled = props[key]
            if type(enabled) is not bool:
                raise ValueError(f"{key} 须为布尔值。")
            out[offset] = (out[offset] & ~mask) | (mask if enabled else 0)
    for key, offset in _COLORS.items():
        if key in props:
            out[offset:offset + 3] = rgb(props[key], key)
    left, top, right, bottom = struct.unpack_from("<4i", out, 0x18)
    struct.pack_into("<2i", out, 0xC1E, (left + right) // 2, (top + bottom) // 2)
    return bytes(out)
