"""Read-only 421s evidence for S7 previews. Never authorize a clipboard paste."""
from functools import lru_cache
import hashlib
import struct

from .canvas_changes import identify
from .s7_profiles import numeric_register
from .numeric_blob import DATA_FORMATS
from .clipboard_translation import _CLASSES, _matches_record, _models, _normalize, _scan_records
from .external_plc_blob import (
    _ABSOLUTE_LAMP_CHANGES, _S7_LAMP_AREAS, _S7_LAMP_DRIVER,
    _project_devices, _read_slots, _s7_lamp_value,
)

# Independent 421s copies in 421s_s7_switches.zip and 421s_s7_momentary.zip.
# This table is for reading only. In particular it does not include inputs.
_SWITCH_SELECTORS = {"lb": 0, "m": 3, "q": 2, "dbnbit": 111}
_SWITCH_BODY = "79ecc90962e8e65b10510694fa76c573f2f212f702cd2ae3db89b8a6133a321f"

# The two 421s layouts have different lengths. Only mask geometry, never
# format, width, input flags, limits, decimals, style or security bytes.
_NUMERIC_BODIES = {
    0x1D: "ed9d8da9a223d5a95af6d8e19ec73e91c51beb8c3c77675b9a215e37dcdeb3cd",
    0x1E: "36892ef95b7fd03e80c4084deb9140a50fc0ce4d1fe93e70651beec8c6ee0a10",
}
_NUMERIC_READ = {
    (0x1D, "16-bit Signed"): ("MW", "DBn"),
    (0x1E, "16-bit Signed"): ("IW", "QW", "MW", "DBn"),
    (0x1E, "16-bit Unsigned"): ("MW",),
    (0x1E, "32-bit Float"): ("MD",),
}
_DISPLAY_SELECTORS = {"LW": 8, "DBn": 0x68, "IW": 0x6A, "QW": 0x6B, "MW": 0x6C, "MD": 0xE4}


@lru_cache(maxsize=None)
def _display_model(area, type_id, fmt):
    for model in _models():
        ref = model["reference"]
        if model["kind"] != "numeric" or hashlib.sha256(ref).hexdigest() != _NUMERIC_BODIES[type_id]:
            continue
        slots = _read_slots(ref, "numeric", 0, len(ref))
        if (not slots or ref[0] != type_id or slots[4].start - 3 != 103 or slots[-1].end != 275
                or ref[103] != 8 or ref[275] != 6 or ref[slots[6].end + 3] != 1):
            return None
        mask = bytearray(len(ref))
        for group in model["rectangles"] + model["anchors"]:
            for offset in group:
                mask[offset:offset+4] = b"\xff" * 4
        signature = bytearray(ref)
        signature[103] = _DISPLAY_SELECTORS[area]
        if area == "MD":
            # Both native MD samples contain 04 here. Keep this byte in
            # the immutable digest. LW contains 02 and cannot transition.
            if slots[6].end != 124 or ref[124] != 2:
                return None
            signature[124] = 4
        signature[slots[6].end + 3], signature[275] = DATA_FORMATS[fmt][:2]
        return dict(model, types={type_id}, s7_numeric_area=area,
                    strings=[(slots[i].start, slots[i].end) for i in (0, 2, 4)],
                    mask=bytes(mask), fixed_bits=~int.from_bytes(mask, "little"),
                    reference_bits=int.from_bytes(signature, "little"))


def _numeric_format(data, start, slots, area):
    fields = data[slots[6].end + 3], data[slots[-1].end]
    for (type_id, fmt), areas in _NUMERIC_READ.items():
        if area == "LW" and fmt == "32-bit Float":
            continue
        if data[start] == type_id and (area == "LW" or area in areas) and fields == DATA_FORMATS[fmt][:2]:
            return fmt


def _display_binding(data, offsets, start, end, area, devices):
    external = area != "LW"
    slots = _read_slots(data, "numeric", start, end)
    if not slots or slots[-1].end >= end:
        return None
    fmt = _numeric_format(data, start, slots, area)
    if not fmt:
        return None
    model = _display_model(area, data[start], fmt)
    if model is None:
        return None
    # The ordinary local reader accepts more styles than can be rebound.
    # Recheck LW against the very same strict signature as the external record.
    if not external:
        try:
            body, offsets, stop = _normalize(data, start, model)
        except (ValueError, UnicodeError):
            return None
        if stop != end or not _matches_record(body, model):
            return None
    left, top, right, bottom = (struct.unpack_from("<i", data, offsets[i])[0]
                                for i in model["rectangles"][0])
    x, y = (struct.unpack_from("<i", data, offsets[i])[0] for i in model["anchors"][0])
    if not (left <= x <= right and top <= y <= bottom):
        return None
    description, device, number = (slots[i].text for i in (0, 2, 4))
    if (not description.strip() or not description.isprintable() or len(description.encode("utf-16-le")) > 128
            or device not in (devices if external else ("Local HMI",))
            or not number.isascii() or not number.isdecimal() or len(number) > 9
            or str(int(number)) != number):
        return None
    if (external and not numeric_register(area, number)) or (not external and int(number) > 65535):
        return None
    # Only the primary device string, selector byte and primary offset may
    # change. Keep even the description, display anchor and all sibling slots.
    return device, f"{area}-{number}", _retained_digest(data, start, end, slots)


def _retained_digest(data, start, end, slots):
    fixed = (data[start:slots[2].start] + data[slots[2].end:slots[4].start-3]
             + data[slots[4].start-2:slots[4].start] + data[slots[4].end:end])
    return hashlib.sha256(fixed).hexdigest()


def _switch_models(model):
    reference = model["reference"]
    if hashlib.sha256(reference).hexdigest() != _SWITCH_BODY:
        return
    slots = _read_slots(reference, "bit_switch", 0, len(reference))
    if not slots or slots[4].start - 3 != 103 or slots[6].end + 14 != 138:
        return
    # Keep each sampled mode separate. Do not inherit the general
    # template's variable mode, labels or safety bits.
    mask = bytearray(len(reference))
    for group in model["rectangles"] + model["anchors"]:
        for offset in group:
            mask[offset:offset + 4] = b"\xff" * 4
    for mode, code, areas, fields in (
        ("设为 ON", 0, _SWITCH_SELECTORS, (2, 4)),
        ("复归型", 3, _SWITCH_SELECTORS, (0, 2, 4)),
    ):
        strings = [(slots[i].start, slots[i].end) for i in fields]
        for area in areas:
            signature = bytearray(reference)
            signature[103] = _SWITCH_SELECTORS[area]
            signature[138] = code
            yield dict(model, strings=strings, s7_switch_area=area, s7_switch_mode=mode,
                       mask=bytes(mask), fixed_bits=~int.from_bytes(mask, "little"),
                       reference_bits=int.from_bytes(signature, "little"))


@lru_cache(maxsize=1)
def _local_switches():
    return tuple(profile for model in _models() if model["kind"] == "bit_switch"
                 for profile in _switch_models(model) if profile["s7_switch_area"] == "lb")


def _local_switch_binding(data, start, end):
    # The generic LB reader also accepts other modes and optional features.
    # Re-match every byte against a single-address profile before giving proof.
    for model in _local_switches():
        try:
            body, offsets, stop = _normalize(data, start, model)
        except (ValueError, UnicodeError):
            continue
        if stop == end and _matches_record(body, model):
            return _switch_binding(data, model, offsets, start, end, ("Local HMI",))


def _switch_binding(data, model, offsets, start, end, devices):
    slots = _read_slots(data, "bit_switch", start, end)
    if not slots or slots[2].text not in devices:
        return None
    if model["s7_switch_mode"] == "复归型":
        description = slots[0].text
        if not description.strip() or not description.isprintable() or len(description.encode("utf-16-le")) > 128:
            return None
    area, number = model["s7_switch_area"], slots[4].text
    if area == "lb":
        if (not number.isascii() or not number.isdecimal() or len(number) > 5
                or str(int(number)) != number or int(number) > 65535):
            return None
    elif _s7_lamp_value(area, number) != number:
        return None

    def values(group):
        return tuple(struct.unpack_from("<i", data, offsets[i])[0] for i in group)

    x, y, right, bottom = values(model["rectangles"][0])
    if right < x or bottom < y or any(values(a) != (x, y) for a in model["anchors"]):
        return None
    address = ("DBnBit" if area == "dbnbit" else area.upper()) + "-" + number
    return slots[2].text, address, _retained_digest(data, start, end, slots)


@lru_cache(maxsize=2)
def _read_models(local_name):
    # Use the existing paired 421s lamp calibration. These signatures extend
    # only the reader. Keep exact_records and all translation masks unchanged.
    models = list(_models())
    if local_name == "Local HMI":
        for (type_id, fmt), areas in _NUMERIC_READ.items():
            for area in areas:
                if display := _display_model(area, type_id, fmt):
                    models.append(display)
    for model in _models():
        if model["kind"] == "bit_switch" and local_name == "Local HMI":
            models.extend(m for m in _switch_models(model) if m["s7_switch_area"] != "lb")
        if model["kind"] != "bit_lamp":
            continue
        reference = model["reference"]
        slots = _read_slots(reference, "bit_lamp", 0, len(reference))
        if not slots or [s.text for s in slots[1:]] != ["Local HMI"] * 3 + ["0"] * 3:
            continue
        strings = sorted(set(model["strings"]) | {(s.start, s.end) for s in slots[1:3]})
        tail = slots[6].end
        # The English local-device variant retained all template style bytes
        # in the independent M-7 / M-10 pair. Do not mask these differences.
        changes = ((0, 4),) if local_name == "Local HMI" else ((0, 4), *_ABSOLUTE_LAMP_CHANGES)
        if any(tail + i >= len(reference) or reference[tail+i] != (2 if i == 0 else 32)
               for i, _ in changes):
            continue
        for area, code in _S7_LAMP_AREAS.items():
            signature = bytearray(reference)
            signature[slots[4].start - 3] = code
            for offset, value in changes:
                signature[tail + offset] = value
            models.append(dict(model, strings=strings, s7_area=area,
                               reference_bits=int.from_bytes(signature, "little")))
    return models


def _header(data, native_count, *, fixed_header=None):
    if (not isinstance(data, bytes) or not 120 <= len(data) <= 20 * 1024 * 1024
            or data[:2] != b"\xff\xff" or data[8:10] != b"\xff\xff"
            or not (data[40:82] == fixed_header if fixed_header is not None else
                    any(data[40:82] == model["header"][:42] for model in _models()))):
        return None
    marker = min((n for cls in _CLASSES.values() if (n := data.find(cls, 86)) >= 0), default=-1)
    table = _project_devices(data, marker, selection=True)
    if not table or table[0] not in ((b"Local HMI", b"\xff\x00\x00"),
                                     ("本机 触摸屏".encode(), b"\xff\x00\x00")):
        return None
    # Native multi-object reads on 421s can retain the single-copy count.
    # Require an independent native enumeration and a full geometry match.
    count = int.from_bytes(data[marker-2:marker], "little")
    if native_count is not None and (type(native_count) is not int or native_count != count):
        return None
    if data[6:8] != data[marker-2:marker] and not (data[6:8] == b"\x01\x00" and count == native_count):
        return None
    names, devices = set(), []
    for key, driver in table:
        try:
            name = key.decode("utf-8")
        except UnicodeError:
            return None
        if not name.isprintable() or name != name.strip() or name.casefold() in names:
            return None
        names.add(name.casefold())
        if driver == _S7_LAMP_DRIVER and name.isascii() and name.casefold() != "local hmi":
            devices.append(name)
    if devices:
        return marker, devices, table[0][0].decode()


def _default_lb_lamp(data, end, model, slots):
    """Only the default LB style observed before both 421s property edits."""
    if ([s.text for s in slots[1:4]] != ["Local HMI"] * 3
            or [s.text for s in slots[5:]] != ["0", "0"]
            or data[slots[4].start-23:slots[4].start] != bytes(23)):
        return False
    number = slots[4].text
    if not (number.isascii() and number.isdecimal() and len(number) <= 5 and str(int(number)) == number):
        return False
    reference = model["reference"]
    template_slots = _read_slots(reference, "bit_lamp", 0, len(reference))
    if not template_slots:
        return False
    tail = template_slots[6].end
    actual = data[slots[6].end:end]
    if len(actual) != len(reference) - tail or not actual or actual[0] != 2:
        return False
    # Ignore coordinates only for the eligibility test. They are included
    # in the subsequent immutable-fields digest and independent geometry check.
    cursor = tail
    for offset in sorted(i for group in model["rectangles"] + model["anchors"] for i in group):
        if offset < cursor or offset + 4 > len(reference):
            return False
        if actual[cursor-tail:offset-tail] != reference[cursor:offset]:
            return False
        cursor = offset + 4
    return actual[cursor-tail:] == reference[cursor:]


def s7_records(data, *, native_count=None):
    """Require a complete project table, complete object spans and exact selectors."""
    header = _header(data, native_count)
    if not header:
        return None
    marker, devices, local_name = header
    records = _scan_records(data, _read_models(local_name), marker - 2)
    if not records:
        return None
    bindings = {}
    for layer, (model, offsets, start, end) in enumerate(records):
        if model["kind"] == "numeric" and local_name == "Local HMI" and data[start] in _NUMERIC_BODIES:
            area = model.get("s7_numeric_area", "LW")
            binding = _display_binding(data, offsets, start, end, area, devices)
            if binding:
                bindings[layer] = binding
            elif area != "LW":
                return None
            continue
        if model["kind"] == "bit_switch" and local_name == "Local HMI":
            external = model.get("s7_switch_area")
            switch = (_switch_binding(data, model, offsets, start, end, devices)
                      if external else _local_switch_binding(data, start, end))
            if switch:
                bindings[layer] = switch
            elif external:
                return None
            continue
        area = model.get("s7_area")
        if not area and (model["kind"] != "bit_lamp" or local_name != "Local HMI"):
            continue
        slots = _read_slots(data, "bit_lamp", start, end)
        if not slots or slots[1].text != local_name:
            return None
        number = slots[4].text
        tail = slots[6].end
        if area:
            if (slots[2].text not in devices or _s7_lamp_value(area, number) != number
                    or data[tail] != 4):
                return None
            address = ("DBnBit" if area == "dbnbit" else area.upper()) + "-" + number
        else:
            if not _default_lb_lamp(data, end, model, slots):
                continue
            address = "LB-" + number
        # Both independent LB -> S7 samples changed the byte after the last
        # slot from 2 to 4. Check it above and compare all other bytes apart
        # from the primary binding. No modified archive leaves this reader.
        fixed = (data[start:slots[2].start] + data[slots[2].end:slots[4].start-3]
                 + data[slots[4].start-2:slots[4].start] + data[slots[4].end:tail] + data[tail+1:end])
        bindings[layer] = (slots[2].text, address, hashlib.sha256(fixed).hexdigest())
    return records, devices, bindings, hashlib.sha256(data[82:marker-2]).hexdigest()


def identify_s7(canvas, scope, archive, *, native_count=None):
    evidence = s7_records(archive, native_count=native_count)
    if not evidence or int.from_bytes(archive[14:16], "little") != canvas["window_no"]:
        return None
    records, devices, bindings, table_hash = evidence
    # A rejected cross-check must not leak partially decoded S7 fields into
    # the caller's generic fallback page.
    page = dict(canvas, widgets=[dict(widget) for widget in canvas["widgets"]])
    result = identify(page, scope, archive, verified_records=records, device_table_hash=table_hash)
    if result["verified_objects"]:
        result["s7_absolute_devices"] = devices
        result["device_table_hash"] = table_hash
        for widget in result["widgets"]:
            ref = widget["object_ref"]
            if ref["layer"] in bindings:
                device, address, fixed = bindings[ref["layer"]]
                if widget["type"] == "bit_switch":
                    _, _, start, end = records[ref["layer"]]
                    slots = _read_slots(archive, "bit_switch", start, end)
                    mode = {0: "设为 ON", 3: "复归型"}.get(archive[slots[6].end+14])
                    if (not mode or widget.get("type_id") != 0x19 or widget.get("mode") != mode
                            or widget.get("device") != device or widget.get("description") != slots[0].text
                            or widget.get("security_address") or widget.get("security_device")):
                        return None
                    ref.update(s7_switch_verified=True, s7_switch_mode=mode, s7_other_fields=fixed)
                elif widget["type"] == "numeric":
                    _, _, start, end = records[ref["layer"]]
                    slots = _read_slots(archive, "numeric", start, end)
                    fmt = _numeric_format(archive, start, slots, address.partition("-")[0])
                    enabled = archive[start] == 0x1D
                    props = {"data_format": fmt, "input_enabled": enabled}
                    # Rebind evidence keeps its original, narrow field set.
                    # Cross-check every additional display field against the
                    # complete record independently verified by s7_records.
                    observed = widget.get("blob_properties")
                    if observed != props:
                        from .part_style_reader import numeric_style
                        style = numeric_style(archive[start:end])
                        if not style or observed != {**props, **style}:
                            return None
                    if (not fmt or widget.get("type_id") != archive[start]
                            or widget.get("device") != device
                            or any(widget.get(k) for k in ("write_device", "write_address",
                                                           "security_device", "security_address"))
                            or widget.get("description") != slots[0].text
                            or observed["input_enabled"] is not enabled):
                        return None
                    widget["blob_properties"] = props
                    ref.update(s7_numeric_verified=True, s7_other_fields=fixed)
                    if enabled or fmt != "16-bit Signed":
                        ref["s7_numeric_format"] = fmt
                        ref["s7_input_enabled"] = enabled
                else:
                    ref["s7_other_fields"] = fixed
                widget.update(device=device, address=address)
    return result
