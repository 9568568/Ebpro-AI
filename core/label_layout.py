"""Size button captions in the remaining area next to an optional icon."""
from functools import lru_cache
import struct


@lru_cache(maxsize=256)
def caption_extent(text, face, size):
    if __package__:
        from .numeric_blob import _windows_font_extent
    else:
        from numeric_blob import _windows_font_extent
    return _windows_font_extent(face, size, text, allow_substitute=True)


def put_caption_anchor(data, anchor, text, size, widget, props, *, horizontal=1, vertical=4):
    padding = props.get("label_padding_left", 0)
    if type(padding) is not int or not 0 <= padding < widget["width"]:
        raise ValueError("label_padding_left 须为非负整数且小于控件宽度。")
    width, height = caption_extent(text, props.get("label_font", "仿宋"), size)
    x, y = struct.unpack_from("<2i", data, 0x18)
    dx = padding + max(0, widget["width"] - padding - width) * horizontal // 2
    dy = max(0, widget["height"] - height) * (vertical // 4) // 2
    struct.pack_into("<2i", data, anchor, x + dx, y + dy)


HORIZONTAL_NAMES = {"left": "左对齐", "center": "置中对齐", "right": "右对齐"}


def horizontal_codes(left, center, right):
    codes = dict(zip(HORIZONTAL_NAMES, (left, center, right)))
    return {**codes, **{chinese: codes[key] for key, chinese in HORIZONTAL_NAMES.items()}}
