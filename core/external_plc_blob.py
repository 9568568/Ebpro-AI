"""Single-control PLC bindings calibrated against EasyBuilder Pro 421s copies."""
import struct
from dataclasses import dataclass

from . import bit_lamp_blob, bit_switch_blob, numeric_blob, set_word_blob, word_lamp_blob
from .bit_lamp_blob import _string_record
from .ebpro_canvas_reader import _DRAW_CLASS, _PART_CLASS
from .plc_registers import h3u_register
from .plc_symbolic import is_symbolic_address


# These codes are verified against typed selections in the original editor.
# Each control/type pair must also have its own successful paste test.
_TYPES = {"BOOL": 0xC1, "INT": 0xC3, "DINT": 0xC4, "REAL": 0xCA}
_PARTS = {"bit_switch": 0x19, "bit_lamp": 0x17, "numeric": 0x1D, "word_lamp": 0x18, "set_word": 0x1A}
QUALIFIED_TYPES = {
    "bit_switch": frozenset({"BOOL"}),
    "bit_lamp": frozenset({"BOOL"}),
    "numeric": frozenset({"INT", "DINT", "REAL"}),
    "word_lamp": frozenset({"INT", "DINT", "REAL", "UINT", "UDINT", "WORD", "DWORD"}),
    "set_word": frozenset({"INT", "DINT", "REAL"}),
}
QUALIFIED_SECURITY = frozenset({"bit_switch"})
QUALIFIED_REGISTERS = {"bit_lamp": frozenset({"0x", "x", "y", "m", "i", "q", "dbnbit"}), "bit_switch": frozenset({"0x"}),
                       "word_lamp": frozenset({"4x"}), "set_word": frozenset({"4x"}),
                       "numeric": frozenset({"3x", "4x"})}
QUALIFIED_REGISTER_SECURITY = frozenset({"bit_switch"})
QUALIFIED_REGISTER_FORMATS = {
    "3x": frozenset({"16-bit Unsigned", "16-bit Signed", "32-bit Signed", "32-bit Float"}),
    "4x": frozenset({"16-bit Unsigned", "16-bit Signed", "32-bit Signed", "32-bit Float"}),
}
DEFAULT_REGISTER_NUMERIC_FORMAT = "16-bit Unsigned"
_REGISTER_LIMITS = {"0x": (1, 65535), "3x": (1, 65535), "4x": (1, 65535)}
_REGISTER_SELECTORS = {"0x": 0x02, "3x": 0x09, "4x": 0x0B}
_BECKHOFF_DRIVER = bytes.fromhex("e2 01 00")
_CODESYS_V3 = bytes.fromhex("15 01 00")
_OMRON_NJ_NX = bytes.fromhex("bd 01 00")
# (widget, IEC type, same-device safety condition) witnessed in the 421s editor.
_SYMBOL_DRIVERS = frozenset({_CODESYS_V3, _OMRON_NJ_NX})
_VERIFIED_SYMBOL_BINDINGS = frozenset({
    ("bit_lamp", "BOOL", False), ("bit_switch", "BOOL", False), ("bit_switch", "BOOL", True),
    ("numeric", "REAL", False), ("word_lamp", "INT", False), ("set_word", "DINT", False),
})
# Independently selected and round-tripped on word lamps in both drivers.
_WORD_SELECTORS = {"UINT": 0x0B, "UDINT": 0x06, "WORD": 0x03, "DWORD": 0x04}
_MODBUS_DRIVER = bytes.fromhex("3a 00 00")
# Paired original 421s copies of the default H3U lamp, for each selector.
_H3U_LAMP_DRIVER = bytes.fromhex("2b 01 00")
_H3U_LAMP_AREAS = {"x": 7, "y": 8, "m": 1}
_S7_LAMP_DRIVER = bytes.fromhex("dd 01 00")
_S7_LAMP_AREAS = {"i": 1, "q": 2, "m": 3, "dbnbit": 111}
_S7_LOCAL_HMI_AREAS = frozenset({"i", "q", "m", "dbnbit"})
_ABSOLUTE_LAMP_AREAS = _H3U_LAMP_AREAS.keys() | _S7_LAMP_AREAS.keys()
# The relative bytes below were independently reproduced for both drivers.
_ABSOLUTE_LAMP_CHANGES = tuple(
    (relative, value)
    for start, value in ((382, 1), (478, 1), (580, 4), (676, 4))
    for relative in range(start, start + 64, 4)
)
QUALIFIED_TEMPLATE_HASHES = {
    "bit_switch": bit_switch_blob.TEMPLATE_HASH, "bit_lamp": bit_lamp_blob.TEMPLATE_HASH,
    "numeric": numeric_blob.TEMPLATE_HASH, "word_lamp": word_lamp_blob.TEMPLATE_HASH,
    "set_word": set_word_blob.TEMPLATE_HASH,
}
_NUMERIC_FORMAT = {"INT": "16-bit Signed", "DINT": "32-bit Signed", "REAL": "32-bit Float"}
# The two complete numeric records were copied from 421s in separate
# projects, both before binding and after selecting different PLC addresses.
_NUMERIC_STOCK_RECORD = bytes.fromhex(
    "00 00 ff fe ff 00 ff fe ff 00 0e 00 00 00 00 00 00 00 1d 00 00 00 00 04 00 00 00")
_NUMERIC_PROJECT_RECORD = bytes.fromhex(
    "00 00 ff fe ff 00 ff fe ff 00 0e 00 02 00 01 00 00 00 00 1d 00 00 00 00 04 00 00 00")


@dataclass(frozen=True)
class _String:
    start: int
    end: int
    text: str


def _project_driver(data, marker, device, *, selection=False):
    """Read a device's exact driver signature in the observed project table."""
    if marker < 89 or not isinstance(device, str) or not device or not selection and not device.isascii():
        return None
    name = device.encode("utf8")
    table = _project_devices(data, marker, selection=selection)
    if table is None:
        return None
    matches = [code for key, code in table if key == name]
    return matches[0] if len(matches) == 1 else None


def _project_devices(data, marker, *, selection=False):
    """Return the complete 421s project table, retaining duplicate names."""
    if marker < 89 or marker > len(data):
        return None
    count = struct.unpack_from("<I", data, 82)[0]
    cursor = 86
    end = marker - 3
    if (not 1 <= count <= (end - cursor) // 6 or data[end] != 0
            or (not selection and data[end:marker] != b"\x00\x01\x00")):
        return None
    entries = []
    for _ in range(count):
        if cursor + 2 > end:
            return None
        length = struct.unpack_from("<H", data, cursor)[0]
        cursor += 2
        if not length or cursor + length + 3 > end:
            return None
        entries.append((bytes(data[cursor:cursor + length]), bytes(data[cursor + length:cursor + length + 3])))
        cursor += length + 3
    return entries if cursor == end else None


def _address_records(data, kind):
    if not isinstance(data, (bytes, bytearray)):
        return None
    marker = data.find(_PART_CLASS, 40)
    start = marker + len(_PART_CLASS)
    if (marker < 42 or data[:2] != b"\xff\xff" or data[8:10] != b"\xff\xff"
            or data[6:8] != b"\x01\x00" or data[marker - 2:marker] != b"\x01\x00"
            or start >= len(data) or data[start] != _PARTS.get(kind)
            or data.find(_PART_CLASS, start) != -1 or data.find(_DRAW_CLASS, 40) != -1):
        return None
    records = _read_slots(data, kind, start, len(data))
    return (marker, records) if records else None


def _slot(data, pos, end, *, extended=False):
    """One bounded MFC Unicode string. Never cross the current part boundary."""
    if pos + 4 > end or data[pos:pos + 3] != b"\xff\xfe\xff":
        return None
    length, begin = data[pos + 3], pos + 4
    if length == 255:
        if not extended or begin + 2 > end:
            return None
        length = int.from_bytes(data[begin:begin + 2], "little")
        begin += 2
        if length < 255 or length >= 0xfffe:
            return None
    stop = begin + 2 * length
    if stop > end:
        return None
    try:
        return _String(pos, stop, data[begin:stop].decode("utf-16-le"))
    except UnicodeError:
        return None


def _device_start(data, cursor, end):
    """Recover only a unique device triple followed by a main address.

    An unfamiliar field before the devices must not turn an arbitrary name,
    notification offset or caption further down the record into a PLC tag.
    """
    found = None
    limit = min(end, cursor + 1024)
    pos = data.find(b"\xff\xfe\xff", cursor, limit)
    while pos >= 0:
        at = pos
        for gap in (0, 0, 0, 23):
            slot = _slot(data, at + gap, end, extended=True)
            if not slot or not slot.text or not slot.text.isprintable():
                break
            at = slot.end
        else:
            if found is not None:
                return None
            found = pos
        pos = data.find(b"\xff\xfe\xff", pos + 3, limit)
    return found


def _read_slots(data, kind, start, end, *, partial=False):
    """Read a verified prefix for inventory, or require the exact writer layout."""
    if not 0 <= start < end <= len(data):
        return [] if partial else None
    gaps = (1, 12, 0, 0, 23, 0, 0)
    if kind in {"numeric", "bit_switch", "function_key"}:
        gaps += (32 if kind == "numeric" else 40, 12, 0, 0, 69)
    def prefix(cursor, distances):
        records = []
        for gap in distances:
            slot = _slot(data, cursor + gap, end, extended=partial)
            if not slot:
                break
            records.append(slot)
            cursor = slot.end
        return records

    records = prefix(start, gaps)
    if not partial:
        return records if len(records) == len(gaps) and records[-1].end < end else None
    # An extra string can masquerade as a valid first device. Check the
    # complete device/descriptor boundary before trusting that alignment.
    if 0 < len(records) < 5:
        offset = _device_start(data, records[0].end, end)
        if offset is not None:
            records = records[:1] + prefix(offset, (0, *gaps[2:]))
    return records


def _read_mode(data, end, kind, slots):
    if len(slots) < 7:
        return None
    # A fourth string in the address list can otherwise look like mode 0.
    base = slots[6].end
    if base + 20 > end or data[base + 15:base + 20] != b"\0\2\0\0\0":
        return None
    code = data[base + 14]
    if kind == "bit_lamp":
        return bit_lamp_blob.MODES[code] if code < len(bit_lamp_blob.MODES) else None
    return next((name for name, mode in bit_switch_blob.MODES.items() if mode == code), None)


def _modbus_offset(value):
    return len(value) <= 5 and value.isascii() and value.isdecimal() and 1 <= int(value) <= 65535


def _numeric_format(data, end, slots):
    """Match the width and format at their own 421s string boundaries."""
    if len(slots) <= 11:
        return None
    # The notification and interlock offsets precede the width. Dynamic
    # limits change slot 1 and the string at +37, not the format byte.
    width_at = slots[6].end + 3
    format_at = slots[11].end
    if not data.startswith(b"\xff\xfe\xff", format_at + 37, end):
        return None
    pair = data[width_at], data[format_at]
    return next((name for name, codes in numeric_blob.DATA_FORMATS.items() if pair == codes[:2]), None)


def _security_enabled(data, end, kind, slots):
    """Locate the enable bit only after verifying the preceding string fields."""
    if kind in ("numeric", "bit_switch") and len(slots) >= 11:
        tail = slots[10].end
    elif kind == "bit_lamp" and len(slots) >= 7:
        # The lamp's two state colors can each add two bytes before the
        # four strings shared with the switch. Do not inspect a stale slot
        # when the option block cannot be located in this record.
        base = slots[6].end
        if base + 44 > end or data[base + 16:base + 20] != b"\x02\0\0\0":
            return False
        tail = data.find(b"\xff\xfe\xff", base + 40, min(base + 47, end))
        if tail - base not in (40, 42, 44):
            return False
        for gap in (0, 12, 0, 0):
            slot = _slot(data, tail + gap, end, extended=True)
            if not slot:
                return False
            tail = slot.end
    else:
        return False
    return tail + 32 < end and bool(data[tail + 32] & 1)


def _read_security(data, end, kind, slots, marker):
    if not _security_enabled(data, end, kind, slots):
        return {}
    device = slots[3].text
    if not device or not device.isprintable():
        return {}
    result = {"security_device": device}
    code, value = data[slots[4].start - 1], slots[6].text
    if device in ("Local HMI", "本机 触摸屏"):
        areas = bit_switch_blob.LOCAL_BIT_AREAS | numeric_blob.LOCAL_WORD_AREAS
        area = next((name for name, selector in areas.items() if selector == code), None)
        if area and value.isascii() and value.isdecimal():
            result["security_address"] = f"{area}-{value}"
    else:
        signature = _project_driver(data, marker, device, selection=True)
        if signature in _SYMBOL_DRIVERS or signature == _BECKHOFF_DRIVER:
            if code == _TYPES["BOOL"] and is_symbolic_address(value):
                result["security_address"] = value
        else:
            from .plc_profile import observed_register
            if address := observed_register(signature, code, value, word=None):
                result["security_address"] = address
    return result


def read_part_fields(data, start, end, kind, marker):
    """Decode independent 421s observations. A missing value grants no write access."""
    if not 0 <= start < end <= len(data):
        return {}
    if kind == "function_key":
        from .function_key_blob import MODES
        slots = _read_slots(data, kind, start, end)
        if not slots:
            return {}
        tail = slots[-1].end
        if tail + 4 > end or data[tail] != MODES["切换基本窗口"]:
            return {}
        return {"mode": "切换基本窗口", "blob_properties": {"window_no": struct.unpack_from("<H", data, tail + 2)[0]}}

    if data[start] != _PARTS.get(kind) and not (kind == "numeric" and data[start] == 0x1E):
        return {}
    slots = _read_slots(data, kind, start, end, partial=True)
    result = {}
    if slots and slots[0].text.isprintable():
        result["description"] = slots[0].text
    if kind == "numeric":
        props = {"input_enabled": data[start] == 0x1D}
        if fmt := _numeric_format(data, end, slots):
            props["data_format"] = fmt
        result["blob_properties"] = props
    elif kind in {"bit_switch", "bit_lamp"}:
        mode = _read_mode(data, end, kind, slots)
        if mode is not None:
            result["mode"] = mode

    result.update(_read_security(data, end, kind, slots, marker))
    if len(slots) < 3 or not slots[2].text or not slots[2].text.isprintable():
        return result
    device = result["device"] = slots[2].text
    if len(slots) < 5:
        return result
    address = slots[4]
    selector = data[address.start - 3]
    value = address.text
    if device in ("Local HMI", "本机 触摸屏"):
        areas = (bit_switch_blob.LOCAL_BIT_AREAS if kind in {"bit_switch", "bit_lamp"}
                 else numeric_blob.LOCAL_WORD_AREAS)
        area = next((name for name, code in areas.items() if code == selector), None)
        if area and value.isascii() and value.isdecimal():
            result["address"] = f"{area}-{value}"
        return result

    driver = _project_driver(data, marker, device, selection=True)
    symbolic = driver in _SYMBOL_DRIVERS or driver == _BECKHOFF_DRIVER
    if symbolic:
        plc_type = next((k for k, v in _TYPES.items() if v == selector), None)
        if kind == "word_lamp" and driver in _SYMBOL_DRIVERS:
            plc_type = next((k for k, v in _WORD_SELECTORS.items() if v == selector), plc_type)
        is_bit = kind in {"bit_lamp", "bit_switch"}
        if plc_type and (plc_type == "BOOL") == is_bit and is_symbolic_address(value):
            result["address"] = value
    elif kind in {"numeric", "bit_lamp", "bit_switch"}:
        from .plc_profile import observed_address
        observed = observed_address(data, start, end, kind, driver, slots)
        if observed:
            result["address"] = observed
    elif driver == _MODBUS_DRIVER and selector == _REGISTER_SELECTORS["4x"]:
        if _modbus_offset(value):
            result["address"] = "4x-" + value
    return result


def _assemble_frame(local_frame, local_marker, seed, seed_marker, changes, selectors):
    frame = bytearray(local_frame)
    for offset, code in selectors:
        frame[offset] = code
    try:
        for field, text in sorted(changes, key=lambda item: item[0].start, reverse=True):
            frame[field.start:field.end] = _string_record(text, "设备地址")
    except ValueError:
        return None
    # The current editor supplies the project settings and device table. The
    # freshly rendered frame supplies geometry and the executor's copy ID.
    header = bytearray(seed[:24])
    header[2:6] = local_frame[2:6]
    header[10:12] = local_frame[10:12]
    return bytes(header + frame[24:40] + seed[40:seed_marker] + frame[local_marker:])


def _numeric_project_frame(local_frame, fields, seed, observed, data_format):
    """Confirm width and format, and keep the original project's numeric record."""
    expected = numeric_blob.DATA_FORMATS[data_format][:2]
    for blob, slots in ((local_frame, fields), (seed, observed)):
        if (blob[slots[6].end + 3], blob[slots[11].end]) != expected:
            return None
    start = fields[11].end + 161
    source = observed[11].end + 161
    if not local_frame.startswith(_NUMERIC_STOCK_RECORD, start):
        return None
    if seed.startswith(_NUMERIC_STOCK_RECORD, source):
        return local_frame
    if seed.startswith(_NUMERIC_PROJECT_RECORD, source):
        # This opaque record belongs to the current project. Only the two
        # independently observed whole records can participate in matching.
        record = seed[source:source + len(_NUMERIC_PROJECT_RECORD)]
        return local_frame[:start] + record + local_frame[start + len(_NUMERIC_STOCK_RECORD):]
    return None


def rebind_symbolic_frame(kind, local_frame, *, seed, device, seed_address, address, plc_type,
                          security_device=None, seed_security_address=None, security_address=None):
    """Bind a calibrated local frame using a freshly verified same-project copy.

    The caller prepares numeric width/display format and enables any requested
    security condition with the regular encoder. It verifies the target tag's
    type in the current project. None leaves the caller on its dialog path.
    """
    if plc_type not in QUALIFIED_TYPES.get(kind, ()) or not is_symbolic_address(address):
        return None
    local = _address_records(local_frame, kind)
    master = _address_records(seed, kind)
    if local is None or master is None:
        return None
    local_marker, local_fields = local
    seed_marker, seed_fields = master
    main_device, guard_device, main_addr, _, guard_addr = local_fields[2:7]
    seed_device, seed_guard_device, seed_addr, _, seed_guard = seed_fields[2:7]
    # The last three bytes before the work address select its area/type,
    # the secondary area/type, and the security area/type respectively.
    driver = _project_driver(seed, seed_marker, device)
    selector = _TYPES.get(plc_type)
    if driver != _BECKHOFF_DRIVER:
        if driver not in _SYMBOL_DRIVERS:
            return None
        extra = _WORD_SELECTORS.get(plc_type) if kind == "word_lamp" and security_address is None else None
        if extra is not None:
            selector = extra
        elif (kind, plc_type, security_address is not None) not in _VERIFIED_SYMBOL_BINDINGS:
            return None
        names = (seed_address, address, seed_security_address, security_address)
        if any(name.startswith("VAR://") != (driver == _OMRON_NJ_NX) for name in names if isinstance(name, str)):
            return None
    if (seed_device.text != device or seed_addr.text != seed_address or device == "Local HMI"
            or main_device.text != "Local HMI" or guard_device.text != "Local HMI"
            or not main_addr.text.isascii() or not main_addr.text.isdecimal()
            or local_fields[1].text != "Local HMI" or seed_fields[1].text != "Local HMI"
            or local_fields[5].text != seed_fields[5].text
            or seed[seed_addr.start - 3] != selector):
        return None
    if kind == "numeric":
        local_frame = _numeric_project_frame(local_frame, local_fields, seed, seed_fields, _NUMERIC_FORMAT[plc_type])
        if local_frame is None:
            return None
    if kind == "bit_switch" and any(bool(blob[slots[10].end + 32] & 1) != (security_address is not None)
                                    for blob, slots in ((local_frame, local_fields), (seed, seed_fields))):
        return None
    updates = [(main_device, device), (main_addr, address)]
    selectors = [(main_addr.start - 3, seed[seed_addr.start - 3])]
    if security_address is not None:
        if (kind not in QUALIFIED_SECURITY or security_device != device or seed_guard_device.text != security_device
                or seed_guard.text != seed_security_address or not is_symbolic_address(security_address)
                or seed[seed_addr.start - 1] != _TYPES["BOOL"] or guard_addr.text != "0"):
            return None
        selectors.append((main_addr.start - 1, seed[seed_addr.start - 1]))
        updates.extend(((guard_device, security_device), (guard_addr, security_address)))
    elif seed_guard_device.text != "Local HMI" or seed_security_address is not None or security_device is not None:
        return None
    return _assemble_frame(local_frame, local_marker, seed, seed_marker, updates, selectors)


def matches_seed_frame(kind, local_frame, *, seed, device, seed_address, plc_type,
                       security_device=None, seed_security_address=None):
    """Require exact reproduction of the first observed object's state and geometry."""
    regenerated = rebind_symbolic_frame(
        kind, local_frame, seed=seed, device=device, seed_address=seed_address,
        address=seed_address, plc_type=plc_type, security_device=security_device,
        seed_security_address=seed_security_address, security_address=seed_security_address,
    )
    # Only the copy ID and source PID are refreshed. _assemble_frame has
    # already preserved the remaining provenance bytes before the envelope.
    return regenerated is not None and regenerated[24:] == seed[24:]


def register_target(kind, address, *, data_format=None):
    """Normalize only certified register areas and their verified address interval."""
    if not isinstance(address, str):
        return None
    area, separator, number = address.partition("-")
    area = area.lower()
    if kind == "bit_lamp" and separator and area in _ABSOLUTE_LAMP_AREAS:
        if data_format is not None:
            return None
        value = _h3u_lamp_value(area, number) or _s7_lamp_value(area, number)
        return (area, value) if value is not None else None
    if (not separator or area not in QUALIFIED_REGISTERS.get(kind, ())
            or not 1 <= len(number) <= 5 or not number.isascii() or not number.isdecimal()):
        return None
    value = int(number)
    low, high = _REGISTER_LIMITS[area]
    if kind == "numeric":
        if data_format is None:
            data_format = DEFAULT_REGISTER_NUMERIC_FORMAT
        if not isinstance(data_format, str) or data_format not in QUALIFIED_REGISTER_FORMATS.get(area, ()):
            return None
        if data_format in {"32-bit Signed", "32-bit Float"}:
            high -= 1
    return (area, str(value)) if low <= value <= high else None


def _h3u_lamp_value(area, number):
    if area not in _H3U_LAMP_AREAS:
        return None
    try:
        register = h3u_register(f"{area}-{number}", kind="bit")
    except ValueError:
        return None
    return register.value if register and register.area.casefold() == area else None


def _s7_lamp_value(area, number):
    if area not in _S7_LAMP_AREAS or not 1 <= len(number) <= 10 or not number.isascii() or not number.isdecimal():
        return None
    value = int(number)
    if value % 10 > 7:
        return None
    if area == "dbnbit":
        return str(value) if 1 <= value // 100000 <= 65535 else None
    return str(value) if value <= 655357 else None


def _rebind_absolute_lamp(local_frame, local_marker, fields, seed, seed_marker, observed, device, source, target):
    """Reproduce the sampled lamp record using the current project's device table."""
    area, number = target
    driver = _project_driver(seed, seed_marker, device)
    extra = {}
    style = _ABSOLUTE_LAMP_CHANGES
    if driver == _H3U_LAMP_DRIVER and area in _H3U_LAMP_AREAS:
        normalize = _h3u_lamp_value
        descriptor = bytes((_H3U_LAMP_AREAS[area], 1, 0))
        secondary = device
    elif driver == _S7_LAMP_DRIVER and area in _S7_LAMP_AREAS:
        normalize = _s7_lamp_value
        descriptor = bytes((_S7_LAMP_AREAS[area], 0, 0))
        table = _project_devices(seed, seed_marker)
        if not table or table[0][1] != b"\xff\x00\x00":
            return None
        if table[0][0] == b"Local HMI" and area in _S7_LOCAL_HMI_AREAS:
            # Paired 421s copies with an English local device retain every
            # stock style byte. Never apply the other profile's substitutions.
            secondary = "Local HMI"
            style = ()
        elif table[0][0] == "本机 触摸屏".encode():
            secondary = "本机 触摸屏"
        else:
            return None
        names = [key.lower() for key, _ in table]
        if (device.casefold() == "local hmi" or not device.isprintable() or device.strip() != device
                or len(set(names)) != len(names)):
            return None
        extra = {0: (2, 4)}
    else:
        return None
    local_end, seed_end = fields[6].end, observed[6].end
    if (normalize(area, source[1]) != source[1] or normalize(area, number) != number
            or [f.text for f in fields[1:7]] != ["Local HMI", "Local HMI", "Local HMI", "0", "0", "0"]
            or [f.text for f in observed[1:7]] != [secondary, device, "Local HMI", source[1], "0", "0"]
            or local_frame[fields[4].start - 23:fields[4].start] != bytes(23)
            or seed[observed[4].start - 23:observed[4].start] != bytes(20) + descriptor
            or local_end + _ABSOLUTE_LAMP_CHANGES[-1][0] >= len(local_frame)
            or seed_end + _ABSOLUTE_LAMP_CHANGES[-1][0] >= len(seed)
            or any(local_frame[local_end + offset] != 32 or seed[seed_end + offset] != (value if style else 32)
                   for offset, value in _ABSOLUTE_LAMP_CHANGES)
            or any((local_frame[local_end + offset], seed[seed_end + offset]) != values
                   for offset, values in extra.items())):
        return None
    changes = [(fields[1], secondary), (fields[2], device), (fields[4], number)]
    selectors = [(fields[4].start - 3 + i, value) for i, value in enumerate(descriptor)]
    selectors.extend((local_end + offset, value) for offset, value in style)
    selectors.extend((local_end + offset, values[1]) for offset, values in extra.items())
    return _assemble_frame(local_frame, local_marker, seed, seed_marker, changes, selectors)


def rebind_register_frame(kind, local_frame, *, seed, device, seed_address, address,
                          security_device=None, seed_security_address=None, security_address=None, data_format=None):
    """Reuse a certified area for another register number in the current project."""
    source = register_target(kind, seed_address, data_format=data_format)
    target = register_target(kind, address, data_format=data_format)
    if source is None or target is None or source[0] != target[0]:
        return None
    local = _address_records(local_frame, kind)
    master = _address_records(seed, kind)
    if local is None or master is None:
        return None
    local_marker, fields = local
    seed_marker, observed = master
    area, number = target
    if area in _ABSOLUTE_LAMP_AREAS:
        if any(value is not None for value in (security_device, seed_security_address, security_address)):
            return None
        return _rebind_absolute_lamp(local_frame, local_marker, fields, seed, seed_marker, observed, device, source, target)
    if (_project_driver(seed, seed_marker, device) != _MODBUS_DRIVER or device == "Local HMI"
            or observed[2].text != device or observed[4].text != source[1]
            or seed[observed[4].start - 3] != _REGISTER_SELECTORS[area]
            or [f.text for f in fields[1:7]] != ["Local HMI", "Local HMI", "Local HMI", "0", "0", "0"]
            or observed[1].text != "Local HMI" or observed[5].text != "0"):
        return None
    changes = [(fields[2], device), (fields[4], number)]
    selectors = [(fields[4].start - 3, _REGISTER_SELECTORS[area])]
    if kind == "numeric":
        local_frame = _numeric_project_frame(local_frame, fields, seed, observed,
                                             data_format or DEFAULT_REGISTER_NUMERIC_FORMAT)
        if local_frame is None:
            return None
    guarded = security_address is not None
    if kind == "bit_switch" and any(bool(blob[slots[10].end + 32] & 1) != guarded
                                    for blob, slots in ((seed, observed), (local_frame, fields))):
        return None
    if guarded:
        old_guard = register_target(kind, seed_security_address)
        new_guard = register_target(kind, security_address)
        if (kind not in QUALIFIED_REGISTER_SECURITY or security_device != device or observed[3].text != device
                or old_guard is None or new_guard is None or old_guard[0] != new_guard[0] or new_guard[0] != area
                or observed[6].text != old_guard[1] or seed[observed[4].start - 1] != _REGISTER_SELECTORS[area]):
            return None
        changes.extend(((fields[3], device), (fields[6], new_guard[1])))
        selectors.append((fields[4].start - 1, _REGISTER_SELECTORS[area]))
    elif (security_device is not None or seed_security_address is not None
          or observed[3].text != "Local HMI" or observed[6].text != "0"):
        return None
    return _assemble_frame(local_frame, local_marker, seed, seed_marker, changes, selectors)


def matches_register_seed(kind, local_frame, *, seed, device, seed_address, security_device=None,
                          seed_security_address=None, data_format=None):
    rebuilt = rebind_register_frame(kind, local_frame, seed=seed, device=device,
                                    seed_address=seed_address, address=seed_address, security_device=security_device,
                                    seed_security_address=seed_security_address, security_address=seed_security_address,
                                    data_format=data_format)
    return rebuilt is not None and rebuilt[24:] == seed[24:]
