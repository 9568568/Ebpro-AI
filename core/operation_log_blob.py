"""Encode the sampled EBPro Operation Log View."""
from __future__ import annotations

import struct

if __package__:
    from .drawing_blob import rgb, validate_template
else:
    from drawing_blob import rgb, validate_template


TEMPLATE_HASH = "4fa4e45e194b4e2b2af18752aa1845da1ea0f48c19ce74a4747614e7ea462621"
FONT_SIZES = (12, 18)
TIME_FORMATS = {"HH:MM:SS": 0, "HH:MM": 1}
_FOLLOWING_COLUMNS = (0x1D8, 0x1E8, 0x1F8, 0x20E, 0x21E, 0x22E, 0x23E, 0x24E)


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "blob_properties": {"font_size": list(FONT_SIZES), "grid_color": "#RRGGBB",
                            "show_grid": "boolean，默认 true", "time_format": list(TIME_FORMATS),
                            "show_time": "boolean，默认 true"},
        "limitations": ["工程需先启用操作记录，并选择需要记录的元件。"],
    }


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    validate_template(raw, geometry, TEMPLATE_HASH, widget, bitmap_reference)
    props = widget["blob_properties"]
    if unknown := props.keys() - {"font_size", "grid_color", "show_grid", "time_format", "show_time"}:
        raise ValueError(f"操作记录检视不支持以下属性：{', '.join(sorted(unknown))}。")
    size = props.get("font_size", 12)
    time_format = props.get("time_format", "HH:MM:SS")
    show_grid, show_time = props.get("show_grid", True), props.get("show_time", True)
    if type(size) is not int or size not in FONT_SIZES:
        raise ValueError("font_size 须为 12 或 18。")
    if not isinstance(time_format, str) or time_format not in TIME_FORMATS:
        raise ValueError("time_format 须为 HH:MM:SS 或 HH:MM。")
    if type(show_grid) is not bool or type(show_time) is not bool:
        raise ValueError("网格和时间列开关须为布尔值。")

    rect = struct.unpack_from("<4i", geometry, 0x18)
    if not all(-32768 <= item <= 32767 for item in rect):
        raise ValueError("操作记录检视的边界坐标超出支持范围。")
    out = bytearray(geometry)
    struct.pack_into("<4h", out, 0xA4, *rect)
    out[0x185] = size
    out[0x19F] = TIME_FORMATS[time_format]
    out[0x1A0] = (out[0x1A0] & ~4) | (0 if show_grid else 4)
    if "grid_color" in props:
        out[0x196:0x199] = rgb(props["grid_color"], "grid_color")
    if not show_time:
        # The editor clears the hidden column's index and compacts following indices.
        out[0x1C2] = 0
        for offset in _FOLLOWING_COLUMNS:
            out[offset] -= 1
    return bytes(out)
