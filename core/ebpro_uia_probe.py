"""Structured local UIA probe actions executed inside the desktop app's session."""
from __future__ import annotations

import ctypes
import hashlib
import json
from pathlib import Path
import re
import time

if __package__:
    from .clipboard_sniffer import capture_custom_formats
    from .inspect_all_tabs import scan_dialog
    from .template_profiler import save_profile
    from .windows_input import double_click_screen
else:
    from clipboard_sniffer import capture_custom_formats
    from inspect_all_tabs import scan_dialog
    from template_profiler import save_profile
    from windows_input import double_click_screen

PROBE_DIR = Path(__file__).resolve().parents[1] / ".local" / "probe_samples"
ALLOWED_KEYS = {"{Delete}", "{Escape}", "{Ctrl}a", "{Ctrl}c", "{Ctrl}z", "{Enter}"}
SAMPLE_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")


def _sample_name(name: str) -> str:
    if not isinstance(name, str) or not SAMPLE_RE.fullmatch(name):
        raise ValueError("sample 名称只允许字母、数字、下划线、点或短横线。")
    return name


def _find_dialog(main_win, sub_name: str = "属性"):
    dlg = main_win.WindowControl(searchDepth=1, SubName=sub_name)
    if dlg.Exists(0.4, 0.05):
        return dlg
    for child in main_win.GetChildren():
        if child.ControlTypeName == "WindowControl" and child.Name:
            return child
    return None


def _walk_bounded(root, *, max_depth: int = 6, top_max_y: int | None = None):
    """Fast BFS/DFS over UIA tree with depth and optional top-band filtering."""
    stack = [(root, 0)]
    while stack:
        node, depth = stack.pop()
        if depth > max_depth:
            continue
        if depth > 0:
            yield node, depth
        if depth == max_depth:
            continue
        # Skip heavy dockable galleries/trees when searching the ribbon band.
        if depth >= 2 and top_max_y is not None:
            try:
                rect = node.BoundingRectangle
                if rect.top > top_max_y and rect.bottom > top_max_y:
                    continue
            except Exception:
                pass
        try:
            children = node.GetChildren()
        except Exception:
            continue
        for child in reversed(children):
            stack.append((child, depth + 1))


def _combo_options(control) -> list[str]:
    options = []
    try:
        expand = control.GetExpandCollapsePattern()
        if expand is not None:
            expand.Expand()
            time.sleep(0.12)
            for item in control.GetChildren():
                if item.ControlTypeName == "ListControl":
                    options = [li.Name for li in item.GetChildren() if li.Name]
                    break
            if not options:
                options = [li.Name for li in control.GetChildren()
                           if li.ControlTypeName == "ListItemControl" and li.Name]
            expand.Collapse()
            time.sleep(0.05)
    except Exception:
        pass
    return options


def _check_click_target(executor, main_win, x, y, *, canvas=None):
    """A global mouse click must still land in the selected editor."""
    import win32con
    import win32gui

    hwnd = executor._checked_editor_hwnd(main_win)
    hit = win32gui.WindowFromPoint((x, y))
    if not hit or win32gui.GetAncestor(hit, win32con.GA_ROOTOWNER) != hwnd:
        raise RuntimeError("点击位置不属于所选编辑器，请核对窗口位置。")
    if canvas is not None:
        child = canvas.NativeWindowHandle
        if not child or (hit != child and not win32gui.IsChild(child, hit)):
            raise RuntimeError("点击位置不属于当前画布。")


def run_probe_action(executor, action: str, params: dict | None = None) -> dict:
    """Execute one structured UIA probe action while holding executor._lock."""
    params = params or {}
    with executor._lock:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            main_win = executor._main_window(auto)

            if action == "inspect_ui":
                main_win.SetActive()
                canvas_rect = None
                try:
                    canvas = executor._focus_canvas(main_win)
                    r = canvas.BoundingRectangle
                    canvas_rect = {"left": r.left, "top": r.top, "right": r.right, "bottom": r.bottom,
                                   "width": r.right - r.left, "height": r.bottom - r.top}
                except Exception:
                    pass
                dialogs = [c.Name for c in main_win.GetChildren()
                           if c.ControlTypeName == "WindowControl" and c.Name]
                return {"main_window": main_win.Name, "canvas": canvas_rect, "dialogs": dialogs}

            if action == "list_controls":
                main_win.SetActive()
                max_depth = int(params.get("max_depth", 6))
                top_max_y = params.get("top_max_y")
                if top_max_y is not None:
                    top_max_y = int(top_max_y)
                name_filter = params.get("filter")
                items = []
                for ctrl, depth in _walk_bounded(main_win, max_depth=max_depth, top_max_y=top_max_y):
                    try:
                        if ctrl.IsOffscreen:
                            continue
                        name = ctrl.Name or ""
                        if not name and params.get("only_named", True):
                            continue
                        if name_filter and name_filter not in name:
                            continue
                        r = ctrl.BoundingRectangle
                        if top_max_y is not None and r.top > top_max_y:
                            continue
                        items.append({
                            "depth": depth,
                            "type": ctrl.ControlTypeName,
                            "class": ctrl.ClassName,
                            "name": name,
                            "id": ctrl.AutomationId,
                            "rect": [r.left, r.top, r.right, r.bottom],
                        })
                    except Exception:
                        continue
                return {"count": len(items), "controls": items}

            if action == "click_any":
                main_win.SetActive()
                target_name = params.get("name", "")
                exact = bool(params.get("exact", True))
                max_depth = int(params.get("max_depth", 8))
                top_max_y = params.get("top_max_y")
                if top_max_y is not None:
                    top_max_y = int(top_max_y)
                index = int(params.get("index", 0))
                matches = []
                for ctrl, _ in _walk_bounded(main_win, max_depth=max_depth, top_max_y=top_max_y):
                    try:
                        if ctrl.IsOffscreen:
                            continue
                        name = ctrl.Name or ""
                        if (exact and name == target_name) or (not exact and target_name in name):
                            matches.append(ctrl)
                    except Exception:
                        continue
                if index >= len(matches):
                    raise RuntimeError(f"未找到控件 {target_name!r}（匹配 {len(matches)} 个）。")
                target = matches[index]
                r = target.BoundingRectangle
                _check_click_target(executor, main_win, (r.left + r.right) // 2, (r.top + r.bottom) // 2)
                target.Click()
                time.sleep(float(params.get("wait", 0.3)))
                dlg = _find_dialog(main_win, params.get("dialog_sub_name", "属性"))
                return {"ok": True, "clicked": target.Name, "type": target.ControlTypeName,
                        "rect": [r.left, r.top, r.right, r.bottom], "dialog": dlg.Name if dlg else None}

            if action == "screen_click":
                main_win.SetActive()
                sx, sy = int(params["x"]), int(params["y"])
                _check_click_target(executor, main_win, sx, sy)
                if params.get("double"):
                    double_click_screen(sx, sy)
                else:
                    auto.Click(sx, sy)
                time.sleep(float(params.get("wait", 0.3)))
                dlg = _find_dialog(main_win, params.get("dialog_sub_name", "属性"))
                return {"ok": True, "screen": [sx, sy], "dialog": dlg.Name if dlg else None}

            if action == "dialog_scan":
                dlg = _find_dialog(main_win, params.get("dialog_sub_name", "属性"))
                if dlg is None:
                    raise RuntimeError("当前未找到打开的属性弹窗。")
                dlg.SetActive()
                report = scan_dialog(auto, dlg)
                if params.get("combo_options"):
                    for rec in report["controls"]:
                        if rec["ControlType"] == "ComboBoxControl":
                            try:
                                executor._select_dialog_tab(dlg, rec["TabName"])
                                ctrl, _ = executor._find_property_control(
                                    dlg, rec["AutomationId"] or rec["Name"])
                                rec["Options"] = _combo_options(ctrl)
                            except Exception:
                                rec["Options"] = []
                return report

            if action == "dialog_apply":
                dlg = _find_dialog(main_win, params.get("dialog_sub_name", "属性"))
                if dlg is None:
                    raise RuntimeError("当前未找到打开的属性弹窗。")
                dlg.SetActive()
                for tab_name, fields in (params.get("properties") or {}).items():
                    if not fields:
                        continue
                    executor._select_dialog_tab(dlg, tab_name)
                    for identifier, value in fields.items():
                        if value is not None:
                            ctrl, kind = executor._find_property_control(dlg, identifier)
                            executor._write_dialog_control(ctrl, kind, value)
                button = params.get("close")
                if button == "ok":
                    executor._require_control(dlg.ButtonControl(AutomationId="1"), "确定按钮 1").Click()
                    time.sleep(0.25)
                elif button == "cancel":
                    executor._require_control(dlg.ButtonControl(AutomationId="2"), "取消按钮 2").Click()
                    time.sleep(0.25)
                return {"ok": True, "dialog_open": dlg.Exists(0.15, 0.05)}

            if action in {"canvas_click", "canvas_dblclick"}:
                main_win.SetActive()
                canvas = executor._focus_canvas(main_win)
                rect = canvas.BoundingRectangle
                if "x" in params and "y" in params:
                    sx = int(rect.left + int(params["x"]))
                    sy = int(rect.top + int(params["y"]))
                else:
                    rx = float(params.get("ratio_x", 0.5))
                    ry = float(params.get("ratio_y", 0.5))
                    sx = int(rect.left + (rect.right - rect.left) * rx)
                    sy = int(rect.top + (rect.bottom - rect.top) * ry)
                _check_click_target(executor, main_win, sx, sy, canvas=canvas)
                if action == "canvas_dblclick":
                    double_click_screen(sx, sy)
                else:
                    auto.Click(sx, sy)
                time.sleep(float(params.get("wait", 0.25)))
                dlg = _find_dialog(main_win, params.get("dialog_sub_name", "属性"))
                return {"ok": True, "screen": [sx, sy], "dialog": dlg.Name if dlg else None}

            if action == "send_keys":
                keys = params.get("keys", "")
                if keys not in ALLOWED_KEYS:
                    raise ValueError(f"不支持的快捷键：{keys!r}，允许：{sorted(ALLOWED_KEYS)}")
                main_win.SetActive()
                canvas = executor._focus_canvas(main_win)
                canvas.SendKeys(keys, waitTime=0.15)
                return {"ok": True, "keys": keys}

            if action == "copy_sample":
                name = _sample_name(params.get("name", ""))
                main_win.SetActive()
                canvas = executor._focus_canvas(main_win)
                before_seq = ctypes.windll.user32.GetClipboardSequenceNumber()
                canvas.SendKeys("{Ctrl}c", waitTime=0.1)
                deadline = time.monotonic() + 2.5
                while ctypes.windll.user32.GetClipboardSequenceNumber() == before_seq:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Ctrl+C 未更新剪贴板；请确认画布中已选中目标控件。")
                    time.sleep(0.05)
                time.sleep(0.08)
                formats = capture_custom_formats()
                eb_formats = [(fid, fname, raw) for fid, fname, raw in formats if fname == "EBClipboardObject"]
                if not eb_formats:
                    raise RuntimeError(f"剪贴板未包含 EBClipboardObject，当前格式：{[n for _, n, _ in formats]}")
                PROBE_DIR.mkdir(parents=True, exist_ok=True)
                fid, fname, raw = eb_formats[0]
                bin_path = PROBE_DIR / f"{name}.bin"
                meta_path = PROBE_DIR / f"{name}.json"
                bin_path.write_bytes(raw)
                digest = hashlib.sha256(raw).hexdigest()
                meta = {"name": name, "format_id": fid, "format_name": fname,
                        "byte_length": len(raw), "sha256": digest, "file": bin_path.name}
                meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                return meta

            if action == "save_profile":
                widget_type = params.get("type", "")
                display_name = params.get("display_name", "")
                name_a = _sample_name(params.get("sample_a", ""))
                name_b = _sample_name(params.get("sample_b", ""))
                meta_a = json.loads((PROBE_DIR / f"{name_a}.json").read_text(encoding="utf-8"))
                meta_b = json.loads((PROBE_DIR / f"{name_b}.json").read_text(encoding="utf-8"))
                raw_a = (PROBE_DIR / meta_a["file"]).read_bytes()
                raw_b = (PROBE_DIR / meta_b["file"]).read_bytes()
                schema = save_profile(
                    widget_type,
                    display_name,
                    [(meta_a["format_id"], meta_a["format_name"], raw_a)],
                    [(meta_b["format_id"], meta_b["format_name"], raw_b)],
                )
                return {"ok": True, "ready": schema["ready"], "schema": schema}

            raise ValueError(f"未知的探针动作：{action!r}")
