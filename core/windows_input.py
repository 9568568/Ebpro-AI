"""Native SendInput mouse events, with the complete x86/x64 INPUT union."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import time


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("data",)
    _fields_ = [("type", wintypes.DWORD), ("data", INPUTUNION)]


def _mouse_click():
    # Keep this signature local. uiautomation.SendKeys uses a different
    # ctypes INPUT class through ctypes.windll.user32.SendInput.
    send_input = ctypes.WinDLL("user32").SendInput
    send_input.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    send_input.restype = wintypes.UINT
    events = (INPUT * 2)()
    events[0].mi.dwFlags = 0x0002  # LEFTDOWN; type=0 is INPUT_MOUSE
    events[1].mi.dwFlags = 0x0004  # LEFTUP
    sent = send_input(2, events, ctypes.sizeof(INPUT))
    if sent != 2:
        raise RuntimeError(f"SendInput 未完整提交鼠标事件：{sent}/2。")


def checked_click(point, *, owner, foreground=None):
    """Click only if the checked window and hit-test survive cursor motion."""
    import win32api
    import win32con
    import win32gui

    hit = win32gui.WindowFromPoint(point)
    def valid():
        return (hit and win32gui.GetAncestor(hit, win32con.GA_ROOT) == owner
                and win32gui.GetForegroundWindow() in (foreground or (owner,)))
    if not valid():
        raise RuntimeError("目标窗口失去焦点或点击位置被遮挡。")
    win32api.SetCursorPos(point)
    if not valid() or win32gui.WindowFromPoint(point) != hit or win32api.GetCursorPos() != point:
        raise RuntimeError("点击前鼠标位置或目标窗口已变化。")
    _mouse_click()


def double_click_screen(x: int, y: int):
    import win32api

    win32api.SetCursorPos((x, y))
    time.sleep(0.08)
    if win32api.GetCursorPos() != (x, y):
        raise RuntimeError("鼠标未到达控件中心，停止双击。")
    for _ in range(2):
        _mouse_click()
        time.sleep(0.05)
