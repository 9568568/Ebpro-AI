"""Build 421s multi-selections only from the executor's calibrated, single-object payloads."""
import struct
from collections import Counter

from .clipboard_translation import _CLASSES

PART = _CLASSES["CPartObject"]
DRAW = _CLASSES["CDrawObject"]
POINT = b"\xff\xff\x01\x00\x0c\x00CPointObject"
CHAR = b"\xff\xff\x01\x00\x0b\x00CCharDouble"
RECT = struct.Struct("<4i")
PLAIN = 103
# All qualified no-picture templates contain one Local HMI entry. A full
# page export carries the project's device table even for plain drawings.
_DEVICES = 82
_LOCAL_TABLE = b"\x01\x00\x00\x00\x09\x00Local HMI\xff\x00\x00\x00"
PICTURE = 259
_GROUP_SIZE = 94
_GROUP_END = 206
_TRAILER = PICTURE - _GROUP_END
_GROUP_PREFIX = bytes.fromhex("01040100000002000000020401000100")


def split(blob):
    for start in (PLAIN, PICTURE):
        marker = blob[start:start+len(PART)]
        if marker in (PART, DRAW) and blob[start-2:start] == b"\x01\x00":
            return start, marker, blob[start+len(marker):]
    raise ValueError("未识别的单件归档。")


def nested(body):
    # The default option list stores two single-digit values. The polygon
    # stores exactly five points. All nested objects share the MFC class map.
    if body[0] == 9:
        marker, offset, count, size = POINT, 166, 5, 8
    elif body[0] == 0x40:
        marker, offset, count, size = CHAR, body.find(CHAR), 2, 5
    else:
        return None
    if (offset < 2 or body[offset-2:offset] != struct.pack("<H", count)
            or not body.startswith(marker, offset) or body.count(marker) != 1):
        raise ValueError("嵌套记录未标定。")
    pos = offset + len(marker)
    values = []
    for i in range(count):
        if i:
            if body[pos:pos+2] != b"\x03\x80":
                raise ValueError("嵌套引用不一致。")
            pos += 2
        value = body[pos:pos+size]
        if len(value) != size or marker == CHAR and value != b"\x01\x00\x00\x00" + bytes([48+i]):
            raise ValueError("嵌套记录长度或内容不一致。")
        values.append(value)
        pos += size
    return offset, marker, values, pos


def header_size(raw):
    if isinstance(raw, bytes) and len(raw) >= PLAIN:
        groups = struct.unpack_from("<I", raw, 46)[0]
        if groups:
            start = PICTURE + (groups - 1) * _GROUP_SIZE
            if start <= len(raw) and raw.startswith((PART, DRAW), start):
                return start
        elif raw[_DEVICES:PLAIN-2] == _LOCAL_TABLE and raw.startswith((PART, DRAW), PLAIN):
            return PLAIN
        elif (1 < struct.unpack_from("<I", raw, _DEVICES)[0] <= 128
              and raw[86:100] == _LOCAL_TABLE[4:-1]):
            # A class marker alone is not evidence of a boundary. Require
            # all names, signatures, terminator and the count to parse.
            from .plc_devices import project_devices
            start = min((i for marker in (PART, DRAW) if (i := raw.find(marker, 86)) >= 0), default=-1)
            if start > PLAIN and project_devices(raw, struct.unpack_from("<H", raw, start-2)[0]):
                return start
    raise ValueError("无法确认画布资源表边界。")


def local_export(raw):
    """Read-only comparison view. Keep the original for verify_prefix()."""
    size = header_size(raw)
    if size == PLAIN or struct.unpack_from("<I", raw, 46)[0]:
        return raw
    return raw[:_DEVICES] + _LOCAL_TABLE + raw[size-2:]


def _resources(raw, size):
    """The resource table is unordered, while object order and frame order are significant."""
    if size == PLAIN:
        return {}
    groups = {raw[190:206]: raw[128:206]}
    end = size - _TRAILER
    for pos in range(_GROUP_END, end, _GROUP_SIZE):
        if not raw.startswith(_GROUP_PREFIX, pos):
            raise ValueError("图片组格式未经标定。")
        data = raw[pos+len(_GROUP_PREFIX):pos+_GROUP_SIZE]
        if data[-16:] in groups:
            raise ValueError("图片组标识重复。")
        groups[data[-16:]] = data
    return groups


def matches_export(actual, expected):
    if actual[24:] == expected[24:]:
        return True
    size = header_size(expected)
    if size == PLAIN:
        return local_export(actual)[24:] == expected[24:]
    if (size <= PICTURE or not struct.unpack_from("<I", expected, 46)[0]
            or header_size(actual) != size):
        return False
    end = size - _TRAILER
    return (actual[24:128] == expected[24:128] and actual[end:] == expected[end:]
            and _resources(actual, size) == _resources(expected, size))


def verify_prefix(raw, page, count, previous=None):
    size = header_size(raw)
    if (raw[:2] != b"\xff\xff" or raw[8:10] != b"\xff\xff"
            or struct.unpack_from("<H", raw, 14)[0] != page
            or struct.unpack_from("<H", raw, size-2)[0] != count):
        raise RuntimeError("分段写入回读的窗口或控件数量不一致。")
    if previous:
        old = header_size(previous)
        pictures = struct.unpack_from("<I", raw, 46)[0]
        prior_pictures = struct.unpack_from("<I", previous, 46)[0]
        if not pictures:
            if raw[40:size-2] != previous[40:old-2]:
                raise RuntimeError("分段写入期间画布设备表或资源发生变化。")
        elif not prior_pictures and old != PLAIN:
            raise RuntimeError("分段写入期间画布资源表格式变化，无法核对设备。")
        # A later segment may append another image group before the object list.
        if (not raw.startswith(previous[old:], size) or size < old
                or raw[40:46] != previous[40:46]
                or raw[size-_TRAILER:size-2] != previous[old-_TRAILER:old-2]
                or prior_pictures and (raw[50:128] != previous[50:128]
                    or not _resources(previous, old).items() <= _resources(raw, size).items())):
            raise RuntimeError("分段写入期间已确认的控件记录发生变化。")


def _with_picture(header, blob):
    """Append one calibrated two-frame group, retaining each original reference."""
    end = len(header) - _TRAILER
    if (header[40:46] != blob[40:46] or header[50:128] != blob[50:128]
            or header[end:-2] != blob[_GROUP_END:PICTURE-2]):
        raise ValueError("图片资源表格式与当前分组不一致。")
    ref = blob[_GROUP_END-16:_GROUP_END]
    if header[_GROUP_END-16:_GROUP_END] == ref:
        if header[50:_GROUP_END] != blob[50:_GROUP_END]:
            raise ValueError("图片组与已写入的资源不一致。")
        return header
    group = _GROUP_PREFIX + blob[128:_GROUP_END]
    for pos in range(_GROUP_END, end, _GROUP_SIZE):
        if header[pos+_GROUP_SIZE-16:pos+_GROUP_SIZE] == ref:
            if header[pos:pos+_GROUP_SIZE] != group:
                raise ValueError("图片组与已写入的资源不一致。")
            return header
    result = header[:end] + group + header[end:]
    struct.pack_into("<I", result, 46, struct.unpack_from("<I", header, 46)[0]+1)
    return result


def _editor_body(body, number, actual, pos):
    """Expected 421s editor-assigned ordinals and Combo Button text origins."""
    if body[0] not in (0x47, 0x3D, 0x44):
        return body
    result = bytearray(body)
    # Flow Block has a shorter prefix. The editor assigns its ordinal at +5.
    struct.pack_into("<H", result, 5 if body[0] == 0x44 else 7, number)
    if body[0] == 0x47:
        if (body[180:204] != bytes.fromhex("0000010000010000005800000002000100000600e4bbbfe5")
                or any(body[p:p+4] != body[214:218] for p in (218, 240, 426))):
            raise ValueError("组合按钮记录特征不匹配。")
        for offset in (214, 218, 240, 426):
            result[offset:offset+4] = body[44:48]
        # Byte 189 varies between otherwise identical pastes. Require a
        # second stable export for this kind and freeze it for later groups.
        if len(actual) <= pos + 189:
            raise ValueError("组合按钮回读不完整。")
        result[189] = actual[pos + 189]
    return result


def selection(blobs, *, prefix=None, entries=(), actual=None, spans=None):
    header = None
    bounds = []
    records = bytearray()
    classes = {}
    index = 1
    counts = Counter()

    if prefix:
        size = header_size(prefix)
        header = bytearray(prefix[:size])
        records.extend(prefix[size:])
        bounds.append(RECT.unpack_from(prefix, 24))
        # Reconstruct class numbers for the appended records only. Prior
        # objects stay byte-for-byte intact, including their dialog fields.
        for kind, *_ in entries:
            marker = DRAW if kind in (2, 4, 5, 9) else PART
            if marker not in classes:
                classes[marker] = index
                index += 1
            index += 1
            counts[kind] += 1
            if kind in (9, 0x40):
                child, count = (POINT, 5) if kind == 9 else (CHAR, 2)
                if child not in classes:
                    classes[child] = index
                    index += 1
                index += count

    def emit(marker):
        nonlocal index
        if marker in classes:
            records.extend(struct.pack("<H", 0x8000 | classes[marker]))
        else:
            classes[marker] = index
            records.extend(marker)
            index += 1
        index += 1

    parts = [split(blob) for blob in blobs]
    for blob, (start, _, _) in zip(blobs, parts):
        if header is None or start > len(header):
            header = bytearray(blob[:start])
        elif start == PICTURE:
            header = _with_picture(header, blob)
            if not prefix and len(header) > PICTURE + _GROUP_SIZE:
                raise ValueError("单次多选最多支持两组已标定图片。")
        elif start == len(header) and header[40:-2] != blob[40:start-2]:
            raise ValueError("混合控件的资源表不一致。")
        bounds.append(RECT.unpack_from(blob, 24))
    for _, marker, body in parts:
        record = len(header) + len(records)
        emit(marker)
        start = len(header) + len(records)
        if actual is not None:
            body = _editor_body(body, counts[body[0]], actual, len(header) + len(records))
            counts[body[0]] += 1
        inner = nested(body)
        if inner:
            offset, child, values, end = inner
            records.extend(body[:offset])
            for value in values:
                emit(child)
                records.extend(value)
            records.extend(body[end:])
        else:
            records.extend(body)
        if spans is not None:
            spans.append((record, start, len(header) + len(records)))
    RECT.pack_into(header, 24, min(r[0] for r in bounds), min(r[1] for r in bounds),
                   max(r[2] for r in bounds), max(r[3] for r in bounds))
    struct.pack_into("<H", header, len(header)-2, len(entries) + len(blobs))
    return bytes(header + records)
