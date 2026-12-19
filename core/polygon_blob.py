"""Encode the five-vertex EBPro polygon sampled in the verification project."""
from __future__ import annotations

import struct

if __package__:
    from .drawing_blob import patch_drawing, shape_capabilities
else:
    from drawing_blob import patch_drawing, shape_capabilities


TEMPLATE_HASH = "90fe88cee54ffc0b0693fb6b5c943f7826300500c388feeb23ee9c3439c12db9"
_VERTEX_OFFSETS = (0x130, 0x13A, 0x144, 0x14E, 0x158)
_PAIR = struct.Struct("<2i")
_BOUNDS = struct.Struct("<4i")


def capabilities():
    result = shape_capabilities()
    result["blob_properties"]["direction"] = ["right", "down", "left", "up"]
    result["limitations"] = ["使用五顶点闭合箭头，按给定宽高缩放顶点。宽高至少 3 像素。"]
    return result


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    props = dict(widget["blob_properties"])
    direction = props.pop("direction", "right")
    if direction not in ("right", "down", "left", "up"):
        raise ValueError("箭头方向须为 right、down、left 或 up。")
    buf = bytearray(patch_drawing(raw, geometry, {**widget, "blob_properties": props},
                                  TEMPLATE_HASH, bitmap_reference))
    old_x, old_y, old_right, old_bottom = _BOUNDS.unpack_from(raw, 0x18)
    x, y, right, bottom = _BOUNDS.unpack_from(geometry, 0x18)
    if right - x < 2 or bottom - y < 2:
        raise ValueError("多边形的宽高至少为 3 像素。")
    # A native resize truncates each scaled coordinate relative to its bounds.
    for offset in _VERTEX_OFFSETS:
        px, py = _PAIR.unpack_from(raw, offset)
        u, v, uw, vh = px - old_x, py - old_y, old_right - old_x, old_bottom - old_y
        if direction == "left":
            u = uw - u
        elif direction == "down":
            u, v, uw, vh = vh - v, u, vh, uw
        elif direction == "up":
            u, v, uw, vh = v, uw - u, vh, uw
        new_x = x + u * (right - x) // uw
        new_y = y + v * (bottom - y) // vh
        _PAIR.pack_into(buf, offset, new_x, new_y)
    buf[0x164] = (buf[0x164] & ~0x02) | (0x02 if buf[0xA7] else 0)
    return bytes(buf)
