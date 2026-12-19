"""Python client for the 32-bit in-process EBPro native bridge (ebpro_bridge_v3.dll).

Runs synchronous UI-thread operations inside the currently open EasyBuilder Pro
process via a local named pipe — zero dialogs, zero mouse/keyboard injection,
zero system clipboard pollution, zero new .emtp files:
  - cmd=1  : ping (returns base VA + active window number)
  - cmd=2  : import two-state PNG pair into active CEBDoc picture library
  - cmd=3  : switch/open window natively via CMainFrame::OpenWindow + ActivateWindow
  - cmd=4  : batch-paste EBClipboardObject blobs directly via CEBDoc::PasteFromMemory
  - cmd=5  : list existing window numbers and open/active flags from WindowMgr
  - cmd=6  : read the active canvas archive
  - cmd=7  : clear selectable objects on the active canvas
  - cmd=8/9/10 : create, read, and update ordinary windows
  - cmd=11 : enumerate active canvas objects and their inclusive rectangles
  - cmd=99 : cleanly unsubclass main HWND and unload DLL
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from functools import lru_cache
import hashlib
import os
import re
from pathlib import Path
from stat import S_ISREG
import struct
import subprocess
import threading
import time
from contextlib import contextmanager

if __package__:
    from .ebpro_assets import NativePicture
    from .ebpro_project_assets import _EDITOR_SHA256, _native_picture
    from .runtime_paths import bundle_root, native_dir
else:
    from ebpro_assets import NativePicture
    from ebpro_project_assets import _EDITOR_SHA256, _native_picture
    from runtime_paths import bundle_root, native_dir

ROOT = bundle_root()
BRIDGE_DLL = native_dir() / "ebpro_bridge_v3.dll"
ATTACH_EXE = native_dir() / "ebpro_attach.exe"

CMD_PING = 1
CMD_IMPORT_PAIR = 2
CMD_SWITCH_WINDOW = 3
CMD_PASTE_BLOBS = 4
CMD_GET_WINDOWS = 5
CMD_READ_CANVAS = 6
CMD_CLEAR_CANVAS = 7
CMD_CREATE_WINDOW = 8
CMD_GET_WINDOW_PROPS = 9
CMD_SET_WINDOW_PROPS = 10
CMD_ENUM_CANVAS_OBJECTS = 11
CMD_ACTIVE_CAPS = 12
CMD_PASTE_ACTIVE = 13
CMD_READ_UNSELECTED = 14
CMD_WINDOW_UNDERLAYS = 15
_ACTIVE_PROTOCOL = 0x42150001
CMD_UNLOAD = 99
_STATUS_NO_WRITABLE_CANVAS = 31
_STATUS_EDITOR_BLOCKED = 45
_STATUS_EDITOR_EXCEPTION = 96
_STATUS_NOT_AVAILABLE = 97
_WRITE_SAFETY_REVISION = 2
_SESSION_FAULT = "EasyBuilder Pro 写入保护已触发，操作已停止。请核对当前工程后重开编辑器。"
_ATTACH_UNAVAILABLE = "当前权限无法使用高速通道，将使用界面方式。"

_REQ_HDR_FMT = "<4I"
_RESP_FMT = "<4I16s16s16s128s"
_RESP_SIZE = struct.calcsize(_RESP_FMT)
_MAX_RESPONSE_BYTES = 32 * 1024 * 1024
_REQUEST_TIMEOUT = 15.0
_WAIT_SIGNALED = 0
_WAIT_TIMEOUT = 258
_WAIT_FAILED = 0xFFFFFFFF
_INFINITE = 0xFFFFFFFF
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_ERROR_IO_PENDING = 997
_EDITOR_CLOSED = "未找到运行中的 EasyBuilder Pro 窗口，请先打开工程。"
_EDITOR_TIMEOUT = "等待 EasyBuilder Pro 响应超时，请检查编辑器和画布。"
_WINDOW_ENTRY = struct.Struct("<2I")
_CANVAS_ENTRY = struct.Struct("<I4i")
_NAMED_WINDOW_ENTRY = struct.Struct("<3I512s")
_WINDOW_SETTINGS = struct.Struct("<I4iI4H256s")
_WINDOW_SETTINGS_VERSION = 1
_SETTING_FIELDS = ("name", "width", "height", "start_x", "start_y", "background_color", "underlay_windows")
_VERIFIED_EDITORS: dict[Path, tuple[int, int]] = {}


class NativeOperationUnavailable(RuntimeError):
    """The operation could not begin and can use the previous workflow."""


class _EditorBuildMismatch(NativeOperationUnavailable):
    """The running executable was readable but did not match the verified build."""


class EditorPolicyDenied(RuntimeError):
    """The operating system denied access to the editor."""


_POLICY_MESSAGE = "操作被拒绝，请检查本机终端安全策略或当前账户权限。"
_DENIED_CODES = {5, 577, 1260, 1314, 0xC0000022, 0xC0000061, 0xC0000428}


def _denied_code(code):
    if not isinstance(code, int):
        return False
    code &= 0xffffffff
    if code >> 16 == 0x8007:
        code &= 0xffff
    return code in _DENIED_CODES


def policy_denied(error):
    return (isinstance(error, (EditorPolicyDenied, PermissionError))
            or _denied_code(getattr(error, "winerror", None))
            or _denied_code(getattr(error, "hresult", None)))


class _EditorSessionStopped(RuntimeError):
    """The editor must be reopened before another operation is attempted."""


class _Overlapped(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t),
        ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD), ("hEvent", wintypes.HANDLE),
    ]


@lru_cache(maxsize=1)
def _kernel32():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    dword, boolean, handle, pointer = wintypes.DWORD, wintypes.BOOL, wintypes.HANDLE, ctypes.c_void_p
    transferred = ctypes.POINTER(dword)
    overlapped = ctypes.POINTER(_Overlapped)
    io_args = (handle, pointer, dword, transferred, overlapped)
    signatures = {
        "CreateFileW": (handle, (wintypes.LPCWSTR, dword, dword, pointer, dword, dword, handle)),
        "ReadFile": (boolean, io_args),
        "WriteFile": (boolean, io_args),
        "CancelIo": (boolean, (handle,)),
        "GetOverlappedResult": (boolean, (handle, overlapped, transferred, boolean)),
        "CreateEventW": (handle, (pointer, boolean, boolean, wintypes.LPCWSTR)),
        "WaitForSingleObject": (dword, (handle, dword)),
        "WaitForMultipleObjects": (dword, (dword, ctypes.POINTER(handle), boolean, dword)),
        "OpenProcess": (handle, (dword, boolean, dword)),
        "CloseHandle": (boolean, (handle,)),
        "QueryFullProcessImageNameW": (boolean, (handle, dword, wintypes.LPWSTR, transferred)),
    }
    for name, (result, arguments) in signatures.items():
        function = getattr(api, name)
        function.restype, function.argtypes = result, arguments
    return api


def _pipe_name(pid: int) -> str:
    return rf"\\.\pipe\weintek_ebpro_bridge_v3_{int(pid)}"


def _read_exact(stream, size: int) -> bytes:
    buf = bytearray()
    while len(buf) < size:
        chunk = stream.read(size - len(buf))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


class _EditorStream:
    def __init__(self, handle, process, api):
        self.handle = handle
        self.process = process
        self.api = api
        self.deadline = time.monotonic() + _REQUEST_TIMEOUT

    def _transfer(self, buffer, size, *, writing):
        api = self.api
        remaining = round((self.deadline - time.monotonic()) * 1000)
        if api.WaitForSingleObject(self.process, 0) == _WAIT_SIGNALED:
            raise RuntimeError(_EDITOR_CLOSED)
        if remaining <= 0:
            raise RuntimeError(_EDITOR_TIMEOUT)
        event = api.CreateEventW(None, True, False, None)
        if not event:
            raise ctypes.WinError(ctypes.get_last_error())
        operation = _Overlapped(hEvent=event)
        transferred = wintypes.DWORD()
        try:
            transfer = api.WriteFile if writing else api.ReadFile
            if not transfer(self.handle, buffer, size, ctypes.byref(transferred), ctypes.byref(operation)):
                error = ctypes.get_last_error()
                if error != _ERROR_IO_PENDING:
                    raise ctypes.WinError(error)
                handles = (wintypes.HANDLE * 2)(event, self.process)
                wait = api.WaitForMultipleObjects(2, handles, False, remaining)
                if wait != _WAIT_SIGNALED:
                    error = ctypes.get_last_error() if wait == _WAIT_FAILED else None
                    api.CancelIo(self.handle)
                    if api.WaitForSingleObject(event, 50) != _WAIT_SIGNALED:
                        # Windows can still reference both objects after a cancellation request.
                        def finish_cancel(event_handle, _operation, _buffer):
                            api.WaitForSingleObject(event_handle, _INFINITE)
                            api.CloseHandle(event_handle)

                        threading.Thread(target=finish_cancel, args=(event, operation, buffer), daemon=True).start()
                        event = None
                    if wait == _WAIT_SIGNALED + 1:
                        raise RuntimeError(_EDITOR_CLOSED)
                    if wait == _WAIT_TIMEOUT:
                        raise RuntimeError(_EDITOR_TIMEOUT)
                    raise ctypes.WinError(error)
                if not api.GetOverlappedResult(self.handle, ctypes.byref(operation), ctypes.byref(transferred), False):
                    raise ctypes.WinError(ctypes.get_last_error())
            return transferred.value
        except OSError:
            if api.WaitForSingleObject(self.process, 0) == _WAIT_SIGNALED:
                raise RuntimeError(_EDITOR_CLOSED) from None
            raise
        finally:
            if event is not None:
                api.CloseHandle(event)

    def write(self, data):
        buffer = ctypes.create_string_buffer(data, len(data))
        if self._transfer(buffer, len(data), writing=True) != len(data):
            raise RuntimeError("未能完整提交 EasyBuilder Pro 请求。")

    def read(self, size):
        buffer = ctypes.create_string_buffer(size)
        count = self._transfer(buffer, size, writing=False)
        return buffer[:count]


@contextmanager
def _open_pipe(pipe: str, *, pid: int, wait_seconds: float = 0.0):
    api = _kernel32()
    process = api.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not process:
        error = ctypes.get_last_error()
        if error == 87:
            raise RuntimeError(_EDITOR_CLOSED)
        raise ctypes.WinError(error)
    try:
        deadline = time.monotonic() + max(0.0, wait_seconds)
        while True:
            if api.WaitForSingleObject(process, 0) == _WAIT_SIGNALED:
                raise RuntimeError(_EDITOR_CLOSED)
            # GENERIC_READ | GENERIC_WRITE, OPEN_EXISTING, FILE_FLAG_OVERLAPPED
            handle = api.CreateFileW(pipe, 0xC0000000, 0, None, 3, 0x40000000, None)
            if handle != _INVALID_HANDLE:
                break
            error = ctypes.get_last_error()
            if error not in (2, 231) or time.monotonic() >= deadline:
                raise ctypes.WinError(error)
            time.sleep(0.01)
        try:
            yield _EditorStream(handle, process, api)
        finally:
            api.CloseHandle(handle)
    finally:
        api.CloseHandle(process)


def _pipe_call(
    pid: int,
    cmd: int,
    arg0: int = 0,
    arg1: int = 0,
    payload: bytes = b"",
    *,
    wait_seconds: float = 1.0,
) -> tuple[int, int, int, bytes, bytes, bytes, str, bytes]:
    req = struct.pack(_REQ_HDR_FMT, cmd, arg0 & 0xFFFFFFFF, arg1 & 0xFFFFFFFF, len(payload)) + payload
    pipe = _pipe_name(pid)
    try:
        with _open_pipe(pipe, pid=pid, wait_seconds=wait_seconds) as stream:
            stream.write(req)
            raw = _read_exact(stream, _RESP_SIZE)
            if len(raw) != _RESP_SIZE:
                raise RuntimeError("高速通道返回结果不完整。")
            status, val0, val1, extra_len, group_id, frame0, frame1, _ = struct.unpack(_RESP_FMT, raw)
            if extra_len > _MAX_RESPONSE_BYTES:
                raise RuntimeError("高速通道返回的结果过大。")
            extra = _read_exact(stream, extra_len) if extra_len > 0 else b""
            if len(extra) != extra_len:
                raise RuntimeError("高速通道返回结果不完整。")
    except OSError as exc:
        # Preserve the connection failure type for startup retries.
        kind = PermissionError if isinstance(exc, PermissionError) else OSError
        error = kind("高速通道连接失败。")
        error.winerror = getattr(exc, "winerror", None)
        raise error from None
    return status, val0, val1, group_id, frame0, frame1, "", extra


def _verify_editor_build(editor_path: Path) -> None:
    try:
        resolved = editor_path.resolve()
        stat = resolved.stat()
        fingerprint = (stat.st_size, stat.st_mtime_ns)
        if _VERIFIED_EDITORS.get(resolved) == fingerprint:
            return
        digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
    except FileNotFoundError:
        raise RuntimeError("找不到 EasyBuilder Pro 程序。") from None
    except OSError as exc:
        if policy_denied(exc):
            raise NativeOperationUnavailable(_ATTACH_UNAVAILABLE) from None
        raise RuntimeError("无法读取 EasyBuilder Pro 程序。") from None
    if digest != _EDITOR_SHA256:
        raise _EditorBuildMismatch("高速通道仅支持指定的 EasyBuilder Pro V6.10.02.421s 版本。")
    _VERIFIED_EDITORS[resolved] = fingerprint


def is_native_bridge_available() -> bool:
    # Path.is_file() may report an access refusal as a missing file.
    try:
        return all(S_ISREG(path.stat().st_mode) for path in (BRIDGE_DLL, ATTACH_EXE))
    except OSError as exc:
        if isinstance(exc, (FileNotFoundError, NotADirectoryError)) or policy_denied(exc):
            return False
        raise


def running_editor_path(pid: int) -> Path | None:
    """Resolve the executable of the selected editor process."""
    if type(pid) is not int or pid <= 0:
        return None
    api = _kernel32()
    try:
        process = api.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    except OSError as exc:
        if policy_denied(exc):
            raise NativeOperationUnavailable(_ATTACH_UNAVAILABLE) from None
        raise
    if not process:
        if _denied_code(ctypes.get_last_error()):
            raise NativeOperationUnavailable(_ATTACH_UNAVAILABLE)
        return None
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        length = wintypes.DWORD(len(buffer))
        if not api.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(length)):
            if _denied_code(ctypes.get_last_error()):
                raise NativeOperationUnavailable(_ATTACH_UNAVAILABLE)
            return None
        path = Path(buffer.value).resolve()
    except NativeOperationUnavailable:
        raise
    except (OSError, RuntimeError) as exc:
        if policy_denied(exc):
            raise NativeOperationUnavailable(_ATTACH_UNAVAILABLE) from None
        return None
    finally:
        api.CloseHandle(process)
    return path if path.name.casefold() == "easybuilder pro.exe" else None


def _online_editor_path(pid: int) -> Path:
    running_path = running_editor_path(pid)
    if running_path is None:
        raise RuntimeError("无法确认当前 EasyBuilder Pro 的安装路径。")
    override = os.environ.get("WEINTEK_EBPRO_EXE", "").strip()
    if override and running_path != Path(override).resolve():
        raise RuntimeError("当前 EasyBuilder Pro 与指定的安装路径不一致。")
    return running_path


def editor_build_status(target, *, blocked=None) -> dict:
    """Inspect the running binary without loading anything into the editor."""
    version = None
    verified = False
    try:
        components = is_native_bridge_available()
    except OSError:
        components = False
    if target is None:
        blocked = blocked or "未确定目标编辑器，请先打开工程。"
    else:
        match = re.match(r"^\s*EasyBuilder Pro\s+V([0-9]+(?:\.[0-9]+){1,3}[a-z]?)(?=[\s:：]|$)",
                         target.get("title", ""), re.I)
        version = "V" + match[1].lower() if match else None
        try:
            _verify_editor_build(_online_editor_path(target["pid"]))
        except _EditorBuildMismatch:
            blocked = ("标题显示 V6.10.02.421s，但程序文件校验不匹配，不能使用高速通道。"
                       if version == "V6.10.02.421s" else "当前程序文件与指定的 V6.10.02.421s 不匹配。")
        except (OSError, RuntimeError, ValueError):
            blocked = blocked or "无法核实运行中的编辑器程序文件，请检查权限与安装配置。"
        else:
            verified = True
            if version and version != "V6.10.02.421s":
                blocked = "窗口标题中的版本与已核实的 V6.10.02.421s 程序文件不一致。"
            version = version or "V6.10.02.421s"
    if not components:
        blocked = blocked or "高速通道组件缺失或不可访问。"
    return dict(editor_version=version, editor_build_verified=verified,
                native_bridge_available=components, fast_path_available=verified and not blocked,
                fast_path_reason=blocked or "指定版本与组件预检通过，具体操作仍需单独核验。")


def can_use_native_bridge(main_win, editor_path, *, strict=False) -> bool:
    """Check the running editor. Keep the legacy path argument for callers."""
    try:
        if not is_native_bridge_available():
            return False
        _verify_editor_build(_online_editor_path(getattr(main_win, "ProcessId", None)))
    except NativeOperationUnavailable:
        return False
    except (OSError, RuntimeError) as exc:
        if strict and not policy_denied(exc):
            raise
        return False
    return True


def _check_ready(response) -> bool:
    status, _, safety_revision, *_ = response
    if status == _STATUS_EDITOR_EXCEPTION:
        raise _EditorSessionStopped(_SESSION_FAULT)
    if status == 0 and safety_revision < _WRITE_SAFETY_REVISION:
        raise NativeOperationUnavailable("当前编辑器需要使用界面方式。")
    if status == _STATUS_NOT_AVAILABLE:
        raise NativeOperationUnavailable("当前编辑器需要使用界面方式。")
    if status:
        if _denied_code(status):
            raise NativeOperationUnavailable(_ATTACH_UNAVAILABLE)
        raise RuntimeError("编辑器尚未就绪，操作已停止。")
    return True


def ensure_attached(pid: int, editor_path: Path) -> str:
    """Ensure ebpro_bridge_v3.dll is attached to EBPro PID and responding to ping."""
    if not is_native_bridge_available():
        raise NativeOperationUnavailable("当前编辑器需要使用界面方式。")
    _verify_editor_build(_online_editor_path(pid))
    try:
        if _check_ready(_pipe_call(pid, CMD_PING, wait_seconds=0.05)):
            return "高速通道已就绪。"
    except OSError as exc:
        if policy_denied(exc):
            raise NativeOperationUnavailable(_ATTACH_UNAVAILABLE) from None
        if getattr(exc, "winerror", None) not in (2, 231):
            raise RuntimeError("高速通道连接失败。") from None

    try:
        proc = subprocess.run(
            [str(ATTACH_EXE), str(int(pid)), str(BRIDGE_DLL.resolve())],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        if policy_denied(exc):
            raise NativeOperationUnavailable(_ATTACH_UNAVAILABLE) from None
        raise RuntimeError("高速通道启动失败。") from None
    if proc.returncode != 0:
        # The helper's exit codes identify steps, not Windows error numbers.
        detail = proc.stderr or b""
        if isinstance(detail, bytes):
            detail = detail.decode("ascii", errors="ignore")
        match = re.search(r"failed:\s*(\d+)\s*$", detail)
        if (match and _denied_code(int(match[1]))) or (proc.returncode not in range(2, 8)
                                                       and _denied_code(proc.returncode)):
            raise NativeOperationUnavailable(_ATTACH_UNAVAILABLE)
        raise RuntimeError(f"高速通道启动失败（状态码 {proc.returncode}）。")

    deadline = time.monotonic() + 4.0
    while time.monotonic() < deadline:
        try:
            if _check_ready(_pipe_call(pid, CMD_PING)):
                return "高速通道已就绪。"
        except OSError as exc:
            if policy_denied(exc):
                raise NativeOperationUnavailable(_ATTACH_UNAVAILABLE) from None
            if getattr(exc, "winerror", None) not in (2, 231):
                raise RuntimeError("高速通道连接失败。") from None
            time.sleep(0.1)
    raise RuntimeError("高速通道连接超时。")


def ping_native(pid: int, editor_path: Path) -> dict:
    ensure_attached(pid, editor_path)
    status, val0, _, _, _, _, _, _ = _pipe_call(pid, CMD_PING)
    if status != 0:
        raise RuntimeError(f"高速通道不可用（状态码 {status}）。")
    active_window = struct.unpack("<i", struct.pack("<I", val0))[0]
    return {"active_window": active_window, "message": "高速通道已就绪。"}


def import_picture_pair_native(pid: int, editor_path: Path, off_path: Path, on_path: Path) -> NativePicture:
    """Insert a two-state PNG pair directly into the open EBPro project's memory."""
    off_bytes = str(off_path.resolve()).encode("utf-16-le")
    on_bytes = str(on_path.resolve()).encode("utf-16-le")
    status, _, _, group_id, frame0, frame1, _, _ = _native_operation(
        pid, editor_path, CMD_IMPORT_PAIR, len(off_bytes) // 2, len(on_bytes) // 2, off_bytes + on_bytes
    )
    if status == _STATUS_EDITOR_BLOCKED:
        raise RuntimeError("EasyBuilder Pro 有待处理的对话框，请关闭后重试。")
    if status != 0:
        raise RuntimeError(f"导入图片失败（状态码 {status}）。")
    if not any(group_id) or not any(frame0) or not any(frame1):
        raise RuntimeError("导入图片失败，未取得图库素材编号。")
    return _native_picture(group_id, (frame0, frame1))


def switch_window_native(pid: int, editor_path: Path, window_no: int) -> dict:
    """Open (if closed) and activate the given EBPro window number natively on UI thread."""
    if type(window_no) is not int or not 0 <= window_no <= 65535:
        raise ValueError("window_no 必须是 0–65535 的整数。")
    ensure_attached(pid, editor_path)
    status, val0, _, _, _, _, _, _ = _pipe_call(pid, CMD_SWITCH_WINDOW, window_no)
    if _denied_code(status):
        raise EditorPolicyDenied(_POLICY_MESSAGE)
    if status == _STATUS_EDITOR_EXCEPTION:
        raise _EditorSessionStopped(_SESSION_FAULT)
    if status != 0:
        raise RuntimeError(f"切换窗口 {window_no} 失败（状态码 {status}）。")
    active_window = struct.unpack("<i", struct.pack("<I", val0))[0]
    if active_window != window_no:
        raise RuntimeError(f"切换窗口回执与目标不一致，预期 {window_no}，回读 {active_window}。")
    return {"active_window": active_window, "message": f"已切换到窗口 {active_window}。"}


def matches_paste_receipt(receipt, count, window_no):
    """One acknowledged archive may represent a whole multi-selection."""
    if not isinstance(receipt, dict):
        return False
    pasted, page = receipt.get("pasted"), receipt.get("active_window")
    return (type(pasted) is int and pasted == count and type(page) is int and 0 <= page <= 65535
            and (window_no is None or page == window_no))


def active_archive_native(pid, editor_path, window_no):
    if type(window_no) is not int or not 10 <= window_no <= 1999:
        raise ValueError("仅支持明确的当前基本窗口")
    for cmd in (CMD_ACTIVE_CAPS, CMD_READ_UNSELECTED):
        status, active, protocol, *_, raw = _native_operation(pid, editor_path, cmd, window_no)
        if status or active != window_no or protocol != _ACTIVE_PROTOCOL:
            raise RuntimeError("静默协议不可用、活动页变化或选区未清空")
    if not raw or len(raw) < 96 or int.from_bytes(raw[14:16], "little") != window_no:
        raise RuntimeError("缺少可核实的首件和设备表，禁止静默写入")
    return raw


def paste_blobs_native(
    pid: int,
    editor_path: Path,
    blobs: list[bytes],
    *,
    window_no: int | None = None,
    active_guard: tuple[str, bytes] | None = None,
) -> dict:
    """Deserialize and insert one or more EBClipboardObject blobs directly into EBPro memory.

    Returns dict with keys: pasted (int), active_window (int), message (str).
    Raises RuntimeError with `.pasted_count` attached if a mid-batch blob fails.
    """
    if not blobs:
        return {"pasted": 0, "active_window": window_no if window_no is not None else -1, "message": "没有待写入的控件。"}
    if window_no is not None and (type(window_no) is not int or not 0 <= window_no <= 65535):
        raise ValueError("window_no 必须是 0–65535 的整数。")
    ensure_attached(pid, editor_path)
    parts = bytearray()
    cmd = CMD_PASTE_BLOBS
    if active_guard is not None:
        title, expected = active_guard
        title_bytes = title.encode("utf-16-le")
        if (not title or len(title_bytes) >= 2048 or len(blobs) > 50
                or active_archive_native(pid, editor_path, window_no)[6:] != expected[6:]):
            raise RuntimeError("静默写入前现场变化，已停止")
        cmd = CMD_PASTE_ACTIVE
        parts.extend(struct.pack("<II", len(title_bytes), len(expected)))
        parts.extend(title_bytes)
        parts.extend(expected)
    for idx, blob in enumerate(blobs):
        if not isinstance(blob, (bytes, bytearray)) or not blob:
            raise ValueError(f"blobs[{idx}] 必须是非空字节串。")
        parts.extend(struct.pack("<I", len(blob)))
        parts.extend(blob)
    arg0 = 0xFFFFFFFF if window_no is None else window_no
    status, pasted, val1, detail, _, _, _, _ = _pipe_call(
        pid, cmd, arg0, len(blobs), bytes(parts)
    )
    active_window = struct.unpack("<i", struct.pack("<I", val1))[0]
    if pasted > len(blobs) or (status == 0 and pasted != len(blobs)):
        raise RuntimeError("无法确认已写入的控件数量，请核对当前画布。")
    if status != 0:
        if status == _STATUS_NOT_AVAILABLE and pasted == 0:
            raise NativeOperationUnavailable("当前编辑器需要使用界面方式。")
        if status in (12, 13, _STATUS_NO_WRITABLE_CANVAS):
            message = f"未识别到可写入的活动画布（状态码 {status}），请在 EasyBuilder Pro 中打开目标窗口后重试。"
        elif status == _STATUS_EDITOR_BLOCKED:
            message = f"EasyBuilder Pro 有待处理的对话框（状态码 {status}），请关闭后重试。"
        elif status == _STATUS_EDITOR_EXCEPTION:
            code, stage, address_rva = struct.unpack_from("<III", detail)
            message = (f"EasyBuilder Pro 写入保护已触发。诊断码 S{stage}-{address_rva:06X}-{code:08X}。"
                       f"已确认写入 {pasted}/{len(blobs)} 个控件，请核对当前画布。")
        else:
            message = f"批量写入失败（状态码 {status}，已写入 {pasted}/{len(blobs)}）。"
        err = EditorPolicyDenied(_POLICY_MESSAGE) if _denied_code(status) else RuntimeError(message)
        err.pasted_count = pasted
        err.active_window = active_window
        identify_item = status == 20
        if status == _STATUS_EDITOR_EXCEPTION:
            err._editor_diagnostics = {"code": code, "stage": stage, "address_rva": address_rva}
            err._previous_editor_fault = bool(detail[12])
            identify_item = stage == 4 and not err._previous_editor_fault
        if identify_item and pasted < len(blobs):
            err.failed_widget_index = pasted
        raise err
    return {"pasted": pasted, "active_window": active_window, "message": f"已写入 {pasted} 个控件。"}


def _native_operation(pid, editor_path, command, *args):
    try:
        ensure_attached(pid, editor_path)
    except (NativeOperationUnavailable, _EditorSessionStopped, EditorPolicyDenied):
        raise
    except (RuntimeError, OSError) as exc:
        if policy_denied(exc):
            raise NativeOperationUnavailable(_ATTACH_UNAVAILABLE) from None
        raise RuntimeError("无法确认编辑器状态，操作已停止。") from None
    response = _pipe_call(pid, command, *args)
    # Small command result codes are application-defined, not Windows errors.
    if response[0] >= 0x80000000 and _denied_code(response[0]):
        raise EditorPolicyDenied(_POLICY_MESSAGE)
    if response[0] == _STATUS_EDITOR_EXCEPTION:
        raise _EditorSessionStopped(_SESSION_FAULT)
    if response[0] in (97, 98):
        raise NativeOperationUnavailable("此操作需要使用界面方式。")
    return response


def list_windows_native(pid: int, editor_path: Path, *, include_names: bool = False) -> dict:
    """Read existing window numbers, flags, and optionally names."""
    args = (1,) if include_names else ()
    status, val0, count, _, _, _, _, extra = _native_operation(pid, editor_path, CMD_GET_WINDOWS, *args)
    if status != 0:
        raise RuntimeError(f"读取窗口列表失败（状态码 {status}）。")
    if include_names and count and len(extra) == count * _WINDOW_ENTRY.size:
        raise NativeOperationUnavailable("当前版本需要通过窗口目录读取名称。")
    entry = _NAMED_WINDOW_ENTRY if include_names else _WINDOW_ENTRY
    if len(extra) != count * entry.size:
        raise RuntimeError("读取窗口列表失败，结果不完整。")
    windows = []
    for win_no, flags, *name_fields in entry.iter_unpack(extra):
        item = {
            "window_no": win_no,
            "is_open": bool(flags & 1),
            "is_active": bool(flags & 2),
        }
        if include_names:
            size, encoded = name_fields
            if size * 2 > len(encoded):
                raise RuntimeError("读取窗口列表失败，名称结果不完整。")
            try:
                item["name"] = encoded[:size * 2].decode("utf-16-le").strip()
            except UnicodeDecodeError:
                raise RuntimeError("读取窗口列表失败，名称格式无效。") from None
        windows.append(item)
    active_window = struct.unpack("<i", struct.pack("<I", val0))[0]
    return {"active_window": active_window, "windows": windows, "message": "已读取窗口列表。"}


def underlays_native(pid, editor_path, window_numbers):
    status, _, count, *_, data = _native_operation(pid, editor_path, CMD_WINDOW_UNDERLAYS)
    row = struct.Struct("<4H")
    if status or count != len(window_numbers) or len(data) != count * row.size:
        raise RuntimeError("窗口底层引用表不完整")
    result = {}
    for number, *targets in row.iter_unpack(data):
        if number in result or number not in window_numbers or any(n > 1999 for n in targets):
            raise RuntimeError("窗口底层引用无效")
        result[number] = tuple(n for n in targets if n)
    return result


def read_canvas_native(pid: int, editor_path: Path, window_no: int) -> bytes:
    status, active, _, _, _, _, _, archive = _native_operation(pid, editor_path, CMD_READ_CANVAS, window_no)
    if status != 0:
        raise RuntimeError(f"读取画布失败（状态码 {status}）。")
    if active != window_no:
        raise RuntimeError("读取画布时活动窗口已变化。")
    return archive


def enumerate_canvas_native(pid: int, editor_path: Path, window_no: int) -> list[tuple[int, ...]]:
    status, active, count, _, _, _, _, data = _native_operation(
        pid, editor_path, CMD_ENUM_CANVAS_OBJECTS, window_no)
    if status != 0:
        raise RuntimeError(f"读取控件列表失败（状态码 {status}）。")
    if active != window_no:
        raise RuntimeError("读取画布时活动窗口已变化。")
    if len(data) != count * _CANVAS_ENTRY.size:
        raise RuntimeError("读取控件列表失败，结果不完整。")
    return list(_CANVAS_ENTRY.iter_unpack(data))


def clear_canvas_native(pid: int, editor_path: Path, window_no: int) -> None:
    status, active, _, _, _, _, _, _ = _native_operation(pid, editor_path, CMD_CLEAR_CANVAS, window_no)
    if status != 0:
        raise RuntimeError(f"清空画布失败（状态码 {status}）。")
    if active != window_no:
        raise RuntimeError("清空画布后活动窗口回读不一致。")


def _pack_window_settings(changes):
    fields = sum(1 << index for index, key in enumerate(_SETTING_FIELDS) if changes.get(key) is not None)
    name = (changes.get("name") or "").encode("utf-16-le")
    layers = list(changes.get("underlay_windows") or [])
    color = int.from_bytes(bytes.fromhex((changes.get("background_color") or "#000000")[1:]), "little")
    return _WINDOW_SETTINGS.pack(
        fields, *(changes.get(key) or 0 for key in _SETTING_FIELDS[1:5]), color,
        *(layers + [0] * (3 - len(layers))), len(name) // 2, name,
    )


def _window_settings_operation(pid, editor_path, command, window_no, **changes):
    operation = {CMD_CREATE_WINDOW: "新建窗口", CMD_GET_WINDOW_PROPS: "读取窗口设置",
                 CMD_SET_WINDOW_PROPS: "修改窗口设置"}[command]
    payload = b"" if command == CMD_GET_WINDOW_PROPS else _pack_window_settings(changes)
    target = 0xFFFFFFFF if window_no is None else window_no
    status, confirmed, _, _, _, _, _, data = _native_operation(
        pid, editor_path, command, target, _WINDOW_SETTINGS_VERSION, payload,
    )
    if status == 40:
        raise ValueError(f"未找到已创建的 {window_no} 号窗口。")
    if status == 41:
        raise ValueError(f"{window_no} 号窗口已存在。")
    if status == 42:
        raise ValueError("底层窗口必须存在，且不能互相引用。")
    if status == 43:
        raise ValueError("窗口设置参数无效。")
    if status:
        raise RuntimeError(f"{operation}失败（状态码 {status}）。")
    if len(data) != _WINDOW_SETTINGS.size or (window_no is not None and confirmed != window_no):
        raise RuntimeError(f"{operation}失败，回读结果不完整或窗口已变化。")
    fields, width, height, x, y, color, l1, l2, l3, units, name = _WINDOW_SETTINGS.unpack(data)
    if fields != (1 << len(_SETTING_FIELDS)) - 1 or units > len(name) // 2 or color > 0xFFFFFF:
        raise RuntimeError(f"{operation}失败，回读结果格式无效。")
    try:
        name = name[:units * 2].decode("utf-16-le").strip()
    except UnicodeDecodeError:
        raise RuntimeError(f"{operation}失败，名称格式无效。") from None
    return {"window_no": confirmed, "name": name, "width": width, "height": height,
            "start_x": x, "start_y": y, "background_color": "#" + color.to_bytes(3, "little").hex().upper(),
            "underlay_windows": [value for value in (l1, l2, l3) if value]}


def get_window_properties_native(pid: int, editor_path: Path, window_no: int | None = None) -> dict:
    return _window_settings_operation(pid, editor_path, CMD_GET_WINDOW_PROPS, window_no)


def update_window_properties_native(pid: int, editor_path: Path, window_no: int | None = None, **changes) -> dict:
    return _window_settings_operation(pid, editor_path, CMD_SET_WINDOW_PROPS, window_no, **changes)


def create_window_native(
    pid: int, editor_path: Path, window_no: int, *,
    name: str | None = None, width: int | None = None, height: int | None = None,
    background_color: str | None = None, start_x: int | None = None, start_y: int | None = None,
    underlay_windows: list[int] | None = None,
) -> dict:
    return _window_settings_operation(
        pid, editor_path, CMD_CREATE_WINDOW, window_no, name=name, width=width, height=height,
        background_color=background_color, start_x=start_x, start_y=start_y, underlay_windows=underlay_windows,
    )


def unload_native(pid: int) -> str:
    """Cleanly unsubclass main HWND and unload ebpro_bridge_v3.dll from EBPro."""
    status, _, _, _, _, _, _, _ = _pipe_call(pid, CMD_UNLOAD)
    if status != 0:
        raise RuntimeError(f"关闭高速通道失败（状态码 {status}）。")
    return "高速通道已关闭。"
