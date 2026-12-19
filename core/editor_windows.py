"""Win32 window probes and diagnostics shared by editor operations."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from functools import lru_cache
import os

from .public_messages import public_text


@lru_cache(maxsize=1)
def _user32():
    api = ctypes.WinDLL("user32", use_last_error=True)
    api.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
    api.GetWindow.restype = wintypes.HWND
    api.IsHungAppWindow.argtypes = (wintypes.HWND,)
    api.IsHungAppWindow.restype = wintypes.BOOL
    return api


def get_related_window(hwnd: int, relation: int) -> int | None:
    """GetWindow can legitimately return NULL without setting a last error."""
    import win32gui

    get_window = _user32().GetWindow
    # use_last_error installs this value with SetLastError on the calling
    # thread immediately before entering GetWindow.
    ctypes.set_last_error(0)
    result = get_window(hwnd, relation)
    if not result and (code := ctypes.get_last_error()):
        raise win32gui.error(code, "GetWindow", ctypes.FormatError(code).strip())
    return result or None


def is_hung_window(hwnd: int) -> bool:
    return bool(_user32().IsHungAppWindow(hwnd))


def process_elevated(pid: int) -> bool | None:
    """Read TokenElevation. An exited or inaccessible process is unknown."""
    import win32api
    import win32con
    import win32security

    process = None
    try:
        process = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        token = win32security.OpenProcessToken(process, win32con.TOKEN_QUERY)
        try:
            return bool(win32security.GetTokenInformation(token, win32security.TokenElevation))
        finally:
            token.Close()
    except (OSError, win32api.error):
        return None
    finally:
        if process is not None:
            process.Close()


_ELEVATION_WARNING = "Maii 服务与 EasyBuilder Pro 的权限级别不一致，请以相同权限运行服务与编辑器。"
_HUNG_MESSAGE = "EasyBuilder Pro 无响应，请恢复编辑器后重试。"


def window_permissions(editor_pid: int | None) -> dict:
    service = process_elevated(os.getpid())
    editor = process_elevated(editor_pid) if editor_pid is not None else None
    mismatch = service != editor if service is not None and editor is not None else None
    return {"service_elevated": service, "editor_elevated": editor, "elevation_mismatch": mismatch,
            "window_access_warning": _ELEVATION_WARNING if mismatch else None}


def window_error_code(exc) -> int | None:
    code = getattr(exc, "winerror", None)
    if code is None:
        code = getattr(exc, "hresult", None)
    if isinstance(code, int):
        unsigned = code & 0xffffffff
        return unsigned & 0xffff if unsigned >> 16 == 0x8007 else code
    return None


def modal_state(hwnd: int) -> tuple[bool, str]:
    import win32con
    import win32gui

    popup = get_related_window(hwnd, win32con.GW_ENABLEDPOPUP)
    visible = popup and popup != hwnd and win32gui.IsWindowVisible(popup)
    title = win32gui.GetWindowText(popup) if visible else ""
    blocking = visible and (title or win32gui.GetClassName(popup) != "Qt5QWindowToolSaveBitsOwnDC")
    return bool(blocking or not win32gui.IsWindowEnabled(hwnd)), public_text(title)


def _window_summary(hwnd: int, pid: int | None) -> dict:
    import win32gui
    import win32process

    target = {"hwnd": hwnd, "pid": pid, "title": ""}
    if hwnd:
        try:
            if pid is None:
                target["pid"] = win32process.GetWindowThreadProcessId(hwnd)[1]
            target["title"] = public_text(win32gui.GetWindowText(hwnd))[:160]
        except (OSError, win32gui.error):
            pass  # The original operation remains the source of the error.
    return target


class EditorWindowError(RuntimeError):
    def __init__(self, reason: str, message: str, stage: str, hwnd: int, *, pid=None, **details):
        target = _window_summary(hwnd, pid)
        summary = f"阶段 {stage}，目标 HWND={hwnd}"
        if target["pid"] is not None:
            summary += f"，PID={target['pid']}"
        if target["title"]:
            summary += f"，窗口「{target['title']}」"
        if details.get("api"):
            summary += f"，API={details['api']}"
        if details.get("winerror") is not None:
            summary += f"，Windows 错误码={details['winerror']}"
        text = f"{message}（{summary}）"
        super().__init__(text)
        self.details = {"reason": reason, "message": text, "stage": stage, "target": target, **details}


def modal_blocked(hwnd: int, title: str) -> EditorWindowError:
    name = f"「{title}」" if title else "待处理的对话框"
    return EditorWindowError("modal_dialog", f"EasyBuilder Pro 有{name}，请先关闭后再继续。",
                             "modal_check", hwnd, modal_dialog_title=title)


def window_unresponsive(hwnd: int, stage: str, *, pid=None, **details) -> EditorWindowError:
    return EditorWindowError("editor_unresponsive", _HUNG_MESSAGE, stage, hwnd, pid=pid, **details)


def window_failure(hwnd: int, stage: str, exc, *, pid=None, uia=False) -> EditorWindowError:
    import win32gui

    code = window_error_code(exc)
    details = {"winerror": code} if code is not None else {}
    if function := getattr(exc, "funcname", None):
        details["api"] = function
    if (stage == "window_probe" and code in (258, 1460)) or (uia and is_hung_window(hwnd)):
        return window_unresponsive(hwnd, stage, pid=pid, **details)
    if uia:
        try:
            blocked, title = modal_state(hwnd)
        except (OSError, win32gui.error):
            blocked = False
        if blocked:
            return modal_blocked(hwnd, title)
    # A token mismatch is diagnostic evidence. Do not treat an unknown token
    # or a failure unrelated to UIA as proof of a privilege mismatch.
    if uia or code == 5:
        if pid is None:
            pid = _window_summary(hwnd, None)["pid"]
        permissions = window_permissions(pid)
        if permissions["elevation_mismatch"] and (code == 5 or not permissions["service_elevated"]):
            return EditorWindowError("elevation_mismatch", _ELEVATION_WARNING, stage, hwnd, pid=pid,
                                     **details, **permissions)
        if code == 5:
            return EditorWindowError("access_denied", "Windows 拒绝访问 EasyBuilder Pro，请核对进程权限。",
                                     stage, hwnd, pid=pid, **details, **permissions)
    message = "EasyBuilder Pro 界面控件树读取失败，请检查编辑器及当前窗口状态。" if uia else "EasyBuilder Pro 窗口操作失败。"
    reason = "uia_tree_failed" if uia else "window_operation_failed"
    return EditorWindowError(reason, message, stage, hwnd, pid=pid, **details)
