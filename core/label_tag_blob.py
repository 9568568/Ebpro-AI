"""421s single-object text-library records, calibrated from editor copies."""
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import re
import struct

from .ebpro_canvas_reader import _PART_CLASS
from .external_plc_blob import _MODBUS_DRIVER, _REGISTER_SELECTORS, _project_driver, register_target
from .numeric_blob import _windows_font_extent
from .static_text_blob import _missing_font_glyphs


@dataclass(frozen=True)
class _Profile:
    part: int
    rectangle: int
    captions: int
    lengths: tuple[int, int]
    plain_sha: str
    bound_sha: str


# Offsets are relative to a single part with empty description/project record/tag
# and primary address 0. Both hashes cover every fixed byte of the part,
# including flags, local device, register area, font, size and alignment.
_PROFILES = {
    "bit_switch": _Profile(25, 302, 365, (854, 1286),
        "67e21114c5240885b31a0013e7e9c8fa26e788b05f33515c2b410663af18253a",
        "4b5484f6d9721d82863ff8f9cf2b4fe65662e434f091b005aaa8a9b0c21c253e"),
    "bit_lamp": _Profile(23, 309, 372, (861, 1293),
        "83f3b3d34f8755f6ba93710c82426e649ac6b49ceeaa6b3adbd9501c3b96b664",
        "c7bbc61e215bf3c00d1521ed0dfd96dc1a93246ab4d83adf43562bdec4de1311"),
    "word_lamp": _Profile(24, 317, 380, (5479, 5911),
        "90adc16760159f6f3f32626079d0cc8f2a7dfa182786a3a7cf95803044be172d",
        "c7fb730fc26489cc00b0193d618600f4354cacc1e23da774f69cc65f635daffc"),
    "set_word": _Profile(26, 362, 425, (5524, 5956),
        "e7c95439bd4e2ac2770e21b6b1331e851122ecac09a76c6fe7dea910eb1062f3",
        "d54088d828484e97e19b04973f1b9bcf39fd7d5479efcdea69f336a54aa891fa"),
    "function_key": _Profile(33, 308, 371, (860, 1292),
        "8c354927cf52acbffc02d90ae4031cdb3b0ac49ace6e62652270d8e129397896",
        "bfd778f7b89c336b5814cd1a0a966050a27b73ca377fc17fd9a937131b1c2f1c"),
    "text": _Profile(21, 291, 354, (419, 839),
        "1c6fe519cb54c55e2ded30e8db02cd434245781759be6e9c07a681c1a9d65e35",
        "c3cf17146ceef01578b613f84c43570b579adebce70cf93396f15d8db235bb48"),
}
QUALIFIED_TYPES = frozenset(_PROFILES)
QUALIFIED_REGISTER_TYPES = frozenset({"bit_lamp"})
# The supplied unbound templates predate the active project. Their envelopes
# contain their original project/window identity and device directory.
_BIT_TEMPLATE_HEADER = "a54b49a6557191dd46b7aca92f3a91a2f3c4bc1853827c97d181f05839d95fa5"
_KEY_TEMPLATE_HEADER = "949d2f6c32803c6740ecdf4570a86cb8a0ea091daeadf62f37dbdf9ac4165e66"
_TEMPLATE_HEADERS = {
    "bit_switch": _BIT_TEMPLATE_HEADER, "bit_lamp": _BIT_TEMPLATE_HEADER,
    "function_key": _KEY_TEMPLATE_HEADER, "set_word": _KEY_TEMPLATE_HEADER,
    "word_lamp": "82f4e6daad8444214c2b2cf7fefc282b966808183ded8c31bed65fa27dadc686",
    "text": "04edd715bc69abc73d63cbce859dd7a90133384e18d80125bb4f4a211078676c",
}
# Independently reopened on four function keys after importing a reordered
# library. Keep this variant intact in the current project's calibrated copy.
_FUNCTION_KEY_REORDERED_SHA = "fb7f3d621228b73c3877ae6ce3fd5286a92788bb62a1e9b00792a4cdf2f68fb6"
_STRING = b"\xff\xfe\xff"
_EMPTY = _STRING + b"\0"
_ZERO = _STRING + b"\x010\0"
_RECT = struct.Struct("<4i")
_POINT = struct.Struct("<2i")
# The cMT font list includes companion platform names in brackets. These two
# exact selections were measured against separately reopened desktop copies.
_DESKTOP_FONTS = {
    "仿宋 [Heiti SC] [Droid Sans]": "仿宋",
    "Arial [Arial] [Droid Sans]": "Arial",
}


def _take(data, offset):
    if data[offset:offset + 3] != _STRING or offset + 4 > len(data) or data[offset + 3] == 255:
        raise ValueError
    end = offset + 4 + data[offset + 3] * 2
    if end > len(data):
        raise ValueError
    return data[offset + 4:end].decode("utf-16-le"), end


def _record(value):
    raw = value.encode("utf-16-le")
    if len(raw) > 508:
        raise ValueError
    return _STRING + bytes([len(raw) // 2]) + raw


@dataclass(frozen=True)
class _Frame:
    header: bytes
    body: bytes
    description: str
    project_record: bytes
    number: str
    name: str
    device: str


def _tag_offset(kind):
    return 154 if kind == "text" else 164


def _fixed_header(header):
    return header[:2] + header[6:24] + header[40:]


def register_group(kind, device, address):
    if (kind in QUALIFIED_REGISTER_TYPES and isinstance(device, str) and device and device != "Local HMI"
            and device.isascii() and device.isprintable()):
        target = register_target(kind, address)
        if target and target[0] == "0x":
            return kind, device, target[0]
    return None


def _unpack(kind, raw, *, bound):
    p = _PROFILES[kind]
    if not isinstance(raw, bytes):
        raise ValueError
    marker = raw.find(_PART_CLASS, 40)
    if (marker < 42 or raw[:2] != b"\xff\xff" or raw[6:10] != b"\x01\x00\xff\xff"
            or raw[marker - 2:marker] != b"\x01\x00" or raw.count(_PART_CLASS) != 1):
        raise ValueError
    header = raw[:marker + len(_PART_CLASS)]
    body = raw[len(header):]
    if not body or body[0] != p.part:
        raise ValueError
    description, end = _take(body, 1)
    if description not in (("", "WLP01") if kind == "word_lamp" else ("",)):
        raise ValueError
    body = body[:1] + _EMPTY + body[end:]
    # Newly bound copies carry a short project-supplied record here. It can
    # change after reordering the library while older copies retain their value.
    end = 9 + struct.unpack_from("<H", body, 7)[0]
    if end >= len(body):
        raise ValueError
    project_record = body[9:end]
    body = body[:7] + b"\0\0" + body[end:]
    device, end = _take(body, 39)
    if device != "Local HMI":
        if (not bound or kind not in QUALIFIED_REGISTER_TYPES
                or _project_driver(header, marker, device) != _MODBUS_DRIVER):
            raise ValueError
        body = body[:39] + _record("Local HMI") + body[end:]
        if body[103:104] != bytes([_REGISTER_SELECTORS["0x"]]):
            raise ValueError
        body = body[:103] + b"\0" + body[104:]
    number, end = _take(body, 106)
    if not re.fullmatch(r"[0-9]{1,5}", number) or int(number) > 65535:
        raise ValueError
    body = body[:106] + _ZERO + body[end:]
    at = _tag_offset(kind)
    name, end = _take(body, at)
    body = body[:at] + _EMPTY + body[end:]
    static = kind == "text"
    if static and not bound:
        _, end = _take(body, p.captions)
        body = body[:p.captions] + _EMPTY + body[end:]
    if len(body) != p.lengths[int(bound)]:
        raise ValueError

    states = 1 if static else 2
    table_size = states * 24 * _POINT.size if bound else 0
    mirrors = p.captions + table_size + 13
    spans = [(p.rectangle, 16)]
    if bound:
        spans.append((p.captions, table_size))
    spans.extend((mirrors + state * 28, _POINT.size) for state in range(states))
    stripped, prev = bytearray(body), 0
    for start, size in spans:
        if start < prev or start + size > len(body):
            raise ValueError
        stripped[start:start + size] = bytes(size)
        prev = start + size
    digest = sha256(stripped).hexdigest()
    if digest != (p.bound_sha if bound else p.plain_sha) and not (
            bound and kind == "function_key" and digest == _FUNCTION_KEY_REORDERED_SHA):
        raise ValueError
    if body[p.rectangle:p.rectangle + 16] != header[24:40]:
        raise ValueError
    return _Frame(header, body, description, project_record, number, name, device)


def _number(kind, widget):
    address = widget.get("address")
    device = widget.get("device")
    if device not in (None, "Local HMI"):
        if register_group(kind, device, address):
            return register_target(kind, address)[1]
        raise ValueError
    if not address:
        return None
    prefix = {"bit_switch": "LB", "bit_lamp": "LB", "word_lamp": "LW", "set_word": "LW"}.get(kind)
    match = re.fullmatch(r"(LB|LW)-([0-9]{1,5})", address)
    if not match or match[1] != prefix or int(match[2]) > 65535:
        raise ValueError
    return str(int(match[2]))


def _rect(widget):
    x, y, w, h = (widget[k] for k in ("x", "y", "width", "height"))
    if any(type(v) is not int for v in (x, y, w, h)) or min(w, h) <= 0:
        raise ValueError
    return x, y, x + w - 1, y + h - 1


@lru_cache(maxsize=512)
def _extent(text, face):
    face = _DESKTOP_FONTS.get(face, face)
    if not face or _missing_font_glyphs(text, face, 16):
        raise ValueError
    return _windows_font_extent(face, 16, text, allow_substitute=False)


def _language_layout(kind, entry, rect, language_fonts):
    x, y, right, bottom = rect
    static = kind == "text"
    states = entry["states"]
    if not isinstance(states, list) or not 1 <= len(states) <= 2:
        raise ValueError
    rows = []
    for row in states[:1] if static else states:
        if not isinstance(row, list) or len(row) != 8:
            raise ValueError
        sizes = []
        for text, face in zip(row, language_fonts):
            if not isinstance(text, str) or (text and not text.isprintable()):
                raise ValueError
            sizes.append(_extent(text, face) if text else None)
        rows.append(sizes)
    sizes = [size for row in rows for size in row if size]
    if not sizes:
        raise ValueError
    max_w, max_h = max(w for w, h in sizes), max(h for w, h in sizes)
    if static:
        right, bottom = x + max_w, y + max_h
    else:
        right, bottom = max(right, x + max_w - 1), max(bottom, y + max_h - 1)
    states_count = 1 if static else 2
    points, mirrors = [], []
    # The eight current project languages are contiguous for each state. The
    # rest of the 24-slot capacity is unused; each state also has one legacy
    # anchor matching its last nonempty language when the dialog is accepted.
    for state in range(states_count):
        row = rows[state] if state < len(rows) else [None] * 8
        mirror = (x, y)
        for size in row:
            point = (x, y)
            if size and not static:
                width, height = size
                point = (x + (right - x + 1 - width) // 2,
                         y + (bottom - y + 1 - height) // 2)
                mirror = point
            points.append(point)
        mirrors.append(mirror)
    points += [(0, 0)] * (states_count * 24 - len(points))
    return (x, y, right, bottom), points, mirrors


@dataclass(frozen=True)
class _Seed:
    kind: str
    archive: _Frame
    language_fonts: tuple


def _build(seed, widget, entry, template):
    k, source = seed.kind, seed.archive
    p = _PROFILES[k]
    if (widget.get("type") != k or widget.get("label_tag") != entry["name"]
            or (widget.get("device") or "Local HMI") != source.device
            or widget.get("blob_properties") or widget.get("properties")
            or widget.get("label") or widget.get("mode") or widget.get("description") is not None):
        raise ValueError
    name = _record(entry["name"])
    number = _record(_number(k, widget) or template.number)
    rect, points, mirrors = _language_layout(k, entry, _rect(widget), seed.language_fonts)
    body = bytearray(source.body)
    _RECT.pack_into(body, p.rectangle, *rect)
    offset = p.captions
    for point in points:
        _POINT.pack_into(body, offset, *point)
        offset += _POINT.size
    for i, point in enumerate(mirrors):
        _POINT.pack_into(body, offset + 13 + 28 * i, *point)
    # Restore variable-length fields from the end backwards, after packing
    # every fixed-size coordinate at its canonical offset.
    at = _tag_offset(k)
    body[at:at + 4] = name
    body[106:112] = number
    if source.device != "Local HMI":
        body[103] = _REGISTER_SELECTORS["0x"]
        body[39:61] = _record(source.device)
    body[7:9] = struct.pack("<H", len(source.project_record)) + source.project_record
    body[1:5] = _record(template.description)
    return source.header[:24] + _RECT.pack(*rect) + source.header[40:] + body


def calibrate(kind, *, plain, bound, seed_widget, bound_widget, entries, language_fonts=None):
    """Accept only an exact reconstruction of the current editor's first binding."""
    try:
        if (not isinstance(language_fonts, (list, tuple)) or len(language_fonts) != 8
                or any(face is not None and not isinstance(face, str) for face in language_fonts)):
            return None
        before = _unpack(kind, plain, bound=False)
        after = _unpack(kind, bound, bound=True)
        tag = seed_widget["label_tag"]
        entry, = [row for row in entries if row["name"].casefold() == tag.casefold()]
        if (_fixed_header(before.header) != _fixed_header(after.header)
                or bound_widget.get("type") != kind or after.name != tag
                or before.description != after.description
                or (int(after.number) != int(_number(kind, seed_widget) or before.number))
                or _RECT.pack(*_rect(bound_widget)) != after.header[24:40]
                or before.header[24:32] != after.header[24:32]):
            return None
        seed = _Seed(kind, after, tuple(language_fonts))
        return seed if _build(seed, seed_widget, entry, before) == bound else None
    except (ValueError, KeyError, TypeError, struct.error, OverflowError, OSError):
        return None


def encode(seed, *, frame, widget, entry):
    """Return one current-project copy, or delegate unqualified layouts to the editor."""
    try:
        if not isinstance(seed, _Seed):
            return None
        source = _unpack(seed.kind, frame, bound=False)
        header = _fixed_header(source.header)
        if (_RECT.pack(*_rect(widget)) != source.header[24:40]
                or (header != _fixed_header(seed.archive.header)
                    and sha256(header).hexdigest() != _TEMPLATE_HEADERS[seed.kind])):
            return None
        return _build(seed, widget, entry, source)
    except (ValueError, KeyError, TypeError, struct.error, OverflowError, OSError):
        return None
