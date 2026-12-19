"""Tree labels are hints, never identifiers. Preserve unmatched rows on both sides."""
from collections import Counter
import struct

from .ebpro_canvas_reader import parse_clipboard_objects, read_active_canvas
from .plc_devices import project_devices

# A 421s rectangle contributes a DW row to the order check only.
_CODES = {4: "DW", 23: "BL", 25: "SB", 29: "NE", 30: "ND", 21: "TX"}
_PLC_PARTS = {23, 25, 29, 30}


def geometry(executor, page):
    return read_active_canvas(executor, geometry_only=True, expected_page=page)


def needs_archive(obj):
    return obj["type_id"] in _PLC_PARTS and not (obj["candidate"] or {}).get("address")


def archive_hints(raw, hwnd, window_no, objects):
    """Match decoded primary addresses by unique geometry, never by layer or tree order."""
    if (not isinstance(raw, bytes) or not hwnd or int.from_bytes(raw[10:14], "little") != hwnd
            or int.from_bytes(raw[14:16], "little") != window_no):
        return None
    devices = project_devices(raw, len(objects))
    if devices is None:
        return None
    try:
        page = parse_clipboard_objects(raw, fields=True)
    except (ValueError, IndexError, struct.error):
        return None

    def key(widget):
        return tuple(widget[k] for k in ("type_id", "x", "y", "width", "height"))

    counts = Counter(map(key, objects))
    if counts != Counter(map(key, page["widgets"])):
        return None
    parts = {key(w): w for w in page["widgets"] if counts[key(w)] == 1}
    hints = {}
    for obj in objects:
        part = parts.get(key(obj))
        if not needs_archive(obj) or not part or not part.get("address"):
            continue
        device = part.get("device")
        driver = devices.get(device, {}).get("driver")
        if driver and driver != "unknown":
            hints[obj["canvas_index"]] = dict(device=device, driver=driver, address=part["address"])
    return hints


def reconcile(canvas, rows, gap=None):
    widgets = canvas["widgets"] if canvas else []
    gaps = [gap] if gap else []
    if not canvas:
        gaps.append("native_unavailable")
    if widgets and not rows and not gap:
        gaps.append("tree_rows_missing")
    if len(widgets) != len(rows):
        gaps.append("count_mismatch")
    names = Counter(row.get("name") for row in rows)
    if None in names:
        gaps.append("unparsed_row")
    if any(n > 1 for n in names.values()):
        gaps.append("duplicate_name")
    codes = [_CODES.get(w["type_id"]) for w in widgets]
    observed = [row.get("name", "").split("_")[0] for row in rows]
    if codes != observed:
        gaps.append("order_or_type_mismatch")
    counts = Counter(codes)
    objects = []
    for i, (w, code) in enumerate(zip(widgets, codes), 1):
        item = {k: w[k] for k in ("type", "type_id", "x", "y", "width", "height")}
        item.update(canvas_index=i, candidate=None, risks=[])
        objects.append(item)
        if code == "DW":
            continue
        if gaps or not code:
            item["risks"].append("unmatched")
        elif counts[code] > 1:
            item["risks"].append("ambiguous_family")
        else:
            item["candidate"] = rows[i-1]
    return objects, gaps
