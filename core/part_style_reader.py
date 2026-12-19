"""Read 421s part styles from the same complete record as its PLC binding."""
from hashlib import sha256
import struct

from . import bit_lamp_blob, numeric_blob
from .external_plc_blob import _read_slots


# The two language layouts appear in the paired 421s H3U and S7 lamps.
_BIT_END = (bytes.fromhex("001420010015200100162001001720"),
            bytes.fromhex("001404010015040100160401001704"))
_NUMBER_END = bytes.fromhex("001420000015200000162000001720")
_PICTURE_PREFIX = bytes.fromhex("0100000100")


def _string(body, pos):
    if not body.startswith(b"\xff\xfe\xff", pos) or pos + 4 > len(body) or body[pos + 3] == 255:
        raise ValueError
    end = pos + 4 + body[pos + 3] * 2
    if end > len(body):
        raise ValueError
    text = body[pos + 4:end].decode("utf-16-le")
    if not text.isprintable():
        raise ValueError
    return text, end


def _caption(body, pos):
    text, face = _string(body, pos)
    font, attrs = _string(body, face)
    if (not font.strip() or attrs - face > 66 or attrs + 16 > len(body)
            or body[attrs] not in numeric_blob.FONT_SIZES or body[attrs + 12] != 0):
        raise ValueError
    return text, font, attrs


def _color(body, pos):
    if body[pos + 3] != 0:
        raise ValueError
    return "#" + body[pos:pos + 3].hex()


def _lamp_colors(body, slots):
    """Both standard-lamp states have paired 421s samples, including reopen."""
    base = slots[6].end + 16
    if body[base:base + 4] != b"\x02\0\0\0":
        raise ValueError
    pos = base + 4
    props = {}
    for name in ("picture_color", "picture_color_state_1"):
        if not body.startswith(_PICTURE_PREFIX, pos):
            raise ValueError
        pos += len(_PICTURE_PREFIX)
        if body.startswith(bytes(3), pos):
            props[name] = "default"
            pos += 3
        elif body[pos] == 1:
            props[name] = _color(body, pos + 1)
            pos += 5
        else:
            raise ValueError
    if not body.startswith(bytes(4) + b"\xff\xfe\xff", pos):
        raise ValueError
    return props, pos


def _numeric(body, slots, rect):
    _, family, attrs = _caption(body, rect + 63)
    # Inputs carry three additional pairs of MFC strings. A longer
    # notification offset or independent write binding grows this block.
    tail = attrs
    if body[0] == 0x1D:
        for gap in (16, 0, 16, 0, 16, 0):
            _, tail = _string(body, tail + gap)
    if len(body) - tail != 257 or not body.endswith(_NUMBER_END):
        raise ValueError
    flags = slots[10].end + 35
    return dict(font_family=family, font_size=body[attrs], font_color=_color(body, attrs + 9),
                draw_interior=bool(body[flags] & 1), draw_frame=bool(body[flags + 1] & 1),
                interior_color=_color(body, rect + 17), frame_color=_color(body, rect + 21))


def numeric_style(body):
    """Check an independently verified S7 numeric record for rebind previews."""
    slots = _read_slots(body, "numeric", 0, len(body))
    if slots and body[0] in (0x1D, 0x1E):
        try:
            return _numeric(body, slots, slots[-1].end + 210)
        except (ValueError, IndexError):
            pass
    return {}


def _bit(body, slots, rect, picture):
    label, font, first = _caption(body, rect + 63)
    second_label, second_font, second = _caption(body, first + 16)
    if len(body) - second != 449 or not body.endswith(_BIT_END):
        raise ValueError
    flags = slots[6].end
    props = dict(label_enabled=bool(body[flags + 6] & 1), label_font=font, label_size=body[first],
                 label_color=_color(body, first + 9), label_italic=bool(body[first + 14] & 2),
                 label_underline=bool(body[first + 14] & 4), label_state_1=second_label,
                 label_font_state_1=second_font, label_size_state_1=body[second],
                 label_color_state_1=_color(body, second + 9))
    result = dict(label=label, blob_properties=props)
    if body[0] == 0x17:
        bitmap, vector = bit_lamp_blob.IMAGES["lamp_standard"]
        if body.startswith(bitmap, second + 16) and body.startswith(vector, slots[3].end):
            props.update(picture)
    return result


def _style_guard(body, slots, rect, props, picture_end):
    """Return absolute anchors separately so each state is checked per edit."""
    keep = sha256()
    left, top, right, bottom = struct.unpack_from("<4i", body, rect)
    anchors = []
    start = 0
    if "picture_color" in props:
        # _lamp_colors already checked both variable-length color records.
        keep.update(body[:slots[6].end + 20])
        start = picture_end
    pos = rect + 63
    for _ in range(1 if body[0] in (0x1D, 0x1E) else 2):
        caption, face = _string(body, pos)
        _, attrs = _string(body, face)
        x, y = struct.unpack_from("<ii", body, attrs + 1)
        if (not (left <= x <= right and top <= y <= bottom)
                or not caption and (x, y) != (left, top)):
            raise ValueError
        anchors.append([x, y])
        keep.update(body[start:face])
        # Font record followed by point size, two coordinates and RGB.
        start = attrs + 12
        pos = attrs + 16
    keep.update(body[start:])
    return keep.hexdigest(), anchors


def _rectangle(body, offset, widget):
    """Locate the unique typed rectangle after the variable-length settings."""
    x, y = widget["x"], widget["y"]
    bounds = struct.pack("<4i", x, y, x + widget["width"] - 1, y + widget["height"] - 1)
    marker = body[:1] + bytes(4)
    rect = None
    while (pos := body.find(marker, offset)) >= 0:
        offset = pos + len(marker)
        if body.startswith(bytes(12) + bounds + b"\0", pos + 19):
            if rect is not None:
                raise ValueError
            rect = pos + 31
    if rect is None:
        raise ValueError
    return rect


def read_fields(data, start, end, widget):
    """Use the binding decoded by read_part_fields for this very record.

    The guard describes the current record minus editable bytes. It is
    compared to the same object after a dialog edit, never to a template.
    """
    if not widget.get("address"):
        return {}
    kind = widget["type"]
    body = data[start:end]
    slots = _read_slots(body, kind, 0, len(body), partial=True)
    if len(slots) < (12 if kind == "numeric" else 7) or slots[2].text != widget.get("device"):
        return {}
    try:
        picture, picture_end = None, None
        if kind == "bit_lamp":
            picture, picture_end = _lamp_colors(body, slots)
        rect = _rectangle(body, picture_end or slots[-1].end, widget)
        if kind == "numeric":
            props = {**widget.get("blob_properties", {}), **_numeric(body, slots, rect)}
            result = {"blob_properties": props}
        else:
            result = _bit(body, slots, rect, picture)
            # Switches with disabled labels have no editable appearance.
            if kind == "bit_switch" and not result["blob_properties"]["label_enabled"]:
                return {}
        result["style_guard_sha256"], result["style_anchors"] = _style_guard(
            body, slots, rect, result["blob_properties"], picture_end)
        return result
    except (ValueError, IndexError, struct.error):
        return {}
