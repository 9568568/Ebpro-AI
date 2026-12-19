"""Save the active project and capture an owned offline simulator window."""
from __future__ import annotations

import ctypes
from contextlib import ExitStack, nullcontext
from ctypes import wintypes
from pathlib import Path
import re
import time
from uuid import uuid4

import numpy as np
import win32api
import win32con
import win32gui
import win32process
import win32ui
from PySide6.QtGui import QImage

from . import ebpro_canvas_reader as reader
from .public_messages import public_text
from .image_detector import _ocr_blocks
from .image_splitter import _reserved_name
from .editor_windows import get_related_window, modal_state, window_failure

_SAVE_COMMAND = 0xE103  # Ctrl+S in the verified editor accelerator table.
_SAVE_AS_COMMAND = 0xE104
_PNG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}\.png", re.IGNORECASE)


def _send(hwnd, message, wparam, lparam, timeout=3000):
    win32gui.SendMessageTimeout(hwnd, message, wparam, lparam,
                               win32con.SMTO_ABORTIFHUNG | win32con.SMTO_BLOCK, timeout)


_PROJECT_EXTENSIONS = {".emtp", ".cmtp"}


def _project_target(executor, name, *, overwrite=False):
    if type(overwrite) is not bool:
        raise ValueError("overwrite 须为布尔值。")
    root = Path(executor.asset_inbox).resolve()
    relative = Path(name)
    if (relative.anchor or relative.suffix.lower() not in _PROJECT_EXTENSIONS
            or any(part == ".." or _reserved_name(part) or part.endswith((" ", "."))
                   or re.search(r'[<>:"|?*\x00-\x1f]', part) for part in relative.parts)):
        raise ValueError("请指定工作区内的 .emtp 或 .cmtp 工程文件名。")
    target = (root / relative).resolve()
    if not target.is_relative_to(root) or (target.exists() and not (overwrite and target.is_file())):
        raise ValueError("保存位置超出工作区或同名工程已存在，请使用新的文件名。")
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def _confirm_replace(hwnd, dialog, target):
    from .ebpro_table_import import _dialog
    prompt = _dialog(hwnd, {"确认另存为", "確認另存新檔", "Confirm Save As"})
    if not prompt or get_related_window(prompt, win32con.GW_OWNER) != dialog:
        return False
    filename = re.escape(target.name.casefold())
    def names_target(labels):
        body = "\n".join(labels).casefold()
        return (re.search(r"(?:^|[\n\s\\“\"'])" + filename + r"(?=$|已存在|[\s”\"'，。？?])", body)
                and any(term in body for term in ("替换", "取代", "replace")))

    children = []
    win32gui.EnumChildWindows(prompt, lambda child, _: children.append(child), None)
    if names_target(win32gui.GetWindowText(child) for child in children):
        for child in children:
            if (win32gui.GetClassName(child) == "Button" and win32gui.GetDlgCtrlID(child) == win32con.IDYES
                    and win32gui.IsWindowEnabled(child)):
                win32gui.PostMessage(child, win32con.BM_CLICK, 0, 0)
                return True

    # Modern file dialogs may expose the prompt and its buttons only via accessibility.
    import uiautomation as auto
    controls = [item for item, _ in auto.WalkControl(auto.ControlFromHandle(prompt), maxDepth=6)]
    if names_target(item.Name for item in controls if item.ControlTypeName == "TextControl"):
        buttons = [item for item in controls if item.ControlTypeName == "ButtonControl" and item.IsEnabled
                   and re.sub(r"\(&?[yY]\)|&", "", item.Name).strip().casefold() in {"是", "yes"}]
        if len(buttons) == 1:
            buttons[0].GetInvokePattern().Invoke()
            return True
    return False


def _file_stamp(path):
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


def _save_request(executor):
    # Direct desktop calls need the same project pin across both preview saves.
    from .ebpro_executor import EBProExecutor
    return executor.editor_request() if isinstance(executor, EBProExecutor) else nullcontext()


def _save(executor, main_win, output_path=None, *, overwrite=False):
    _read_ready(lambda: executor._require_no_modal(main_win))
    caption = _read_ready(lambda: reader._editor_title(main_win))
    title = reader._window_context(caption)
    hwnd = main_win.NativeWindowHandle
    named = Path(title["project"]).suffix.lower() in _PROJECT_EXTENSIONS
    if named and output_path is None:
        executor._checked_editor_hwnd(main_win)
        _send(hwnd, win32con.WM_COMMAND, _SAVE_COMMAND, 0, 20000)
        _read_ready(lambda: executor._require_no_modal(main_win))
        current = _read_ready(lambda: reader._window_context(reader._editor_title(main_win)))
        if current["project"] != title["project"]:
            raise RuntimeError("保存过程中活动工程发生变化。")
        return {"ok": True, "project": current["project"], "message": "工程已保存。"}

    from .ebpro_table_import import _dialog, _file_dialog
    target = _project_target(executor, output_path, overwrite=overwrite) if output_path is not None else None
    old_scope = executor._picture_scope(main_win, caption)
    previous = _file_stamp(target) if target and target.is_file() else None
    executor._checked_editor_hwnd(main_win)
    win32gui.PostMessage(hwnd, win32con.WM_COMMAND, _SAVE_AS_COMMAND if named else _SAVE_COMMAND, 0)
    dialog = reader._poll(10, lambda: _dialog(hwnd, {"另存为"}))
    if not dialog:
        raise RuntimeError("未打开工程另存为窗口，请检查当前工程。")
    candidates = [target] if target is not None else []
    if not candidates:
        # Preserve the editor's selected project format on the first save.
        from .ebpro_table_import import _control
        proposed = _control(dialog, "EditControl", 1001).GetValuePattern().Value
        suffix = Path(proposed).suffix.lower()
        stem = f"projects/{uuid4().hex[:12]}"
        if suffix in _PROJECT_EXTENSIONS:
            target = _project_target(executor, stem + suffix)
            candidates = [target]
        else:
            candidates = [_project_target(executor, stem + ext) for ext in sorted(_PROJECT_EXTENSIONS)]
            target = candidates[0].with_suffix("")
    _file_dialog(hwnd, "另存为", target)

    confirmed = False
    def saved():
        nonlocal confirmed
        if win32gui.IsWindow(dialog) or not win32gui.IsWindowEnabled(hwnd):
            if previous is not None and not confirmed:
                confirmed = _confirm_replace(hwnd, dialog, target)
            return None
        current_caption = reader._editor_title(main_win)
        context = reader._window_context(current_caption)
        shown = Path(context["project"])
        for candidate in candidates:
            if (shown.name.casefold() == candidate.name.casefold()
                    and (not shown.is_absolute() or shown == candidate)
                    and candidate.is_file() and candidate.stat().st_size and _file_stamp(candidate) != previous):
                return context["project"], candidate, executor._picture_scope(main_win, current_caption)
        return None

    current = reader._poll(20, saved)
    if not current:
        raise RuntimeError("未能确认指定位置的工程已保存，请检查编辑器。")
    project, destination, new_scope = current
    executor._accept_saved_project(hwnd, title["project"], project)
    executor._migrate_saved_scope(old_scope, new_scope)
    return {"ok": True, "project": project, "output_path": str(destination), "message": "工程已保存。"}


def save_project(executor, output_path=None, *, overwrite=False):
    with _save_request(executor), reader._editor(executor) as (_, main_win):
        return _save(executor, main_win, output_path, overwrite=overwrite)


def _capture_client(hwnd):
    _, _, width, height = win32gui.GetClientRect(hwnd)
    if not (0 < width <= 4096 and 0 < height <= 4096):
        raise RuntimeError("预览窗口尺寸无效。")
    window_dc = win32gui.GetDC(hwnd)
    src = win32ui.CreateDCFromHandle(window_dc)
    dst = src.CreateCompatibleDC()
    image = win32ui.CreateBitmap()
    try:
        image.CreateCompatibleBitmap(src, width, height)
        old = dst.SelectObject(image)
        try:
            render = ctypes.windll.user32.PrintWindow
            render.argtypes = (wintypes.HWND, wintypes.HDC, wintypes.UINT)
            render.restype = wintypes.BOOL
            if not render(hwnd, dst.GetSafeHdc(), 3):  # Client area, including composed content.
                raise RuntimeError("无法截取当前窗口，请恢复窗口后重试。")
            raw = image.GetBitmapBits(True)
        finally:
            dst.SelectObject(old)
        return np.frombuffer(raw, dtype=np.uint8).reshape(height, width, 4)[:, :, :3].copy()
    finally:
        if image.GetHandle():
            win32gui.DeleteObject(image.GetHandle())
        dst.DeleteDC()
        win32gui.ReleaseDC(hwnd, window_dc)


def _target_point(records, names, x, y):
    candidates = [box for box, label, score in records
                  if score >= .65 and "".join(label.split()) in names]
    if len(candidates) != 1:
        return None
    box = candidates[0]
    return x + box.x + box.width // 2, y + box.y + box.height // 2


def _post_click(root, point, *, asynchronous=False):
    if not win32gui.IsWindowVisible(root) or not win32gui.IsWindowEnabled(root):
        raise RuntimeError("目标窗口不可操作，请检查是否有弹窗。")
    _, _, width, height = win32gui.GetClientRect(root)
    x, y = point
    if not (0 <= x < width and 0 <= y < height):
        raise ValueError("点击位置超出窗口。")
    screen = win32gui.ClientToScreen(root, point)
    hwnd = root
    while True:
        child = win32gui.ChildWindowFromPointEx(
            hwnd, win32gui.ScreenToClient(hwnd, screen),
            win32con.CWP_SKIPINVISIBLE | win32con.CWP_SKIPDISABLED | win32con.CWP_SKIPTRANSPARENT,
        )
        if not child or child == hwnd:
            break
        hwnd = child
    if win32gui.GetAncestor(hwnd, win32con.GA_ROOT) != root:
        raise RuntimeError("预览操作未定位到目标窗口。")
    coords = win32api.MAKELONG(*win32gui.ScreenToClient(hwnd, screen))
    _send(hwnd, win32con.WM_MOUSEMOVE, 0, coords)
    click = win32gui.PostMessage if asynchronous else _send
    click(hwnd, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, coords)
    click(hwnd, win32con.WM_LBUTTONUP, 0, coords)


def _start_simulation(hwnd):
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
    # Use only the editor's ribbon and require an exact offline caption.
    captions = {"离线模拟", "離線模擬", "OfflineSimulation", "Off-lineSimulation"}
    for attempt in range(2):
        entries = _read_ready(lambda: _ocr_blocks(_capture_client(hwnd)[:250, :1600]))
        button = _target_point(entries, captions, 0, 0)
        if button:
            _post_click(hwnd, button, asynchronous=True)
            return
        if attempt == 0:
            tab = _target_point(entries, {"工程文件", "工程檔案", "Project"}, 0, 0)
            if tab:
                _post_click(hwnd, tab)
                time.sleep(.3)
                continue
        break
    raise RuntimeError("未找到离线模拟按钮，请展开工程文件工具栏后重试。")


def _simulator_children(pid):
    from win32com.client import GetObject

    return {int(proc.ProcessId) for proc in GetObject("winmgmts:").ExecQuery(
        f"SELECT ProcessId FROM Win32_Process WHERE ParentProcessId={pid} "
        "AND (Name='gui_e30.exe' OR Name='cMTViewer.exe')")}


def _simulation_windows(processes, *, visible):
    handles = []
    if not processes:
        return handles

    def visit(hwnd, _):
        try:
            if (win32process.GetWindowThreadProcessId(hwnd)[1] not in processes
                    or visible and not win32gui.IsWindowVisible(hwnd)):
                return
            kind = win32gui.GetClassName(hwnd).casefold()
            if (kind == "fltk" or kind.startswith("qt") and re.search(
                    r"\bcmt\s*viewer\b|\bsimulation\b", win32gui.GetWindowText(hwnd), re.I)):
                handles.append(hwnd)
        except win32gui.error as exc:
            if _window_error_code(exc) != 1400:
                raise

    win32gui.EnumWindows(visit, None)
    return handles


def _simulation_window(pid, canvas_size=None):
    processes = _simulator_children(pid)
    handles = _simulation_windows(processes, visible=True)
    candidates = []
    for hwnd in handles:
        try:
            owner = get_related_window(hwnd, win32con.GW_OWNER)
            if (owner and win32process.GetWindowThreadProcessId(owner)[1] in processes
                    or win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOOLWINDOW):
                continue
            _, _, width, height = win32gui.GetClientRect(hwnd)
        except win32gui.error as exc:
            if _window_error_code(exc) != 1400:
                raise
            continue
        if width > 0 and height > 0:
            candidates.append(((canvas_size == (width, height), width * height), hwnd))
    if not candidates:
        return None
    best = max(rank for rank, _ in candidates)
    primary = [hwnd for rank, hwnd in candidates if rank == best]
    if len(primary) > 1:
        raise RuntimeError("当前工程出现多个模拟窗口，请先关闭后重试。")
    return primary[0]


def _window_error_code(exc):
    return getattr(exc, "winerror", None) or (exc.args[0] if exc.args else None)


def _simulator_client(pid, timeout=5., *, canvas_size=None):
    deadline = time.monotonic() + timeout
    while True:
        hwnd = _simulation_window(pid, canvas_size)
        if hwnd and win32gui.IsWindow(hwnd):
            try:
                _, _, width, height = win32gui.GetClientRect(hwnd)
            except (OSError, win32gui.error) as exc:
                if _window_error_code(exc) != 1400:
                    raise
            else:
                if width > 0 and height > 0:
                    return hwnd, width, height
        if time.monotonic() >= deadline:
            raise PreviewIssue("simulator_window_unavailable",
                               "模拟窗口已关闭或画面尺寸无效，请检查离线模拟器后重试。")
        time.sleep(.1)


def _project_canvas_size(auto, main_win):
    from comtypes import COMError
    from .canvas_drop import _read_status_snapshot

    if auto is not None:
        try:
            snapshot = _read_status_snapshot(auto, main_win, main_win.NativeWindowHandle)
            if snapshot and (status := snapshot()):
                return status[2]
        except (OSError, win32gui.error, COMError):
            pass
    return None


def _simulation_tap(hwnd, point):
    screen = win32gui.ClientToScreen(hwnd, point)
    hit = win32gui.WindowFromPoint(screen)
    root = win32gui.GetAncestor(hit, win32con.GA_ROOT) if hit else None
    if (root and root != hwnd
            and win32process.GetWindowThreadProcessId(root)[1] == win32process.GetWindowThreadProcessId(hwnd)[1]
            and (win32gui.GetClassName(root).lower() == "fltk" or get_related_window(root, win32con.GW_OWNER) == hwnd)):
        _post_click(root, win32gui.ScreenToClient(root, screen))
    else:
        _post_click(hwnd, point)


class PreviewIssue(RuntimeError):
    def __init__(self, reason, message, **details):
        super().__init__(public_text(message))
        self.details = {"reason": reason, "message": str(self), **details}


def editor_status(hwnd=None):
    from .ebpro_executor import _visible_ebpro_window
    state = dict(active_window_title="", has_modal_dialog=False, modal_dialog_title="", modal_check_error=None)
    try:
        hwnd = _visible_ebpro_window() if hwnd is None else hwnd
        if hwnd and win32gui.IsWindow(hwnd):
            state["active_window_title"] = public_text(win32gui.GetWindowText(hwnd))
            state["has_modal_dialog"], state["modal_dialog_title"] = modal_state(hwnd)
    except (OSError, win32gui.error) as exc:
        state["has_modal_dialog"] = None
        state["modal_check_error"] = window_failure(hwnd or 0, "modal_check", exc).details
    return state


def _check_modal(main_win):
    state = editor_status(main_win.NativeWindowHandle)
    if error := state.get("modal_check_error"):
        raise PreviewIssue(error["reason"], error["message"], stage=error["stage"], target=error["target"])
    if state["has_modal_dialog"]:
        title = state["modal_dialog_title"] or "当前对话框"
        raise PreviewIssue("modal_dialog", f"请先处理并关闭「{title}」，再运行预览。", **state)


class PreviewBusy(RuntimeError):
    retry_after = 2

    def __init__(self):
        super().__init__("编辑器正忙，请在 2 秒后重试预览。")


class RenderPending(RuntimeError):
    def __init__(self):
        super().__init__("模拟画面尚未稳定，请稍后重新预览。")


def _busy_error(exc):
    if isinstance(exc, reader.EditorBusy):
        return True
    code = getattr(exc, "hresult", None)
    if code is None and exc.args:
        code = exc.args[0]
    return isinstance(code, int) and code & 0xffffffff in {
        0x80010001, 0x8001010A, 0x800700AA, (-2146233083 & 0xffffffff)}


def _read_ready(read):
    for delay in (.15, .3, .6, 1., None):
        try:
            return read()
        except Exception as exc:
            if not _busy_error(exc):
                raise
            if delay is None:
                raise PreviewBusy() from None
            time.sleep(delay)


def _stable_frame(hwnd, timeout=10., *, pid=None, canvas_size=None):
    deadline = time.monotonic() + timeout
    previous = None
    previous_shape = None
    matches = 0
    while True:
        try:
            pixels = _read_ready(lambda: _capture_client(hwnd))
        except (OSError, win32gui.error, RuntimeError) as exc:
            if pid is None or (_window_error_code(exc) != 1400 and win32gui.IsWindow(hwnd)):
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            hwnd, _, _ = _simulator_client(pid, timeout=remaining, canvas_size=canvas_size)
            previous, previous_shape, matches = None, None, 0
            continue
        h, w = pixels.shape[:2]
        sample = pixels[::max(1, h // 100), ::max(1, w // 160)].astype(np.int16)
        # A solid colour (including a tinted loading window) has no spatial detail.
        background = np.median(sample, axis=(0, 1))
        foreground = np.max(np.abs(sample - background), axis=2) >= 12
        content = foreground.mean() >= .005
        if content and previous is not None and pixels.shape == previous_shape:
            changed = np.max(np.abs(sample - previous), axis=2) > 10
            matches = matches + 1 if changed.mean() <= .015 else 0
            if matches >= 2:
                return pixels
        else:
            matches = 0
        previous = sample if content else None
        previous_shape = pixels.shape
        if time.monotonic() >= deadline:
            raise RenderPending()
        time.sleep(.4)


def _finish_simulation(pid, *, launch_grace=0):
    closing = set()
    earliest_exit = time.monotonic() + launch_grace
    def finished():
        processes = _read_ready(lambda: _simulator_children(pid))
        if not processes:
            return True if time.monotonic() >= earliest_exit else None
        # Close a modal keypad before its disabled parent.
        for hwnd in sorted(_simulation_windows(processes, visible=False), key=win32gui.IsWindowEnabled, reverse=True):
            if hwnd not in closing and win32gui.IsWindow(hwnd):
                try:
                    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
                except win32gui.error as exc:
                    if _window_error_code(exc) != 1400:
                        raise
                closing.add(hwnd)
        return None
    if reader._poll(8, finished):
        return
    # A viewer that stalled before creating a window cannot receive a close request.
    for child in _simulator_children(pid):
        try:
            handle = win32api.OpenProcess(win32con.PROCESS_TERMINATE, False, child)
        except win32api.error as exc:
            if child not in _simulator_children(pid):
                continue
            raise RuntimeError("离线模拟器未退出，请关闭本次启动的模拟器。") from exc
        try:
            if child in _simulator_children(pid):
                win32api.TerminateProcess(handle, 1)
        finally:
            handle.Close()
    if not reader._poll(3, lambda: True if not _simulator_children(pid) else None):
        raise RuntimeError("离线模拟器未退出，请关闭本次启动的模拟器。")


def _wait_for_simulation(hwnd, pid, canvas_size=None, timeout_seconds=90):
    from .ebpro_table_import import _dialog
    from comtypes import COMError
    import uiautomation as auto
    submitted = set()
    next_result_check = 0
    compile_titles = {"编译", "編譯", "Compile"}
    last_dialog = None

    def ready():
        nonlocal next_result_check, last_dialog
        sim = _simulation_window(pid, canvas_size)
        if sim:
            return sim
        dialog = _dialog(hwnd, compile_titles)
        if not dialog:
            return None
        last_dialog = dialog
        try:
            inspect_compile(dialog)
        except (COMError, win32gui.error) as exc:
            # The compile dialog and its result rows disappear as the viewer opens.
            if (getattr(exc, "hresult", 0) & 0xffffffff == 0x80040201
                    or _window_error_code(exc) == 1400 or not win32gui.IsWindow(dialog)):
                return None
            raise
        return None

    def inspect_compile(dialog):
        nonlocal next_result_check
        if time.monotonic() >= next_result_check:
            next_result_check = time.monotonic() + .5
            root = auto.ControlFromHandle(dialog)
            if any(root.ListItemControl(Name=label, searchDepth=9).Exists(0, 0)
                   for label in ("失败", "失敗", "Failed")):
                details = [item.Name for item, _ in auto.WalkControl(root, maxDepth=9)
                           if item.ControlTypeName == "ListItemControl" and (item.Name.startswith(tuple("123456789")) or re.search(r"error|错误|錯誤", item.Name, re.I))]
                close = win32gui.GetDlgItem(dialog, 1)
                if (close and win32gui.GetWindowText(close).strip() == "关闭"
                        and win32gui.IsWindowEnabled(close)):
                    win32gui.PostMessage(close, win32con.BM_CLICK, 0, 0)
                hint = public_text(" ".join(details[:3]))
                raise PreviewIssue("compile_failed", "工程编译失败，请修改后重试。" + hint, compiler_output=hint)
        if dialog not in submitted:
            buttons = []
            def visit(child, _):
                if (win32gui.GetClassName(child) == "Button" and win32gui.IsWindowVisible(child)
                        and win32gui.IsWindowEnabled(child)
                        and win32gui.GetWindowText(child).strip() in {"开始编译", "開始編譯", "Start compiling"}):
                    buttons.append(child)
            win32gui.EnumChildWindows(dialog, visit, None)
            if len(buttons) == 1:
                submitted.add(dialog)
                win32gui.PostMessage(buttons[0], win32con.BM_CLICK, 0, 0)
    result = reader._poll(timeout_seconds, lambda: _read_ready(ready))
    # A still-compiling project can otherwise open a viewer after our cleanup.
    if result is None and last_dialog and _dialog(hwnd, compile_titles) == last_dialog:
        _stop_preview_compile(last_dialog)
    return result


def _stop_preview_compile(dialog):
    sent = set()
    def request_close():
        if not win32gui.IsWindow(dialog):
            return True
        # The offline compiler exposes Stop while working, then Close in its result view.
        for control_id, captions in ((1508, {"停止", "Stop"}), (1, {"关闭", "關閉", "Close"})):
            button = win32gui.GetDlgItem(dialog, control_id)
            if (button and win32gui.IsWindowVisible(button) and win32gui.IsWindowEnabled(button)
                    and win32gui.GetWindowText(button).strip() in captions):
                if control_id not in sent:
                    win32gui.PostMessage(button, win32con.BM_CLICK, 0, 0)
                    sent.add(control_id)
                    break
        return None
    def closed():
        try:
            return request_close()
        except win32gui.error as exc:
            if _window_error_code(exc) == 1400 and not win32gui.IsWindow(dialog):
                return True
            raise
    if not reader._poll(5, closed):
        raise PreviewIssue("simulator_timeout", "等待离线模拟窗口超时，编译窗口尚未关闭，请检查编译状态。")


def _png_path(executor, name=None, *, overwrite=False, allow_stem=False):
    if type(overwrite) is not bool:
        raise ValueError("overwrite 须为布尔值。")
    if (allow_stem and isinstance(name, str) and not name.endswith(".")
            and not name.lower().endswith(".png")):
        name += ".png"
    name = f"simulation-{uuid4().hex[:12]}.png" if name is None else name
    if not isinstance(name, str) or not _PNG.fullmatch(name) or _reserved_name(name):
        raise ValueError("output_name 须为工作区中的 PNG 文件名。")
    root = Path(executor.asset_inbox).resolve()
    target = (root / name).resolve()
    if target.parent != root:
        raise ValueError("预览保存位置超出工作区。")
    if (root / name).is_symlink() or (target.exists() and not (overwrite and target.is_file())):
        raise ValueError("同名预览已存在，请使用新的文件名。")
    return target


def capture_simulation_preview(executor, *, output_name=None, window_no=None, navigation=None, overwrite=False,
                               timeout_seconds=90):
    if type(timeout_seconds) is not int or not 15 <= timeout_seconds <= 180:
        raise ValueError("timeout_seconds 须为 15 到 180 之间的整数。")
    try:
        return _preview(executor, output_name, window_no, navigation, overwrite, timeout_seconds)
    except Exception as exc:
        if _busy_error(exc):
            raise PreviewBusy() from None
        from .ebpro_executor import _EDITOR_CLOSED
        if str(exc) == _EDITOR_CLOSED:
            raise PreviewIssue("editor_not_running", _EDITOR_CLOSED) from None
        if _window_error_code(exc) == 1400:
            raise PreviewIssue("window_handle_invalid", "预览目标窗口已关闭或重建（Windows 错误 1400），请重新运行预览。") from None
        if isinstance(exc, win32gui.error) or hasattr(exc, "hresult"):
            code = getattr(exc, "hresult", None) or _window_error_code(exc)
            description = exc.args[-1] if exc.args else str(exc)
            raise RuntimeError(f"预览窗口操作失败（错误码 {code}）：{public_text(description)}") from None
        raise


def _preview(executor, output_name, window_no, navigation, overwrite=False, timeout_seconds=90):
    """Capture offline startup, or apply explicit taps on the simulator to navigate."""
    taps = [] if navigation is None else navigation
    if (not isinstance(taps, list) or len(taps) > 12 or
            any(not isinstance(pair, list) or len(pair) != 2 or any(type(v) is not int or v < 0 for v in pair)
                for pair in taps)):
        raise ValueError("navigation 须为最多 12 个模拟器客户区 [x, y] 点击坐标。")
    def check_editor(main_win):
        hwnd = main_win.NativeWindowHandle
        popup = get_related_window(hwnd, win32con.GW_ENABLEDPOPUP)
        if (popup and popup != hwnd and win32gui.IsWindowVisible(popup)
                and win32gui.GetWindowText(popup) in {"编译", "編譯", "Compile"}):
            raise reader.EditorBusy("工程正在编译。")
        _check_modal(main_win)
        executor._require_no_modal(main_win)

    with _save_request(executor), ExitStack() as stack:
        auto, main_win = _read_ready(lambda: stack.enter_context(
            reader._editor(executor, lock_timeout=.1, modal_check=check_editor)))
        target = _png_path(executor, output_name, overwrite=overwrite, allow_stem=True)
        current = _read_ready(lambda: reader._window_context(reader._editor_title(main_win),
                                                             main_win=main_win, executor=executor))
        if current["window_no"] is None:
            raise PreviewIssue("no_active_canvas", "请先在 EasyBuilder Pro 中打开目标画布，再运行预览。")
        if window_no is not None and window_no != current["window_no"]:
            raise ValueError("请先切换到请求的编辑页面。")
        pid = win32process.GetWindowThreadProcessId(main_win.NativeWindowHandle)[1]
        if _read_ready(lambda: _simulator_children(pid)):
            raise RuntimeError("当前工程已运行模拟，请先关闭现有模拟器。")
        canvas_size = _project_canvas_size(auto, main_win)
        saved = _save(executor, main_win)
        try:
            _start_simulation(main_win.NativeWindowHandle)
            if not _wait_for_simulation(main_win.NativeWindowHandle, pid, canvas_size, timeout_seconds):
                _check_modal(main_win)
                raise PreviewIssue("simulator_timeout", "等待离线模拟窗口超时，请检查工程编译结果。")
            # The window opens before the device service connects. Let the
            # startup actions and the first dynamic controls render.
            time.sleep(2.5)
            for col, row in taps:
                sim, width, height = _simulator_client(pid, canvas_size=canvas_size)
                if col >= width or row >= height:
                    raise ValueError("导航点击位置超出模拟器画面。")
                _simulation_tap(sim, (col, row))
                time.sleep(.25)
            sim, _, _ = _simulator_client(pid, canvas_size=canvas_size)
            pixels = _stable_frame(sim, pid=pid, canvas_size=canvas_size)
            height, width = pixels.shape[:2]
        except BaseException as error:
            try:
                # The compiler can disappear just before the viewer process starts.
                pending = isinstance(error, PreviewIssue) and error.details["reason"] == "simulator_timeout"
                _finish_simulation(pid, launch_grace=2 if pending else 0)
            except Exception as cleanup_error:
                raise error from cleanup_error
            raise
        else:
            _finish_simulation(pid)
        _save(executor, main_win)
        image = QImage(pixels.data, width, height, width * 3, QImage.Format.Format_BGR888)
        temporary = target.with_name(f".{uuid4().hex}.png")
        try:
            if not image.save(str(temporary), "PNG"):
                raise RuntimeError("保存预览图片失败。")
            if overwrite:
                temporary.replace(target)
            else:
                temporary.rename(target)  # Windows refuses an existing destination.
        finally:
            temporary.unlink(missing_ok=True)
        return {"ok": True, "project": saved["project"], "editor_window_no": current["window_no"],
                "path": str(target), "width": width, "height": height, "render_stable": True}
