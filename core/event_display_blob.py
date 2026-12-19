"""Encode the sampled EBPro Event Display list."""
from __future__ import annotations

import struct

if __package__:
    from .drawing_blob import rgb, validate_template
else:
    from drawing_blob import rgb, validate_template


TEMPLATE_HASH = "2242b8edbc60a8754a85310c8da371e3cdb68f9f4449d6f2a947e1b4b3a6ffed"
FONT_SIZES = (16, 20)
_GRID = slice(0x2B4, 0x2B8)


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "blob_properties": {"font_size": list(FONT_SIZES), "grid_color": "#RRGGBB",
                            "show_grid": "boolean，默认 true", "show_trigger_date": "boolean，默认 false"},
        "limitations": ["展示工程已配置的事件登录，沿用模板的即时模式。"],
    }


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    validate_template(raw, geometry, TEMPLATE_HASH, widget, bitmap_reference)
    props = widget["blob_properties"]
    if unknown := props.keys() - {"font_size", "show_grid", "grid_color", "show_trigger_date"}:
        raise ValueError(f"事件显示不支持以下属性：{', '.join(sorted(unknown))}。")
    out = bytearray(geometry)
    if "font_size" in props:
        size = props["font_size"]
        if type(size) is not int or size not in FONT_SIZES:
            raise ValueError("font_size 须为 16 或 20。")
        out[0x21F] = size
    show_grid = props.get("show_grid", True)
    show_date = props.get("show_trigger_date", False)
    if type(show_grid) is not bool or type(show_date) is not bool:
        raise ValueError("网格和触发日期开关须为布尔值。")
    if "grid_color" in props:
        if not show_grid:
            raise ValueError("设置网格颜色时须启用网格。")
        out[_GRID] = rgb(props["grid_color"], "grid_color") + b"\x00"
    elif not show_grid:
        out[_GRID] = b"\xff" * 4
    out[0x264] = 3 if show_date else 0
    # The second native sample records the table's top-left for font layout.
    out[0x220:0x228] = struct.pack("<2i", *struct.unpack_from("<2i", geometry, 0x18))
    return bytes(out)
