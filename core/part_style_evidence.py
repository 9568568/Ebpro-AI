"""Compare complete page records across variable-length 421s style edits.

The general-purpose clipboard translator rejects a custom lamp color or a
variable numeric font record. Its verdict must not change for selection,
deletion or relocation. A style comparison needs only a unique association
between geometry, MFC layer and the complete, unmodified record body.
"""
from hashlib import sha256
import struct


class _Page(dict):
    # Keep evidence out of public canvas responses and object references.
    __slots__ = ("_style_records",)


def _candidate(row):
    address = row.get("address")
    if not address:
        return False
    # A switch without a caption has no editable font. Its full record
    # still protects the mode and auxiliary bindings during a readdress.
    return bool(row.get("style_guard_sha256") or (
        row.get("type") in ("numeric", "bit_lamp", "bit_switch")
        and row.get("device") not in (None, "Local HMI", "本机 触摸屏") and "-" in address))


def _key(row):
    if not row.get("type") or row["type"] == "unknown":
        raise ValueError
    numbers = tuple(row[k] for k in ("type_id", "x", "y", "width", "height"))
    if any(type(v) is not int for v in numbers) or min(numbers[-2:]) < 1:
        raise ValueError
    return (row["class_name"], row["type"], *numbers)


def _comparison_archive(raw, count):
    # Older 421s exports can use a localized name for the first (HMI)
    # device. Validate the original table, then use the canonical prefix
    # solely for the flat-record boundary check. Keep every object byte.
    from .local_selection import _LOCAL_TABLE, PART, DRAW
    from .plc_devices import project_devices

    if raw.startswith("本机 触摸屏".encode(), 88) and project_devices(raw, count) is not None:
        marker = min(i for c in (PART, DRAW) if (i := raw.find(c, 86)) >= 0)
        return raw[:82] + _LOCAL_TABLE + raw[marker-2:]
    return raw


def _offset_guard(body, row):
    """For an observed register, keep every byte except the primary offset."""
    from .external_plc_blob import _read_slots

    if row["type"] not in ("numeric", "bit_lamp", "bit_switch") or not row.get("address"):
        return None
    area, dash, value = row["address"].partition("-")
    if not area or not dash or row.get("device") in (None, "Local HMI", "本机 触摸屏"):
        return None
    slots = _read_slots(body, row["type"], 0, len(body), partial=True)
    if len(slots) < 5 or slots[2].text != row["device"] or slots[4].text != value:
        return None
    offset = slots[4]
    return sha256(body[:offset.start] + body[offset.end:]).digest()


def _index(page, raw):
    from .ebpro_canvas_reader import parse_clipboard_objects
    from .layout_checkpoint import _clock_view, _spans
    from .local_selection import verify_prefix
    from .part_style_reader import _BIT_END, _NUMBER_END

    count = page["count"]
    if not isinstance(raw, bytes) or not 1 <= count <= 1024 or count != len(page["widgets"]):
        raise ValueError
    parsed = parse_clipboard_objects(raw, fields=True)
    raw = _comparison_archive(raw, count)
    verify_prefix(raw, page["window_no"], count)
    rows = parsed["widgets"]
    if parsed["count"] != count or len(rows) != count:
        raise ValueError
    # The archive is ordered by layer. Native enumeration can have a
    # different order. Require a one-to-one mapping, never a nearest match.
    keys = [_key(w) for w in rows]
    live = [_key(w) for w in page["widgets"]]
    if len(set(keys)) != count or set(keys) != set(live):
        raise ValueError
    entries = [(kind, x, y, x + width - 1, y + height - 1)
               for _, _, kind, x, y, width, height in keys]
    spans = _spans(raw, entries)
    if not page["verified_objects"]:
        raw = _clock_view(raw, entries)
    by_key = {}
    for layer, (key, (a, b)) in enumerate(zip(keys, spans, strict=True)):
        body = raw[a:b]
        # Compare even non-editable siblings byte for byte. A disabled
        # caption or a non-stock font need not match any paste profile.
        if key[1] in ("bit_lamp", "bit_switch") and not body.endswith(_BIT_END):
            raise ValueError
        if key[1] == "numeric" and not body.endswith(_NUMBER_END):
            raise ValueError
        if key[1] == "date_time" and not page["verified_objects"]:
            # _clock_view has checked both guards and the native rectangle.
            # +184..185 is the volatile word used by _archive_digest.
            body = body[:184] + bytes(2) + body[186:]
        by_key[key] = layer, sha256(body).hexdigest(), _offset_guard(body, rows[layer])
    result = []
    for key, w in zip(live, page["widgets"], strict=True):
        layer, fingerprint, guard = by_key[key]
        if _candidate(w) and any(rows[layer].get(k) != w.get(k) for k in (
                "device", "address", "mode", "label", "blob_properties", "style_guard_sha256", "style_anchors")):
            raise ValueError
        ref = w["object_ref"]
        if page["verified_objects"] and (ref["layer"], ref["fingerprint"]) != (layer, fingerprint):
            raise ValueError
        result.append((key, layer, fingerprint, guard))
    return tuple(result)


def attach(page, archive):
    """Keep private comparison evidence for style and primary offset changes."""
    if not any(_candidate(row) for row in page["widgets"]):
        return page
    if archive is None and "mode" not in page:
        return page
    result = _Page(page)
    try:
        result._style_records = _index(page, archive)
    except (ValueError, RuntimeError, KeyError, TypeError, IndexError, struct.error):
        # Reading or inspecting the canvas remains possible. Planning and
        # resuming an edit must fail if any record is ambiguous.
        result._style_records = None
    return result


def check_offset_change(before, after, index, device, area):
    """Compare same-area changes using previously verified native records."""
    from .canvas_changes import ChangeConflict

    records = getattr(before, "_style_records", None)
    target = before["widgets"][index]
    if (not records or records[index][3] is None or target.get("device") != device
            or not area or (target.get("address") or "").partition("-")[0] != area):
        return
    observed = getattr(after, "_style_records", None)
    if not observed or len(observed) != len(records):
        raise ChangeConflict("换址后无法核实原控件的归档记录。")
    # A changed offset may shift every subsequent field. The digest retains
    # the selector, device, decimal places, limits and all auxiliary bindings.
    for i, (old, new) in enumerate(zip(records, observed, strict=True)):
        if i == index:
            if old[:2] != new[:2] or old[3] != new[3]:
                raise ChangeConflict("换址后主偏移以外的控件内容或图层发生变化。")
        elif old != new:
            raise ChangeConflict("换址期间其他控件的内容或图层发生变化。")


def view(page):
    """A transient comparison view. Never use it to locate or select objects."""
    from .canvas_changes import ChangeConflict

    if not isinstance(page, _Page):
        if "mode" not in page or not any(_candidate(w) for w in page["widgets"]):
            return page
        raise ChangeConflict("控件缺少完整外观记录，请重新读取画布。")
    records = page._style_records
    if not records or len(records) != page["count"] or len(records) != len(page["widgets"]):
        raise ChangeConflict("无法完整核实控件的归档边界或图层顺序，已停止外观修改。")
    widgets = []
    for row, (key, layer, fingerprint, _) in zip(page["widgets"], records, strict=True):
        if _key(row) != key:
            raise ChangeConflict("控件与归档几何证据不符。")
        ref = dict(row["object_ref"], layer=layer, fingerprint=fingerprint)
        widgets.append(dict(row, object_ref=ref))
    return dict(page, verified_objects=True, widgets=widgets)
