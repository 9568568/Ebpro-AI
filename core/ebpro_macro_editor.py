"""Edit and compile a project macro using the editor's own controls."""
from contextlib import contextmanager
from decimal import Decimal
import re
import time

import uiautomation as auto
import win32api
import win32clipboard
import win32con
import win32gui as gui
import win32process

from . import ebpro_canvas_reader as reader
from .ebpro_preview import _capture_client, _post_click
from .ebpro_table_import import _await, _button, _control, _windows
from .image_detector import _ocr_blocks
from .public_messages import public_text
from .editor_windows import get_related_window


_ROW = re.compile(r"\[ID\s*:\s*(\d+)\]\s*(?:\{([^}]*)\})?\t(.+)")
_SUMMARY = re.compile(r"(-?\d+) error\(s\) (\d+) warning\(s\)", re.I)
_WARNING = re.compile(r"^(?:注意|警告|warning)\s*(?:W\d+\b|[:：])", re.I)


def _dialogs(main):
    identity = win32process.GetWindowThreadProcessId(main)
    return _windows(lambda h: gui.GetClassName(h) == "#32770"
                    and win32process.GetWindowThreadProcessId(h) == identity)


def _find_dialog(main, title, owner):
    windows = [h for h in _dialogs(main) if gui.GetWindowText(h) == title
               and get_related_window(h, win32con.GW_OWNER) == (owner or None)]
    if len(windows) > 1:
        raise RuntimeError("发现多个宏设置窗口，请先关闭多余窗口。")
    return windows[0] if windows else None


def _open_manager(main):
    if _dialogs(main):
        raise RuntimeError("当前工程有正在使用的设置窗口，请处理后再试。")
    if gui.IsIconic(main):
        gui.ShowWindow(main, win32con.SW_RESTORE)
    for first in (True, False):
        strip = _capture_client(main)[:215, :1250]
        records = _ocr_blocks(strip)
        for caption in ("宏指令", "工程文件") if first else ("宏指令",):
            boxes = [box for box, text, score in records if text.replace(" ", "") == caption
                     and score >= .50 and box.y < 150 and (box.y < 35) == (caption == "工程文件")]
            if len(boxes) != 1:
                continue
            box = boxes[0]
            try:
                _post_click(main, (box.x + box.width // 2, box.y + box.height // 2))
            except gui.error as exc:
                if caption != "宏指令" or exc.winerror != 1460:
                    raise
            if caption == "宏指令":
                # The manager is a modeless top-level window on the editor thread.
                return _await(lambda: _find_dialog(main, "宏指令", 0), "未能打开宏指令列表。")
            time.sleep(.2)
            break
    raise RuntimeError("请展开「工程文件」工具栏中的「宏指令」后再试。")


def _rows(manager):
    entries = {}
    for list_id in (1014, 1015):
        for item in _control(manager, "ListControl", list_id).GetChildren():
            if item.ControlTypeName != "ListItemControl":
                continue
            match = _ROW.fullmatch(item.Name)
            if not match or int(match[1]) in entries:
                raise RuntimeError("宏指令列表的编号无法核对。")
            flags = {f.strip() for f in (match[2] or "").split(",") if f.strip()}
            entries[int(match[1])] = (match[3], flags, item, list_id == 1014)
    return entries


def _destination(entries, request):
    number, name = request["macro_id"], request["name"]
    if any(existing.casefold() == name.casefold() and ident != number
           for ident, (existing, *_) in entries.items()):
        raise ValueError("当前工程已有同名宏，请指定原编号以更新，或使用其他名称。")
    if number is not None:
        return number
    for candidate in range(1, 256):
        if candidate not in entries:
            return candidate
    raise ValueError("当前工程没有可用的宏编号。")


def _text_field(editor, ident):
    return _control(editor, "EditControl", ident).GetValuePattern()


def _assign(editor, ident, value):
    pattern = _text_field(editor, ident)
    if pattern.Value != value:
        pattern.SetValue(value)
        if pattern.Value != value:
            raise RuntimeError("宏指令设置与输入值不一致。")


def _toggle(editor, ident, name, enabled):
    pattern = _control(editor, "CheckBoxControl", ident, name=name).GetTogglePattern()
    if pattern.ToggleState != int(enabled):
        pattern.Toggle()
        if pattern.ToggleState != int(enabled):
            raise RuntimeError("执行方式设置未生效。")


def _show_editor(main, manager, entry=None):
    if entry is not None:
        select = entry[2].GetSelectionItemPattern()
        select.Select()
        # The list's double-click opens the chosen row directly. The separate
        # Edit button can retain an earlier row when several macros exist.
        rect = entry[2].BoundingRectangle
        parent = entry[2].GetParentControl().NativeWindowHandle
        pos = (rect.left + rect.width() // 2, rect.top + rect.height() // 2)
        local = gui.ScreenToClient(parent, pos)
        _, _, width, height = gui.GetClientRect(parent)
        if not (0 <= local[0] < width and 0 <= local[1] < height):
            raise RuntimeError("所选宏条目不可见，已停止修改。")
        point = win32api.MAKELONG(*local)
        for msg, flags in ((win32con.WM_LBUTTONDOWN, 1), (win32con.WM_LBUTTONUP, 0),
                           (win32con.WM_LBUTTONDBLCLK, 1), (win32con.WM_LBUTTONUP, 0)):
            gui.PostMessage(parent, msg, flags, point)
    else:
        _button(manager, 1012, "新增...")
    return _await(lambda: _find_dialog(main, "编辑器", manager), "未能打开宏编辑器。")


def _send(hwnd, msg, wp=0, lp=0, timeout=3000):
    gui.SendMessageTimeout(hwnd, msg, wp, lp, win32con.SMTO_ABORTIFHUNG | win32con.SMTO_BLOCK, timeout)


def _source(editor):
    return _control(editor, "PaneControl", 1019)


def _apply(editor, request, number):
    _assign(editor, 1005, str(number))
    _assign(editor, 1003, request["name"])
    period = request["periodic_seconds"]
    _toggle(editor, 2728, "周期执行", period is not None)
    if period is not None:
        _assign(editor, 2727, str(int(Decimal(str(period)) * 10)))
    _toggle(editor, 2731, "当 HMI 启动时即执行一次", request["run_on_startup"])
    source = _source(editor)
    _send(source.NativeWindowHandle, win32con.WM_SETTEXT, 0, request["code"])
    if source.Name.replace("\r\n", "\n") != request["code"]:
        raise RuntimeError("编辑器中的源代码与提交内容不一致，已停止编译。")


def _summary(lines):
    if lines and (match := _SUMMARY.fullmatch(lines[-1].strip())):
        return abs(int(match[1])), int(match[2])
    return None


def _warnings(lines):
    count = _summary(lines)[1]
    warnings = [line for line in lines[:-1] if _WARNING.match(line)]
    if count != len(warnings):
        warnings.append(lines[-1])
    return warnings


def _line_number(code, selected):
    selected = selected.rstrip("\r\n")
    matches = [i for i, line in enumerate(code.split("\n"), 1) if line == selected]
    return matches[0] if selected and len(matches) == 1 else None


def _error_line(editor, output, index, code):
    # Double-clicking a diagnostic selects its source line in the editor.
    # Only use newly copied text from that editor; repeated lines are ambiguous.
    list_hwnd = output.NativeWindowHandle
    items = output.GetChildren()
    if index >= len(items):
        return None
    items[index].GetSelectionItemPattern().Select()
    rect = items[index].BoundingRectangle
    if rect.width() <= 0 or rect.height() <= 0:
        return None
    pos = gui.ScreenToClient(list_hwnd, (rect.left + rect.width() // 2, rect.top + rect.height() // 2))
    if not (0 <= pos[0] < gui.GetClientRect(list_hwnd)[2] and 0 <= pos[1] < gui.GetClientRect(list_hwnd)[3]):
        return None
    point = win32api.MAKELONG(*pos)
    for msg, flags in ((win32con.WM_LBUTTONDOWN, 1), (win32con.WM_LBUTTONUP, 0),
                       (win32con.WM_LBUTTONDBLCLK, 1), (win32con.WM_LBUTTONUP, 0)):
        _send(list_hwnd, msg, flags, point)
    source = _source(editor).NativeWindowHandle
    toolbar = _control(editor, "ToolBarControl", 59392)
    copy = toolbar.ButtonControl(Name="复制", searchDepth=2)
    if not copy.Exists(maxSearchSeconds=.2) or not copy.IsEnabled:
        return None
    rect = copy.BoundingRectangle
    screen = (rect.left + rect.width() // 2, rect.top + rect.height() // 2)
    seq = win32clipboard.GetClipboardSequenceNumber()
    _post_click(editor, gui.ScreenToClient(editor, screen))
    if win32clipboard.GetClipboardSequenceNumber() == seq:
        return None
    def opened():
        try:
            win32clipboard.OpenClipboard()
            return True
        except win32clipboard.error:
            return None

    if not reader._poll(.6, opened):
        return None
    try:
        owner = win32clipboard.GetClipboardOwner()
        if (not owner or win32process.GetWindowThreadProcessId(owner) != win32process.GetWindowThreadProcessId(source)
                or not win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT)):
            return None
        return _line_number(code, win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT))
    finally:
        win32clipboard.CloseClipboard()


def _compile(editor, code):
    button = _control(editor, "ButtonControl", 1011, name="保存 & 编译")
    manager = get_related_window(editor, win32con.GW_OWNER)
    if set(_dialogs(editor)) != {manager, editor} or not gui.IsWindowEnabled(editor) or not button.IsEnabled:
        raise RuntimeError("当前宏不可编译，请检查编辑器状态。")
    # Synchronous activation ensures a previous compile's output is not reused.
    _send(button.NativeWindowHandle, win32con.BM_CLICK, timeout=30000)
    if set(_dialogs(editor)) != {manager, editor}:
        raise RuntimeError("宏编辑器有待处理的提示，已停止核对。")
    output = _control(editor, "ListControl", 1007)
    def complete():
        lines = [item.Name.strip() for item in output.GetChildren() if item.ControlTypeName == "ListItemControl"]
        return lines if _summary(lines) is not None else None
    lines = _await(complete, "未取得宏编译结果，请查看编辑器。", 15)
    if _summary(lines)[0]:
        for i, message in enumerate(lines[:-1]):
            if not message.lower().startswith("error"):
                continue
            try:
                line = _error_line(editor, output, i, code)
            except Exception:
                # Optional line location must never hide the compiler's diagnostics.
                line = None
            if line is not None:
                lines[i] = f"源码第 {line} 行　{message}"
        raise ValueError(public_text("宏编译失败。\n" + "\n".join(lines)))
    return lines


def _leave(hwnd, ident, name):
    _button(hwnd, ident, name)
    _await(lambda: True if not gui.IsWindow(hwnd) else None, "请检查宏编辑器中待处理的提示。")


@contextmanager
def _target_editor(executor):
    def check_modal(window):
        pending = executor._pending_macros.get(window.NativeWindowHandle)
        if not pending or not gui.IsWindow(pending[3]):
            executor._require_no_modal(window)
    with reader._editor(executor, modal_check=check_modal) as (_, main):
        yield main


def write_macro(executor, request: dict) -> dict:
    """写入宏、编译并核对工程中的编号和执行方式。"""
    with _target_editor(executor) as target:
        main = target.NativeWindowHandle
        project = reader._window_context(reader._editor_title(target))["project"]
        pending = getattr(executor, "_pending_macros", {}).get(main)
        if pending and main == pending[0] and project == pending[1] and gui.IsWindow(pending[3]):
            _, _, manager, editor, number, name = pending
            if (set(_dialogs(main)) != {manager, editor}
                    or _find_dialog(main, "编辑器", manager) != editor or _find_dialog(main, "宏指令", 0) != manager
                    or request["macro_id"] not in (None, number) or request["name"] != name
                    or _text_field(editor, 1005).Value != str(number) or _text_field(editor, 1003).Value != name):
                raise RuntimeError("请先处理上次未完成的宏编译。")
        else:
            manager = _open_manager(main)
            entries = _rows(manager)
            try:
                number = _destination(entries, request)
            except ValueError:
                _leave(manager, 2, "离开")
                raise
            editor = _show_editor(main, manager, entries.get(number))
            if number in entries and _text_field(editor, 1005).Value != str(number):
                raise RuntimeError("选中的宏编号与请求不一致。")
        _apply(editor, request, number)
        executor._pending_macros[main] = (main, project, manager, editor, number, request["name"])
        lines = _compile(editor, request["code"])
        _leave(editor, 1012, "关闭")
        del executor._pending_macros[main]
        entry = _rows(manager).get(number)
        if (not entry or not entry[3] or entry[0] != request["name"]
                or ("P" in entry[1]) != (request["periodic_seconds"] is not None)
                or ("I" in entry[1]) != request["run_on_startup"]):
            raise RuntimeError("宏已编译，编号、名称或执行方式回读不一致。")
        _leave(manager, 2, "离开")
        reader._same_project(target, project)
        return {"ok": True, "macro_id": number, "name": entry[0], "compiler_output": "\n".join(lines),
                "warnings": _warnings(lines)}
