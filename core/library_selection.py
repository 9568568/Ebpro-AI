"""Place an unprofiled library selection using the editor's own move operation."""
from collections import Counter

from . import ebpro_canvas_reader as reader
from .public_messages import public_text
from .canvas_drop import _active_view, _canvas_coordinates
from .clipboard_sniffer import ensure_editor_paste_cache, windows_clipboard, write_clipboard_payloads


def _same_view(view, active):
    return active is not None and all(active[k] == view[k] for k in ("root", "hwnd", "project", "window_no"))


def _canvas_target(executor, main, view):
    import uiautomation as auto
    import win32gui

    executor._require_no_modal(main)
    active = _active_view(main)
    if not _same_view(view, active) or win32gui.GetForegroundWindow() != view["root"]:
        raise RuntimeError("活动画布已变化，请核对收藏的放置位置。")
    return auto.ControlFromHandle(view["hwnd"])


def _copy_selection(executor, main, view):
    import win32clipboard
    import win32process

    target = _canvas_target(executor, main, view)
    previous = executor._clipboard_sequence()
    target.SendKeys("{Ctrl}c", waitTime=.12)
    sequence = reader._poll(executor.timeout, lambda: (
        current if (current := executor._clipboard_sequence()) != previous else None))
    if sequence is None:
        raise RuntimeError("未能回读刚粘贴的选区，请核对当前画布。")
    owner = win32clipboard.GetClipboardOwner()
    if not owner or win32process.GetWindowThreadProcessId(owner)[1] != main.ProcessId:
        raise RuntimeError("未能核对编辑器选区，请核对当前画布。")
    archives = [raw for _, name, raw in reader.capture_custom_formats() if name == "EBClipboardObject"]
    if len(archives) != 1 or executor._clipboard_sequence() != sequence or not _same_view(view, _active_view(main)):
        raise RuntimeError("选区或活动画布已变化，请核对已粘贴的控件。")
    return archives[0]


def _move(executor, main, view, dx, dy):
    for delta, negative, positive in ((dx, "Left", "Right"), (dy, "Up", "Down")):
        key = negative if delta < 0 else positive
        for index in range(0, abs(delta), 32):
            target = _canvas_target(executor, main, view)
            # Real keystrokes pass through the editor's accelerator table.
            amount = min(abs(delta) - index, 32)
            target.SendKeys(f"{{{key} {amount}}}", interval=.004, waitTime=.01)


def _geometry(snapshot):
    return Counter((w["type_id"], w["x"], w["y"], w["width"], w["height"])
                   for w in snapshot["widgets"])


def _shifted(geometry, dx, dy):
    return Counter({(kind, x + dx, y + dy, w, h): n for (kind, x, y, w, h), n in geometry.items()})


def _ready_geometry(geometry):
    return all(all(type(value) is int for value in key) for key in geometry)


def _archive_parts(data, count):
    # The device list ahead of the object declarations varies between projects.
    offsets = [pos for marker in (reader._PART_CLASS, reader._DRAW_CLASS)
               if (pos := data.find(marker, 0x2A)) >= 0]
    if offsets:
        start = min(offsets) - 2
        if count > 0 and int.from_bytes(data[start:start+2], "little") == count:
            return memoryview(data)[start:]
    return None


def _bounds(geometry):
    return dict(left=min(x for _,x,_,_,_ in geometry), top=min(y for _,_,y,_,_ in geometry),
                right=max(x+w-1 for _,x,_,w,_ in geometry), bottom=max(y+h-1 for _,_,y,_,h in geometry))


def _contains(key, point):
    _, x, y, w, h = key
    return x <= point[0] < x + w and y <= point[1] < y + h


def _selection_gesture(old, added):
    """Choose a blank-start marquee or individual clicks, before sending any input."""
    if old & added:
        raise RuntimeError("已粘贴收藏，新旧控件在同一位置重合，请在编辑器中核对选区。")
    keys = list(added)
    left, top = min(k[1] for k in keys), min(k[2] for k in keys)
    right, bottom = max(k[1] + k[3] - 1 for k in keys), max(k[2] + k[4] - 1 for k in keys)
    # Use a box only when the entire area is clear of old controls. A drag
    # started on an existing background could move that background instead.
    first, last = (left - 3, top - 3), (right + 3, bottom + 3)
    def center(key):
        _, x, y, w, h = key
        return x + w//2, y + h//2
    if len(keys) < added.total() or any(_contains(other, center(key)) for key in keys for other in keys if other != key):
        if min(first) >= 0 and not any(x <= last[0] and x+w > first[0] and y <= last[1] and y+h > first[1]
                                       for _, x, y, w, h in old):
            return "box", [first, last]
    if any(n != 1 for n in added.values()):
        raise RuntimeError("已粘贴收藏，重叠控件的选区需在编辑器中核对。")
    points = []
    for key in keys:
        _, x, y, w, h = key
        # Prefer the center; for a plate beneath a smaller part, consider its corners too.
        candidates = [center(key), (x+min(2,w-1),y+min(2,h-1)),
                      (x+max(0,w-3),y+min(2,h-1)), (x+min(2,w-1),y+max(0,h-3)),
                      (x+max(0,w-3),y+max(0,h-3))]
        points.append(min(candidates, key=lambda p: sum(_contains(k,p) for k in keys if k != key)))
    return "click", points


def _select_added(executor, main, view, old, added):
    import uiautomation as auto
    import win32con
    import win32gui

    gesture, coordinates = _selection_gesture(old, added)
    target = _canvas_target(executor, main, view)
    target.SendKeys("{Escape}", waitTime=.05)
    projection_view = dict(view)
    center = tuple((view[a]+view[b])//2 for a,b in (("left","right"),("top","bottom")))
    _canvas_coordinates(auto, main, projection_view, *center, 1, 1)
    if not (projection := projection_view.get("_projection")):
        raise RuntimeError("已粘贴收藏，无法核对可见画布中的选区位置。")
    origin, scale, _ = projection
    screen = []
    for index, (x, y) in enumerate(coordinates):
        point = (round(view["left"] + origin[0] + scale*x), round(view["top"] + origin[1] + scale*y))
        for _ in range(3):
            if win32gui.WindowFromPoint(point) != view["hwnd"]:
                break
            observed = _canvas_coordinates(auto, main, projection_view, *point, 1, 1)
            if observed == (x, y):
                screen.append(point)
                break
            if observed is None:
                break
            # At fractional zoom, the nearest screen pixel can belong to the adjacent canvas cell.
            point = (point[0] + round((x - observed[0])*scale), point[1] + round((y - observed[1])*scale))
        if len(screen) <= index:
            raise RuntimeError("已粘贴收藏，待选控件超出可见画布或被遮挡。")
    if gesture == "box":
        _canvas_target(executor, main, view)
        if any(win32gui.WindowFromPoint(point) != view["hwnd"] for point in screen):
            raise RuntimeError("待选控件已被其他窗口遮挡，请核对当前画布。")
        auto.DragDrop(*screen[0], *screen[1], waitTime=.12)
        return
    for index, point in enumerate(screen):
        _canvas_target(executor, main, view)
        if win32gui.WindowFromPoint(point) != view["hwnd"]:
            raise RuntimeError("待选控件已被其他窗口遮挡，请核对当前画布。")
        if index:
            auto.PressKey(win32con.VK_CONTROL, waitTime=0)
        try:
            auto.Click(*point, waitTime=.08)
        finally:
            if index:
                auto.ReleaseKey(win32con.VK_CONTROL, waitTime=0)


def _added_widgets(executor, before, count):
    if before is None:
        return None
    def additions():
        after = executor._paste_snapshot()
        if after is None:
            return None
        if (after["scope"], after["window_no"]) != (before["scope"], before["window_no"]):
            raise RuntimeError("活动画布已变化，请核对已粘贴的控件。")
        old, current = _geometry(before), _geometry(after)
        delta = current - old
        if not old - current and delta.total() == count:
            return delta
        return None
    added = reader._poll(executor.timeout, additions)
    if added is None:
        raise RuntimeError("新增控件数量无法核对，请检查当前画布。")
    return added


def place_selection(executor, main, records, x, y, window_no):
    """Paste full original formats once, then move only the freshly pasted selection."""
    if window_no is not None:
        reader.switch_project_window(executor, window_no, prefer_native=False)
    executor._activate(main)
    view = _active_view(main)
    if not view or window_no is not None and window_no != view["window_no"]:
        raise RuntimeError("无法核对收藏的目标窗口。")
    data = dict(records)["EBClipboardObject"]
    source = reader.parse_clipboard_objects(data)
    rect = source["envelope"]
    dx, dy = x - rect["left"], y - rect["top"]
    if rect["right"] + dx > 65535 or rect["bottom"] + dy > 65535:
        raise ValueError("收藏移到目标位置后超出坐标范围。")
    before = executor._paste_snapshot()
    if before is not None and before["window_no"] != view["window_no"]:
        raise RuntimeError("活动画布与目标窗口不一致。")
    original = _geometry(before) if before is not None else None
    source_geometry = _geometry(source)
    tree_before = None
    if original and (dx or dy or not _ready_geometry(source_geometry)):
        if _ready_geometry(source_geometry):
            try:
                _selection_gesture(original, source_geometry)
                needs_tree = False
            except RuntimeError:
                needs_tree = True
        else:
            needs_tree = any(rect["left"] <= px and px+w-1 <= rect["right"] and
                             rect["top"] <= py and py+h-1 <= rect["bottom"] for _,px,py,w,h in original)
        if needs_tree:
            from . import library_tree_selection as tree
            tree_before = tree.snapshot(executor, main, view, original.total())
    _canvas_target(executor, main, view).SendKeys("{Escape}", waitTime=.1)
    ensure_editor_paste_cache(main.ProcessId)
    clipboard = windows_clipboard()
    write_clipboard_payloads([(clipboard.RegisterClipboardFormat(name), raw) for name, raw in records])
    _canvas_target(executor, main, view).SendKeys("{Ctrl}v", waitTime=.15)
    executor.paste_index += 1
    receipt = dict(ok=True, count=source["count"], translated=True, mode="clipboard", x=x, y=y,
                   before_count=original.total() if original is not None else None, after_count=None,
                   actual_bounds=None, paste_index=executor.paste_index, warnings=[])
    try:
        result = _finish_selection(executor, main, view, before, original, source_geometry, tree_before,
                                 source, rect, data, x, y, dx, dy, receipt)
        result.pop("stage", None)
        return result
    except Exception as exc:
        # Ctrl+V already returned. A second paste would risk duplicating the block.
        confirmed = receipt.get("pasted", False)
        receipt["actual_bounds"] = None
        try:
            final = executor._paste_snapshot()
            if (before is not None and final is not None and
                    (before["scope"], before["window_no"]) == (final["scope"], final["window_no"])):
                current = _geometry(final)
                receipt["after_count"] = current.total()
                delta = current - original
                if not original - current and delta.total() == source["count"]:
                    confirmed = True
                    if _ready_geometry(delta):
                        receipt["actual_bounds"] = _bounds(delta)
        except (OSError, RuntimeError, ValueError):
            pass
        return {**receipt, "ok": False, "pasted": confirmed, "sent_count": source["count"],
                "count": source["count"] if confirmed else 0, "confirmed_count": source["count"] if confirmed else 0,
                "state": "pasted_pending_position" if confirmed else "paste_unconfirmed",
                "stage": receipt.get("stage", "paste_verification"), "paste_index": executor.paste_index,
                "message": ("已粘贴，位置待确认，请先核对画布勿重复粘贴。" if confirmed else
                            "粘贴已发送，结果待确认，请先核对画布勿重复粘贴。"),
                "detail": public_text(exc)}


def _finish_selection(executor, main, view, before, original, source_geometry, tree_before,
                      source, rect, data, x, y, dx, dy, receipt):
    executor._require_no_modal(main)
    added = _added_widgets(executor, before, source["count"])
    if added is not None:
        receipt.update(pasted=True, after_count=original.total() + added.total(), stage="selection")
        if _ready_geometry(added):
            receipt["actual_bounds"] = _bounds(added)
        # A complete receipt at the requested coordinates needs no selection or movement.
        if _ready_geometry(source_geometry) and added == _shifted(source_geometry, dx, dy):
            return receipt
        if tree_before is not None:
            bounds = _bounds(added)
            offset_x, offset_y = bounds["left"] - rect["left"], bounds["top"] - rect["top"]
            if (bounds["right"] - rect["right"] != offset_x or bounds["bottom"] - rect["bottom"] != offset_y
                    or _ready_geometry(source_geometry) and _shifted(source_geometry, offset_x, offset_y) != added):
                raise RuntimeError("新增控件的布局与母版不一致，请核对画布。")
            dx, dy = x - bounds["left"], y - bounds["top"]
            receipt["stage"] = "move"
            from . import library_tree_selection as tree
            tree.move_new(executor, main, view, tree_before, added, dx, dy)
            receipt["stage"] = "position_verification"
            _verify_final(executor, before, original, added, dx, dy)
            receipt["actual_bounds"] = _bounds(_shifted(added, dx, dy))
            receipt["paste_index"] = executor.paste_index
            return receipt
        elif original:
            _select_added(executor, main, view, original, added)
        else:
            _canvas_target(executor, main, view).SendKeys("{Ctrl}a", waitTime=.1)
    selected = _copy_selection(executor, main, view)
    picked = reader.parse_clipboard_objects(selected)
    # Some editor objects refresh display data on every copy. In that case
    # independently match all selected objects to the newly inserted geometry.
    bounds = picked["envelope"]
    offset_x, offset_y = bounds["left"] - rect["left"], bounds["top"] - rect["top"]
    parts = _archive_parts(data, source["count"])
    same_objects = (parts is not None and (offset_x, offset_y) == (0, 0)
                    and parts == _archive_parts(selected, picked["count"]))
    if added is not None and _ready_geometry(source_geometry):
        same_objects = _shifted(source_geometry, offset_x, offset_y) == _geometry(picked) == added
    if (picked["source_window"] != view["window_no"] or picked["count"] != source["count"] or
            bounds["right"] - rect["right"] != offset_x or bounds["bottom"] - rect["bottom"] != offset_y
            or not same_objects):
        raise RuntimeError("已发送收藏，未核实新选区与母版一致，请核对当前画布。")
    receipt.update(pasted=True, actual_bounds=bounds)
    dx, dy = x - bounds["left"], y - bounds["top"]
    if dx or dy:
        receipt["stage"] = "move"
        _move(executor, main, view, dx, dy)
        receipt["stage"] = "position_verification"
        moved = reader.parse_clipboard_objects(_copy_selection(executor, main, view))
        expected = dict(left=x, top=y, right=bounds["right"]+dx, bottom=bounds["bottom"]+dy)
        if (moved["source_window"] != view["window_no"] or moved["count"] != picked["count"] or
                moved["envelope"] != expected):
            raise RuntimeError("已粘贴收藏，选区的位置或尺寸与目标不一致，请核对当前画布。")
        receipt["actual_bounds"] = expected
        if added is not None:
            _verify_final(executor, before, original, added, dx, dy)
    receipt["paste_index"] = executor.paste_index
    return receipt


def _verify_final(executor, before, original, added, dx, dy):
    final = executor._paste_snapshot()
    if (final is None or (final["scope"], final["window_no"]) != (before["scope"], before["window_no"])
            or _geometry(final) != original + _shifted(added, dx, dy)):
        raise RuntimeError("收藏中的控件位置未完全对应，请核对当前画布。")
