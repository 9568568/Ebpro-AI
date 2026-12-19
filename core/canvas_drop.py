"""Map a screen drop to the current HMI page and place its native controls."""
from __future__ import annotations

from copy import deepcopy
import re
import os
from time import monotonic

from .asset_themes import DEFAULT_THEME
from .ebpro_canvas_reader import _editor, _editor_title, _window_context, switch_project_window
from .ebpro_executor import serialized


def _active_view(main_win):
    import win32con
    import win32gui

    root = main_win.NativeWindowHandle
    if win32gui.IsIconic(root):
        return None
    context = _window_context(_editor_title(main_win), main_win=main_win)
    if context["window_no"] is None:
        return None
    mdi = win32gui.FindWindowEx(root, 0, "MDIClient", None)
    if not mdi:
        return None
    # WM_MDIGETACTIVE returns the actual MDI child even when several pages are visible.
    _, active = win32gui.SendMessageTimeout(mdi, 0x0229, 0, 0, win32con.SMTO_ABORTIFHUNG, 250)
    if not active:
        return None
    title = win32gui.GetWindowText(active).strip()
    views = []

    def collect(hwnd, _):
        if (win32gui.GetClassName(hwnd) == "AfxFrameOrView140u"
                and win32gui.GetWindowText(hwnd).strip() == title and win32gui.IsWindowVisible(hwnd)):
            views.append(hwnd)

    win32gui.EnumChildWindows(active, collect, None)
    if len(views) != 1:
        return None
    hwnd = views[0]
    _, _, width, height = win32gui.GetClientRect(hwnd)
    left, top = win32gui.ClientToScreen(hwnd, (0, 0))
    if width <= 0 or height <= 0:
        return None
    return {**context, "root": root, "hwnd": hwnd, "left": left, "top": top,
            "right": left + width, "bottom": top + height}


def locate_ebpro_canvas_rect(executor) -> dict | None:
    try:
        with _editor(executor) as (_, main_win):
            view = _active_view(main_win)
    except RuntimeError:
        return None
    return {key: view[key] for key in ("left", "top", "right", "bottom")} if view else None


def _editor_under_pointer(x, y):
    import win32con
    import win32gui

    hit = win32gui.WindowFromPoint((x, y))
    root = win32gui.GetAncestor(hit, win32con.GA_ROOT) if hit else 0
    return root if root and win32gui.GetClassName(root) == "EasyBuilderPro" else None


def _session_view(executor, main_win):
    import win32con
    import win32gui
    cached = getattr(executor, '_drop_snapshot', None)
    if cached and monotonic() - cached[0] < 2:
        view = dict(cached[1])
        root, hwnd = view['root'], view['hwnd']
        if root == main_win.NativeWindowHandle and win32gui.IsWindow(hwnd) and not win32gui.IsIconic(root):
            mdi = win32gui.FindWindowEx(root, 0, 'MDIClient', None)
            _, active = win32gui.SendMessageTimeout(mdi, 0x0229, 0, 0, win32con.SMTO_ABORTIFHUNG, 50) if mdi else (0, 0)
            _, _, width, height = win32gui.GetClientRect(hwnd)
            left, top = win32gui.ClientToScreen(hwnd, (0, 0))
            if (active and win32gui.IsChild(active, hwnd) and win32gui.IsWindowVisible(hwnd)
                    and (left, top, left + width, top + height) == tuple(view[k] for k in ('left','top','right','bottom'))):
                return view
    return _active_view(main_win)


def _read_status_snapshot(auto, main_win, root):
    import win32gui
    from uiautomation.uiautomation import _AutomationClient

    status = None
    child = win32gui.FindWindowEx(root, 0, None, None)
    while child:
        if win32gui.GetClassName(child).startswith("EBRibbonStatusBar:") and win32gui.IsWindowVisible(child):
            status = child
            break
        child = win32gui.FindWindowEx(root, child, None, None)

    uia = _AutomationClient.instance().IUIAutomation
    if status:
        host = win32gui.FindWindowEx(status, 0, "Qt5QWindowIcon", None) or status
        element = uia.ElementFromHandle(host)
    else:
        control = main_win.StatusBarControl(searchDepth=6)
        if not control.Exists(0.18, 0.05):
            return None
        element = control.Element
    request = uia.CreateCacheRequest()
    request.AddProperty(auto.PropertyId.NameProperty)
    condition = uia.CreatePropertyCondition(auto.PropertyId.ControlTypeProperty, auto.ControlType.TextControl)

    def snapshot():
        # Qt exposes these labels as virtual children of a single HWND.
        # Fetch their names as one snapshot so a sample cannot mix old and new axes.
        cached = element.FindAllBuildCache(4, condition, request)  # TreeScope_Descendants
        coordinates, zoom, size = {}, 0, None
        for index in range(cached.Length):
            label = cached.GetElement(index).CachedName or ""
            if match := re.fullmatch(r"\s*([XY])\s*=\s*(-?\d+)\s*", label):
                coordinates[match[1]] = int(match[2])
            elif match := re.fullmatch(r"(\d+)\s*%", label):
                zoom = int(match[1]) / 100
            elif match := re.search(r"\((\d+)\s*[x×]\s*(\d+)\)\s*$", label):
                size = int(match[1]), int(match[2])
        if len(coordinates) == 2 and zoom > 0 and size and min(size) > 0:
            return (coordinates["X"], coordinates["Y"]), zoom, size
        return None

    return snapshot


def _canvas_coordinates(auto, main_win, view, screen_x, screen_y, item_width, item_height):
    import win32con
    import win32gui
    from comtypes import COMError

    if not (view["left"] <= screen_x < view["right"] and view["top"] <= screen_y < view["bottom"]):
        return None
    hit = win32gui.WindowFromPoint((screen_x, screen_y))
    hwnd = view["hwnd"]
    if not view.get('_prewarm') and (not hit or (hit != hwnd and not win32gui.IsChild(hwnd, hit))):
        return None
    span = view["right"] - view["left"], view["bottom"] - view["top"]
    if min(span) < 20:
        return None
    local = screen_x - view["left"], screen_y - view["top"]

    try:
        snapshot = _read_status_snapshot(auto, main_win, view["root"])
        if snapshot is None:
            return None

        def measure(x, y):
            # Read after the view has synchronously processed the probe. This
            # updates its coordinate display without moving the real pointer.
            win32gui.SendMessageTimeout(hwnd, win32con.WM_MOUSEMOVE, 0,
                                        (y << 16) | x, win32con.SMTO_ABORTIFHUNG, 100)
            return snapshot()

        reading = measure(*local)
        if reading is None:
            return None
        point, scale, size = reading
        origin = tuple(pixel - coord * scale for pixel, coord in zip(local, point))
        warmed = view.get('_projection')
        centered = scale == 1 and all(start >= 0 and abs(total - model - 2 * start) <= 1
                                      for start, total, model in zip(origin, span, size))
        if not centered and warmed != (origin, scale, size):
            # Check nonstandard projections (including popups) against one
            # independent nearby point before accepting the coordinates.
            delta = tuple(12 if pixel + 12 < total else -12 for pixel, total in zip(local, span))
            sample = measure(*(pixel + offset for pixel, offset in zip(local, delta)))
            if (sample is None or sample[1:] != reading[1:]
                    or any(abs((value - start) * scale - offset) > max(2, scale)
                           for value, start, offset in zip(sample[0], point, delta))):
                return None
    except (COMError, win32gui.error):
        return None

    view['_projection'] = (origin, scale, size)

    extent = []
    for default, total, start in zip(size, span, origin):
        # A smaller page is centered. With an edge offscreen, keep the
        # existing visible and device bounds as independent limits.
        span_from_origin = total - (2 * start if start > 2 else start)
        extent.append(min(default, round(span_from_origin / scale)))
    width, height = extent
    x, y = point
    if not (0 <= x < width and 0 <= y < height) or width < item_width or height < item_height:
        return None
    return min(x, width - item_width), min(y, height - item_height)


@serialized
def warm_canvas_drop(executor):
    """Prepare a short-lived numeric snapshot; never share UI objects between threads."""
    if not executor.check_ebpro_running():
        return None
    with _editor(executor) as (auto, window):
        view = _active_view(window)
        if view:
            x, y = (view['left'] + view['right']) // 2, (view['top'] + view['bottom']) // 2
            view['_prewarm'] = True
            try:
                _canvas_coordinates(auto, window, view, x, y, 1, 1)
            finally:
                view.pop('_prewarm', None)
            executor._drop_snapshot = (monotonic(), dict(view))
            return {k: v for k, v in view.items() if not k.startswith('_')}
    return None


def capture_clipboard_preview(executor, envelope):
    """Capture only a visible, unobscured canvas selection; otherwise use the schematic."""
    import win32con
    import win32gui
    import win32ui
    import win32process
    from PySide6.QtGui import QImage

    if not executor.check_ebpro_running():
        return None
    try:
        with _editor(executor) as (auto, window):
            view = _active_view(window)
            if not view or not win32gui.IsWindowEnabled(view['root']):
                return None
            foreground = win32gui.GetForegroundWindow()
            # Saving from our own small panel is safe when the selected canvas
            # remains fully visible. Other foreground applications are excluded.
            if (foreground != view['root'] and (not foreground
                    or win32process.GetWindowThreadProcessId(foreground)[1] != os.getpid())):
                return None
            center = (view['left'] + view['right']) // 2, (view['top'] + view['bottom']) // 2
            _canvas_coordinates(auto, window, view, *center, 1, 1)
            if not (projection := view.get('_projection')):
                return None
            origin, scale, _ = projection
            left = round(view['left'] + origin[0] + envelope['x'] * scale)
            top = round(view['top'] + origin[1] + envelope['y'] * scale)
            width, height = round(envelope['width'] * scale), round(envelope['height'] * scale)
            if (min(width, height) < 1 or max(width, height) > 4096
                    or left < view['left'] or top < view['top']
                    or left + width > view['right'] or top + height > view['bottom']):
                return None
            # Check a grid over the selection, not just the center, for overlay windows.
            for x in (left, left + width // 2, left + width - 1):
                for y in (top, top + height // 2, top + height - 1):
                    hit = win32gui.WindowFromPoint((x, y))
                    if hit != view['hwnd'] and not win32gui.IsChild(view['hwnd'], hit):
                        return None
            dc = win32gui.GetDC(view['hwnd'])
            src = win32ui.CreateDCFromHandle(dc)
            dst = src.CreateCompatibleDC()
            bitmap = win32ui.CreateBitmap()
            old = None
            try:
                bitmap.CreateCompatibleBitmap(src, width, height)
                old = dst.SelectObject(bitmap)
                dst.BitBlt((0, 0), (width, height), src,
                           (left - view['left'], top - view['top']), win32con.SRCCOPY)
                raw = bitmap.GetBitmapBits(True)
                image = QImage(raw, width, height, width * 4, QImage.Format.Format_RGB32).copy()
                if image.isNull() or _active_view(window) != {k:v for k,v in view.items() if not k.startswith('_')}:
                    return None
                return image
            finally:
                if old is not None:
                    dst.SelectObject(old)
                if bitmap.GetHandle():
                    win32gui.DeleteObject(bitmap.GetHandle())
                dst.DeleteDC()
                win32gui.ReleaseDC(view['hwnd'], dc)
    except Exception:
        return None


def screen_point_to_canvas(screen_x: int, screen_y: int, executor, *,
                           item_width: int = 1, item_height: int = 1) -> tuple[int, int] | None:
    root = _editor_under_pointer(screen_x, screen_y)
    if not root:
        return None
    with _editor(executor) as (auto, main_win):
        view = _active_view(main_win)
        if view and view["root"] == root:
            return _canvas_coordinates(auto, main_win, view, screen_x, screen_y, item_width, item_height)
    return None


def place_library_item(executor, library, item_id: str, x: int, y: int, *,
                       window_no: int | None = None, progress_callback=None,
                       theme=DEFAULT_THEME) -> dict:
    if any(type(n) is not int or not 0 <= n <= 65535 for n in (x, y)):
        raise ValueError("素材坐标须为 0–65535 的整数。")
    if window_no is not None and (type(window_no) is not int or not 0 <= window_no <= 65535):
        raise ValueError("窗口编号须为 0–65535 的整数。")
    item = library.get(item_id, theme=theme)
    result = _place(executor, library, item, x, y, window_no, progress_callback)
    if result["ok"]:
        _record_placement(library, item_id)
    return result


@serialized
def _place(executor, library, item, x, y, window_no, progress):
    if item.get("clipboard_brand", "weintek") != "weintek":
        raise ValueError("此收藏与 EasyBuilder Pro 不兼容。")
    if item.get("clipboard_file"):
        formats = library.clipboard_formats(item)
        result = executor.replay_library_clipboard(formats, x=x, y=y, envelope=item["envelope"], window_no=window_no)
        if result.get("ok") is False:
            return {**result, "item_id": item["id"], "name": item["name"]}
        return {**result, "ok": True, "item_id": item["id"], "name": item["name"], "count": item["object_count"]}
    widgets = deepcopy(item["widgets"])
    for widget in widgets:
        widget["x"] += x
        widget["y"] += y
    pairs, bindings = [], []
    for widget in widgets:
        if skin := widget.pop("skins", None):
            pairs.append(skin)
            bindings.append(widget)
    for widget in widgets:
        executor._validate_widget(widget)
    widgets, address_warnings = executor.allocate_library_addresses(widgets,window_no)
    # Allocation returns copied widgets, so rebuild the skin-to-widget references.
    bindings = [widget for widget,original in zip(widgets,item['widgets']) if original.get('skins')]
    if window_no is not None:
        switch_project_window(executor, window_no)
    if pairs:
        imported = executor.import_picture_assets_batch(pairs, progress_callback=progress)
        for widget, image in zip(bindings, imported, strict=True):
            widget.setdefault("blob_properties", {})["image_asset_id"] = image["asset_id"]
    result = executor.place_widgets(widgets, window_no=window_no, progress_callback=progress)
    if result.get("ok") is not False:
        executor._record_library_addresses(widgets)
    return {"ok": True, **result, "item_id": item["id"], "name": item["name"], "x": x, "y": y,
            'warnings': [*result.get('warnings',[]),*address_warnings]}


def drop_library_item(executor, library, item_id, screen_x, screen_y, *,
                      progress_callback=None, theme=DEFAULT_THEME):
    root = _editor_under_pointer(screen_x, screen_y)
    if not root:
        return None
    item = library.get(item_id, theme=theme)
    if item.get("clipboard_brand", "weintek") != "weintek":
        raise ValueError("此收藏与 EasyBuilder Pro 不兼容。")
    result = _drop(executor, library, item, root, screen_x, screen_y, progress_callback)
    if result and result["ok"]:
        _record_placement(library, item_id)
    return result


def _record_placement(library, item_id):
    try:
        library.record_recent(item_id)
    except (OSError, ValueError):
        pass  # Recording recent use must not turn a successful placement into a failure.


@serialized
def _drop(executor, library, item, root, screen_x, screen_y, progress_callback):
    with _editor(executor) as (auto, main_win):
        view = _session_view(executor, main_win)
        if not view or view["root"] != root:
            return None
        point = _canvas_coordinates(auto, main_win, view, screen_x, screen_y,
                                    item["width"], item["height"])
        if point is None:
            return None
        view.pop('_projection', None)
        current = _session_view(executor, main_win)
        if current:
            current.pop('_projection', None)
        if current != view:
            return None
        return _place(executor, library, item, *point, view["window_no"], progress_callback)
