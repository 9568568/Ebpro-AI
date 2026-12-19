"""Read and update the current project's multilingual text labels."""
from __future__ import annotations

import re
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

import win32con
import win32gui as gui

from . import ebpro_canvas_reader as reader
from . import ebpro_table_import as tables
from .editor_workbook import workbook_rows, write_workbook
from .inspect_all_tabs import read_value
from .public_messages import public_text
from .editor_windows import get_related_window


def _open_library(main):
    return tables._open_manager(main, "文字库", tab="工程文件", command="文字标签", split_icon=True)


def _accept_manager(manager):
    tables._button(manager, 1, "确定")
    tables._await(lambda: True if not gui.IsWindow(manager) else None, "未能确认文字标签库已写入工程。")


def _all_languages(main):
    dialog = tables._await(lambda: tables._dialog(main, {"语言选项"}), "未能打开文字标签的语言选项。")
    combo = tables._control(dialog, "ComboBoxControl", 2068)
    def all_selected():
        value = read_value(combo, "ComboBoxControl")[0]
        return isinstance(value, str) and value.startswith("所有语言")
    if not all_selected():
        expand = combo.GetExpandCollapsePattern()
        expand.Expand()
        items = [item for child in combo.GetChildren() for item in
                 (child.GetChildren() if child.ControlTypeName == "ListControl" else [child])
                 if item.ControlTypeName == "ListItemControl" and item.Name.startswith("所有语言")]
        if len(items) != 1:
            raise RuntimeError("未找到文字标签的「所有语言」选项。")
        items[0].GetSelectionItemPattern().Select()
        expand.Collapse()
        if not all_selected():
            raise RuntimeError("未能核对文字标签的「所有语言」选项。")
    tables._button(dialog, 1, "确定")


def _read_manager(main, manager, path):
    export = tables._control(manager, "ButtonControl", 1247, name="导出为 EXCEL 文件...")
    if not export.IsEnabled:
        # Cross-check the empty-library command states observed in the editor.
        # A temporarily blocked manager or just one disabled export cannot establish an empty list.
        if (not gui.IsWindowEnabled(manager)
                or tables._control(manager, "ButtonControl", 7, name="删除全部").IsEnabled
                or tables._control(manager, "ButtonControl", 1245, name="导出文字库文件...").IsEnabled
                or not tables._control(manager, "ButtonControl", 4, name="新增...").IsEnabled):
            raise RuntimeError("文字标签库当前无法导出，未能确认现有条目。")
        return [], []
    tables._button(manager, 1247, "导出为 EXCEL 文件...")
    _all_languages(main)
    tables._file_dialog(main, "另存为", path)
    tables._complete(main, manager)
    try:
        rows = workbook_rows(path)
    except (OSError, BadZipFile, ParseError, ValueError, KeyError):
        raise RuntimeError("无法读取编辑器导出的文字标签表。") from None
    return _parse_rows(rows)


def _parse_rows(rows):
    """The editor writes one row per label and only writes cells for its actual states."""
    if not rows or rows[0][:2] != ["文字标签名称", "描述"]:
        raise ValueError("文字标签表的名称、描述列与编辑器格式不一致。")
    headers = rows[0][2:]
    columns = [re.fullmatch(r"(.+), 状态 ([0-9]+)", header) for header in headers]
    if not columns or any(column is None for column in columns):
        raise ValueError("无法识别文字标签表的语言和状态列。")
    languages = [column[1] for column in columns if column[2] == "0"]
    width = len(languages)
    if (not width or len(set(languages)) != width or len(columns) % width
            or any(column[1] != languages[i % width] or column[2] != str(i // width)
                   for i, column in enumerate(columns))):
        raise ValueError("文字标签表的语言或状态列不完整。")
    entries = []
    for row in rows[1:]:
        if not 2 < len(row) <= len(rows[0]) or not row[0] or (len(row) - 2) % width:
            raise ValueError("文字标签行的名称、状态或语言列不完整。")
        entries.append({"name": row[0], "description": row[1],
                        "states": [row[i:i + width] for i in range(2, len(row), width)]})
    return languages, entries


def _write_labels(path, languages, entries):
    state_count = max(len(entry["states"]) for entry in entries)
    header = ["文字标签名称", "描述"] + [f"{language}, 状态 {state}" for state in range(state_count)
                               for language in languages]
    rows = [header] + [[entry["name"], entry["description"],
                        *(text for state in entry["states"] for text in state)] for entry in entries]
    return write_workbook(rows, path, sheet_name="标签")


def _empty_library_languages(main, manager, folder):
    # The empty library cannot export. A temporary editor-created row supplies
    # this project's language columns; the submitted workbook replaces it before OK.
    tables._button(manager, 4, "新增...")
    new = tables._await(lambda: tables._dialog(main, {"文字标签"}), "未能读取空文字标签库的语言设置。")
    seed_name = tables._control(new, "EditControl", 1568).GetValuePattern().Value
    if not seed_name:
        raise RuntimeError("未能读取编辑器新建的文字标签名称。")
    tables._button(new, 1, "确定")
    tables._await(lambda: True if not gui.IsWindow(new) and gui.IsWindowEnabled(manager) else None,
                  "未能读取空文字标签库的语言设置。")
    languages, seed = _read_manager(main, manager, folder / "languages.xlsx")
    if len(seed) != 1 or seed[0]["name"] != seed_name:
        raise RuntimeError("未能确认当前工程文字标签的语言列。")
    return languages


def _import_prompt(main, manager):
    prompt = tables._dialog(main, {"注意"})
    if prompt is not None:
        return prompt
    if (gui.IsWindowEnabled(manager) or gui.GetAncestor(manager, win32con.GA_ROOTOWNER) != main):
        return None
    thread = tables.win32process.GetWindowThreadProcessId(main)
    matches = tables._windows(lambda hwnd: gui.GetClassName(hwnd) == "#32770"
                              and gui.GetWindowText(hwnd) == "注意" and gui.IsWindowEnabled(hwnd)
                              and not get_related_window(hwnd, win32con.GW_OWNER)
                              and tables.win32process.GetWindowThreadProcessId(hwnd) == thread
                              and gui.GetDlgItemText(hwnd, 65535) == "删除现有的文字标签")
    return matches[0] if len(matches) == 1 else None


def _import_manager(main, manager, languages, entries, path, *, replace):
    _write_labels(path, languages, entries)
    tables._button(manager, 1248, "导入 EXCEL 文件...")
    tables._file_dialog(main, "打开", path)
    _all_languages(main)
    prompt = tables._await(lambda: _import_prompt(main, manager),
                           "未找到文字标签库导入方式的确认窗口。")
    tables._control(prompt, "TextControl", 65535, name="删除现有的文字标签")
    tables._button(prompt, 6 if replace else 7, "是(Y)" if replace else "否(N)")
    tables._await(lambda: True if not gui.IsWindow(prompt) else None,
                  "编辑器尚未结束文字标签导入方式的确认。")
    tables._complete(main, manager)


def _cancel_manager(main, manager):
    requested = set()

    def closed():
        if not gui.IsWindow(manager):
            return True
        if gui.IsWindowEnabled(manager):
            if manager not in requested:
                tables._button(manager, 2, "取消")
                requested.add(manager)
            return None
        # Dismiss only a modal child of this manager, including its file chooser.
        def owned(hwnd):
            if gui.GetClassName(hwnd) != "#32770" or not gui.IsWindowEnabled(hwnd):
                return False
            owner = get_related_window(hwnd, win32con.GW_OWNER)
            while owner and owner != main:
                if owner == manager:
                    return True
                owner = get_related_window(owner, win32con.GW_OWNER)
            return False

        for child in tables._windows(owned):
            if child not in requested:
                if (gui.GetWindowText(child) == "EasyBuilder Pro"
                        and gui.GetDlgItemText(child, 65535) == "是否要保存变更 ?"):
                    tables._button(child, 7, "否(N)")
                else:
                    gui.PostMessage(child, win32con.WM_CLOSE, 0, 0)
                requested.add(child)
        return None

    tables._await(closed, "文字标签库尚未关闭。", timeout=5)


def _entry_patches(entries):
    if not isinstance(entries, list) or not entries:
        raise ValueError("请提供至少一个文字标签。")
    patches = {}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) - {"name", "description", "text", "texts", "states"}:
            raise ValueError("文字标签仅支持 name、description、text、texts 和 states 字段。")
        name = entry.get("name")
        if (not isinstance(name, str) or not name.strip() or name.strip() != name
                or len(name.splitlines()) != 1):
            raise ValueError("文字标签名称应为单行非空文本，首尾不能有空白。")
        if name.casefold() in patches:
            raise ValueError(f"本次请求含重复文字标签名称「{name}」。")
        description = entry.get("description")
        if description is not None and not isinstance(description, str):
            raise ValueError(f"文字标签「{name}」的描述须为文本。")
        choices = entry.keys() & {"text", "texts", "states"}
        if not choices and description is not None:
            patches[name.casefold()] = (name, None, description)
            continue
        if len(choices) != 1:
            raise ValueError(f"文字标签「{name}」请在 text、texts 和 states 中指定一项。")
        key = choices.pop()
        states = entry[key]
        if key == "text":
            states = [[states]]
        elif key == "texts":
            states = [states]
        if (not isinstance(states, list) or not states
                or any(not isinstance(row, list) or not row
                       or any(not isinstance(text, str) for text in row) for row in states)):
            raise ValueError(f"文字标签「{name}」的每个状态须提供按语言顺序排列的文本。")
        patches[name.casefold()] = (name, states, description)
    return patches


def _merge_entries(existing, patches, language_count):
    """Apply the submitted language/state prefixes while preserving existing slots and order."""
    merged = {entry["name"].casefold(): {**entry,
              "states": [list(state) for state in entry["states"]]} for entry in existing}
    if len(merged) != len(existing):
        raise ValueError("当前文字标签库存在同名条目，无法唯一确定更新目标。")
    added = updated = 0
    for key, (name, states, description) in patches.items():
        if any(len(state) > language_count for state in states or ()):
            raise ValueError(f"文字标签「{name}」的文本列数超过当前工程的语言数。")
        current = merged.get(key)
        new_entry = current is None
        if current is None:
            if states is None:
                raise ValueError(f"新增文字标签「{name}」请提供文本。")
            current = merged[key] = {"name": name, "description": "", "states": []}
            added += 1
        elif name != current["name"]:
            raise ValueError(f"请使用现有文字标签的完整名称「{current['name']}」。")
        old_states = current["states"]
        new_states = [list(state) for state in old_states]
        for i, texts in enumerate(states or ()):
            if i == len(new_states):
                new_states.append([""] * language_count)
            new_states[i][:len(texts)] = texts
        new_description = current.get("description", "") if description is None else description
        if not new_entry and (new_states != old_states or new_description != current.get("description", "")):
            updated += 1
        current["states"] = new_states
        current["description"] = new_description
    return list(merged.values()), added, updated


def _verify_contents(expected, actual):
    def by_name(contents):
        languages, entries = contents
        return languages, sorted(entries, key=lambda entry: entry["name"])
    if by_name(actual) != by_name(expected):
        raise RuntimeError("文字标签库回读与预期不一致，请检查标签、状态和各语言的文本。")


def _run_library(executor, patches):
    with tables._selected_editor(executor) as editor, TemporaryDirectory(prefix="maii-labels-") as temp:
        main = editor.NativeWindowHandle
        project = reader._window_context(reader._editor_title(editor))["project"]
        folder = Path(temp)
        manager = None
        status = "not_started"
        added = updated = 0
        close_error = None
        try:
            try:
                manager = _open_library(main)
                languages, entries = _read_manager(main, manager, folder / "before.xlsx")
                if patches is not None:
                    if not languages:
                        status = "staging"
                        languages = _empty_library_languages(main, manager, folder)
                    merged, added, updated = _merge_entries(entries, patches, len(languages))
                    if added or updated:
                        status = "staging"
                        replace = bool(updated) or not entries
                        submitted = merged if replace else merged[len(entries):]
                        _import_manager(main, manager, languages, submitted, folder / "labels.xlsx",
                                        replace=replace)
                        expected = (languages, merged)
                        _verify_contents(expected, _read_manager(main, manager, folder / "staged.xlsx"))
                        status = "unconfirmed"
                        _accept_manager(manager)
                        manager = None
                        reader._same_project(editor, project, settle_timeout=2)
                        manager = _open_library(main)
                        languages, entries = _read_manager(main, manager, folder / "after.xlsx")
                        _verify_contents(expected, (languages, entries))
                        status = "verified"
                    else:
                        status = "unchanged"
            finally:
                if manager is not None and gui.IsWindow(manager):
                    try:
                        _cancel_manager(main, manager)
                    except Exception as exc:
                        close_error = exc
            if close_error:
                raise close_error
            reader._same_project(editor, project, settle_timeout=2)
        except Exception as exc:
            status_text = {
                "not_started": "本次未提交写入。",
                "staging": "未提交文字标签库更改。",
                "unconfirmed": "已请求写入，工程回读尚未确认。",
                "verified": "文字标签已写入并通过回读核对。",
                "unchanged": "文字标签已一致，无需写入。",
            }[status]
            closed = "未能关闭文字标签库，请手动关闭。" if close_error else "文字标签库已关闭。"
            reason = "" if exc is close_error else public_text(exc)
            error = (ValueError if isinstance(exc, ValueError) and status in {"not_started", "staging"}
                     else RuntimeError)
            raise error(f"{reason}{status_text if patches is not None else ''}{closed}") from None
        result = {"ok": True, "project": project, "manager_closed": True,
                  "languages": languages, "entries": entries, "total_count": len(entries)}
        if patches is not None:
            result.update(write_status=status, added_count=added, updated_count=updated)
        return result


def read_label_library(executor):
    return _run_library(executor, None)


def configure_label_library(executor, entries):
    return _run_library(executor, _entry_patches(entries))
