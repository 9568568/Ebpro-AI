"""Append a complete configuration workbook using the editor's Import command."""
from contextlib import contextmanager
from pathlib import Path
import re
import time

import uiautomation as auto
import win32api
import win32con
import win32gui as gui
import win32process

from . import ebpro_canvas_reader as reader
from .ebpro_preview import _capture_client, _post_click, _target_point
from .editor_workbook import _records, matching_table_headers, verify_workbook_append, workbook_rows, write_workbook
from .image_detector import _ocr_blocks
from .public_messages import public_text
from .editor_windows import get_related_window


# Captions, IDs and message text observed in the editor's two list managers.
_TABLES = {
    "sampling": ("资料取样", 1147, 1146, 1289, "是否要删除现有的资料取样 ?"),
    "alarms": ("事件登录", 7, 2278, 1290, "删除现有的事件登录 ?"),
}


def _windows(predicate):
    matches = []

    def visit(hwnd, _):
        if gui.IsWindowVisible(hwnd) and predicate(hwnd):
            matches.append(hwnd)

    gui.EnumWindows(visit, None)
    return matches


@contextmanager
def _selected_editor(executor):
    with reader._editor(executor) as (_, main):
        yield main


def _await(check, message, timeout=12):
    value = reader._poll(timeout, check)
    if value is None:
        raise RuntimeError(message)
    return value


def _dialog(main, titles, *, active_manager=None):
    thread_process = win32process.GetWindowThreadProcessId(main)

    def belongs(hwnd):
        if (gui.GetClassName(hwnd) != "#32770" or not gui.IsWindowEnabled(hwnd)
                or win32process.GetWindowThreadProcessId(hwnd) != thread_process):
            return False
        title = gui.GetWindowText(hwnd)
        if title not in titles:
            return False
        if gui.GetAncestor(hwnd, win32con.GA_ROOTOWNER) == main:
            return True
        # The event manager's verified append prompt has no owner. Require its
        # exact body on the editor thread and the active, owned manager beside it.
        return (title == "注意" and not get_related_window(hwnd, win32con.GW_OWNER)
                and gui.GetDlgItemText(hwnd, 65535) == _TABLES["alarms"][-1]
                and (active_manager is not None or _dialog(main, {"事件登录"}) is not None))

    dialogs = _windows(belongs)
    if len(dialogs) > 1:
        raise RuntimeError("有多个相同的设置窗口，请检查当前工程。")
    return dialogs[0] if dialogs else None


def _open_manager(main, title, *, tab="资料/历史", command=None, split_icon=False):
    if gui.IsIconic(main):
        gui.ShowWindow(main, win32con.SW_RESTORE)
    # A folded ribbon renders a separate strip outside the main client image.
    # Use the editor's own accessibility action before looking for a list.
    root = auto.ControlFromHandle(main)
    expand = root.MenuItemControl(searchDepth=5, Name="展开功能区")
    if expand.Exists(maxSearchSeconds=.15, searchIntervalSeconds=.05):
        if not expand.IsEnabled or not gui.IsWindowEnabled(main):
            raise RuntimeError("请先处理当前编辑器中的提示。")
        expand.GetInvokePattern().Invoke()
        expanded = root.MenuItemControl(searchDepth=5, Name="最小化功能区")
        if not expanded.Exists(maxSearchSeconds=2, searchIntervalSeconds=.05):
            raise RuntimeError("未能确认编辑器功能区已展开。")
    # The custom ribbon exposes its captions as pixels. Search only its top strip,
    # not similarly named controls on the canvas. File and manager controls use UIA.
    for select_tab in (True, False):
        pixels = _capture_client(main)[:185, :1450]
        entries = _ocr_blocks(pixels)
        tools = [r for r in entries if r[0].y > 30 and r[0].y < 142]
        point = _target_point(tools, {command or title}, 0, 0)
        if point:
            if split_icon:
                # The large split button runs the command from the icon above its caption.
                box = next(box for box, label, score in tools
                           if score >= .65 and "".join(label.split()) == command)
                point = point[0], box.y - box.height
            try:
                _post_click(main, point)
            except gui.error as exc:
                if exc.winerror != 1460:
                    raise
            return _await(lambda: _dialog(main, {title}), "未能打开工程配置列表。")
        point = _target_point(entries, {tab}, 0, 0)
        if not select_tab or not point:
            break
        _post_click(main, point)
        time.sleep(.25)
    raise RuntimeError(f"请展开编辑器中的「{tab}」工具栏后再试。")


def _control(hwnd, kind, ident, *, name=None):
    root = auto.ControlFromHandle(hwnd)
    kwargs = dict(AutomationId=str(ident), searchDepth=9)
    if name is not None:
        kwargs["Name"] = name
    control = getattr(root, kind)(**kwargs)
    if not control.Exists(maxSearchSeconds=2, searchIntervalSeconds=.05):
        raise RuntimeError("未找到所需的配置项，请检查编辑器设置窗口。")
    return control


def _button(hwnd, ident, name):
    # Windows file dialogs can expose IDOK as a split button; the primary
    # action is still on its left, under the same verified caption and ID.
    if ident == 1 and name in {"打开(O)", "保存(S)"}:
        button = _control(hwnd, "Control", ident, name=name)
        if button.ControlTypeName not in {"ButtonControl", "SplitButtonControl"}:
            raise RuntimeError("未能核对文件选择窗口的确认按钮。")
    else:
        button = _control(hwnd, "ButtonControl", ident, name=name)
    target = button.NativeWindowHandle
    if (not target or gui.GetAncestor(target, win32con.GA_ROOT) != hwnd
            or not gui.IsWindowEnabled(hwnd) or not gui.IsWindowEnabled(target)):
        raise RuntimeError("当前编辑器按钮不可操作。")
    _, _, width, height = gui.GetClientRect(target)
    point = win32api.MAKELONG(width // 2, height // 2)
    gui.PostMessage(target, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, point)
    gui.PostMessage(target, win32con.WM_LBUTTONUP, 0, point)


def _count(manager, ident):
    text = _control(manager, "TextControl", ident).Name
    match = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", text)
    if not match:
        raise RuntimeError("未能识别配置列表的记录数。")
    return int(match[1]), int(match[2])


def _file_dialog(main, title, path, deletion_prompt=None):
    dialog = _await(lambda: _dialog(main, {title, "注意", "EasyBuilder Pro"}),
                    "未找到文件选择窗口，请检查编辑器。")
    if gui.GetWindowText(dialog) != title:
        if deletion_prompt is None:
            raise RuntimeError("编辑器有待确认的提示，已停止汇入。")
        _control(dialog, "TextControl", 65535, name=deletion_prompt)
        _button(dialog, 7, "否(N)")
        dialog = _await(lambda: _dialog(main, {title}), "未找到追加配置的文件选择窗口。")
    opening = title == "打开"
    edit = _control(dialog, "EditControl", 1148 if opening else 1001).GetValuePattern()
    edit.SetValue(str(path))
    if edit.Value != str(path):
        raise RuntimeError("未能核对配置表文件名。")
    _button(dialog, 1, "打开(O)" if opening else "保存(S)")


def _complete(main, manager, deletion_prompt=None):
    def notice():
        return _dialog(main, {"EasyBuilder Pro", "注意"})

    popup = _await(notice, "未收到编辑器完成确认，请检查配置列表。", 45)
    message = _control(popup, "TextControl", 65535).Name
    if deletion_prompt and message == deletion_prompt:
        _button(popup, 7, "否(N)")
        popup = _await(lambda: _dialog(main, {"EasyBuilder Pro"})
                       if not gui.IsWindow(popup) else None, "未收到配置追加确认。", 45)
        message = _control(popup, "TextControl", 65535).Name
    if message != "成功":
        raise RuntimeError("编辑器未确认操作成功，请查看当前提示。")
    _button(popup, 2, "确定")
    _await(lambda: True if not gui.IsWindow(popup) and gui.IsWindowEnabled(manager) else None,
           "配置列表尚未就绪。")


def _export(main, manager, ident, path):
    if path.exists():
        raise RuntimeError("核对文件已存在，请重新发起导入。")
    _button(manager, ident, "导出...")
    _file_dialog(main, "另存为", path)
    _complete(main, manager)
    if not path.is_file():
        raise RuntimeError("未取得配置列表的核对文件。")


def _missing_records(kind, rows, before):
    header, requested = _records(kind, rows)
    old_header, old = _records(kind, workbook_rows(before))
    if not matching_table_headers(kind, header, old_header):
        raise RuntimeError("工程配置表头与待导入记录不一致。")
    def key(record):
        return tuple(map(tuple, record)) if kind == "sampling" else tuple(record)
    positions = {key(record): index for index, record in reversed(list(enumerate(old, 1)))}
    missing, indices = [], []
    for record in requested:
        value = key(record)
        if value not in positions:
            missing.append(record)
            positions[value] = len(old) + len(missing)
        indices.append(positions[value])
    new_rows = [row for group in missing for row in group] if kind == "sampling" else missing
    return indices, len(missing), header + new_rows


def _check_history_folders(rows, before):
    def folders(table):
        for group in _records("sampling", table)[1]:
            # A channel can itself be named "Folder Name". Only inspect
            # settings following a History File section in the same group.
            history = False
            for row in group:
                if row[:2] == ["", "History File"]:
                    history = True
                elif history and row[:3] == ["", "", "Folder Name"] and len(row) >= 4:
                    yield row[3].strip().casefold()

    requested = set(folders(rows))
    if requested and requested.intersection(folders(workbook_rows(before))):
        raise ValueError("历史记录文件夹已被工程中的取样组使用，请指定其他名称。")


def _close_manager(main, manager, deletion_prompt):
    requested = set()

    def closed():
        if not gui.IsWindow(manager):
            return True
        popup = _dialog(main, {"打开", "另存为", "EasyBuilder Pro", "注意"}, active_manager=manager)
        target = popup or (manager if gui.IsWindowEnabled(manager) else None)
        if target and target not in requested:
            try:
                if (popup and gui.GetWindowText(popup) in {"注意", "EasyBuilder Pro"}
                        and gui.GetDlgItemText(popup, 65535) == deletion_prompt):
                    _button(popup, 7, "否(N)")
                else:
                    gui.PostMessage(target, win32con.WM_CLOSE, 0, 0)
            except gui.error as exc:
                if exc.winerror != 1400:
                    raise
            requested.add(target)
        return None

    _await(closed, "配置列表尚未关闭。", timeout=4)


def import_workbook(executor, kind: str, path: Path, *, reuse_existing=False) -> dict:
    """向当前工程追加记录，并逐项回读核对。"""
    title, import_id, export_id, count_id, deletion_prompt = _TABLES[kind]
    path = Path(path).resolve(strict=True)
    rows = workbook_rows(path)
    added = (sum(row[:1] == ["Data Sampling"] for row in rows)
             if kind == "sampling" else len(rows) - 2)
    with _selected_editor(executor) as editor:
        main = editor.NativeWindowHandle
        project = reader._window_context(reader._editor_title(editor), main_win=editor)["project"]
        manager = _open_manager(main, title)
        write_status = "not_started"
        close_error = None
        try:
            try:
                count, limit = _count(manager, count_id)
                if added < 1 or (not reuse_existing and count + added > limit):
                    raise ValueError("追加后的记录数超出当前工程上限。")
                before = path.with_name("before.xlsx") if count else None
                after = path.with_name("after.xlsx")
                indices = None
                if before:
                    _export(main, manager, export_id, before)
                    new_rows = rows
                    if reuse_existing:
                        indices, added, new_rows = _missing_records(kind, rows, before)
                        if added:
                            path = write_workbook(new_rows, path.with_name("additional.xlsx"),
                                                  sheet_name="Event" if kind == "alarms" else "sheet1")
                    if kind == "sampling" and added:
                        _check_history_folders(new_rows, before)
                if count + added > limit:
                    raise ValueError("追加后的记录数超出当前工程上限。")
                if added:
                    _button(manager, import_id, "导入...")
                    write_status = "unconfirmed"
                    _file_dialog(main, "打开", path, deletion_prompt)
                    _complete(main, manager, deletion_prompt)
                    write_status = "written_unverified"
                    if _count(manager, count_id)[0] != count + added:
                        raise RuntimeError("追加后的配置数量与请求不一致，请检查编辑器。")
                    _export(main, manager, export_id, after)
                    result = verify_workbook_append(kind, before, path, after)
                    if result["previous_count"] != count or result["imported_count"] != added:
                        raise RuntimeError("配置列表与导出的记录数量不一致。")
                    write_status = "verified"
                else:
                    result = {"previous_count": count, "total_count": count, "imported_count": 0}
                if indices is not None:
                    result["indices"] = indices
            finally:
                try:
                    _close_manager(main, manager, deletion_prompt)
                except Exception as exc:
                    close_error = exc
            if close_error is not None:
                raise close_error
            reader._same_project(editor, project, settle_timeout=2)
        except Exception as exc:
            status = {
                "not_started": "本次未提交写入。",
                "unconfirmed": "已发起导入，写入结果未确认。",
                "written_unverified": "编辑器已确认写入，回读核对未通过。",
                "verified": "配置已写入并通过回读核对。",
            }[write_status]
            dialog = "配置列表已关闭。" if close_error is None else "未能关闭配置列表，请手动关闭。"
            reason = "" if exc is close_error else public_text(exc)
            error = ValueError if isinstance(exc, ValueError) and write_status == "not_started" else RuntimeError
            raise error(f"{reason}{status}{dialog}") from None
        return {"ok": True, "project": project, "write_status": write_status, "manager_closed": True, **result}
