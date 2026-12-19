"""Coordinate the desktop service and its launchers within the Windows session."""
from contextlib import ExitStack, contextmanager
import ctypes
from ctypes import wintypes
from functools import lru_cache
import math


@lru_cache(maxsize=1)
def _kernel32():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    api.CreateMutexW.restype = wintypes.HANDLE
    api.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    api.WaitForSingleObject.restype = wintypes.DWORD
    api.ReleaseMutex.argtypes = (wintypes.HANDLE,)
    api.ReleaseMutex.restype = wintypes.BOOL
    api.CloseHandle.argtypes = (wintypes.HANDLE,)
    api.CloseHandle.restype = wintypes.BOOL
    return api


@contextmanager
def service_mutex(port: int, purpose: str, timeout: float = 0):
    # Local namespace keeps the desktop session boundary. Both CLI and UI
    # name the lock by the same loopback port rather than by package path.
    api = _kernel32()
    handle = api.CreateMutexW(None, False, f"Local\\MaiiStudio.{port}.{purpose}")
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    owns = False
    try:
        milliseconds = min(0xfffffffe, math.ceil(max(0., timeout) * 1000))
        result = api.WaitForSingleObject(handle, milliseconds)
        owns = result in (0, 0x80)  # Acquired normally or recovered from an exited owner.
        if not owns and result != 0x102:
            raise ctypes.WinError(ctypes.get_last_error())
        yield owns
    finally:
        if owns:
            api.ReleaseMutex(handle)
        api.CloseHandle(handle)


@contextmanager
def desktop_instance(port: int, *, launched_by_cli: bool):
    with ExitStack() as stack:
        if launched_by_cli:
            # The parent launcher owns the startup mutex while waiting for us.
            owns = stack.enter_context(service_mutex(port, "desktop"))
        else:
            with service_mutex(port, "startup") as can_start:
                owns = can_start and stack.enter_context(service_mutex(port, "desktop"))
        yield owns
