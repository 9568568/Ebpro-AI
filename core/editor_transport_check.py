"""Exercise the packaged editor client's local request and response path."""

import ctypes
from ctypes import wintypes
import hashlib
import os
import struct
import threading

from . import ebpro_native_bridge as client


def verify_editor_runtime():
    """Exercise frozen process identification without requiring an open editor."""
    import win32api
    import win32process
    from .ebpro_executor import _project_id

    pid = os.getpid()
    actual = _project_id(pid, "Demo")
    # A restricted PID may omit creation time in production. This process must
    # always be able to read its own time, including pywin32's timezone import.
    created = win32process.GetProcessTimes(win32api.GetCurrentProcess())["CreationTime"]
    expected = hashlib.sha256(f"{pid}|{created}|Demo".encode("utf-8")).hexdigest()
    if actual != expected:
        raise RuntimeError("进程创建时间核验失败。")
    verify_editor_transport()


def verify_editor_transport():
    api = client._kernel32()
    handle_type, dword = wintypes.HANDLE, wintypes.DWORD
    api.CreateNamedPipeW.argtypes = (wintypes.LPCWSTR, dword, dword, dword, dword, dword, dword, ctypes.c_void_p)
    api.CreateNamedPipeW.restype = handle_type
    api.ConnectNamedPipe.argtypes = (handle_type, ctypes.c_void_p)
    api.ConnectNamedPipe.restype = wintypes.BOOL

    pid = os.getpid()
    # Duplex, first instance, local clients only. This endpoint belongs to the
    # self-check process and never connects to an open editor or project.
    endpoint = api.CreateNamedPipeW(client._pipe_name(pid), 0x00080003, 8, 1, 4096, 4096, 0, None)
    if endpoint == client._INVALID_HANDLE:
        raise ctypes.WinError(ctypes.get_last_error())

    payload = b"Maii\x00check"
    header = struct.pack(client._REQ_HDR_FMT, client.CMD_PASTE_BLOBS, 12, 5, len(payload))
    response = struct.pack(client._RESP_FMT, 0, 12, 5, len(payload), bytes(16),
                           bytes(16), bytes(16), b"") + payload
    completed = threading.Event()

    def serve():
        request = ctypes.create_string_buffer(len(header) + len(payload))
        copied = dword()
        try:
            if not api.ConnectNamedPipe(endpoint, None) and ctypes.get_last_error() != 535:
                return
            if (not api.ReadFile(endpoint, request, len(request), ctypes.byref(copied), None)
                    or copied.value != len(request) or request.raw != header + payload):
                return
            if (api.WriteFile(endpoint, response, len(response), ctypes.byref(copied), None)
                    and copied.value == len(response)):
                completed.set()
        finally:
            api.CloseHandle(endpoint)

    threading.Thread(target=serve, daemon=True).start()
    actual = client._pipe_call(pid, client.CMD_PASTE_BLOBS, 12, 5, payload)
    if actual[:3] != (0, 12, 5) or actual[-1] != payload or not completed.wait(1):
        raise RuntimeError("编辑器通信自检未通过。")
