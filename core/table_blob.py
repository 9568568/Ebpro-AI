"""Encode the verified equal-spacing EBPro Table object."""
from __future__ import annotations

import struct

if __package__:
    from .drawing_blob import WIDTHS, rgb, validate_template
else:
    from drawing_blob import WIDTHS, rgb, validate_template


TEMPLATE_HASH = "569235346fa5603eefc895ebd4d596a2bddca21ee19f0b1b913451cef2aebdc7"
_WIDTH_FIELDS = {"border_width": 0x145, "grid_width": 0x156}
_COLOR_FIELDS = {"border_color": 0x14A, "grid_color": 0x15B}
_DIVIDERS = 0x16F


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "blob_properties": {"rows": "1–255 的整数，默认 3", "columns": "1–255 的整数，默认 3",
                            "filled": "boolean，默认 false",
                            **dict.fromkeys(_WIDTH_FIELDS, list(WIDTHS)), **dict.fromkeys(_COLOR_FIELDS, "#RRGGBB")},
        "limitations": ["使用等距网格。宽高需为边框、网格线和每个单元格留出空间。"],
    }


def _dividers(size, cells, border_width, grid_width):
    if type(cells) is not int or not 1 <= cells <= 255:
        raise ValueError("表格的行数和列数须为 1–255 的整数。")
    inset = border_width - 1
    divider = grid_width - 1
    span = size - 1 - 2 * inset - (cells - 1) * divider
    if span < cells:
        raise ValueError("当前表格尺寸不足以容纳设置的行列与线宽。")
    coordinates = [inset + (index - 1) * divider + index * span // cells for index in range(1, cells)]
    return struct.pack(f"<I{len(coordinates)}h", len(coordinates), *coordinates)


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    validate_template(raw, geometry, TEMPLATE_HASH, widget, bitmap_reference)
    props = widget["blob_properties"]
    if unknown := props.keys() - {*_WIDTH_FIELDS, *_COLOR_FIELDS, "rows", "columns", "filled"}:
        raise ValueError(f"表格不支持以下属性：{', '.join(sorted(unknown))}。")
    out = bytearray(geometry)
    for key, offset in _WIDTH_FIELDS.items():
        width = props.get(key, raw[offset])
        if type(width) is not int or width not in WIDTHS:
            raise ValueError(f"{key} 须为 1–8 的整数。")
        out[offset] = width
    for key, offset in _COLOR_FIELDS.items():
        if key in props:
            out[offset:offset + 3] = rgb(props[key], key)
    if "filled" in props:
        filled = props["filled"]
        if type(filled) is not bool:
            raise ValueError("filled 须为布尔值。")
        out[0x13F] = (out[0x13F] & ~2) | (2 if filled else 0)

    x, y, right, bottom = struct.unpack_from("<4i", out, 0x18)
    width, height = right - x + 1, bottom - y + 1
    if not all(-32768 <= item <= 32767 for item in (x, y, right, bottom, width, height)):
        raise ValueError("表格的坐标与尺寸超出支持范围。")
    struct.pack_into("<4h", out, 0xA4, x, y, right, bottom)
    border, grid = out[0x145], out[0x156]
    horizontal_lines = _dividers(height, props.get("rows", 3), border, grid)
    vertical_lines = _dividers(width, props.get("columns", 3), border, grid)
    return bytes(out[:_DIVIDERS]) + horizontal_lines + vertical_lines + raw[0x17F:]
