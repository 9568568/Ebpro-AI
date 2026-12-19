"""Read sampled EBPro clipboard records and operate on the active editor page."""
from __future__ import annotations

from collections import defaultdict
from contextlib import ExitStack, contextmanager, nullcontext
import hashlib
import re
import struct
import time
import unicodedata

from .clipboard_sniffer import capture_custom_formats
from .ebpro_native_bridge import (
    NativeOperationUnavailable, can_use_native_bridge, clear_canvas_native,
    create_window_native, enumerate_canvas_native, get_window_properties_native, list_windows_native,
    read_canvas_native, switch_window_native, update_window_properties_native,
)
from .windows_input import double_click_screen
from .editor_windows import get_related_window, window_failure
from .overwrite_guard import require_confirmation
from .canvas_changes import ChangeConflict

_RECT = struct.Struct("<4i")
_SHORT_RECT = struct.Struct("<4h")
_PART_CLASS = b"\xff\xff\x01\x00\x0b\x00CPartObject"
_DRAW_CLASS = b"\xff\xff\x01\x00\x0b\x00CDrawObject"
_DRAW_TYPES = {0x02: "line", 0x04: "rectangle", 0x05: "ellipse", 0x09: "polygon"}
_PART_TYPES = {
    0x1C: "multi_state_switch", 0x22: "moving_shape", 0x24: "indirect_window", 0x2B: "direct_window",
    0x15: "text", 0x16: "picture", 0x17: "bit_lamp", 0x18: "word_lamp",
    0x19: "bit_switch", 0x1A: "set_word", 0x1D: "numeric", 0x1E: "numeric",
    0x1F: "ascii", 0x20: "ascii", 0x21: "function_key", 0x25: "bar_graph",
    0x26: "alarm_table", 0x29: "trend_display", 0x2E: "meter",
    0x30: "alarm_display", 0x32: "event_display", 0x35: "xy_plot", 0x39: "history_data_display",
    0x3D: "slider", 0x40: "option_list", 0x43: "recipe_view", 0x44: "flow_block",
    0x45: "operation_log", 0x47: "combo_button", 0x4A: "date_time", 0x4E: "pie_chart", 0x55: "table",
}
_UTF8_PARTS = {0x25, 0x3D, 0x47, 0x4E}
_UTF8_SHORT_RECTS = {0x25, 0x3D}
_EDITABLE_FILL_PARTS = {0x1D, 0x1E, 0x1F, 0x20, 0x40}
_CLOCK_PREFIX = b"\x4a\x01\x00\x06\x00\x04\x00"
_FLOW_PREFIX = b"\x44\x06\x00\x04\x00"
_OPERATION_PREFIX = b"\x45\x01\x00\x06\x00\x04\x00"
_TABLE_PREFIX = b"\x55\x04\x00\x06\x00\x04\x00"
_PART_RECORD = b"|".join((rb".(?:\xff\xfe\xff|..\x06\x00\x04\x00\x00\x00)",
                          _CLOCK_PREFIX, _FLOW_PREFIX, _OPERATION_PREFIX, _TABLE_PREFIX))
# The first record declares CPartObject. Later records in the PRS-01
# selection reference that class and carry the same type/description prefix.
_PART_REFERENCE = re.compile(rb"\x01\x80(?=" + _PART_RECORD + rb")", re.DOTALL)
# Mixed selections allocate different class reference numbers according to
# object order. Match the record prefixes seen on the verification pages.
_DRAW_PREFIX = rb"[\x02\x04\x05\x09]\x00\x00\x00\x00\x01\x00\x00\x00"
_DRAW_REFERENCE = re.compile(rb".[\x80-\xff](?=" + _DRAW_PREFIX + rb")", re.DOTALL)
_MIXED_PART_REFERENCE = re.compile(rb".[\x80-\xff](?=" + _PART_RECORD + rb")", re.DOTALL)
# The offsets from each record's type byte are confirmed by clipboard samples
# from the verification pages, including the mixed polygon/table/flow selection.
_LONG_PART_RECTS = {0x32: 348, 0x35: 476, 0x39: 298, 0x43: 298}
_EDITOR_TITLE = re.compile(r"^EasyBuilder Pro.*?\s+:\s+(?P<project>.+)$", re.IGNORECASE)
_ACTIVE_PAGE = re.compile(r" - \[(?P<number>[0-9]+)\s*-\s*(?P<name>.*)\]\s*$")
_MDI_PAGE = re.compile(r"^(?:\[(\d+)\s*-\s*(.+)\]|\[(\d+)\]\s*(?:[-:]\s*)?(.*)|(\d+)\s*-\s*(.+))$")
_TREE_PAGE = re.compile(r"^\s*(?P<number>[0-9]+)\s*:\s*(?P<name>\S.*?)\s*$")
_WINDOW_SETTINGS = "窗口设置"
# EasyBuilder Pro V6.10.02.421s (Chinese), verified on slots 11, 150 and 1999.
_WINDOW_FIELDS = {"number": "1330", "name": "1329", "width": "1045", "height": "1044"}
# Verified in both new-window and existing base-window settings, including applied values.
_POPUP_FIELDS = {"start_x": "1331", "start_y": "1332"}
_UNDERLAY_IDS = ("1486", "1487", "1488")
_UNDERLAY_ITEM = re.compile(r"^(\d{1,4})\.\s")
_BACKGROUND_LABEL = "1355"
_BACKGROUND_FILL = "1217"
_COLOR_CHANNELS = ("16964", "16965", "16966")
_DIRECTORY_PANE_ID = "2287"
_QT_DIRECTORY_MENU = "Qt5QWindowPopupDropShadowSaveBits"


def _rectangle(values):
    return dict(zip(("left", "top", "right", "bottom"), values))


def _description(data, start, end, kind):
    if data[start:start + 3] == b"\xff\xfe\xff" and start + 4 <= end:
        length, start, encoding = data[start + 3] * 2, start + 4, "utf-16-le"
    elif (kind in _UTF8_PARTS and start + 10 <= end
          and data[start + 2:start + 8] == b"\x06\x00\x04\x00\x00\x00"):
        length = int.from_bytes(data[start + 8:start + 10], "little")
        start, encoding = start + 10, "utf-8"
    else:
        return None
    if start + length > end:
        return None
    try:
        value = data[start:start + length].decode(encoding)
    except UnicodeDecodeError:
        return None
    return value if not value or value.isprintable() else None


def _part_rectangle(data, start, end, kind, envelope):
    # Template rect_groups locate this repeated type byte 31 bytes before
    # the native rectangle. The same record signature occurs in PRS-01.
    marker = bytes([kind]) + b"\0" * 4
    candidates = set()
    left, top, right, bottom = envelope
    pos = data.find(marker, start, end)
    while pos >= 0:
        rect = pos + 31
        tail = data[rect + 16:min(rect + 29, end)]
        # In the sampled text-based input controls the first two colors can
        # change. The third color and the separators still guard the record.
        known_fill = (kind in _EDITABLE_FILL_PARTS and len(tail) == 13 and tail[0] == tail[4] == 0
                      and tail[8:13] == b"\x00\xf0\xf0\xf0\x00")
        if known_fill or tail.startswith(b"\x00\xf0\xf0\xf0"):
            x1, y1, x2, y2 = _RECT.unpack_from(data, rect)
            if left <= x1 <= x2 <= right and top <= y1 <= y2 <= bottom:
                candidates.add((x1, y1, x2, y2))
        pos = data.find(marker, pos + len(marker), end)
    return candidates.pop() if len(candidates) == 1 else None


def _widget(kind=None, description=None, rect=None, *, drawing=False):
    return {
        "type": (_DRAW_TYPES if drawing else _PART_TYPES).get(kind), "type_id": kind,
        "class_name": "CDrawObject" if drawing else "CPartObject" if kind is not None else None,
        "description": description, "x": rect[0] if rect else None,
        "y": rect[1] if rect else None,
        "width": rect[2] - rect[0] + 1 if rect else None,
        "height": rect[3] - rect[1] + 1 if rect else None,
    }


def _fixed_rectangle(data, offset, end, layout, envelope):
    if offset + layout.size > end:
        return None
    left, top, right, bottom = envelope
    x1, y1, x2, y2 = layout.unpack_from(data, offset)
    return (x1, y1, x2, y2) if left <= x1 <= x2 <= right and top <= y1 <= y2 <= bottom else None


def _read_text_fields(data, start, end):
    # The text sample and live multi-selection both place the body record here.
    position = start + 0x162

    def read_string(offset):
        if offset + 4 > end or data[offset:offset + 3] != b"\xff\xfe\xff":
            return None, offset
        limit = offset + 4 + 2 * data[offset + 3]
        if limit > end:
            return None, offset
        try:
            return data[offset + 4:limit].decode("utf-16-le"), limit
        except UnicodeDecodeError:
            return None, offset

    label, position = read_string(position)
    font, attrs = read_string(position)
    if not label or not font or attrs + 16 > end or not font.isprintable():
        return {}
    if any(char not in "\r\n" and not char.isprintable() for char in label):
        return {}
    from .static_text_blob import TEXT_ALIGNMENT, _STYLE_MASKS
    props = {
        "font": font, "font_size": data[attrs], "color": "#" + data[attrs + 9:attrs + 12].hex(),
        **{k: bool(data[attrs + 14] & mask) for k, mask in _STYLE_MASKS.items()},
    }
    # static_text_blob's annotation flag precedes the first string by two
    # bytes. Keep it in the recovery fingerprint even on mixed pages.
    annotation = data[start + 0x160:start + 0x162]
    if annotation in (b"\0\0", b"\xff\0"):
        props["annotation"] = annotation == b"\xff\0"
    # Same sampled byte as the static text encoder. Do not infer unknown values.
    from .label_layout import HORIZONTAL_NAMES
    for name in HORIZONTAL_NAMES.values():
        if TEXT_ALIGNMENT[name] == data[attrs + 13]:
            props["alignment"] = name
            break
    return {"label": label, "blob_properties": props}


def _read_record(data, start, end, drawing, envelope, single, marker=None):
    kind = data[start]
    if drawing:
        # For orthogonal lines the selection envelope includes editor padding.
        rect = _fixed_rectangle(data, start + 31, end, _RECT, envelope) if kind in _DRAW_TYPES else None
        widget = _widget(kind, rect=rect, drawing=True)
        # Selection checks need the single-object style. A bulk geometry
        # scan remains field-free until every mixed record is accounted for.
        if rect and kind in (0x02, 0x04) and (single or marker is not None):
            from .drawing_blob import read_properties
            if props := read_properties(memoryview(data)[start:end]):
                widget["blob_properties"] = props
        return widget
    if data.startswith((_CLOCK_PREFIX, _OPERATION_PREFIX, _TABLE_PREFIX), start, end):
        rect = _fixed_rectangle(data, start + 44, end, _SHORT_RECT, envelope)
    elif data.startswith(_FLOW_PREFIX, start, end):
        rect = _fixed_rectangle(data, start + 42, end, _SHORT_RECT, envelope)
    elif (kind in _UTF8_SHORT_RECTS and start + 11 <= end
          and data[start + 3:start + 9] == b"\x06\x00\x04\x00\x00\x00"):
        # Captured with empty and Chinese descriptions. The inclusive int16
        # rectangle follows the description bytes at a fixed distance.
        desc_size = int.from_bytes(data[start + 9:start + 11], "little")
        rect = _fixed_rectangle(data, start + 44 + desc_size, end, _SHORT_RECT, envelope)
    elif kind in _LONG_PART_RECTS:
        rect = _fixed_rectangle(data, start + _LONG_PART_RECTS[kind], end, _RECT, envelope)
    else:
        rect = envelope if single else _part_rectangle(data, start + 1, end, kind, envelope)
    widget = _widget(kind, _description(data, start + 1, end, kind), rect)
    if kind == 0x15:
        widget.update(_read_text_fields(data, start, end))
    if marker is not None and rect:
        if widget["type"] in {"bit_lamp", "bit_switch", "numeric", "function_key", "word_lamp", "set_word"}:
            from .external_plc_blob import read_part_fields
            widget.update(read_part_fields(data, start, end, widget["type"], marker))
            if widget["type"] in {"bit_lamp", "bit_switch", "numeric"}:
                from .part_style_reader import read_fields
                widget.update(read_fields(data, start, end, widget))
        elif end - start < 400:
            return widget
        elif widget["type"] in {"trend_display", "alarm_table"}:
            widget["record_sha256"] = hashlib.sha256(data[start:end]).hexdigest()
        elif widget["type"] == "history_data_display":
            from .history_data_display_blob import read_properties
            if props := read_properties(memoryview(data)[start:end]):
                widget["blob_properties"] = props
    return widget


def _read_mixed_records(data, draw, part, count, envelope, fields):
    declarations = [(offset, cls, drawing) for offset, cls, drawing in
                    ((draw, _DRAW_CLASS, True), (part, _PART_CLASS, False)) if offset >= 0]
    records = []
    for offset, cls, drawing in declarations:
        first = offset + len(cls)
        if first >= len(data):
            continue
        records.append((offset, first, drawing))
        pattern = _DRAW_REFERENCE if drawing else _MIXED_PART_REFERENCE
        for match in pattern.finditer(data, first + 1):
            if drawing or data[match.end()] in _PART_TYPES:
                records.append((match.start(), match.end(), drawing))
    records.sort()
    if len(records) > count:
        records = records[:1]
    return [_read_record(data, start, records[index + 1][0] if index + 1 < len(records) else len(data),
                         drawing, envelope, count == 1,
                         records[0][0] if fields and len(records) == count else None)
            for index, (_, start, drawing) in enumerate(records)]


def parse_clipboard_objects(data: bytes, *, fields=False) -> dict:
    """Decode the observed archive header and as many native parts as possible."""
    if fields:
        from .plc_profile import batch_resources
        with batch_resources():
            return _parse_archive(data, fields=True)
    return _parse_archive(data, fields=False)


def _parse_archive(data, *, fields):
    if len(data) < 0x28 or data[:2] != b"\xff\xff" or data[8:10] != b"\xff\xff":
        raise ValueError("无效或截断的 EBClipboardObject 头部。")
    envelope = _RECT.unpack_from(data, 0x18)
    object_count = struct.unpack_from("<H", data, 0x06)[0]
    source_window = struct.unpack_from("<H", data, 0x0E)[0]
    declared_count = None
    widgets = []
    declaration = data.find(_PART_CLASS, 0x2A)
    draw = data.find(_DRAW_CLASS, 0x2A)
    if draw >= 0:
        first = min(draw, declaration) if declaration >= 0 else draw
        declared_count = struct.unpack_from("<H", data, first - 2)[0]
        widgets = _read_mixed_records(data, draw, declaration, declared_count or object_count, envelope, fields)
    elif declaration >= 0 and declaration + len(_PART_CLASS) < len(data):
        declared_count = struct.unpack_from("<H", data, declaration - 2)[0]
        first = declaration + len(_PART_CLASS)
        positions = [first]
        if declared_count > 1:
            positions.extend(match.end() for match in _PART_REFERENCE.finditer(data, first + 1))
        if len(positions) > declared_count > 0:
            # Nested/ambiguous class references cannot safely be assigned to slots.
            positions = positions[:1]
        for index, pos in enumerate(positions):
            end = positions[index + 1] - 2 if index + 1 < len(positions) else len(data)
            widgets.append(_read_record(data, pos, end, False, envelope, declared_count == object_count == 1,
                                        declaration if fields and len(positions) == declared_count else None))
    # In prs01_split_verify.bin the header value is 1 but the native part
    # list contains 27. Keep both numbers visible to consumers.
    count = declared_count or object_count
    widgets.extend(_widget() for _ in range(count - len(widgets)))
    return {"envelope": _rectangle(envelope), "object_count": object_count,
            "source_window": source_window, "count": count, "widgets": widgets}


def translate_clipboard_archive(data: bytes, x: int, y: int):
    from .clipboard_translation import translate_clipboard_archive as translate
    return translate(data,x,y)


def _active_mdi_child(main_win, *, require_access=False):
    import win32con
    import win32gui

    root = main_win if type(main_win) is int else main_win.NativeWindowHandle
    if type(root) is not int or not root or not win32gui.IsWindow(root):
        return None
    mdi = win32gui.FindWindowEx(root, 0, "MDIClient", None)
    if not mdi:
        return None
    try:
        _, child = win32gui.SendMessageTimeout(mdi, 0x0229, 0, 0, win32con.SMTO_ABORTIFHUNG, 250)
    except win32gui.error:
        if require_access:
            raise
        return None
    return child if child and win32gui.IsChild(mdi, child) and win32gui.IsWindowVisible(child) else None


def _active_mdi_page(main_win):
    import win32gui

    if child := _active_mdi_child(main_win):
        if match := _MDI_PAGE.fullmatch(win32gui.GetWindowText(child).strip()):
            first, first_name, second, second_name, third, third_name = match.groups()
            return int(first or second or third), (first_name or second_name or third_name or "").strip()
    return None, None


def _window_context(title, *, require_page=False, main_win=None, executor=None):
    match = _EDITOR_TITLE.fullmatch(title)
    if not match:
        raise RuntimeError("无法从 EasyBuilder Pro 主窗口标题识别当前工程。")
    project = match["project"]
    page = _ACTIVE_PAGE.search(project)
    if page:
        return {"project": project[:page.start()].strip(), "window_no": int(page["number"]),
                "window_name": page["name"].strip()}
    number, name = None, None
    if main_win is not None and executor is not None:
        result = _native_or_unavailable(executor, main_win, list_windows_native, include_names=True)
        if result is not _UNAVAILABLE and result["active_window"] >= 0:
            number = result["active_window"]
            name = next((item["name"] for item in result["windows"] if item["window_no"] == number), None)
    if main_win is not None and (number is None or not name):
        child_no, child_name = _active_mdi_page(main_win)
        if number is None or child_no == number:
            number, name = child_no, child_name
    if number is None and require_page:
        raise RuntimeError("未识别到当前活动画布，请在 EasyBuilder Pro 中打开目标窗口。")
    return {"project": project.strip(), "window_no": number, "window_name": name}


def _editor_title(main_win):
    hwnd = main_win.NativeWindowHandle
    if type(hwnd) is int and hwnd:
        import win32gui

        title = win32gui.GetWindowText(hwnd)
        if title:
            return title
    return main_win.Name


class EditorBusy(RuntimeError):
    pass


@contextmanager
def _editor(executor, *, lock_timeout=None, modal_check=None):
    import uiautomation as auto
    import win32gui
    from comtypes import COMError

    owned = getattr(getattr(executor, "_thread_state", None), "owns_lock", False) is True
    import threading
    state = getattr(executor, '_thread_state', None)
    state = state if isinstance(state, threading.local) else None
    session = getattr(state, 'editor_window', None)
    with ExitStack() as stack:
        if not owned:
            if lock_timeout is None:
                stack.enter_context(executor._lock)
            elif executor._lock.acquire(timeout=lock_timeout):
                stack.callback(executor._lock.release)
            else:
                raise EditorBusy("编辑器正在执行其他操作。")
        if session is None:
            stack.enter_context(auto.UIAutomationInitializerInThread())
        main_win = executor._main_window(auto)
        try:
            (modal_check or executor._require_no_modal)(main_win)
            if state is not None:
                state.editor_window = main_win
            yield auto, main_win
        except (COMError, win32gui.error) as exc:
            identity = getattr(state, "editor_identity", None)
            hwnd, pid = identity[1:] if identity else (0, None)
            uia = isinstance(exc, COMError)
            stage = "uia_tree" if uia else "window_operation"
            raise window_failure(hwnd, stage, exc, pid=pid, uia=uia) from exc
        finally:
            if state is not None:
                if getattr(state, "editor_window", None) is main_win:
                    state.editor_window = session
                if session is None:
                    state.editor_identity = None


def _activate_editor(executor, main_win):
    executor._activate(main_win)


def _open_window_node(main_win, node):
    import win32con
    import win32gui

    bounds = node.BoundingRectangle
    # EBPro's Qt directory row spans the pane, but double-click opens the
    # page only within the item label. The real Common Window row confirms it.
    label_ratio = 0.22
    point = (bounds.left + int((bounds.right - bounds.left) * label_ratio),
             (bounds.top + bounds.bottom) // 2)
    hwnd = main_win.NativeWindowHandle
    foreground = win32gui.GetForegroundWindow()
    hit = win32gui.WindowFromPoint(point)
    root = win32gui.GetAncestor(hit, win32con.GA_ROOT) if hit else 0
    if foreground != hwnd or root != hwnd:
        raise RuntimeError(f"目标窗口目录未处于前台或被遮挡，已停止切换。"
                           f"前台窗口：{win32gui.GetWindowText(foreground)!r}；"
                           f"坐标 {point} 命中窗口：{win32gui.GetWindowText(root)!r}。")
    double_click_screen(*point)


_UNAVAILABLE = object()


def _native_or_unavailable(executor, main_win, operation, *args, **kwargs):
    editor_exe = getattr(executor, "ebpro_executable", None)
    writes = operation in (clear_canvas_native, create_window_native, update_window_properties_native, switch_window_native)
    if can_use_native_bridge(main_win, editor_exe, strict=writes):
        try:
            return operation(main_win.ProcessId, editor_exe, *args, **kwargs)
        except NativeOperationUnavailable:
            pass
    return _UNAVAILABLE


def _empty_canvas(context):
    return {**context, "count": 0, "widgets": [], "object_count": 0,
            "envelope": None, "source_window": None}


def _system_fast_selection(context, entries, archive):
    """421s window 3 exposes one non-serializable editor placeholder."""
    return (context.get("window_no") == 3 and context.get("window_name") == "Fast Selection"
            and entries == [(0x2C, 0, 0, 99, 20)] and archive == b"")


def _canvas_from_entries(context, entries):
    if not entries:
        return _empty_canvas(context)
    widgets = []
    for kind, left, top, right, bottom in entries:
        if not 0 <= kind <= 255 or left > right or top > bottom:
            raise RuntimeError("读取控件列表失败，含无效的类型或矩形。")
        widget = _widget(kind, rect=(left, top, right, bottom), drawing=kind in _DRAW_TYPES)
        widget["type"] = widget["type"] or "unknown"
        widgets.append(widget)
    envelope = _rectangle((min(row[1] for row in entries), min(row[2] for row in entries),
                           max(row[3] for row in entries), max(row[4] for row in entries)))
    return {**context, "count": len(widgets), "widgets": widgets, "object_count": len(widgets),
            "envelope": envelope, "source_window": context["window_no"]}


def _add_archive_fields(widgets, archive, records=None):
    def key(widget):
        return tuple(widget[field] for field in ("type_id", "x", "y", "width", "height"))

    try:
        parsed = parse_clipboard_objects(archive, fields=True)
    except (ValueError, struct.error):
        return
    by_geometry = defaultdict(list)
    for widget in parsed["widgets"]:
        by_geometry[key(widget)].append(widget)
    targets = defaultdict(list)
    for widget in widgets:
        targets[key(widget)].append(widget)
    for geometry, group in targets.items():
        sources = by_geometry.get(geometry, [])
        if len(group) == len(sources) == 1:
            group[0].update({field: sources[0][field] for field in ("description", "label", "blob_properties",
                                                                     "address", "device", "mode", "record_sha256",
                                                                     "security_device", "security_address",
                                                                     "style_guard_sha256", "style_anchors")
                             if field in sources[0]})
    if all(w["type"] in {"bit_lamp", "bit_switch", "numeric"} for w in widgets):
        return
    from .clipboard_translation import archive_address_widgets
    addresses=defaultdict(list)
    for widget in archive_address_widgets(archive, records):
        addresses[key(widget)].append(widget)
    for geometry,group in targets.items():
        sources=addresses.get(geometry,[])
        if len(group)==len(sources)==1 and group[0]["type"] not in {"bit_lamp", "bit_switch", "numeric"}:
            group[0]['address']=sources[0]['address']
            group[0]['blob_properties']={**group[0].get('blob_properties',{}),**sources[0]['blob_properties']}


def _object_scope(main_win, project):
    from .canvas_changes import digest
    hwnd = main_win.NativeWindowHandle
    child = _active_mdi_child(main_win) if type(hwnd) is int and hwnd else None
    return digest([project, str(main_win.ProcessId), str(hwnd), str(child)])


def read_active_canvas(executor, *, include_archive_fields=True, prefer_native=True, geometry_only=False,
                       expected_page=None, expected_scope=None, s7_evidence=False, plc_devices=False,
                       include_device_header=False) -> dict | None:
    with _editor(executor) as (_, main_win):
        def current():
            return _window_context(_editor_title(main_win), require_page=True, main_win=main_win,
                                   executor=executor if prefer_native else None)

        from .canvas_changes import identify
        context = current()
        scope = _object_scope(main_win, context["project"])
        # Reject a stale selection before enumerating controls, selecting the
        # canvas, or using the compatibility clipboard path on another project.
        if expected_page is not None and (context["project"], context["window_no"]) != expected_page:
            raise ChangeConflict("当前工程或活动页与请求不一致，请重新选窗。")
        if expected_scope is not None and scope != expected_scope:
            raise ChangeConflict("编辑器实例或目标窗口已变化，请重新读取画布。")

        def finish(result, archive=None, records=None):
            if _object_scope(main_win, context["project"]) != scope:
                raise RuntimeError("读取期间活动画布已变化。")
            if geometry_only:
                return {**result, "scope": scope}
            if plc_devices or include_device_header:
                from .plc_devices import project_devices
                result = {**result, "plc_devices": project_devices(archive, len(result["widgets"]))}
            if s7_evidence and archive and not records:
                from .s7_archive import identify_s7
                count = len(geometry) if geometry is not _UNAVAILABLE else None
                if verified := identify_s7(result, scope, archive, native_count=count):
                    return verified
            return identify(result, scope, archive if isinstance(archive, bytes) else None,
                            verified_records=records)

        geometry = (_native_or_unavailable(executor, main_win, enumerate_canvas_native, context["window_no"])
                    if prefer_native else _UNAVAILABLE)
        if geometry is not _UNAVAILABLE:
            result = _canvas_from_entries(context, geometry)
            # Older callers use the text and description fields when available.
            # Archive records may add metadata but never change the object list.
            archive = None if geometry else b""
            records = None
            if geometry and include_archive_fields and not geometry_only:
                try:
                    archive = _native_or_unavailable(executor, main_win, read_canvas_native, context["window_no"])
                except RuntimeError:
                    archive = _UNAVAILABLE
                if archive is not _UNAVAILABLE and archive:
                    from .clipboard_translation import exact_records
                    # An unrecognized archive also has a final result. Never retry or
                    # reuse its offsets on a subsequent read of the same page.
                    records = exact_records(archive) or []
                    _add_archive_fields(result["widgets"], archive, records)
            if _window_context(_editor_title(main_win), require_page=True, main_win=main_win, executor=executor) != context:
                raise RuntimeError("读取期间活动工程或窗口已变化。")
            if plc_devices and _system_fast_selection(context, geometry, archive):
                # Only this exact empty system page. Never change the object
                # type for selection, editing, or general canvas inventory.
                result["system_fast_selection_only"] = True
            return finish({**result, "mode": "native"}, archive, records)
        if plc_devices:
            raise RuntimeError("无法取得工程设备表的原生枚举，禁止回退剪贴板")
        if geometry_only:
            # A paste receipt must not select or copy objects to inspect them.
            return None
        archive = (_native_or_unavailable(executor, main_win, read_canvas_native, context["window_no"])
                   if prefer_native else _UNAVAILABLE)
        if archive is not _UNAVAILABLE:
            if _window_context(_editor_title(main_win), require_page=True, main_win=main_win, executor=executor) != context:
                raise RuntimeError("读取期间活动工程或窗口已变化。")
            result = {**context, **parse_clipboard_objects(archive, fields=include_archive_fields)} if archive else _empty_canvas(context)
            return finish({**result, "mode": "native"}, archive)
        archive = _copy_active_archive(executor, main_win, context, current)
        if archive is None:
            return finish(_empty_canvas(context))
        return finish({**context, **parse_clipboard_objects(archive, fields=include_archive_fields)}, archive)


def _copy_active_archive(executor, main_win, context, current):
    """A clipboard timeout is inconclusive and must never authorize a destructive action."""
    _activate_editor(executor, main_win)
    executor._blob_paste_target(main_win).SendKeys("{Ctrl}a", waitTime=0.15)
    if current() != context:
        raise RuntimeError("读取期间活动工程或窗口已变化。")
    canvas = executor._blob_paste_target(main_win)
    before = executor._clipboard_sequence()
    canvas.SendKeys("{Ctrl}c", waitTime=0.15)

    def changed():
        sequence = executor._clipboard_sequence()
        return sequence if sequence != before else None

    sequence = _poll(executor.timeout, changed)
    if sequence is None:
        executor._blob_paste_target(main_win)
        if current() != context:
            raise RuntimeError("读取期间活动工程或窗口已变化。")
        return None
    matches = [data for _, name, data in capture_custom_formats() if name == "EBClipboardObject"]
    if executor._clipboard_sequence() != sequence or len(matches) != 1:
        raise RuntimeError("复制后未能取得稳定的控件数据，请重新读取画布。")
    # Internal reads do not change the caller's paste origin or counter.
    # Every subsequent generated payload carries a fresh copy identity.
    if current() != context:
        raise RuntimeError("读取期间活动工程或窗口已变化。")
    return matches[0]


def _archive_digest(raw):
    """Ignore only the copy ID and the observed volatile clock word on 421s."""
    if not isinstance(raw, bytes) or (raw and (len(raw) < 40 or raw[:2] != b"\xff\xff" or raw[8:10] != b"\xff\xff")):
        raise RuntimeError("画布记录不完整，未执行覆盖。")
    data = bytearray(raw)
    # Two copies of the same clock can differ at +184..185, including when
    # revisiting the page. Require a part boundary, the short clock header and
    # both sampled adjacent fields. Never mask an entire date/time object.
    declaration = raw.find(_PART_CLASS, 42)
    if declaration >= 0:
        first = declaration + len(_PART_CLASS)
        starts = [first, *(m.end() for m in _MIXED_PART_REFERENCE.finditer(raw, first + 1))]
        for start in starts:
            if (raw.startswith(_CLOCK_PREFIX, start)
                    and raw[start + 164:start + 184] == bytes.fromhex("0000000100000001000001000004000000000000")
                    and raw[start + 186:start + 200] == bytes(8) + b"\x01" + bytes(5)):
                data[start + 184:start + 186] = b"\x00\x00"
    return hashlib.sha256(data[:2] + data[6:]).hexdigest()


def _content_digest(executor, main_win, context):
    """Bind an approval to the actual records, including fields the parser cannot decode."""
    def current():
        return _window_context(_editor_title(main_win), require_page=True, main_win=main_win, executor=executor)

    if current() != context:
        raise ChangeConflict("读取控件前工程或页面已变化，请重新预览。", state="confirmation_invalid")
    raw = _native_or_unavailable(executor, main_win, read_canvas_native, context["window_no"])
    if raw is _UNAVAILABLE:
        raw = _copy_active_archive(executor, main_win, context, current)
        if not raw:
            raise RuntimeError("无法取得稳定的页面内容，未执行覆盖。请检查画布或启用编辑器组件。")
    if current() != context:
        raise ChangeConflict("读取控件期间工程或页面已变化，请重新预览。", state="confirmation_invalid")
    return _archive_digest(raw)


def overwrite_stamps(executor, project, numbers):
    """Read existing pages under the project-generation lock and restore the active page."""
    with _editor(executor) as (_, main):
        def current():
            ctx = _window_context(_editor_title(main), require_page=True, main_win=main, executor=executor)
            if ctx["project"] != project:
                raise ChangeConflict("工程已变化，请重新预览。", state="confirmation_invalid")
            return ctx

        original = current()["window_no"]
        stamps = {}
        try:
            for number in numbers:
                if current()["window_no"] != number:
                    switch_project_window(executor, number)
                context = current()
                if context["window_no"] != number:
                    raise RuntimeError("未能核对预览目标窗口。")
                stamps[number] = _content_digest(executor, main, context)
        finally:
            if current()["window_no"] != original:
                switch_project_window(executor, original)
                if current()["window_no"] != original:
                    raise RuntimeError("预览后未能切回原窗口。")
        return stamps


def clear_active_canvas(executor, *, confirm=False, confirmation_id=None, _approved_page=None) -> dict:
    with _editor(executor) as (_, main_win):
        context = _window_context(_editor_title(main_win), require_page=True, main_win=main_win, executor=executor)
        project, number = context["project"], context["window_no"]
        if _approved_page is None:
            preview = require_confirmation(
                executor, main_win, "clear_active_canvas", project,
                [dict(window_no=number, name=context["window_name"])],
                confirm=confirm, confirmation_id=confirmation_id,
                content=_content_digest(executor, main_win, context))
            if preview is not None:
                return preview
        elif _approved_page[:2] != (project, number):
            # The four-page builder already consumed the approval under the same lock.
            raise RuntimeError("清页前活动工程或窗口已变化。")
        elif len(_approved_page) != 3 or _content_digest(executor, main_win, context) != _approved_page[2]:
            raise ChangeConflict("清页前控件已变化，请重新预览。", state="confirmation_invalid")
        result = _native_or_unavailable(executor, main_win, clear_canvas_native, context["window_no"])
        if result is not _UNAVAILABLE:
            executor._clear_address_ledger(main_win,context['window_no'])
            return {**context, "ok": True, "mode": "native"}
        _activate_editor(executor, main_win)
        canvas = executor._blob_paste_target(main_win)
        canvas.SendKeys("{Ctrl}a", waitTime=0.15)
        if _window_context(_editor_title(main_win), require_page=True, main_win=main_win, executor=executor) != context:
            raise RuntimeError("清页前活动工程或窗口已变化。")
        canvas = executor._blob_paste_target(main_win)
        canvas.SendKeys("{Delete}", waitTime=0.15)
        executor._clear_address_ledger(main_win,context['window_no'])
        return {**context, "ok": True}


def _window_nodes(auto, main_win):
    # The directory exposes both flat TreeItems and parents containing
    # objects. Number-only entries are unconfigured slots in observed trees.
    for tree, _ in auto.WalkControl(main_win, includeTop=False, maxDepth=8):
        if tree.ControlTypeName != "TreeControl" or tree.IsOffscreen:
            continue
        for node, _ in auto.WalkControl(tree, includeTop=False, maxDepth=8):
            if node.ControlTypeName == "TreeItemControl" and not node.IsOffscreen:
                if match := _TREE_PAGE.fullmatch(node.Name or ""):
                    yield int(match["number"]), match["name"], node


def list_project_windows(executor) -> dict:
    with _editor(executor) as (auto, main_win):
        context = _window_context(_editor_title(main_win), main_win=main_win)
        result = _native_or_unavailable(executor, main_win, list_windows_native, include_names=True)
        if result is not _UNAVAILABLE:
            if _window_context(_editor_title(main_win), main_win=main_win) != context:
                raise RuntimeError("读取窗口列表期间活动工程或窗口已变化。")
            windows = [{key: window[key] for key in ("window_no", "name", "is_active")}
                       for window in result["windows"]]
            return {**context, "windows": windows, "mode": "native"}
        windows = {}
        for number, name, _ in _window_nodes(auto, main_win):
            windows.setdefault(number, {"window_no": number, "name": name,
                                        "is_active": number == context["window_no"]})
        return {**context, "windows": list(windows.values()), "complete": False}


def _poll(timeout, check):
    deadline = time.monotonic() + timeout
    while True:
        result = check()
        if result is not None or time.monotonic() >= deadline:
            return result
        time.sleep(0.05)


def _same_project(main_win, project, *, settle_timeout=0, target_page=None, target_name=None):
    def current():
        title = _editor_title(main_win)
        if not _EDITOR_TITLE.fullmatch(title or ""):
            return None
        context = _window_context(title)
        if context["project"] != project:
            raise RuntimeError("操作期间活动工程已变化。")
        if target_page is not None and context["window_no"] != target_page:
            return None
        if target_name is not None and context["window_name"] != target_name:
            return None
        return context
    result = _poll(settle_timeout, current)
    if result is None and target_page is None:
        raise RuntimeError("无法核对当前工程标题。")
    return result


def _created_window(executor, auto, main_win, project, number, name, mode, tree=None):
    current = _same_project(main_win, project, settle_timeout=executor.timeout,
                            target_page=number, target_name=name)
    if current is not None:
        return {**current, "ok": True, "created": True, "active_confirmed": True, "mode": mode}
    _same_project(main_win, project)
    def directory_row(directory_tree):
        row = _find_directory_row(auto, directory_tree, number)
        match = _TREE_PAGE.fullmatch(row.Name or "") if row else None
        return [(number, match["name"])] if match and int(match["number"]) == number else []

    if tree is None:
        directory = _native_or_unavailable(executor, main_win, list_windows_native, include_names=True)
        if directory is not _UNAVAILABLE:
            rows = [(r["window_no"], r["name"]) for r in directory["windows"]]
        else:
            with _filtered_directory(executor, auto, main_win, project, number) as filtered:
                rows = directory_row(filtered)
    else:
        rows = directory_row(tree)
    _same_project(main_win, project)
    for n, actual_name in rows:
        if n == number:
            return dict(ok=False, created=True, active_confirmed=False, state="created_pending_activation",
                        project=project, window_no=number, window_name=actual_name, mode=mode,
                        message="窗口已创建，但活动页切换待确认。请核对窗口目录，勿重复创建。")
    raise RuntimeError(f"提交后未能核实 {number} 号窗口，请先检查工程目录。")


def _window_directory(main_win, timeout):
    pane = main_win.PaneControl(Name="目录树", AutomationId=_DIRECTORY_PANE_ID, searchDepth=8)
    tree = pane.TreeControl(searchDepth=5)
    if not tree.Exists(timeout, 0.1) or tree.IsOffscreen:
        raise RuntimeError("未找到可见的 EasyBuilder Pro 目录树。")
    # The Qt edit has no AutomationId. It is the only edit sibling of this
    # specifically identified tree in the observed native directory pane.
    filters = [node for node in tree.GetParentControl().GetChildren()
               if node.ControlTypeName == "EditControl" and not node.IsOffscreen]
    if len(filters) != 1:
        raise RuntimeError("未能定位目录树唯一可见的编号筛选框。")
    return tree, filters[0]


def _checked_point(main_win, control, *, owner=None, x_offset=None, parent=None):
    import win32con
    import win32gui

    bounds = control.BoundingRectangle
    point = (bounds.left + x_offset if x_offset is not None else (bounds.left + bounds.right) // 2,
             (bounds.top + bounds.bottom) // 2)
    hit = win32gui.WindowFromPoint(point)
    owner = main_win.NativeWindowHandle if owner is None else owner
    if (win32gui.GetForegroundWindow() not in (owner, main_win.NativeWindowHandle, parent)
            or not hit or win32gui.GetAncestor(hit, win32con.GA_ROOT) != owner):
        raise RuntimeError("目录树控件未处于前台或被遮挡，已停止窗口操作。")
    return point


def _set_directory_filter(auto, main_win, edit, text):
    # The Qt filter's ValuePattern supports reading but not SetValue.
    auto.Click(*_checked_point(main_win, edit), waitTime=0.08)
    edit.SendKeys("{Ctrl}a{Delete}", waitTime=0.05)
    if text:
        # Send literal UTF-16 units so restoring a user's filter cannot parse
        # braces as shortcuts or modify the Windows clipboard.
        for (unit,) in struct.iter_unpack("<H", text.encode("utf-16-le")):
            auto.SendUnicodeChar(chr(unit))
    if _poll(0.5, lambda: True if edit.GetValuePattern().Value == text else None) is None:
        raise RuntimeError("目录树筛选值回读不一致。")


@contextmanager
def _filtered_directory(executor, auto, main_win, project, window_no):
    tree, edit = _window_directory(main_win, executor.timeout)
    requested = str(window_no)
    previous = edit.GetValuePattern().Value or ""
    changed = previous != requested
    try:
        if changed:
            _set_directory_filter(auto, main_win, edit, requested)
        yield tree
    finally:
        if changed:
            # Never send keys through a native validation dialog after an
            # unsuccessful confirmation. The caller can inspect it in EBPro.
            try:
                _same_project(main_win, project)
                executor._require_no_modal(main_win)
            except RuntimeError:
                pass
            else:
                _activate_editor(executor, main_win)
                _set_directory_filter(auto, main_win, edit, previous)


def _find_directory_row(auto, tree, window_no):
    for node, _ in auto.WalkControl(tree, includeTop=False, maxDepth=8):
        if node.ControlTypeName != "TreeItemControl" or node.IsOffscreen:
            continue
        name = node.Name or ""
        match = _TREE_PAGE.fullmatch(name)
        if name == str(window_no) or (match and int(match["number"]) == window_no):
            return node
    return None


def _active_window_if_ready(main_win, project, window_no):
    title = _editor_title(main_win)
    # During activation EBPro briefly shows the window without the project name.
    if not _EDITOR_TITLE.fullmatch(title or ""):
        return None
    current = _window_context(title, main_win=main_win)
    if current["project"] != project:
        raise RuntimeError("操作期间活动工程已变化。")
    return current if current["window_no"] == window_no else None


def _activate_window_row(executor, main_win, project, window_no, node):
    executor._require_no_modal(main_win)
    _same_project(main_win, project)
    _activate_editor(executor, main_win)
    _open_window_node(main_win, node)

    def active():
        executor._require_no_modal(main_win)
        return _active_window_if_ready(main_win, project, window_no)

    if (result := _poll(executor.timeout, active)) is not None:
        return {**result, "ok": True}
    raise RuntimeError(f"切换窗口超时，主窗口标题未确认 {window_no} 号窗口。")


def switch_project_window(executor, window_no: int, *, prefer_native: bool = True) -> dict:
    if type(window_no) is not int or not 0 <= window_no <= 65535:
        raise ValueError("window_no 必须是 0–65535 的整数。")
    with _editor(executor) as (auto, main_win):
        context = _window_context(_editor_title(main_win), main_win=main_win)
        if context["window_no"] == window_no:
            return {**context, "ok": True}
        project = context["project"]
        if prefer_native and _native_or_unavailable(
            executor, main_win, switch_window_native, window_no
        ) is not _UNAVAILABLE:

            def native_active():
                executor._require_no_modal(main_win)
                return _active_window_if_ready(main_win, project, window_no)

            confirmed = _poll(max(executor.timeout, 1.5), native_active)
            if confirmed is not None:
                return {**confirmed, "ok": True, "mode": "native"}
            current = _same_project(main_win, project)
            return {**current, "window_no": window_no, "ok": True, "mode": "native"}
        _activate_editor(executor, main_win)
        node = next((node for number, _, node in _window_nodes(auto, main_win) if number == window_no), None)
        if node is not None:
            return _activate_window_row(executor, main_win, project, window_no, node)
        with _filtered_directory(executor, auto, main_win, project, window_no) as tree:
            node = _poll(executor.timeout, lambda: _find_directory_row(auto, tree, window_no))
            if node is None or not _TREE_PAGE.fullmatch(node.Name or ""):
                raise RuntimeError(f"窗口目录中未找到已创建的 {window_no} 号窗口。")
            return _activate_window_row(executor, main_win, project, window_no, node)


def _window_menu(auto, main_win, action):
    import win32gui
    import win32process

    menus = []

    def find(hwnd, _):
        if (win32gui.IsWindowVisible(hwnd) and win32gui.GetClassName(hwnd) == _QT_DIRECTORY_MENU
                and win32process.GetWindowThreadProcessId(hwnd)[1] == main_win.ProcessId):
            menu = auto.ControlFromHandle(hwnd)
            item = menu.MenuItemControl(Name=action)
            if item.Exists(0.1, 0.05) and item.IsEnabled:
                menus.append((hwnd, item))

    win32gui.EnumWindows(find, None)
    return menus[0] if len(menus) == 1 else None


def _owned_window_settings(auto, main_win):
    import win32con
    import win32gui

    hwnd = get_related_window(main_win.NativeWindowHandle, win32con.GW_ENABLEDPOPUP)
    if (hwnd and hwnd != main_win.NativeWindowHandle and win32gui.IsWindowVisible(hwnd)
            and get_related_window(hwnd, win32con.GW_OWNER) == main_win.NativeWindowHandle
            and win32gui.GetClassName(hwnd) == "#32770" and win32gui.GetWindowText(hwnd) == _WINDOW_SETTINGS):
        return auto.ControlFromHandle(hwnd)
    return None


def _open_new_window_settings(executor, auto, main_win, node):
    return _open_directory_settings(executor, auto, main_win, node, "新增")


def _open_directory_settings(executor, auto, main_win, node, action):
    # Short numeric labels occupy only a small portion of the Qt tree row.
    auto.RightClick(*_checked_point(main_win, node, x_offset=30), waitTime=0.15)
    menu = _poll(executor.timeout, lambda: _window_menu(auto, main_win, action))
    if menu is None:
        raise RuntimeError(f"目标窗口未出现可用的「{action}」菜单。")
    hwnd, item = menu
    try:
        auto.Click(*_checked_point(main_win, item, owner=hwnd), waitTime=0.15)
        dialog = _poll(executor.timeout, lambda: _owned_window_settings(auto, main_win))
        if dialog is None:
            raise RuntimeError("未打开由当前 EasyBuilder Pro 所属的「窗口设置」对话框。")
        return dialog
    except RuntimeError:
        if _window_menu(auto, main_win, action) is not None:
            import win32gui

            if win32gui.GetForegroundWindow() == main_win.NativeWindowHandle:
                auto.SendKeys("{Escape}", waitTime=0.1)
        raise


def _settings_control(executor, dialog, factory, ident):
    control = factory(AutomationId=ident)
    if not control.Exists(executor.timeout, 0.1):
        raise RuntimeError("当前窗口设置与已验证的界面不一致。")
    return control


def _set_window_value(control, value):
    pattern = control.GetValuePattern()
    if not control.IsEnabled or pattern is None:
        raise RuntimeError("当前窗口设置字段不可编辑。")
    pattern.SetValue(value)
    if pattern.Value != value:
        raise RuntimeError("窗口设置字段回读不一致。")


def _confirm_new_window(executor, dialog, window_no, name, width, height, *, apply_extra=None):
    def edit(field):
        return _settings_control(executor, dialog, dialog.EditControl, _WINDOW_FIELDS[field])

    try:
        number = edit("number")
        if number.IsEnabled:
            _set_window_value(number, str(window_no))
        if number.GetValuePattern().Value != str(window_no):
            raise RuntimeError("窗口设置中的编号与请求不一致，已停止新建。")
        for field, value in (("name", name), ("width", width), ("height", height)):
            if value is not None:
                _set_window_value(edit(field), str(value))
        if apply_extra is not None:
            apply_extra()
        ok = _settings_control(executor, dialog, dialog.ButtonControl, "1")
        if not ok.IsEnabled:
            raise RuntimeError("「窗口设置」的确定按钮不可用。")
    except Exception:
        cancel = dialog.ButtonControl(AutomationId="2")
        if cancel.Exists(0.2, 0.05) and cancel.IsEnabled:
            cancel.Click(waitTime=0.15)
        raise
    ok.Click(waitTime=0.15)
    if not dialog.Disappears(executor.timeout, 0.05):
        raise RuntimeError("确认后「窗口设置」未关闭，请检查 EasyBuilder Pro 的输入校验提示。")


def _validated_window_changes(window_no, *, name=None, background_color=None,
                              width=None, height=None, start_x=None, start_y=None, underlay_windows=None):
    fields = {}
    if name is not None:
        if (not isinstance(name, str)
                or any(unicodedata.category(ch) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for ch in name)
                or not 1 <= len(name.strip()) <= 64):
            raise ValueError("name 必须是 1–64 字符的非空单行字符串，不能含控制字符。")
        fields["name"] = name.strip()
    if background_color is not None:
        if not isinstance(background_color, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", background_color):
            raise ValueError("background_color 必须是 #RRGGBB 格式的颜色。")
        fields["background_color"] = background_color.upper()
    for field, value in (("width", width), ("height", height)):
        if value is not None:
            if type(value) is not int or not 16 <= value <= 4096:
                raise ValueError(f"{field} 必须是 16–4096 的整数。")
            fields[field] = value
    for field, value in (("start_x", start_x), ("start_y", start_y)):
        if value is not None:
            if type(value) is not int or not 0 <= value < 4096:
                raise ValueError(f"{field} 必须是 0–4095 的整数，具体上限取决于工程机型。")
            fields[field] = value
    if underlay_windows is not None:
        if (not isinstance(underlay_windows, list) or len(underlay_windows) > 3
                or any(type(number) is not int or not 3 <= number <= 1999 for number in underlay_windows)):
            raise ValueError("underlay_windows 须为包含最多 3 个 3–1999 号窗口编号的列表。")
        if len(set(underlay_windows)) != len(underlay_windows) or window_no in underlay_windows:
            raise ValueError("底层窗口不能重复，也不能引用当前窗口。")
        fields["underlay_windows"] = list(underlay_windows)
    return fields


def _property_window_no(window_no):
    if window_no is not None and (type(window_no) is not int or not 3 <= window_no <= 1999):
        raise ValueError("window_no 必须是 3–1999 的整数。")


def _wait_button(executor, dialog, ident):
    button = _settings_control(executor, dialog, dialog.ButtonControl, ident)
    invoke = button.GetInvokePattern()
    if not button.IsEnabled or invoke is None:
        raise RuntimeError("窗口设置的确认或取消操作不可用。")
    invoke.Invoke()
    if not dialog.Disappears(executor.timeout, 0.05):
        raise RuntimeError("窗口设置对话框未关闭，请检查 EasyBuilder Pro 的提示。")


def _owned_colors(auto, settings):
    import win32con
    import win32gui

    owner = settings.NativeWindowHandle
    hwnd = get_related_window(owner, win32con.GW_ENABLEDPOPUP)
    if (hwnd and hwnd != owner and win32gui.IsWindowVisible(hwnd)
            and get_related_window(hwnd, win32con.GW_OWNER) == owner
            and win32gui.GetClassName(hwnd) == "#32770" and win32gui.GetWindowText(hwnd) == "Colors"):
        return auto.ControlFromHandle(hwnd)
    return None


def _edit_value(control):
    pattern = control.GetValuePattern()
    if pattern is None:
        raise RuntimeError("窗口设置字段不可读取。")
    return pattern.Value


def _color_swatch(executor, settings, label_id):
    label = _settings_control(executor, settings, settings.TextControl, label_id).BoundingRectangle
    # The picker gets a different ID in each dialog. Its Qt child is the
    # only picker on the same row, immediately to the right of this label.
    peers = []
    for control in settings.GetChildren():
        if control.ControlTypeName != "TextControl" or control.IsOffscreen:
            continue
        rect = control.BoundingRectangle
        if rect.left >= label.right and rect.top <= label.ycenter() < rect.bottom:
            pane = control.PaneControl(ClassName="Qt5QWindowIcon", searchDepth=1)
            if pane.Exists(0, 0):
                peers.append(pane)
    if len(peers) != 1:
        raise RuntimeError("未能唯一定位颜色选择器。")
    return peers[0]


def _color_fields(executor, auto, main_win, settings, desired=None):
    swatch = _color_swatch(executor, settings, _BACKGROUND_LABEL)
    return _picker_color(executor, auto, main_win, settings, swatch, desired)


def _picker_color(executor, auto, main_win, settings, swatch, desired):
    auto.Click(*_checked_point(main_win, swatch, owner=settings.NativeWindowHandle), waitTime=0.10)
    menu = _poll(executor.timeout, lambda: _window_menu(auto, main_win, "更多颜色..."))
    if menu is None:
        raise RuntimeError("未找到颜色选择器。")
    hwnd, item = menu
    auto.Click(*_checked_point(main_win, item, owner=hwnd, parent=settings.NativeWindowHandle), waitTime=0.10)
    colors = _poll(executor.timeout, lambda: _owned_colors(auto, settings))
    if colors is None:
        raise RuntimeError("未找到所属窗口的颜色详细设置。")
    try:
        tabs = _settings_control(executor, colors, colors.TabControl, "12320")
        tab = tabs.TabItemControl(Name="Custom")
        if not tab.Exists(executor.timeout, 0.05):
            raise RuntimeError("未找到颜色的自定义设置。")
        if not tab.GetSelectionItemPattern().IsSelected:
            auto.Click(*_checked_point(main_win, tab, owner=colors.NativeWindowHandle), waitTime=0.10)
        channels = [_settings_control(executor, colors, colors.EditControl, ident) for ident in _COLOR_CHANNELS]
        if desired is not None:
            for control, value in zip(channels, bytes.fromhex(desired[1:])):
                _set_window_value(control, str(value))
        try:
            rgb = [int(_edit_value(control)) for control in channels]
            color = "#" + bytes(rgb).hex().upper()
        except (TypeError, ValueError) as exc:
            raise RuntimeError("无法读取颜色。") from exc
        if desired is not None and color != desired:
            raise RuntimeError("颜色回读与请求不一致。")
    except Exception:
        _wait_button(executor, colors, "2")
        raise
    _wait_button(executor, colors, "1" if desired is not None else "2")
    return color


def _underlay_number(label):
    if label == "无":
        return None
    if isinstance(label, str) and (match := _UNDERLAY_ITEM.match(label)):
        return int(match[1])
    raise RuntimeError("无法识别底层窗口的选中值。")


def _choose_underlay(executor, auto, main_win, settings, combo, number):
    if _underlay_number(_edit_value(combo)) == number:
        return
    if not combo.IsEnabled:
        raise ValueError("当前窗口不支持修改底层窗口。")
    expand = combo.GetExpandCollapsePattern()
    expand.Expand()
    try:
        listing = combo.ListControl(ClassName="ComboLBox")
        if not listing.Exists(executor.timeout, 0.05):
            raise RuntimeError("未找到可用的底层窗口列表。")
        item = (listing.ListItemControl(Name="无") if number is None
                else listing.ListItemControl(RegexName=rf"^{number}\.\s"))
        if not item.Exists(0.3, 0.05):
            if number == 4:
                raise ValueError("4 号公共窗口在当前工程中单独管理，不能在这里选作底层窗口。")
            raise ValueError(f"当前工程无法选择 {number} 号底层窗口。")
        if item.IsOffscreen:
            scroll = item.GetScrollItemPattern()
            if scroll is None:
                raise RuntimeError("无法滚动到底层窗口选项。")
            scroll.ScrollIntoView()
        # A real click commits the list selection. SelectionItem.Select alone
        # changed the displayed value but did not persist it in the editor.
        point = _checked_point(main_win, item, owner=listing.NativeWindowHandle,
                               parent=settings.NativeWindowHandle)
        auto.Click(*point, waitTime=0.08)
        if _underlay_number(_edit_value(combo)) != number:
            raise RuntimeError("底层窗口选中值与请求不一致。")
    finally:
        if expand.ExpandCollapseState == 1:
            expand.Collapse()


def _window_edits(executor, settings, window_no):
    edits = {field: _settings_control(executor, settings, settings.EditControl, ident)
             for field, ident in _WINDOW_FIELDS.items()}
    if _edit_value(edits.pop("number")) != str(window_no):
        raise RuntimeError("窗口设置中的编号与请求不一致，已停止操作。")
    for field, ident in _POPUP_FIELDS.items():
        control = settings.EditControl(AutomationId=ident)
        if control.Exists(0.1, 0.05):
            edits[field] = control
        elif window_no >= 10:
            raise RuntimeError("当前窗口缺少预期的起始位置设置。")
    combos = [settings.ComboBoxControl(AutomationId=ident) for ident in _UNDERLAY_IDS]
    combos = [combo for combo in combos if combo.Exists(0.1, 0.05)]
    if len(combos) != 3 and (combos or window_no >= 10):
        raise RuntimeError("当前窗口的底层设置与预期不一致。")
    return edits, combos


def _read_window_settings(executor, auto, main_win, settings, window_no, edits, combos):
    result = {"window_no": window_no, "name": _edit_value(edits["name"]).strip()}
    try:
        for field in ("width", "height", *_POPUP_FIELDS):
            result[field] = int(_edit_value(edits[field])) if field in edits else None
    except (TypeError, ValueError) as exc:
        raise RuntimeError("无法读取窗口尺寸或起始位置。") from exc
    result["underlay_windows"] = [number for combo in combos
                                  if (number := _underlay_number(_edit_value(combo))) is not None]
    result["background_color"] = _color_fields(executor, auto, main_win, settings)
    return result


def _apply_window_settings(executor, auto, main_win, settings, edits, combos, changes):
    for field in changes:
        if field in _POPUP_FIELDS and field not in edits:
            raise ValueError("当前窗口不支持设置弹窗起始位置。")
    if "underlay_windows" in changes:
        requested = changes["underlay_windows"]
        if not combos and requested:
            raise ValueError("当前窗口不支持设置底层窗口。")
        selected = [_underlay_number(_edit_value(combo)) for combo in combos]
        desired = requested + [None] * (len(combos) - len(requested))
        if selected != desired:
            # Clear changed slots first so moving a window between layers
            # does not temporarily select it twice.
            for combo, old, new in zip(combos, selected, desired):
                if old is not None and old != new:
                    _choose_underlay(executor, auto, main_win, settings, combo, None)
            for combo, number in zip(combos, desired):
                _choose_underlay(executor, auto, main_win, settings, combo, number)
    for field, value in changes.items():
        if field in edits:
            _set_window_value(edits[field], str(value))
    if "background_color" in changes:
        _color_fields(executor, auto, main_win, settings, changes["background_color"])
        fill = settings.CheckBoxControl(AutomationId=_BACKGROUND_FILL)
        if fill.Exists(0.1, 0.05) and fill.IsEnabled:
            toggle = fill.GetTogglePattern()
            if toggle.ToggleState == 0:
                toggle.Toggle()
            if toggle.ToggleState != 1:
                raise RuntimeError("页面背景填充未生效。")


@contextmanager
def _existing_window_settings(executor, auto, main_win, project, window_no):
    _activate_editor(executor, main_win)
    tree, _ = _window_directory(main_win, executor.timeout)
    node = _find_directory_row(auto, tree, window_no)
    visible = node is not None and _TREE_PAGE.fullmatch(node.Name or "")
    with (nullcontext(tree) if visible else _filtered_directory(executor, auto, main_win, project, window_no)) as tree:
        if not visible:
            node = _poll(executor.timeout, lambda: _find_directory_row(auto, tree, window_no))
        if node is None or not _TREE_PAGE.fullmatch(node.Name or ""):
            raise ValueError(f"未找到已创建的 {window_no} 号窗口。")
        _same_project(main_win, project)
        executor._require_no_modal(main_win)
        yield _open_directory_settings(executor, auto, main_win, node, "设置...")


def _read_project_window_settings(executor, auto, main_win, project, window_no):
    with _existing_window_settings(executor, auto, main_win, project, window_no) as dialog:
        try:
            edits, combos = _window_edits(executor, dialog, window_no)
            return _read_window_settings(executor, auto, main_win, dialog, window_no, edits, combos)
        finally:
            _wait_button(executor, dialog, "2")


def get_window_properties(executor, window_no: int | None = None) -> dict:
    """Read the specified or active page's settings without changing them."""
    _property_window_no(window_no)
    with _editor(executor) as (auto, main_win):
        context = _window_context(_editor_title(main_win), require_page=window_no is None, main_win=main_win, executor=executor)
        target = window_no if window_no is not None else context["window_no"]
        result = _native_or_unavailable(executor, main_win, get_window_properties_native, target)
        if result is not _UNAVAILABLE:
            _same_project(main_win, context["project"])
            return result
        return _read_project_window_settings(executor, auto, main_win, context["project"], target)


def _verify_window_properties(actual, expected):
    differences = [field for field, value in expected.items() if actual[field] != value]
    if differences:
        raise RuntimeError(f"窗口设置已提交，但下列字段回读不一致：{', '.join(differences)}。")
    return actual


def update_window_properties(
    executor, window_no: int | None = None, *, name=None, background_color=None, width=None,
    height=None, start_x=None, start_y=None, underlay_windows=None,
) -> dict:
    """Change only the supplied settings and reopen the dialog to verify persisted values."""
    _property_window_no(window_no)
    changes = _validated_window_changes(window_no, name=name, background_color=background_color,
                                        width=width, height=height, start_x=start_x, start_y=start_y,
                                        underlay_windows=underlay_windows)
    if not changes:
        return get_window_properties(executor, window_no)
    with _editor(executor) as (auto, main_win):
        context = _window_context(_editor_title(main_win), require_page=window_no is None, main_win=main_win, executor=executor)
        target = window_no if window_no is not None else context["window_no"]
        if target in changes.get("underlay_windows", []):
            raise ValueError("底层窗口不能引用当前窗口。")
        project = context["project"]
        result = _native_or_unavailable(executor, main_win, update_window_properties_native, target, **changes)
        if result is not _UNAVAILABLE:
            _same_project(main_win, project)
            return _verify_window_properties(result, changes)
        with _existing_window_settings(executor, auto, main_win, project, target) as dialog:
            try:
                edits, combos = _window_edits(executor, dialog, target)
                before = _read_window_settings(executor, auto, main_win, dialog, target, edits, combos)
                unchanged = all(before[field] == value for field, value in changes.items())
                if unchanged and "background_color" in changes:
                    fill = dialog.CheckBoxControl(AutomationId=_BACKGROUND_FILL)
                    unchanged = (not fill.Exists(0.1, 0.05) or not fill.IsEnabled
                                 or fill.GetTogglePattern().ToggleState == 1)
                if not unchanged:
                    _apply_window_settings(executor, auto, main_win, dialog, edits, combos, changes)
            except Exception:
                _wait_button(executor, dialog, "2")
                raise
            if unchanged:
                _wait_button(executor, dialog, "2")
                return before
            _wait_button(executor, dialog, "1")
        actual = _read_project_window_settings(executor, auto, main_win, project, target)
        return _verify_window_properties(actual, {**before, **changes})


def create_project_window(
    executor, window_no: int, *, name: str | None = None, width: int | None = None,
    height: int | None = None, background_color: str | None = None, start_x: int | None = None,
    start_y: int | None = None, underlay_windows: list[int] | None = None,
) -> dict:
    """Create an unused native editor window and verify it is the active page."""
    if type(window_no) is not int or not 10 <= window_no <= 1999:
        raise ValueError("window_no 必须是 10–1999 的整数，3–9 为系统预留窗口。")
    changes = _validated_window_changes(window_no, name=name, width=width, height=height,
                                        background_color=background_color, start_x=start_x, start_y=start_y,
                                        underlay_windows=underlay_windows)
    name = changes.get("name")
    extras = changes.keys() - {"name", "width", "height"}

    with _editor(executor) as (auto, main_win):
        project = _window_context(_editor_title(main_win), main_win=main_win)["project"]
        result = _native_or_unavailable(executor, main_win, create_window_native, window_no, **changes)
        if result is not _UNAVAILABLE:
            _verify_window_properties(result, changes)
            return _created_window(executor, auto, main_win, project, window_no, name, "native")
        _activate_editor(executor, main_win)
        with _filtered_directory(executor, auto, main_win, project, window_no) as tree:
            def find():
                return _find_directory_row(auto, tree, window_no)

            node = _poll(executor.timeout, find)
            if node is None:
                raise RuntimeError(f"目录树中找不到 {window_no} 号槽位。")
            if _TREE_PAGE.fullmatch(node.Name or ""):
                raise ValueError(f"{window_no} 号窗口已存在。")

            executor._require_no_modal(main_win)
            _same_project(main_win, project)
            dialog = _open_new_window_settings(executor, auto, main_win, node)
            def apply_extra():
                edits, combos = _window_edits(executor, dialog, window_no)
                _apply_window_settings(executor, auto, main_win, dialog, edits, combos,
                                       {field: changes[field] for field in extras})

            _confirm_new_window(executor, dialog, window_no, name, width, height,
                                apply_extra=apply_extra if extras else None)
            executor._require_no_modal(main_win)
            current = _created_window(executor, auto, main_win, project, window_no, name, "editor", tree)
            if not current["ok"]:
                return current
        if extras:
            actual = _read_project_window_settings(executor, auto, main_win, project, window_no)
            _verify_window_properties(actual, changes)
        return {**current, "ok": True}
