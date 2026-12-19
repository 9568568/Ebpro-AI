"""421s MW and qualified lamp offset-only proofs. Expected bytes are solely for comparison."""
from dataclasses import dataclass
from hashlib import sha256
import re

from .canvas_changes import ChangeConflict, digest, geometry
from .ebpro_canvas_reader import _PART_REFERENCE, parse_clipboard_objects
from .external_plc_blob import _read_slots
from .s7_archive import _CLASSES, _header, _numeric_format

_PART = _CLASSES["CPartObject"]
# Archive protocol signature, independent of any object template.
_HEADER = b"\x04" + bytes(15) + b"\x04" + bytes(15) + b"\x01" + bytes(9)


def stable(data):
    # 421s writes GetTickCount() at [2,6). Keep even the editor HWND at [10,14).
    return data[:2] + data[6:]


def _hash(data):
    return sha256(data).hexdigest()


def offset(value):
    if not isinstance(value, str) or not re.fullmatch(r"0|[1-9][0-9]{0,4}", value) or int(value) > 65533 or int(value)%2:
        raise ChangeConflict("MW 仅允许规范的偶数字节偏移")
    return value


@dataclass(frozen=True)
class VerifiedPage:
    raw: bytes
    spans: tuple
    devices: tuple
    marker: int
    snapshot: str
    device_hash: str

    def ref(self, canvas, index):
        if type(index) is not int or not 1 <= index <= len(self.spans):
            raise ChangeConflict("序号与当前页不符")
        start, end = self.spans[index-1]
        return dict(project=canvas["project"], window_no=canvas["window_no"], scope=canvas["scope"],
                    layer=index-1, fingerprint=_hash(self.raw[start:end]), snapshot=self.snapshot)

    def resolve(self, canvas, *, snapshot=None, canvas_index=None, object_ref=None):
        if object_ref is not None:
            if (snapshot is not None or canvas_index is not None or not isinstance(object_ref, dict)
                    or type(object_ref.get("layer")) is not int):
                raise ChangeConflict("请单独提供完整 object_ref")
            canvas_index = object_ref["layer"] + 1
            if self.ref(canvas, canvas_index) != object_ref:
                raise ChangeConflict("控件、图层或页面已变化")
        elif snapshot != self.snapshot:
            raise ChangeConflict("盘点结果不可写或快照已过期")
        self.ref(canvas, canvas_index)
        return canvas_index


def verify_page(raw, canvas):
    count = len(canvas["widgets"])
    header = _header(raw, count, fixed_header=_HEADER)
    if not header or not 1 <= count <= 1024:
        raise ChangeConflict("设备表或页对象数量无法证明")
    marker, devices, _ = header
    first = marker + len(_PART)
    if (not raw.startswith(_PART, marker) or raw.count(_PART) != 1
            or _CLASSES["CDrawObject"] in raw):
        raise ChangeConflict("仅核验单一 CPartObject 类的整页")
    starts = [first] + [m.end() for m in _PART_REFERENCE.finditer(raw, first+1)]
    if len(starts) != count or starts[-1] >= len(raw):
        raise ChangeConflict("记录边界有歧义")
    spans = tuple(zip(starts, [s-2 for s in starts[1:]]+[len(raw)]))
    parsed = parse_clipboard_objects(raw)
    if parsed["source_window"] != canvas["window_no"] or parsed["count"] != count:
        raise ChangeConflict("归档来源页不一致")
    for (start, end), w, record in zip(spans, canvas["widgets"], parsed["widgets"], strict=True):
        if (end <= start or w["type_id"] != raw[start] or geometry(w) != geometry(record)
                or any(type(n) is not int for n in geometry(w)[1:])):
            raise ChangeConflict("对象几何、图层或类型与原生枚举不符")
    return VerifiedPage(raw, spans, tuple(devices), marker,
                        digest([canvas["scope"], canvas["window_no"], _hash(stable(raw))]),
                        _hash(raw[40:marker-2]))


@dataclass(frozen=True)
class ExpectedPage:
    expected: bytes
    layer: int
    device_hash: str
    start: int
    end: int

    def verify(self, actual):
        if not isinstance(actual, bytes) or stable(actual) != stable(self.expected):
            raise ChangeConflict("整页与写前预期不符，保留现场", state="needs_review")


def _single_layer(page, index, selection, part):
    """A unique entire native selection must coincide with exactly one complete layer."""
    if type(index) is not int or not 1 <= index <= len(page.spans):
        raise ChangeConflict("目标序号不符")
    start, end = page.spans[index-1]
    raw, marker = page.raw, page.marker
    header = _header(selection, 1, fixed_header=_HEADER)
    if (not header or header[0] != marker or selection[8:24] != raw[8:24]
            or selection[40:marker-2] != raw[40:marker-2] or not selection.startswith(_PART, marker)):
        raise ChangeConflict("单选来源、设备表或类不一致")
    body = selection[marker+len(_PART):]
    if (not body or body[0] != part or body != raw[start:end] or raw.count(body) != 1
            or geometry(parse_clipboard_objects(selection)["widgets"][0]) !=
            geometry(parse_clipboard_objects(raw)["widgets"][index-1])):
        raise ChangeConflict("单选记录未唯一对应完整目标控件")
    return start, end


def expected_lamp(page, index, selection, fields, new, executor):
    from .plc_driver_registry import checked_profiles
    from .plc_profile import describe, frame, match, single
    from .bit_lamp_blob import _string_record
    start, end = _single_layer(page, index, selection, 23)
    device, area, old = fields.get("device"), fields.get("area"), fields.get("offset")
    if (not device or not isinstance(old, str) or not isinstance(new, str) or new == old or
            fields != dict(device=device, area=area, offset=old, description="", safety="absent",
                           restriction="无", primary_read="confirmed", primary_read_address=f"{area}-{old}",
                           primary_write="absent")):
        raise ChangeConflict("仅支持无联锁、无权限限制的默认只读位灯")
    signature, _, slots = single(selection, "bit_lamp", device)
    if (signature, area) not in {("2b0100", "M"), ("3a0000", "0x")}:
        raise ChangeConflict("该设备或位灯区未通过原位换绑验收")
    item = parse_clipboard_objects(selection)["widgets"][0]
    widget = dict(type="bit_lamp", device=device, address=f"{area}-{old}",
                  **{k:item[k] for k in ("x","y","width","height")})
    profile = match(widget, checked_profiles()[0], signature=signature)
    if (not profile or not match(dict(widget,address=f"{area}-{new}"), (profile,))
            or describe(selection, frame(executor,widget), "bit_lamp", device, old) != profile["shape"]):
        raise ChangeConflict("位灯首件、保护字段或目标地址未经核实")
    a, b = start + slots[4].start, start + slots[4].end
    return ExpectedPage(page.raw[:a]+_string_record(new,"主偏移")+page.raw[b:],
                        index-1, page.device_hash, a, b)


def expected_mw(page, index, selection, *, device, description, old, new):
    start, end = _single_layer(page, index, selection, 30)
    raw = page.raw
    slots = _read_slots(raw, "numeric", start, end)
    if (not slots or device not in page.devices or not description.strip()
            or slots[0].text != description or slots[2].text != device
            or slots[4].text != offset(old) or offset(new) == old
            or raw[slots[4].start-3:slots[4].start] != b"\x6c\0\0"
            or raw[slots[6].end] != 2 or _numeric_format(raw, start, slots, "MW") != "16-bit Signed"
            or [s.text for s in slots[5:7]] != ["0", "0"]):
        raise ChangeConflict("主读 MW、设备、格式或偏移未获独立核实")
    # Only the observed direct-address descriptor and auxiliary address flags.
    # No station override, index, or unrecognized address variant is inferred.
    descriptor = raw[slots[3].end:slots[4].start] + raw[slots[6].end:slots[7].start]
    if (_hash(descriptor) != "e64cf7e5f4b174697341fb84497ee25f83c1a8da4f1936aa8c7c32907d1bb3d2"
            or any(s.text for s in slots[7:11])):
        raise ChangeConflict("站号、索引或辅助地址描述未标定")
    a, b = slots[4].start, slots[4].end
    encoded = b"\xff\xfe\xff" + bytes([len(new)]) + new.encode("utf-16-le")
    return ExpectedPage(raw[:a]+encoded+raw[b:], index-1, page.device_hash, a, b)
