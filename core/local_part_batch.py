"""Verified, ordered 421s multi-selections on an initially empty page."""
import re
import struct

from . import ebpro_native_bridge as bridge
from .bit_switch_blob import DEFAULT_VECTOR
from .clipboard_sniffer import ensure_editor_paste_cache
from .clipboard_translation import exact_records
from .local_selection import (RECT as _RECT, header_size, local_export, matches_export,
                              selection as _selection, split, verify_prefix)
from .ebpro_canvas_reader import _canvas_from_entries, _editor_title, _window_context, parse_clipboard_objects
from .layout_errors import item_error
from .public_messages import public_text
from .static_text_blob import resolve_text_widget

_BOX = ("type", "x", "y", "width", "height")
_BASE = {*_BOX, "blob_properties"}
_DRAWINGS = {"rectangle", "ellipse", "line", "polygon"}
_WORDS = {"word_lamp", "set_word", "multi_state_switch", "slider", "option_list", "ascii"}
# Lengths from the type byte for a single address digit and empty description.
# A three-state moving shape adds 60 bytes to the default one-state layout.
_CONTROL_LENGTH = {"direct_window": 818, "indirect_window": 816, "meter": 1166, "moving_shape": 2099}
_CONTROLS = set(_CONTROL_LENGTH)
_ALARM_DEFAULTS = {
    "alarm_display": dict(transparent=False, date_format="MM/DD/YY", time_format="HH:MM:SS",
                          speed=5, smooth_scroll=False),
    "alarm_table": dict(transparent=False, date_format="MM/DD/YY", time_format="HH:MM:SS",
                        sort_by="优先等级"),
}
_ALARMS = set(_ALARM_DEFAULTS)
_DISPLAYS = _ALARMS | {"event_display"}
_EXTRA = _DRAWINGS | _WORDS | _CONTROLS | _DISPLAYS | {"picture", "combo_button", "flow_block"}
_FIELDS = {
    **{kind: _BASE for kind in _DRAWINGS | _DISPLAYS | {"picture", "combo_button"}},
    **{kind: _BASE | {"address"} for kind in _WORDS | _CONTROLS},
    "set_word": _BASE | {"address", "mode", "label"},
    "flow_block": _BASE | {"address"},
    "bit_lamp": _BASE | {"address"},
    "bit_switch": _BASE | {"address", "mode", "label"},
    "numeric": _BASE | {"address"},
    "text": _BASE | {"label"},
    "function_key": _BASE | {"mode", "label"},
}
_FORMATS = ("16-bit Unsigned", "16-bit Signed", "32-bit Unsigned", "32-bit Signed", "32-bit Float")


def _eligible(w):
    kind = w["type"]
    if (kind not in _FIELDS or w.keys() - _FIELDS[kind]
            or min(w["x"], w["y"]) < 0 or max(w["x"] + w["width"], w["y"] + w["height"]) > 65536):
        return False
    props = w.get("blob_properties") or {}
    address = w.get("address") or ""
    if kind in _DRAWINGS:
        return kind != "line" or min(w["width"], w["height"]) > 1
    if kind == "event_display":
        return props.keys() <= {"font_size", "show_trigger_date", "show_grid", "grid_color"}
    if kind in _ALARMS:
        return (props.keys() <= _ALARM_DEFAULTS[kind].keys()
                and props.get("date_format", "MM/DD/YY") in ("MM/DD/YY", "DD/MM/YY")
                and props.get("time_format", "HH:MM:SS") in ("HH:MM:SS", "HH:MM"))
    if kind == "set_word" and (props or "mode" in w or "label" in w):
        value = props.get("value")
        return (w.get("mode") == "写入常数"
                and props.keys() <= {"value", "data_format"}
                and props.get("data_format", "16-bit Unsigned") == "16-bit Unsigned"
                and type(value) is int and 0 <= value <= 65535
                and bool(re.fullmatch(r"LW-(?:0|[1-9][0-9]{0,4})", address))
                and int(address[3:]) <= 65535)
    if kind in _WORDS:
        return not props and bool(re.fullmatch(r"LW-(?:0|[1-9][0-9]*)", address))
    if kind == "flow_block":
        return (min(w["width"], w["height"]) >= 36
                and props.keys() <= {"speed", "reverse", "foreground_color", "background_color"}
                and (not address or ("speed" not in props
                     and bool(re.fullmatch(r"LW-(?:0|[1-9][0-9]{0,3})", address)))))
    if kind in _CONTROLS:
        area = "LB" if kind == "direct_window" else "LW"
        if not re.fullmatch(area + r"-(?:0|[1-9][0-9]{0,4})", address) or int(address[3:]) > 65535:
            return False
        if kind == "direct_window":
            return "window_no" in props and props.keys() <= {"window_no", "trigger_state", "show_control_bar"}
        if kind == "indirect_window":
            return props.keys() <= {"show_control_bar"}
        if kind == "moving_shape":
            return not props or props == {"state_count": 3, "use_vector": True}
        return not props and w["width"] == w["height"]
    if kind == "combo_button":
        return not props
    if kind == "picture":
        token = props.get("image_asset_id")
        return isinstance(token, str) and bool(token.strip()) and props.keys() <= {"image_asset_id", "frame"}
    if kind in ("bit_lamp", "bit_switch"):
        return (not props and bool(re.fullmatch(r"LB-(?:0|[1-9][0-9]*)", address))
                and (kind == "bit_lamp" or w.get("mode") in ("复归型", "切换开关", "设为 ON", "设为 OFF")))
    if kind == "numeric":
        return (bool(re.fullmatch(r"LW-(?:0|[1-9][0-9]*)", address))
                and props.keys() <= {"input_enabled", "data_format"}
                and props.get("data_format", "16-bit Unsigned") in _FORMATS)
    if kind == "text":
        return bool(w.get("label")) and props.keys() <= {"align_in_box", "font_size", "color"}
    return w.get("mode") == "切换基本窗口" and props.keys() == {"window_no"}


def _differences(widgets, rows):
    for index, (widget, row) in enumerate(zip(widgets, rows), 1):
        kind = widget["type"]
        w = resolve_text_widget(widget) if kind == "text" else widget
        fields = {k: w[k] for k in _BOX}
        props = w.get("blob_properties") or {}
        if "address" in w:
            fields.update(device="Local HMI", address=w["address"])
        if "mode" in w:
            fields["mode"] = w["mode"]
        if kind == "text":
            del fields["width"], fields["height"]
            fields["label"] = w["label"]
            if "font_size" in props:
                fields["font_size"] = props["font_size"]
            if "color" in props:
                fields["color"] = props["color"].lower()
        if kind == "numeric":
            fields.update(input_enabled=props.get("input_enabled", True),
                          data_format=props.get("data_format", "16-bit Unsigned"))
        if kind == "function_key":
            fields["window_no"] = props["window_no"]
        for field, value in fields.items():
            observed = row.get(field, row.get("blob_properties", {}).get(field))
            if type(observed) is not type(value) or observed != value:
                yield index, w, field, value, observed


def _control_fields(kind, body):
    """Read the measured 421s default-description record relative to its type byte."""
    if (len(body) < _CONTROL_LENGTH[kind] or body[1:5] != b"\xff\xfe\xff\x00"
            or body[17:39] != b"\xff\xfe\xff\x09" + "Local HMI".encode("utf-16-le")
            or body[106:109] != b"\xff\xfe\xff" or not 1 <= body[109] <= 5):
        return {}
    count = body[109]
    shift = 2 * (count - 1)
    extra = 60 if kind == "moving_shape" and body[140+shift] == 3 else 0
    if len(body) != _CONTROL_LENGTH[kind] + shift + extra:
        return {}
    digits = body[110:110+count*2:2]
    direct = kind == "direct_window"
    if (not digits.isdigit() or body[111:110+count*2:2] != bytes(count)
            or body[103] != (0 if direct else 8)):
        return {}
    fields = {"address": ("LB-" if direct else "LW-") + digits.decode("ascii")}
    if kind in {"direct_window", "indirect_window"}:
        if body[131+shift] not in (0, 1):
            return {}
        fields["show_control_bar"] = bool(body[131+shift])
        if direct:
            target, = struct.unpack_from("<H", body, 257+shift)
            if body[134+shift] != target >> 15:
                return {}
            fields.update(window_no=target & 0x7fff, trigger_state="OFF" if target >> 15 else "ON")
    elif kind == "moving_shape":
        states = body[140+shift]
        if states == 3:
            if body[83:99] != DEFAULT_VECTOR or body[1534+shift:1550+shift] != bytes(16):
                return {}
        elif states != 1 or body[83:99] != bytes(16):
            return {}
        fields.update(state_count=states, use_vector=states == 3)
    return fields


def _display_fields(kind, body):
    """Read the measured, description-free event and alarm display layouts."""
    if kind == "event_display":
        if (len(body) != 756 or not body.startswith(b"\x32\xff\xfe\xff\x00")
                or body[423] not in (16, 20) or body[492] not in (0, 3)):
            return {}
        grid = body[572:576]
        visible = grid != b"\xff" * 4
        if visible and grid[3] != 0:
            return {}
        x, y = struct.unpack_from("<2i", body, 424)
        return dict(x=x, y=y, font_size=body[423], show_trigger_date=bool(body[492]),
                    show_grid=visible, grid_color="#" + grid[:3].hex() if visible else None)
    bar = kind == "alarm_display"
    if (len(body) != (777 if bar else 776) or body[0] != (0x30 if bar else 0x26)
            or body[1:5] != b"\xff\xfe\xff\x00" or body[131] not in ((0,) if bar else (0, 64))
            or body[132] > 1 or body[133] > 1):
        return {}
    alpha = 456 if bar else 455
    if body[alpha] not in (0, 255) or body[alpha] != body[alpha+28]:
        return {}
    fields = dict(transparent=bool(body[alpha]), date_format=("MM/DD/YY", "DD/MM/YY")[body[133]],
                  time_format=("HH:MM:SS", "HH:MM")[body[132]])
    if bar:
        speed = body[275] & 0x7f
        if not 1 <= speed <= 9:
            return {}
        fields.update(speed=speed, smooth_scroll=bool(body[275] & 0x80))
    else:
        fields["sort_by"] = "发生次数" if body[131] else "优先等级"
    return fields


def _constant_fields(body):
    """Check both 16-bit format selectors, the action, constant and optional state-zero caption."""
    if (len(body) < 5524 or not body.startswith(b"\x1a\xff\xfe\xff\x00")
            or body[103] != 8 or body[106:109] != b"\xff\xfe\xff" or not 1 <= body[109] <= 5):
        return {}
    shift = 2 * (body[109] - 1)
    caption = 425 + shift
    if (body[124+shift] != 2 or body[318+shift] != 2 or body[138+shift] != 0
            or body[caption:caption+3] != b"\xff\xfe\xff"):
        return {}
    size = body[caption+3] * 2
    if len(body) != 5524 + shift + size or body[130+shift] != int(bool(size)):
        return {}
    value, = struct.unpack_from("<d", body, 265+shift)
    if not value.is_integer() or not 0 <= value <= 65535:
        return {}
    try:
        label = body[caption+4:caption+4+size].decode("utf-16-le")
    except UnicodeDecodeError:
        return {}
    return dict(mode="写入常数", data_format="16-bit Unsigned", value=int(value), label=label)


def _confirmed_flow(w, blob):
    """Verify the 421s right-then-down path with fixed speed or a local LW address."""
    props = w.get("blob_properties") or {}
    address = w.get("address")
    digits = address[3:].encode("ascii") if address else b"0"
    flags = 3 | (4 if props.get("reverse") else 0) | (8 if address else 0)
    width, height = w["width"], w["height"]
    return (len(blob) == 404 + len(digits)
            and blob[120:129] == bytes.fromhex("440600040001000000")
            and struct.unpack_from("<4h", blob, 162) == _RECT.unpack_from(blob, 24)
            and blob[317] == flags and blob[335] == props.get("speed", 5)
            and blob.startswith(b"Local HMI\x08" + struct.pack("<H", len(digits)) + digits, 340)
            and struct.unpack_from("<6h", blob, len(blob)-19) == (0, 16, width-18, 16, width-18, height-2))


def _confirmed_single(w, blob):
    """Validate each calibrated record before MFC sharing changes its offsets."""
    kind = w["type"]
    if kind not in _EXTRA and not exact_records(blob):
        return False
    row, = parse_clipboard_objects(blob, fields=True)["widgets"]
    if kind == "set_word" and w.get("mode") == "写入常数":
        expected = dict(mode=w["mode"], data_format="16-bit Unsigned",
                        value=w["blob_properties"]["value"], label=w.get("label") or "")
        return (all(row.get(k) == w[k] for k in _BOX)
                and row.get("device") == "Local HMI" and row.get("address") == w["address"]
                and _constant_fields(split(blob)[2]) == expected)
    if kind in _DISPLAYS:
        props = w.get("blob_properties") or {}
        if kind == "event_display":
            visible = props.get("show_grid", True)
            fields = dict(x=w["x"], y=w["y"], font_size=props.get("font_size", 16),
                          show_trigger_date=props.get("show_trigger_date", False), show_grid=visible,
                          grid_color=props.get("grid_color", "#7d9ec0").lower() if visible else None)
        else:
            fields = {**_ALARM_DEFAULTS[kind], **props}
        return all(row.get(k) == w[k] for k in _BOX) and _display_fields(kind, split(blob)[2]) == fields
    if kind == "flow_block":
        return all(row.get(k) == w[k] for k in _BOX) and _confirmed_flow(w, blob)
    if kind in _CONTROLS:
        fields = {"address": w["address"]}
        if kind in {"direct_window", "indirect_window"}:
            fields["show_control_bar"] = False
        if kind == "direct_window":
            fields["trigger_state"] = "ON"
        if kind == "moving_shape":
            fields.update(state_count=1, use_vector=False)
        fields.update(w.get("blob_properties") or {})
        return all(row.get(k) == w[k] for k in _BOX) and _control_fields(kind, split(blob)[2]) == fields
    if kind in {"slider", "option_list", "ascii", "multi_state_switch"}:
        digits = w["address"][3:]
        if kind == "slider":
            record = b"Local HMI\x08" + struct.pack("<H", len(digits)) + digits.encode("ascii")
            matches = blob.startswith(record, 329)
        else:
            record = b"\xff\xfe\xff" + bytes([len(digits)]) + digits.encode("utf-16-le")
            matches = blob[223] == 8 and blob.startswith(record, 226)
            if kind == "multi_state_switch":
                matches = matches and blob.startswith(record, 226 + len(record))
        if not matches:
            return False
        return all(row.get(k) == w[k] for k in _BOX)
    return not any(_differences([w], [row]))


def prepare(executor, widgets, *, first=0, templates=None):
    """Keep only this batch's preflight bytes. All other cases use normal preflight."""
    if (not 2 <= len(widgets) <= 1000 or executor.base_x or executor.base_y or executor.cascade_step
            or not all(map(_eligible, widgets))):
        return None

    blobs = []
    pictures = {}
    if templates is None:
        templates = {}
    for index, widget in enumerate(widgets):
        kind = widget["type"]
        try:
            if kind not in templates:
                schemas, payloads = executor._payload_template(kind)
                if (len(schemas) != 1 or len(payloads) != 1 or
                        schemas.get(payloads[0][0], {}).get("name") != "EBClipboardObject"):
                    return None
                templates[kind] = schemas, payloads
            binary = dict(widget, blob_properties=widget.get("blob_properties") or {})
            blob = executor._prepare_payloads(binary, absolute=True, stamp_clipboard_id=False,
                                              template=templates[kind], picture_cache=pictures)[0][1]
        except (ValueError, TypeError, FileNotFoundError) as exc:
            if widget.get("blob_properties") is None:
                return None  # Original code may require the property dialog.
            raise item_error("widgets", first + index, widget, exc) from exc
        blobs.append(blob)

    try:
        selection = _selection(blobs)
    except ValueError:
        return None
    if any(w["type"] in _EXTRA for w in widgets):
        return blobs if all(_confirmed_single(w, b) for w, b in zip(widgets, blobs)) else None
    if not exact_records(selection):
        return None
    rows = parse_clipboard_objects(selection, fields=True)["widgets"]
    if len(rows) != len(widgets) or any(_differences(widgets, rows)):
        return None
    return blobs


def prepare_runs(executor, widgets, *, templates=None):
    """Preserve request order and cap each selection at two measured picture groups."""
    runs = {}
    if not 2 <= len(widgets) <= 1000 or executor.base_x or executor.base_y or executor.cascade_step:
        return runs
    # Share only validated, unpatched templates within this request. Asset
    # bindings are checked again immediately before their actual paste.
    if templates is None:
        templates = {}
    start = 0
    while start < len(widgets):
        w = widgets[start]
        # CTrendLimit, CXYBlock and variable-length CCharDouble arrays shift
        # the MFC indices of later classes. Never guess their prefix lengths.
        # Bar graphs, pie charts, clocks and tables vary on consecutive exports.
        if (w["type"] in {"trend_display", "xy_plot", "bar_graph", "pie_chart", "table", "date_time"}
                or w["type"] == "option_list" and "options" in (w.get("blob_properties") or {})):
            break
        end = start
        assets = set()
        while end < len(widgets) and _eligible(widgets[end]):
            if widgets[end]["type"] == "picture":
                token = widgets[end]["blob_properties"]["image_asset_id"]
                if token not in assets and len(assets) == 2:
                    break
                assets.add(token)
            end += 1
        if end - start >= 2:
            blobs = prepare(executor, widgets[start:end], first=start, templates=templates)
            if blobs:
                runs[start] = blobs
        start = max(start + 1, end)
    return runs


def _mixed_error(page, actual, expected, widgets, spans):
    """Explain a rejected archive using the expected order, never as evidence of success."""
    from .external_plc_blob import read_part_fields

    if not spans or header_size(actual) != header_size(expected):
        return
    first = len(widgets) - len(spans)
    if actual[header_size(actual):spans[0][0]] != expected[header_size(expected):spans[0][0]]:
        return
    for index, (record, start, end) in enumerate(spans, first):
        if actual[record:end] == expected[record:end]:
            continue
        w = widgets[index]
        kind = w["type"]
        label = f"窗口 {page} 第 {index+1} 件 {kind} ({w['x']}, {w['y']})"
        # Decode an observed value only if both record boundaries are confirmed.
        if (kind in _CONTROLS | _DISPLAYS | {"bit_lamp", "bit_switch", "numeric", "function_key", "word_lamp", "set_word"}
                and len(actual) == len(expected) and actual[record:start+1] == expected[record:start+1]
                and actual[end:] == expected[end:]):
            if kind in _DISPLAYS:
                observed = _display_fields(kind, actual[start:end])
            elif kind in _CONTROLS:
                observed = _control_fields(kind, actual[start:end])
            else:
                observed = read_part_fields(actual, start, end, kind, header_size(actual))
                if kind == "set_word" and w.get("mode") == "写入常数":
                    observed.update(_constant_fields(actual[start:end]))
            for key in ("address", "mode", "window_no", "input_enabled", "data_format",
                        "trigger_state", "show_control_bar", "state_count", "use_vector",
                        "speed", "smooth_scroll", "transparent", "date_format", "time_format", "sort_by",
                        "font_size", "show_trigger_date", "show_grid", "grid_color", "value"):
                wanted = w.get(key, (w.get("blob_properties") or {}).get(key))
                if key == "grid_color" and isinstance(wanted, str):
                    wanted = wanted.lower()
                value = observed.get(key, observed.get("blob_properties", {}).get(key))
                if wanted is not None and value is not None and value != wanted:
                    raise RuntimeError(f"{label} {key} 预期 {wanted}，回读 {value}。")
        raise RuntimeError(f"{label} 处的记录与预期不一致。")


def _verify_page(page, actual, expected, widgets, spans=None):
    # Timestamp, owner, and source metadata vary between copy and readback.
    # Compare the envelope, device, part count and all records, including earlier groups.
    if (not isinstance(actual, bytes) or len(actual) < 103 or actual[:2] != expected[:2]
            or actual[6:10] != expected[6:10] or struct.unpack_from("<H", actual, 14)[0] != page):
        raise RuntimeError(f"窗口 {page} 控件回读缺失或来源不一致。")
    if matches_export(actual, expected):
        return
    if not any(w["type"] in _CONTROLS or w["type"] == "set_word" for w in widgets) and exact_records(actual):
        rows = parse_clipboard_objects(actual, fields=True)["widgets"]
        for index, w, field, value, observed in _differences(widgets, rows):
            raise RuntimeError(f"窗口 {page} 第 {index} 件 {w['type']} ({w['x']}, {w['y']}) "
                               f"{field} 预期 {value}，回读 {observed}。")
    _mixed_error(page, actual, expected, widgets, spans)
    raise RuntimeError(f"窗口 {page} 回读与预期的 {len(widgets)} 件控件记录不一致。")


def _fit_new_text(blobs, entries, start, end):
    """421s sizes text to its glyphs. Only accept the independently enumerated right/bottom once."""
    if len(entries) != end:
        raise RuntimeError("原生控件数量与批次不一致。")
    for i in range(start, end):
        blob = blobs[i]
        if split(blob)[2][0] != 0x15:
            continue
        kind, x, y, right, bottom = entries[i]
        if (kind != 0x15 or (x, y) != _RECT.unpack_from(blob, 24)[:2]
                or not (x <= right <= 65535 and y <= bottom <= 65535)):
            raise RuntimeError(f"第 {i+1} 件静态文字的类型、原点或尺寸不一致。")
        (model, offsets, _, _), = exact_records(blob)
        rect, = model["rectangles"]
        adjusted = bytearray(blob)
        for box in ((24, 28, 32, 36), tuple(offsets[k] for k in rect)):
            struct.pack_into("<i", adjusted, box[2], right)
            struct.pack_into("<i", adjusted, box[3], bottom)
        blobs[i] = bytes(adjusted)


def _current(executor, main):
    return _window_context(_editor_title(main), main_win=main, executor=executor)["window_no"]


def begin(executor, main, page):
    scope = executor._external_scope()
    if not scope or _current(executor, main) != page:
        return None
    try:
        if bridge.enumerate_canvas_native(main.ProcessId, executor.ebpro_executable, page):
            return None
    except bridge.NativeOperationUnavailable:
        return None
    return scope


def check_target(executor, main, page, scope):
    hwnd = executor._checked_editor_hwnd(main)
    if executor._external_scope(checked_hwnd=hwnd) != scope or _current(executor, main) != page:
        raise RuntimeError("批量写入期间工程或活动窗口已变化，已停止。")


def _check_entries(page, widgets, entries):
    if len(entries) != len(widgets):
        raise RuntimeError("分段写入前控件数量变化，已停止。")
    rows = _canvas_from_entries({"window_no": page}, entries)["widgets"]
    for index, (w, row) in enumerate(zip(widgets, rows), 1):
        # EBPro fits text to the installed font, keeping only the resolved origin.
        text = w["type"] == "text"
        expected = resolve_text_widget(w) if text else w
        if any(row[key] != expected[key] for key in (_BOX[:3] if text else _BOX)):
            raise RuntimeError(f"窗口 {page} 第 {index} 件 {w['type']} 的类型或位置尺寸不一致，已停止。")


def _check_pictures(executor, widgets, blobs, offset):
    # The progress callback may change projects between preflight and begin().
    # Compare both frame identifiers and the group reference in the target project.
    pictures = {}
    for index, (w, blob) in enumerate(zip(widgets, blobs), offset+1):
        if w["type"] != "picture":
            continue
        token = w["blob_properties"]["image_asset_id"]
        if token not in pictures:
            pictures[token] = executor._native_picture(w)
        if blob[40:206] != pictures[token].picture_block:
            raise RuntimeError(f"第 {index} 件图片的工程素材已变化，已停止。")


def write_run(executor, main, page, widgets, blobs, group_size, log, *, offset, scope, previous):
    """One acknowledgement counts archives. Confirm individual records before advancing."""
    pid, path = main.ProcessId, executor.ebpro_executable
    prefix, entries = None, ()
    if offset:
        check_target(executor, main, page, scope)
        entries = bridge.enumerate_canvas_native(pid, path, page)
        prefix = bridge.read_canvas_native(pid, path, page)
        check_target(executor, main, page, scope)
        _check_entries(page, widgets[:offset], entries)
        verify_prefix(prefix, page, offset, previous)
        previous = prefix
        prefix = local_export(prefix)

    total = len(widgets)
    expected = blobs.copy()
    for start in range(0, len(blobs), group_size):
        end = min(start + group_size, len(blobs))
        lo, hi = offset + start, offset + end
        selection = executor._stamp_unique_clipboard_id(_selection(blobs[start:end]))
        log(f"[{lo+1}-{hi}/{total}] 正在写入本机控件，目标窗口 {page}。")
        ensure_editor_paste_cache(pid)
        _check_pictures(executor, widgets[lo:hi], blobs[start:end], lo)
        check_target(executor, main, page, scope)
        try:
            receipt = bridge.paste_blobs_native(pid, path, [selection], window_no=page)
            if not bridge.matches_paste_receipt(receipt, 1, page):
                raise RuntimeError("原生多选回执与目标窗口不一致。")
            check_target(executor, main, page, scope)
            if any(w["type"] == "text" for w in widgets[lo:hi]):
                current = bridge.enumerate_canvas_native(pid, path, page)
                _fit_new_text(expected, current[offset:], start, end)
            raw = bridge.read_canvas_native(pid, path, page)
            if any(w["type"] == "combo_button" for w in widgets[lo:hi]):
                repeat = bridge.read_canvas_native(pid, path, page)
                if raw[24:] != repeat[24:]:
                    raise RuntimeError("组合按钮的连续两次回读不一致。")
            check_target(executor, main, page, scope)
            # Align the editor-assigned fields and record spans to the
            # template. Only the unmodified archive can prove continuity.
            actual = local_export(raw)
            spans = []
            wanted = _selection(expected[:end], prefix=prefix, entries=entries, actual=actual, spans=spans)
            _verify_page(page, actual, wanted, widgets[:hi], spans)
            verify_prefix(raw, page, hi, previous)
            previous = raw
        except Exception as exc:
            if getattr(exc, "_editor_diagnostics", None):
                executor._native_paste_faults.add(pid)
            raise RuntimeError(f"第 {lo+1}–{hi} 件未确认，已停止。此前已确认 {lo} 件，"
                               f"本组可能已写入窗口 {page}，请先核对画布，不要重复写入。{public_text(exc)}") from exc
        executor.paste_index += end - start
        # Use the confirmed project identity even if focus changes after readback.
        executor._register_addresses(widgets[lo:hi], key=(*scope[:3], page))
        log(f"[{lo+1}-{hi}/{total}] 本机控件整页回读通过。")
    return previous
