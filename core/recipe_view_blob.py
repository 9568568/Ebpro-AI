"""Encode the sampled EBPro Recipe View."""
from __future__ import annotations

import struct

if __package__:
    from .drawing_blob import rgb, validate_template
else:
    from drawing_blob import rgb, validate_template


TEMPLATE_HASH = "8cd3f5adede6ecb1639c98a33649e626a75d2dcd298e9d04407b76a906b8d282"
FONT_SIZES = (16, 18)
_COLORS = {"background_color": 0x24C, "grid_color": 0x268}


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "blob_properties": {"font_size": list(FONT_SIZES), "show_grid": "boolean，默认 true",
                            **dict.fromkeys(_COLORS, "#RRGGBB")},
        "limitations": ["工程须先配置配方数据库，使用模板的首个配方目录。"],
    }


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    validate_template(raw, geometry, TEMPLATE_HASH, widget, bitmap_reference)
    props = widget["blob_properties"]
    if unknown := props.keys() - {*_COLORS, "font_size", "show_grid"}:
        raise ValueError(f"配方检视不支持以下属性：{', '.join(sorted(unknown))}。")
    size, show_grid = props.get("font_size", 16), props.get("show_grid", True)
    if type(size) is not int or size not in FONT_SIZES:
        raise ValueError("font_size 须为 16 或 18。")
    if type(show_grid) is not bool:
        raise ValueError("show_grid 须为布尔值。")
    out = bytearray(geometry)
    out[0x1EF] = size
    out[0xFD] = (out[0xFD] & ~1) | int(not show_grid)
    for key, offset in _COLORS.items():
        if key in props:
            out[offset:offset + 3] = rgb(props[key], key)

    # Translation and half-size changes relocate the label anchor in the editor.
    left, top, right, bottom = struct.unpack_from("<4i", geometry, 0x18)
    old_left, old_top, old_right, old_bottom = struct.unpack_from("<4i", raw, 0x18)
    anchor_x, anchor_y = struct.unpack_from("<2i", raw, 0x1F0)
    anchor_x += left - old_left + (right - left - (old_right - old_left)) // 2
    anchor_y += top - old_top + (bottom - top - (old_bottom - old_top)) // 2
    struct.pack_into("<2i", out, 0x1F0, anchor_x, anchor_y)
    return bytes(out)
