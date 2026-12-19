"""Read-only comparison of one complete request with its active 421s page.

This evidence is scoped to the request. It never authorizes editing, moving or
deleting an object and does not mark generic object references as verified.
"""
from collections import Counter
import struct

from . import ebpro_canvas_reader as reader, layout_checkpoint as checkpoint, plc_profile
from .canvas_changes import geometry
from .layout_quality import assess_quality
from .local_selection import split, verify_prefix
from .plc_address import resolve_widget
from .plc_devices import project_devices
from .static_text_blob import resolve_text_widget


def _snapshot(executor, number):
    """Read the active document only, with no selection, dialog or clipboard fallback."""
    with reader._editor(executor) as (_, main):
        def context():
            return reader._window_context(reader._editor_title(main), require_page=True,
                                          main_win=main, executor=executor)

        def read(operation, *args):
            return reader._native_or_unavailable(executor, main, operation, *args)

        page = context()
        if not page["project"] or page["window_no"] != number:
            return "wrong_page"
        scope = reader._object_scope(main, page["project"])
        props = read(reader.get_window_properties_native, number)
        directory = read(reader.list_windows_native)
        if (not isinstance(props, dict) or props.get("window_no") != number
                or not all(type(props.get(k)) is int and props[k] > 0 for k in ("width", "height"))
                or not isinstance(directory, dict) or directory.get("active_window") != number):
            return "window_info_unavailable"
        numbers = [w["window_no"] for w in directory["windows"]]
        if number not in numbers or len(numbers) != len(set(numbers)):
            return "window_info_unavailable"
        entries = read(reader.enumerate_canvas_native, number)
        raw = read(reader.read_canvas_native, number)
        if not isinstance(entries, list) or not isinstance(raw, bytes) or bool(entries) != bool(raw):
            return "native_read_unavailable"
        if (read(reader.enumerate_canvas_native, number) != entries
                or read(reader.get_window_properties_native, number) != props
                or read(reader.list_windows_native) != directory or page != context()
                or reader._object_scope(main, page["project"]) != scope):
            return "canvas_changed"
        return entries, raw, (props["width"], props["height"]), set(numbers)


def _local_matches(executor, w, templates, entry, observed):
    """Compare a fresh, unstamped local encoding. Never rewrite observed bytes."""
    kind = w["type"]
    if kind not in templates:
        templates[kind] = executor._payload_template(kind)
    template = templates[kind]
    if kind in ("bit_lamp", "bit_switch") and executor._has_business_properties(w):
        # As in placement, try the native encoder for address-only local requests.
        w = dict(w, blob_properties={})
    (_, blob), = executor._prepare_payloads(w, absolute=True, stamp_clipboard_id=False, template=template)
    if kind == "text":
        # The static text encoder keeps its second rectangle before all variable
        # strings. Only the two glyph-dependent extents come from native enumeration.
        schema, = template[0].values()
        _, box = schema["rect_groups"]
        expected = bytearray(blob)
        for key, value in zip(("right", "bottom"), entry[-2:]):
            struct.pack_into("<i", expected, box[key], value)
        blob = bytes(expected)
    body = split(blob)[2]
    if kind == "date_time":
        # The clock contains volatile editor data. Compare the exact decoration
        # and display fields produced by date_time_blob.patch_properties only.
        from .date_time_blob import _DECORATION
        start = len(blob) - len(body)
        return (len(observed) == len(body) and observed.startswith(reader._CLOCK_PREFIX)
                and observed[_DECORATION.start - start:_DECORATION.stop - start] == blob[_DECORATION]
                and observed[0x147 - start:] == blob[0x147:])
    return observed == body


def _compare_fields(w, row, numbers, report):
    fields = checkpoint._fields(w)
    for field, expected in fields.items():
        observed = row.get(field, row.get("blob_properties", {}).get(field))
        if field == "label" and isinstance(observed, str):
            expected = expected.replace("\r\n", "\n").replace("\r", "\n")
            observed = observed.replace("\r\n", "\n").replace("\r", "\n")
        if observed is None:
            report(field, "unreadable")
        elif type(observed) is not type(expected) or observed != expected:
            report(field, "different", mismatch=True)
    if "window_no" in fields and fields["window_no"] not in numbers:
        report("window_no", "missing_target", mismatch=True)


@plc_profile.batch_resources()
def audit_layout(executor, widgets, window_no):
    """Check the full active page under the caller's executor lock. Indices start at one."""
    if type(window_no) is not int or not 3 <= window_no <= 1999 or not widgets:
        raise ValueError("画面验收须提供目标窗口编号和完整布局。")
    checked = [executor._validate_widget(w) for w in widgets]
    page = dict(window_no=window_no, expected_count=len(checked), count=None, matched_count=0,
                plc_count=sum(bool(w.get("device")) for w in checked), matched_plc_count=0,
                navigation_count=sum(w["type"] == "function_key" for w in checked),
                matched_navigation_count=0, issue_count=0, issues=[])
    unchecked = {"runtime_behavior", "visual_rendering"}
    if page["plc_count"]:
        unchecked.add("online_communication")
    state = "verified"

    def issue(index, field, reason, *, mismatch=False):
        nonlocal state
        if state != "mismatch":
            state = "mismatch" if mismatch else "needs_review"
        page["issue_count"] += 1
        if len(page["issues"]) < 20:
            page["issues"].append(dict(index=index, field=field, reason=reason))

    def result():
        return dict(page, state=state, ok=state == "verified", unchecked=sorted(unchecked))

    snapshot = _snapshot(executor, window_no)
    if isinstance(snapshot, str):
        issue(None, "page", snapshot)
        return result()
    entries, raw, size, numbers = snapshot
    page["count"] = len(entries)
    page["width"], page["height"] = size
    if len(entries) != len(checked):
        issue(None, "count", "different", mismatch=True)
        for index in range(len(entries) + 1, len(checked) + 1):
            issue(index, "object", "missing", mismatch=True)
    if not entries:
        return result()
    try:
        verify_prefix(raw, window_no, len(entries))
        native = reader._canvas_from_entries({"window_no": window_no}, entries)["widgets"]
        devices = project_devices(raw, len(entries))
        spans = checkpoint._spans(raw, entries)
        rows = reader.parse_clipboard_objects(raw, fields=True)["widgets"]
        if devices is None or len(rows) != len(entries):
            raise ValueError
    except (ValueError, RuntimeError, IndexError, struct.error):
        issue(None, "archive", "unreadable")
        return result()

    counts = Counter(map(geometry, native))
    templates = {}
    verified = []
    for index, (entry, actual, row, span) in enumerate(zip(entries, native, rows, spans, strict=True), 1):
        before = page["issue_count"]

        def report(field, reason, *, mismatch=False):
            issue(index, field, reason, mismatch=mismatch)

        if counts[geometry(actual)] > 1:
            report("geometry", "duplicate")
        _, x, y, right, bottom = entry
        if not (0 <= x <= right < size[0] and 0 <= y <= bottom < size[1]):
            report("geometry", "out_of_bounds", mismatch=True)
        if index > len(checked):
            report("object", "unexpected", mismatch=True)
            continue
        if geometry(actual) != geometry(row) or actual["type_id"] != row["type_id"]:
            report("archive", "native_disagreement")
            continue
        w = checked[index - 1]
        kind = w["type"]
        if kind != actual["type"]:
            report("type", "different", mismatch=True)
            continue
        if kind == "text":
            unchecked.add("text.auto_size")
        if kind == "date_time":
            unchecked.add("date_time.internal_state")
        try:
            w = resolve_widget(w, devices)
            expected = resolve_text_widget(w) if kind == "text" else w
            limit = 3 if kind == "text" else 5
            if geometry(expected)[:limit] != geometry(actual)[:limit]:
                report("geometry", "different", mismatch=True)
            _compare_fields(w, row, numbers, report)
            if w.get("device"):
                driver = devices.get(w["device"])
                if not driver or driver["driver"] == "unknown":
                    report("device", "unconfirmed_driver")
                else:
                    checkpoint._signed_blob(executor, w, driver["signature"], raw, span)
            elif w.get("properties"):
                report("properties", "unverified_dialog_fields")
            elif not _local_matches(executor, w, templates, entry, raw[span[0]:span[1]]):
                report("record", "different", mismatch=True)
        except (ValueError, KeyError, IndexError, struct.error):
            report("record", "unsupported_or_unverified")
        if page["issue_count"] == before:
            verified.append(expected)
            page["matched_count"] += 1
            page["matched_plc_count"] += bool(w.get("device"))
            page["matched_navigation_count"] += kind == "function_key"
    if state == "verified":
        try:
            page["quality"] = assess_quality(verified, native, size, numbers)
        except (OSError, ValueError, TypeError, OverflowError):
            # A measurement failure must neither discard the structural proof nor certify rendering.
            page["quality"] = dict(state="unavailable", issue_count=0, issues=[])
    return result()
