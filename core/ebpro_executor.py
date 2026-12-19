"""Patch each template's independently profiled schema, then paste widgets."""
from __future__ import annotations

import ctypes
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

import struct
import argparse
import hashlib
from collections import Counter
from copy import deepcopy
import math
import os
import re
import sys
import json
from pathlib import Path
import time
import threading
from contextlib import ExitStack, contextmanager, nullcontext
from contextvars import ContextVar
from ctypes import wintypes
from functools import wraps
from uuid import uuid4

if __package__:
    from .editor_windows import (EditorWindowError, get_related_window, is_hung_window,
                                 modal_blocked, modal_state, window_error_code, window_failure,
                                 window_unresponsive)
    from .tool_catalog import LABEL_TAG_WIDGET_TYPES
    from .plc_registers import h3u_register, is_register_shorthand, s7_register
    from .plc_symbolic import is_symbolic_address
    from . import ebpro_native_bridge as editor_access
    from .ebpro_assets import PictureAsset, pair_id, read_png
    from .ebpro_project_assets import embed_lamp_asset
    from .bit_lamp_blob import patch_properties as patch_lamp_properties
    from .bit_switch_blob import patch_properties as patch_switch_properties
    from .numeric_blob import (DATA_FORMATS as NUMERIC_DISPLAY_FORMATS, TEMPLATE_HASH as NUMERIC_TEMPLATE_HASH,
                               patch_properties as patch_numeric_properties)
    from .word_lamp_blob import patch_properties as patch_word_lamp_properties
    from .direct_window_blob import patch_properties as patch_direct_window
    from .indirect_window_blob import patch_properties as patch_indirect_window
    from .multi_state_switch_blob import patch_properties as patch_multi_state_switch
    from .moving_shape_blob import patch_properties as patch_moving_shape
    from .static_text_blob import patch_properties as patch_text_properties, resolve_text_widget
    from . import static_picture_blob
    from .function_key_blob import patch_properties as patch_function_key_properties
    from .set_word_blob import patch_properties as patch_set_word_properties
    from .ascii_blob import patch_properties as patch_ascii_properties
    from .bar_graph_blob import patch_properties as patch_bar_graph_properties
    from .meter_blob import patch_properties as patch_meter_properties
    from .option_list_blob import patch_properties as patch_option_list_properties
    from .slider_blob import patch_properties as patch_slider_properties
    from .trend_display_blob import patch_properties as patch_trend_display_properties
    from .alarm_display_blob import patch_properties as patch_alarm_display_properties
    from .combo_button_blob import patch_properties as patch_combo_button_properties
    from .alarm_table_blob import patch_properties as patch_alarm_table_properties
    from .pie_chart_blob import patch_properties as patch_pie_chart_properties
    from .rectangle_blob import patch_properties as patch_rectangle_properties
    from .ellipse_blob import patch_properties as patch_ellipse_properties
    from .line_blob import patch_properties as patch_line_properties
    from .date_time_blob import patch_properties as patch_date_time_properties
    from .polygon_blob import patch_properties as patch_polygon_properties
    from .history_data_display_blob import patch_properties as patch_history_data_display_properties
    from .event_display_blob import patch_properties as patch_event_display_properties
    from .flow_block_blob import patch_properties as patch_flow_block_properties
    from .recipe_view_blob import patch_properties as patch_recipe_view_properties
    from .operation_log_blob import patch_properties as patch_operation_log_properties
    from .xy_plot_blob import patch_properties as patch_xy_plot_properties
    from .table_blob import patch_properties as patch_table_properties
    from .clipboard_sniffer import (TEMPLATE_DIR, ensure_editor_paste_cache, load_template_payloads,
                                    template_name, windows_clipboard, write_clipboard_payloads)
    from .template_schema import load_template_schema, patch_schema_format
    from .inspect_all_tabs import read_value
    from .public_messages import public_text
    from .layout_errors import item_error
    from .template_vault import list_template_files, read_template_bytes, read_template_text
    from .runtime_paths import (
        asset_inbox as _runtime_asset_inbox,
        config_path as _runtime_config_path,
        project_inbox as _runtime_project_inbox,
    )
else:
    from tool_catalog import LABEL_TAG_WIDGET_TYPES
    from plc_registers import h3u_register, is_register_shorthand, s7_register
    from plc_symbolic import is_symbolic_address
    import ebpro_native_bridge as editor_access
    from core.editor_windows import (EditorWindowError, get_related_window, is_hung_window,
                                     modal_blocked, modal_state, window_error_code, window_failure,
                                     window_unresponsive)
    from ebpro_assets import PictureAsset, pair_id, read_png
    from ebpro_project_assets import embed_lamp_asset
    from bit_lamp_blob import patch_properties as patch_lamp_properties
    from bit_switch_blob import patch_properties as patch_switch_properties
    from numeric_blob import (DATA_FORMATS as NUMERIC_DISPLAY_FORMATS, TEMPLATE_HASH as NUMERIC_TEMPLATE_HASH,
                              patch_properties as patch_numeric_properties)
    from word_lamp_blob import patch_properties as patch_word_lamp_properties
    from direct_window_blob import patch_properties as patch_direct_window
    from indirect_window_blob import patch_properties as patch_indirect_window
    from multi_state_switch_blob import patch_properties as patch_multi_state_switch
    from moving_shape_blob import patch_properties as patch_moving_shape
    from static_text_blob import patch_properties as patch_text_properties, resolve_text_widget
    import static_picture_blob
    from function_key_blob import patch_properties as patch_function_key_properties
    from set_word_blob import patch_properties as patch_set_word_properties
    from ascii_blob import patch_properties as patch_ascii_properties
    from bar_graph_blob import patch_properties as patch_bar_graph_properties
    from meter_blob import patch_properties as patch_meter_properties
    from option_list_blob import patch_properties as patch_option_list_properties
    from slider_blob import patch_properties as patch_slider_properties
    from trend_display_blob import patch_properties as patch_trend_display_properties
    from alarm_display_blob import patch_properties as patch_alarm_display_properties
    from combo_button_blob import patch_properties as patch_combo_button_properties
    from alarm_table_blob import patch_properties as patch_alarm_table_properties
    from pie_chart_blob import patch_properties as patch_pie_chart_properties
    from rectangle_blob import patch_properties as patch_rectangle_properties
    from ellipse_blob import patch_properties as patch_ellipse_properties
    from line_blob import patch_properties as patch_line_properties
    from date_time_blob import patch_properties as patch_date_time_properties
    from polygon_blob import patch_properties as patch_polygon_properties
    from history_data_display_blob import patch_properties as patch_history_data_display_properties
    from event_display_blob import patch_properties as patch_event_display_properties
    from flow_block_blob import patch_properties as patch_flow_block_properties
    from recipe_view_blob import patch_properties as patch_recipe_view_properties
    from operation_log_blob import patch_properties as patch_operation_log_properties
    from xy_plot_blob import patch_properties as patch_xy_plot_properties
    from table_blob import patch_properties as patch_table_properties
    from clipboard_sniffer import (TEMPLATE_DIR, ensure_editor_paste_cache, load_template_payloads,
                                   template_name, windows_clipboard, write_clipboard_payloads)
    from template_schema import load_template_schema, patch_schema_format
    from inspect_all_tabs import read_value
    from public_messages import public_text
    from layout_errors import item_error
    from template_vault import list_template_files, read_template_bytes, read_template_text
    from runtime_paths import (
        asset_inbox as _runtime_asset_inbox,
        config_path as _runtime_config_path,
        project_inbox as _runtime_project_inbox,
    )


def _default_ebpro_executable() -> Path:
    env_exe = os.environ.get("WEINTEK_EBPRO_EXE", "").strip()
    if env_exe:
        return Path(env_exe)
    executable = "EasyBuilder Pro.exe"
    from shutil import which

    on_path = which(executable)
    if on_path:
        return Path(on_path)
    for key in ("ProgramFiles(x86)", "ProgramFiles", "SystemDrive"):
        root = os.environ.get(key)
        if root:
            candidate = Path(root + os.sep) / "EBpro" / executable
            if candidate.is_file():
                return candidate
    return Path(executable)


_SECURITY_CHECK = "使用寄存器状态/数值"

BLOB_ENCODERS = {
    "bit_lamp": patch_lamp_properties,
    "bit_switch": patch_switch_properties,
    "numeric": patch_numeric_properties,
    "word_lamp": patch_word_lamp_properties,
    "direct_window": patch_direct_window,
    "indirect_window": patch_indirect_window,
    "multi_state_switch": patch_multi_state_switch,
    "moving_shape": patch_moving_shape,
    "text": patch_text_properties,
    "picture": static_picture_blob.patch_properties,
    "function_key": patch_function_key_properties,
    "set_word": patch_set_word_properties,
    "ascii": patch_ascii_properties,
    "bar_graph": patch_bar_graph_properties,
    "meter": patch_meter_properties,
    "option_list": patch_option_list_properties,
    "slider": patch_slider_properties,
    "trend_display": patch_trend_display_properties,
    "alarm_display": patch_alarm_display_properties,
    "combo_button": patch_combo_button_properties,
    "alarm_table": patch_alarm_table_properties,
    "pie_chart": patch_pie_chart_properties,
    "rectangle": patch_rectangle_properties,
    "ellipse": patch_ellipse_properties,
    "line": patch_line_properties,
    "date_time": patch_date_time_properties,
    "polygon": patch_polygon_properties,
    "history_data_display": patch_history_data_display_properties,
    "event_display": patch_event_display_properties,
    "flow_block": patch_flow_block_properties,
    "recipe_view": patch_recipe_view_properties,
    "operation_log": patch_operation_log_properties,
    "xy_plot": patch_xy_plot_properties,
    "table": patch_table_properties,
}


class EditorDependencyError(RuntimeError):
    """The editor identity must stay unavailable until the runtime is repaired."""

    code = "missing_win32timezone"

    def __init__(self):
        super().__init__("缺少 win32timezone，无法核实编辑器工程身份。请重新解压完整的新版便携包并重启服务，源码环境请修复 pywin32。")


def _project_id(pid, project):
    """Identify the raw project before public_text, including PID reuse when readable."""
    import win32api
    import win32con
    import win32process

    created = None
    try:
        process = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        try:
            created = win32process.GetProcessTimes(process)["CreationTime"]
        except ModuleNotFoundError as exc:
            # pywin32 imports win32timezone while converting a FILETIME.
            if exc.name == "win32timezone" or str(exc) == "No module named 'win32timezone'":
                raise EditorDependencyError() from None
            raise
        finally:
            process.Close()
    except (OSError, win32api.error):
        pass  # A restricted process may still expose its window and project title.
    return hashlib.sha256(f"{pid}|{created}|{project}".encode("utf-8")).hexdigest()


def _editor_instance(hwnd):
    import win32gui
    import win32process
    from core.ebpro_canvas_reader import _window_context

    if win32gui.GetClassName(hwnd) != "EasyBuilderPro" or not win32gui.IsWindowVisible(hwnd):
        return None
    title = win32gui.GetWindowText(hwnd)
    try:
        project = _window_context(title)["project"]
    except RuntimeError:
        project = ""
    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    return dict(hwnd=hwnd, pid=pid, title=public_text(title), project=public_text(project),
                project_id=_project_id(pid, project) if project else None)


def editor_instances():
    import win32gui

    rows = []
    def collect(hwnd, _):
        try:
            if row := _editor_instance(hwnd):
                rows.append(row)
        except win32gui.error:
            pass  # A window can close during enumeration.
        return True

    try:
        win32gui.EnumWindows(collect, None)
    except win32gui.error:
        pass  # Keep the windows observed before a desktop enumeration failure.
    return rows


def _choose_instance(rows, hwnd=None, project=None):
    matches = [r for r in rows if (hwnd is None or r["hwnd"] == hwnd) and
               (project is None or project.casefold() in (r["project"].casefold(), r["title"].casefold()))]
    if len(matches) == 1:
        return matches[0]
    titles = "、".join(f"{r['title']}（{r['hwnd']}）" for r in rows)
    raise ValueError("无法唯一确定目标工程，请按窗口句柄选择。当前工程：" + (titles or "无"))


def _visible_ebpro_window(scope=None):
    rows = editor_instances()
    if not rows:
        return None
    match = _choose_instance(rows)
    if scope is not None:
        # Pin this one enumeration only until the current request finishes.
        scope[:2] = [(match["hwnd"], match["pid"]), match.copy()]
    return match["hwnd"]


_EDITOR_CLOSED = "未找到运行中的 EasyBuilder Pro 窗口，请先打开工程。"
_TARGET_CHANGED = "所选编辑器实例或工程已变化，或无法核实工程身份，请重新选择目标工程。"
_INHERIT_SELECTION = object()
_MAX_PASTE_GROUP = 40


@contextmanager
def _attached_input(hwnd):
    import win32api
    import win32process

    current = win32api.GetCurrentThreadId()
    target = win32process.GetWindowThreadProcessId(hwnd)[0]
    attach = ctypes.windll.user32.AttachThreadInput
    attach.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.BOOL)
    attach.restype = wintypes.BOOL
    attached = bool(target and current != target and attach(current, target, True))
    try:
        yield
    finally:
        if attached:
            attach(current, target, False)


def _probe_window(hwnd):
    import win32api
    import win32con
    import win32gui

    if is_hung_window(hwnd):
        raise window_unresponsive(hwnd, "window_probe")
    try:
        win32api.SetLastError(0)
        win32gui.SendMessageTimeout(hwnd, win32con.WM_NULL, 0, 0, win32con.SMTO_ABORTIFHUNG, 250)
    except (OSError, win32gui.error) as exc:
        # A blocked message probe can still leave foreground and UI Automation available.
        if window_error_code(exc) != 5 and not editor_access.policy_denied(exc):
            raise window_failure(hwnd, "window_probe", exc) from exc


def _set_focus(hwnd):
    import win32gui

    _probe_window(hwnd)
    with _attached_input(hwnd):
        win32gui.SetFocus(hwnd)
        focused = win32gui.GetFocus()
        if focused != hwnd and not (focused and win32gui.IsChild(hwnd, focused)):
            raise RuntimeError("无法聚焦 EasyBuilder Pro 的目标窗口。")


@contextmanager
def serialized_scope(self, check_wait=None):
    """Hold the usual batch lock. A queued background writer can stop before editor I/O."""
    if getattr(self._thread_state, "owns_lock", False):
        yield
        return
    with ExitStack() as stack:
        if check_wait is None:
            stack.enter_context(self._lock)
        else:
            while not self._lock.acquire(timeout=0.1):
                check_wait()
            stack.callback(self._lock.release)
            check_wait()
        stack.enter_context(self.editor_request())
        self._thread_state.owns_lock = True
        try:
            yield
        finally:
            self._thread_state.label_catalog = None
            self._thread_state.owns_lock = False
            if getattr(self._thread_state, "editor_window", None) is None:
                self._thread_state.editor_identity = None


def serialized(method):
    """Hold one instance Lock for a complete batch, including nested pastes."""
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with serialized_scope(self):
            return method(self, *args, **kwargs)
    return wrapped


class _DialogOptionMissing(ValueError):
    """The scoped list has not supplied the requested option yet."""


class _DialogValueMismatch(RuntimeError):
    def __init__(self, kind, expected, actual):
        super().__init__(f"{kind} 写入未生效：期望 {expected!r}，实际 {actual!r}。")
        self.actual = actual


def _same_foreground_dialog(dlg, control, identity):
    import win32gui
    import win32process

    hwnd, pid = identity
    return bool(hwnd and pid and dlg.NativeWindowHandle == hwnd and dlg.ProcessId == pid
                and control.ProcessId == pid and win32gui.GetForegroundWindow() == hwnd
                and win32gui.IsWindowEnabled(hwnd) and win32gui.IsWindowVisible(hwnd)
                and win32process.GetWindowThreadProcessId(hwnd)[1] == pid)


class _AmbiguousTagCell(ValueError):
    """Multiple visible rows share a name in the device picker."""


class EBProExecutor:
    BINARY_LENGTH = 974
    RECT_GROUPS = ((0x0018, 0x001C, 0x0020, 0x0024), (0x01A6, 0x01AA, 0x01AE, 0x01B2))
    ANCHOR_GROUPS = ((0x01F2, 0x01F6), (0x020E, 0x0212))

    CASCADE_STEP = 0

    def __init__(self, timeout: float = 3.0, base_x: int = 0, base_y: int = 0, cascade_step: int | None = None,
                 *, paste_mode: str = "auto"):
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout 必须是大于 0 的有限数值。")
        self.timeout = timeout
        self.config_warning = ""
        for key, value in (("base_x", base_x), ("base_y", base_y)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{key} 必须是整数。")
        if cascade_step is not None and (isinstance(cascade_step, bool) or not isinstance(cascade_step, int)):
            raise ValueError("cascade_step 必须是整数。")
        self.base_x = base_x
        self.base_y = base_y
        self.cascade_step = self.CASCADE_STEP if cascade_step is None else cascade_step
        self.paste_index = 0
        if paste_mode not in ("auto", "clipboard"):
            raise ValueError("paste_mode 仅支持 auto 或 clipboard。")
        self.paste_mode = paste_mode
        self._native_paste_faults = set()
        self._clipboard_nonce = (int(time.time() * 1000) ^ os.getpid()) & 0xFFFFFFFF
        self._selected_instance = None
        self._pending_macros = {}
        self._request_instance = ContextVar("editor_request_target", default=None)
        self._batch_main_win = None
        self._batch_checkpoint = None
        self._external_batch = None
        self._label_batch = None
        self._lock = threading.Lock()
        self._thread_state = threading.local()
        self.asset_inbox = _runtime_asset_inbox()
        self.project_inbox = _runtime_project_inbox()
        self.ebpro_executable = _default_ebpro_executable()
        self._picture_assets = {}
        self._embedded_assets = {}
        self._address_ledger = {}
        self._change_plans = {}
        self._overwrite_confirmations = {}

    @serialized
    def plan_hmi_change(self, action, **options):
        from .canvas_changes import plan
        from .ebpro_change_editor import ChangeEditor
        from .tool_catalog import check_change_arguments
        check_change_arguments("plan_hmi_change", {"action": action, **options})
        return plan(self, ChangeEditor(self), action, **options)

    @serialized
    def inspect_plc_bindings(self, request):
        from .plc_inventory import InspectPLC, inspect
        return inspect(self, InspectPLC.model_validate(request))

    @serialized
    def read_plc_rebind_page(self, project, window_no):
        from .plc_rebind import read_page
        return read_page(self, project, window_no)

    @serialized
    def plan_plc_lamp_rebind(self, **options):
        from .plc_rebind import plan_lamp
        return plan_lamp(self, **options)

    @serialized
    def plan_plc_mw_rebind(self, **options):
        from .plc_rebind import plan
        return plan(self, **options)

    @serialized
    def plan_s7_rebind(self, request):
        from .ebpro_change_editor import ChangeEditor
        from .s7_rebind import S7Rebind, plan_rebind
        return plan_rebind(self, ChangeEditor(self), S7Rebind.model_validate(request))

    @serialized
    def apply_hmi_change(self, plan_id, **options):
        from .canvas_changes import apply
        from .ebpro_change_editor import ChangeEditor
        from .tool_catalog import check_change_arguments
        check_change_arguments("apply_hmi_change", {"plan_id": plan_id, **options})
        return apply(self, ChangeEditor(self), plan_id, **options)

    @serialized
    def plan_batch_update(self, items):
        from . import style_batch
        from .ebpro_change_editor import ChangeEditor
        return style_batch.plan(self, ChangeEditor(self), items)

    @serialized
    def apply_batch_update(self, plan_id, *, confirm=False, cancel=False, resume=False,
                           restore=False, limit=None):
        from . import style_batch
        from .ebpro_change_editor import ChangeEditor
        return style_batch.apply(self, ChangeEditor(self), plan_id, confirm=confirm, cancel=cancel,
                                 resume=resume, restore=restore, limit=limit)

    def get_batch_update_status(self, plan_id):
        # Read the atomic recovery record without waiting behind the editor lock.
        from . import style_batch
        return style_batch.status(self, plan_id)

    @property
    def is_busy(self):
        return self._lock.locked()

    def _standard_paste_selected(self, main_win):
        return (self.paste_mode == "clipboard" or main_win.ProcessId in self._native_paste_faults
                or not editor_access.can_use_native_bridge(main_win, self.ebpro_executable))

    def editor_compatibility(self, target, permissions, *, blocked=None):
        """Report read-only prerequisites for the same target as the write path."""
        if target and not blocked:
            if not target.get("project"):
                blocked = "请先在 EasyBuilder Pro 中打开可识别的工程。"
            elif permissions.get("elevation_mismatch"):
                blocked = "服务与编辑器权限级别不一致，请以相同权限运行。"
            elif permissions.get("elevation_mismatch") is None:
                blocked = "无法核实服务与编辑器的权限级别。"
            elif permissions.get("modal_check_error") or permissions.get("has_modal_dialog"):
                blocked = "请先核对并处理编辑器的弹窗。"
            elif self.paste_mode == "clipboard":
                blocked = "当前已选择剪贴板模式。"
            elif target["pid"] in self._native_paste_faults:
                blocked = "当前实例的高速写入曾失败，请核查工程后重启编辑器。"
        return editor_access.editor_build_status(target, blocked=blocked)

    def _can_fallback_paste(self, pid, exc):
        """Remember failed high-speed writes and continue only before a write began."""
        pasted = getattr(exc, "pasted_count", 0)
        if diagnostics := getattr(exc, "_editor_diagnostics", None):
            self._native_paste_faults.add(pid)
            return diagnostics["stage"] in (1, 2, 3) and not pasted
        return isinstance(exc, editor_access.NativeOperationUnavailable) and not pasted

    def try_clipboard_action(self, action) -> bool:
        """Run a UI-thread clipboard action only when no batch owns the lock."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            action()
            return True
        finally:
            self._lock.release()

    @staticmethod
    def list_available_templates() -> list[str]:
        names = []
        root = TEMPLATE_DIR.resolve()
        files = set(list_template_files(root=root))
        for meta in sorted(f for f in files if "/" not in f and f.endswith("_meta.json")):
            try:
                name = template_name(meta.removesuffix("_meta.json"))
                data = json.loads(read_template_text(meta, root))
                formats = data["formats"]
                if data.get("version") != 1 or not formats:
                    continue
                schema = load_template_schema(name, root=root)
                if all(Path(entry["file"]).name == entry["file"] and entry["file"] in files for entry in formats) and {
                    entry["name"] for entry in schema["formats"]
                }.issubset({entry["name"] for entry in formats}):
                    names.append(name)
            except (OSError, ValueError, TypeError, KeyError, argparse.ArgumentTypeError):
                continue
        return names

    @serialized
    def reset_paste_index(self):
        """Reset only the local counter; this does not send Ctrl+C to EBPro."""
        if self._batch_main_win is not None:
            raise RuntimeError("不能在同一批次的回调中重置计数。")
        self.paste_index = 0

    @classmethod
    def from_config(cls, path=None):
        config_path = Path(path) if path is not None else _runtime_config_path()
        try:
            config = json.loads(config_path.read_text(encoding="utf-8-sig"))
            if not isinstance(config, dict):
                raise ValueError("执行器配置必须是 JSON 对象。")
            for old, new in (("base_offset_x", "base_x"), ("base_offset_y", "base_y")):
                if old in config:
                    if new in config:
                        raise ValueError(f"配置不能同时包含 {old} 和 {new}。")
                    config[new] = config.pop(old)
            if set(config) - {"timeout", "base_x", "base_y", "cascade_step", "paste_mode"}:
                raise ValueError("执行器配置只支持 timeout、base_x、base_y、cascade_step 和 paste_mode。")
            return cls(**config)
        except FileNotFoundError:
            if path is not None:
                raise
            return cls()
        except (OSError, ValueError, OverflowError, RecursionError):
            if path is not None:
                raise
            runner = cls()
            runner.config_warning = "无法读取执行器配置，已使用默认设置。请检查 executor_config.json 是否可读，并使用 UTF-8 编码的 JSON。"
            return runner

    @staticmethod
    def patch_binary_rect(raw_bytes: bytes, x: int, y: int, width: int, height: int, format_schema=None) -> bytes:
        """Patch a schema format; the no-schema signature retains legacy bit_switch compatibility."""
        if format_schema is not None:
            return patch_schema_format(raw_bytes, format_schema, x, y, width, height)
        for key, value in (("x", x), ("y", y), ("width", width), ("height", height)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{key} 必须是整数。")
        if width <= 0 or height <= 0:
            raise ValueError("width 和 height 必须大于 0。")
        right, bottom = x + width - 1, y + height - 1
        if any(not -(2 ** 31) <= value < 2 ** 31 for value in (x, y, right, bottom)):
            raise ValueError("矩形坐标或边界超出 int32 范围。")
        if len(raw_bytes) != EBProExecutor.BINARY_LENGTH:
            raise ValueError(f"当前偏移仅适用于 974 字节模板，实际为 {len(raw_bytes)} 字节。")
        buf = bytearray(raw_bytes)
        for group in EBProExecutor.RECT_GROUPS:
            for offset, value in zip(group, (x, y, right, bottom)):
                struct.pack_into("<i", buf, offset, value)
        for group in EBProExecutor.ANCHOR_GROUPS:
            for offset, value in zip(group, (x, y)):
                struct.pack_into("<i", buf, offset, value)
        return bytes(buf)

    @contextmanager
    def editor_request(self, hwnd=None, *, selection=_INHERIT_SELECTION, on_saved_selection=None):
        """A client passing None explicitly never inherits the desktop selection."""
        if self._request_instance.get() is not None and hwnd is None and selection is _INHERIT_SELECTION:
            yield
            return
        if hwnd is not None:
            selection = _choose_instance(editor_instances(), hwnd=hwnd)
            on_saved_selection = None  # A one-off override cannot change a persistent target.
        elif selection is _INHERIT_SELECTION:
            selection = self._selected_instance

            def update_desktop(row):
                if self._selected_instance is selection:
                    self._selected_instance = row

            on_saved_selection = update_desktop
        target = (selection["hwnd"], selection["pid"]) if selection is not None else None
        token = self._request_instance.set([target, selection.copy() if selection else None,
                                            on_saved_selection if selection else None])
        try:
            yield
        finally:
            self._request_instance.reset(token)

    @property
    def requested_instance(self):
        scope = self._request_instance.get()
        if scope is not None:
            return scope[0]
        selected = self._selected_instance
        return (selected["hwnd"], selected["pid"]) if selected else None

    def _requested_selection(self):
        scope = self._request_instance.get()
        return scope[1] if scope is not None else self._selected_instance

    def _accept_saved_project(self, hwnd, previous, project):
        """Follow a verified Save As only for its initiating request and client."""
        selected = self._requested_selection()
        if selected is None:
            return
        current = _editor_instance(hwnd)
        pid = selected["pid"]
        # Recompute both IDs using the live process to detect even a recycled PID.
        if not current or hwnd != selected["hwnd"] or current["pid"] != pid:
            raise RuntimeError(_TARGET_CHANGED)
        old_id = selected.get("project_id")
        same_origin = (old_id == _project_id(pid, previous) if old_id
                       else selected["project"] == public_text(previous))
        if not same_origin or current["project_id"] != _project_id(pid, project):
            raise RuntimeError(_TARGET_CHANGED)
        if previous == project:
            return
        scope = self._request_instance.get()
        if scope is None:
            self._selected_instance = current
        else:
            scope[1] = current
            if callback := scope[2]:
                callback(current.copy())

    def matches_requested_instance(self, row):
        if (row["hwnd"], row["pid"]) != self.requested_instance:
            return False
        selected = self._requested_selection()
        if selected is None:
            return True
        if selected.get("project_id"):
            return selected["project_id"] == row.get("project_id")
        return bool(selected.get("project")) and selected["project"] == row.get("project")

    def _verify_editor_target(self, hwnd, pid):
        import win32gui

        selected = self._requested_selection()
        if selected is None:
            return
        try:
            if selected.get("project_id"):
                # Check just this HWND, not the entire desktop, on the write path.
                current = _editor_instance(hwnd)
            else:
                current = next((r for r in editor_instances() if r["hwnd"] == hwnd), None)
        except (OSError, win32gui.error) as exc:
            raise window_failure(hwnd, "editor_identity", exc, pid=pid) from exc
        if not current or not self.matches_requested_instance(current):
            self._thread_state.editor_window = self._thread_state.editor_identity = None
            raise RuntimeError(_TARGET_CHANGED)

    @staticmethod
    def resolve_instance(hwnd=None, project=None):
        """Resolve a selection for a single client without changing other clients."""
        rows = editor_instances()
        match = _choose_instance(rows, hwnd, project) if hwnd is not None or project is not None else None
        if match and not match.get("project"):
            raise ValueError(_TARGET_CHANGED)
        return {"selected_instance": match, "instances": rows}

    def select_instance(self, hwnd=None, project=None):
        with self._lock:
            result = self.resolve_instance(hwnd, project)
            match = result["selected_instance"]
            self._selected_instance = match.copy() if match else None
            return result

    def _main_window(self, auto):
        if window := getattr(self._thread_state, 'editor_window', None):
            self._checked_editor_hwnd(window)
            return window
        scope = self._request_instance.get()
        target = self.requested_instance
        hwnd = target[0] if target else _visible_ebpro_window(scope)
        pid = self._editor_pid(hwnd, target[1]) if target else self._editor_pid(hwnd)
        if pid is None:
            raise RuntimeError(_TARGET_CHANGED if target else _EDITOR_CLOSED)
        self._verify_editor_target(hwnd, pid)
        import win32gui
        from comtypes import COMError

        try:
            _probe_window(hwnd)
        except EditorWindowError:
            if self._editor_pid(hwnd, pid) is None:
                raise RuntimeError(_EDITOR_CLOSED) from None
            raise
        try:
            window = auto.ControlFromHandle(hwnd)
        except (OSError, win32gui.error, COMError) as exc:
            if self._editor_pid(hwnd, pid) is None:
                raise RuntimeError(_EDITOR_CLOSED) from None
            raise window_failure(hwnd, "uia_handle", exc, pid=pid, uia=True) from exc
        if scope is not None:
            scope[0] = (hwnd, pid)
        self._thread_state.editor_identity = window, hwnd, pid
        return window

    @staticmethod
    def _editor_pid(hwnd, expected=None):
        import win32gui
        import win32process
        if __package__:
            from .ebpro_native_bridge import running_editor_path
        else:
            from ebpro_native_bridge import running_editor_path

        try:
            if type(hwnd) is not int or not hwnd or not win32gui.IsWindow(hwnd):
                return None
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if expected is not None:
                return pid if pid == expected else None
            try:
                return pid if running_editor_path(pid) else None
            except editor_access.NativeOperationUnavailable:
                return pid if win32gui.GetClassName(hwnd) == "EasyBuilderPro" else None
        except (OSError, win32gui.error):
            return None

    def _checked_editor_hwnd(self, window):
        from comtypes import COMError

        identity = getattr(self._thread_state, "editor_identity", None)
        if identity and identity[0] is window:
            _, hwnd, expected = identity
        else:
            try:
                hwnd, expected = window.NativeWindowHandle, None
            except (OSError, COMError):
                hwnd, expected = None, None
        if pid := self._editor_pid(hwnd, expected):
            self._verify_editor_target(hwnd, pid)
            self._thread_state.editor_identity = window, hwnd, pid
            return hwnd
        self._thread_state.editor_window = self._thread_state.editor_identity = None
        raise RuntimeError(_EDITOR_CLOSED)

    def _ui_context(self, auto):
        return nullcontext() if getattr(self._thread_state, 'editor_window', None) is not None else auto.UIAutomationInitializerInThread()

    def check_ebpro_running(self) -> bool:
        return bool(editor_instances())

    def _import_table(self, kind, records, build_workbook, *, reuse_existing=False):
        from tempfile import TemporaryDirectory
        from core.ebpro_table_import import import_workbook

        try:
            with TemporaryDirectory(prefix="maii-import-") as folder:
                path = build_workbook(records, Path(folder) / f"{kind}.xlsx")
                if reuse_existing:
                    return import_workbook(self, kind, path, reuse_existing=True)
                return import_workbook(self, kind, path)
        except OSError as exc:
            raise RuntimeError("无法完成表格汇入，请检查文件访问权限和编辑器状态。") from exc

    @serialized
    def import_data_sampling(self, groups: list[dict], *, reuse_existing=False) -> dict:
        """校验并整表汇入当前工程的定时资料取样。"""
        from core.data_sampling import build_data_sampling_xlsx
        return self._import_table("sampling", groups, build_data_sampling_xlsx, reuse_existing=reuse_existing)

    @serialized
    def import_event_alarms(self, alarms: list[dict], *, reuse_existing=False) -> dict:
        """校验并整表汇入当前工程的位触发报警。"""
        from core.event_alarms import build_event_alarms_xlsx
        return self._import_table("alarms", alarms, build_event_alarms_xlsx, reuse_existing=reuse_existing)

    @serialized
    def read_label_library(self) -> dict:
        from core.ebpro_label_library import read_label_library
        return read_label_library(self)

    @serialized
    def configure_label_library(self, entries: list[dict]) -> dict:
        from core.ebpro_label_library import configure_label_library
        return configure_label_library(self, entries)

    @serialized
    def upsert_ebpro_macro(self, name: str, code: str, macro_id: int | None = None,
                           periodic_seconds: float | None = None, run_on_startup: bool = False) -> dict:
        """在当前工程中写入宏，返回编辑器的编译结果。"""
        from core.ebpro_macros import upsert_ebpro_macro
        return upsert_ebpro_macro(self, name, code, macro_id=macro_id,
                                 periodic_seconds=periodic_seconds, run_on_startup=run_on_startup)

    @staticmethod
    def _external_widget_fields(widget):
        """Accept address-only shorthand without letting a fallback drop either binding."""
        props = widget.get("blob_properties")
        if widget["type"] not in {"bit_switch", "bit_lamp", "numeric", "word_lamp", "set_word"} or not isinstance(props, dict):
            return widget
        address = widget.get("address")
        if widget.get("device") and widget.get("device") != "Local HMI" and isinstance(address, str):
            from .plc_profile import match, validate_resources
            if match(widget, validate_resources()):
                # The signed style is rendered locally. Only the actual property
                # window may supply the external binding for the first record.
                return widget
        primary = "plc_device" in props or "address" in props and (
            widget.get("device") or is_symbolic_address(props["address"]))
        safety = "security_device" in props or is_symbolic_address(props.get("security_address"))
        if (widget["type"] == "numeric" and ("data_format" in props or "input_enabled" in props) and
                (primary or widget.get("device") not in (None, "Local HMI") or isinstance(address, str) and ":" in address)):
            # These fields have exact dialog equivalents even when no signed
            # external style applies. Never drop other blob properties.
            display = props.get("data_format")
            if "data_format" in props and (not isinstance(display, str) or display not in NUMERIC_DISPLAY_FORMATS):
                raise ValueError("numeric 的 data_format 须为编辑器支持的资料格式。")
            if "input_enabled" in props and type(props["input_enabled"]) is not bool:
                raise ValueError("numeric 的 input_enabled 须为布尔值。")
            tabs = widget.get("properties") or {}
            for key, tab, cid, label in (("data_format", "格式", "1952", "资料格式"),
                                         ("input_enabled", "一般属性", "1206", "启用输入功能")):
                if key not in props:
                    continue
                if not isinstance(tabs, dict) or not isinstance(tabs.get(tab, {}), dict):
                    raise ValueError(f"properties.{tab} 须为包含属性名与属性值的对象。")
                page, value = tabs.get(tab, {}), props[key]
                if any(k in page and (type(page[k]) is not type(value) or page[k] != value) for k in (cid, label)):
                    raise ValueError(f"{key} 与 properties.{tab} 中设置的{label}不一致。")
                tabs = {**tabs, tab: {**page, cid: value}}
            props = {k: v for k, v in props.items() if k not in {"data_format", "input_enabled"}}
            widget = {**widget, "properties": tabs, "blob_properties": props}
        if not primary and not safety:
            if not props:
                tabs = widget.get("properties")
                security_tab = tabs.get("安全") if isinstance(tabs, dict) else None
                if (widget.get("device") not in (None, "Local HMI") or isinstance(address, str) and ":" in address
                        or isinstance(security_tab, dict) and ("address" in security_tab or "device" in security_tab)):
                    return {**widget, "blob_properties": None}
            return widget
        extra = set(props) - {"plc_device", "address", "security_device", "security_address"}
        if extra:
            raise ValueError("此组外部地址与样式字段暂不支持组合使用。请通过属性页设置对应样式，或用 update_object 绑定地址。")
        widget = {**widget, "blob_properties": None}

        def merge(fields, device_key, address_key, location):
            fields = dict(fields)
            for key, alias in (("device", device_key), ("address", address_key)):
                if alias in props:
                    if not isinstance(props[alias], str) or not props[alias].strip():
                        raise ValueError(f"blob_properties.{alias} 须为非空文本。")
                    if fields.get(key) not in (None, "", props[alias]):
                        raise ValueError(f"{location} 的 {key} 与 blob_properties.{alias} 不一致。")
                    fields[key] = props[alias]
            if not fields.get("device") and is_symbolic_address(fields.get("address")):
                raise ValueError(f"请在{location}填写 device 和 address，指定工程中的设备。")
            EBProExecutor.dialog_address(fields)
            return fields

        if primary or "address" in props:
            widget = merge(widget, "plc_device", "address", "控件顶层")
        if safety or "security_address" in props:
            tabs = widget.get("properties")
            if tabs is not None and (not isinstance(tabs, dict) or not isinstance(tabs.get("安全", {}), dict)):
                raise ValueError("properties.安全 须为包含属性名与属性值的对象。")
            tabs = dict(tabs or {})
            tabs["安全"] = merge(tabs.get("安全", {}), "security_device", "security_address", "properties.安全")
            widget["properties"] = tabs
        return widget

    @staticmethod
    def _validate_widget(widget: dict) -> dict:
        if not isinstance(widget, dict) or not isinstance(widget.get("type"), str):
            raise ValueError("widget 必须是包含 type 模板名称的字典。")
        widget = EBProExecutor._external_widget_fields(widget)
        try:
            template_name(widget["type"])
        except argparse.ArgumentTypeError as exc:
            raise ValueError("type 须为有效的控件名称。") from exc
        for key in ("x", "y", "width", "height"):
            if key not in widget:
                raise ValueError(f"widget 缺少 {key}。")
            if isinstance(widget[key], bool) or not isinstance(widget[key], int):
                raise ValueError(f"widget 的 {key} 必须是整数。")
        result = {key: widget[key] for key in ("type", "x", "y", "width", "height")}
        for key in ("address", "label", "mode", "description"):
            if key in widget:
                if widget[key] is not None and not isinstance(widget[key], str):
                    raise ValueError(f"{key} 必须是字符串或 null。")
                result[key] = widget[key]
        if widget.get("label_tag") is not None:
            EBProExecutor._validate_label_tag(widget, widget["type"])
            result["label_tag"] = widget["label_tag"]
        address = result.get("address") or ""
        if widget.get("device") is not None or ":" in address or is_symbolic_address(address):
            name, sep, value = address.partition(":")
            external = (widget.get("device") or (name if sep else "Local HMI")) != "Local HMI"
            if widget.get("blob_properties") is not None and (external or is_symbolic_address(value if sep else name)):
                from .plc_profile import match, validate_resources
                if not match(widget, validate_resources()):
                    raise ValueError("blob_properties 仅支持已标定的本机地址或已验证的外部样式。请省略 blob_properties，"
                                     "用 device 和 address 绑定工程中的设备标签，或用 update_object 原位换址。")
            if external:
                from .plc_profile import validate_resources
                validate_resources()
            device, area, value = EBProExecutor.dialog_address(widget, writing=widget["type"] in {"bit_switch", "set_word"})
            result["address"] = f"{area}-{value}" if area else value
            if device != "Local HMI":
                if widget["type"] in {"picture", "text", "line", "rectangle", "ellipse", "polygon", "date_time"}:
                    raise ValueError(f"{widget['type']} 控件不支持顶层字段 address，请移除该字段。")
                result["device"] = device
            address = result["address"]
        if address and "device" not in result and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*-[0-9]+", address):
            raise ValueError("address 格式应为 LB-10 或 LW-200（寄存器类型-非负十进制地址）。")
        if result.get("mode") is not None and not result["mode"].strip():
            raise ValueError("mode 不能是空字符串；不修改模式时请省略或设为 null。")
        if "properties" in widget:
            properties = widget["properties"]
            if properties is not None:
                EBProExecutor._validate_property_tabs(properties)
            result["properties"] = deepcopy(properties)
        blob_properties = widget.get("blob_properties")
        safety = (result.get("properties") or {}).get("安全", {})
        if (blob_properties is None and "device" not in result and not ("address" in safety or "device" in safety)
                and widget["type"] in BLOB_ENCODERS
                and widget["type"] not in ("bit_lamp", "bit_switch")
                and not (result.get("label_tag") and result.get("properties"))):
            blob_properties = {}
        if blob_properties is not None:
            if not isinstance(blob_properties, dict) or not all(isinstance(key, str) for key in blob_properties):
                raise ValueError("blob_properties 必须是属性名到值的字典。")
            if "security_device" in blob_properties or is_symbolic_address(blob_properties.get("security_address")):
                raise ValueError("设备安全标签请省略 blob_properties，在 properties.安全 中填写 device 和 address。")
            if "plc_device" in blob_properties or is_symbolic_address(blob_properties.get("address")):
                raise ValueError("设备标签请省略 blob_properties，在控件顶层填写 device 和 address。")
            if widget["type"] not in BLOB_ENCODERS:
                raise ValueError("该模板尚未配置 Blob 属性写入。")
            if result.get("properties"):
                raise ValueError("blob_properties 与属性窗口的 properties 不能同时使用。")
            result["blob_properties"] = deepcopy(blob_properties)
        if unknown := set(widget) - set(result) - {"blob_properties", "device", "label_tag"}:
            raise ValueError(f"控件包含未识别的字段：{', '.join(sorted(map(str, unknown)))}。")
        return result

    @staticmethod
    def _validate_property_tabs(properties):
        if not isinstance(properties, dict):
            raise ValueError("properties 必须是 {选项卡: {AutomationId或Name: 值}} 字典。")
        for tab, fields in properties.items():
            if not isinstance(tab, str) or not tab.strip() or not isinstance(fields, dict):
                raise ValueError("properties 的选项卡名称必须非空，且对应值必须是字典。")
            if tab == "安全" and ("device" in fields or "address" in fields):
                EBProExecutor.dialog_address(fields)
                if fields.get(_SECURITY_CHECK) is not None and fields[_SECURITY_CHECK] is not True:
                    raise ValueError(f"绑定安全地址时，{_SECURITY_CHECK} 须为 true，或省略此项。")
            for key, value in fields.items():
                if not isinstance(key, str) or not key.strip():
                    raise ValueError("properties 的控件标识必须是非空字符串。")
                if value is not None and not isinstance(value, (str, int, float, bool)):
                    raise ValueError("properties 的控件值必须是字符串、数值、布尔值或 null。")
                if isinstance(value, float) and not math.isfinite(value):
                    raise ValueError("properties 不能包含 NaN 或无穷数值。")

    @staticmethod
    def dialog_address(changes, *, register_panel=False, expected_kind=None, writing=False):
        address = changes.get("address")
        device = changes.get("device")
        if device is not None and (not isinstance(device, str) or not device.strip() or not device.isprintable()):
            raise ValueError("device 须为工程中已配置的设备名称。")
        if not isinstance(address, str) or not address.strip() or not address.isprintable():
            raise ValueError("修改设备或地址时，请填写 address，例如 LB-10 或 设备名:D-100。")
        prefix, separator, value = address.partition(":")
        if separator and not address.strip().startswith("VAR://"):
            if not prefix.strip() or device is not None and device.strip() != prefix.strip():
                raise ValueError("address 的设备名前缀须与 device 一致。")
            device, address = prefix, value
        device = device.strip() if device is not None else "Local HMI"
        address = address.strip()
        symbolic = is_symbolic_address(address)
        if device != "Local HMI" and (register_panel or not symbolic) and "-" not in address:
            display = ((changes.get("properties") or {}).get("格式") or {}).get("1952") if register_panel else None
            words = 2 if isinstance(display, str) and display.startswith("32-bit") else 1
            register = s7_register(address)
            if not register and register_panel and re.fullmatch(r"(?:H[MD][0-9]+|[XY][0-9]{5,})", address, re.I):
                # Unresolved extended addresses must never reach the H3U parser.
                raise ValueError("请核实目标驱动与保持区或扩展 I/O 地址。")
            if not register:
                register = h3u_register(address, kind=expected_kind, words=words)
            if register:
                if writing and register.read_only:
                    raise ValueError("外部 PLC 寄存器为只读，不能绑定写入控件。")
                if expected_kind and register.kind != expected_kind:
                    raise ValueError("控件与 PLC 寄存器的位／字类型不兼容。")
                if display and register.words != words:
                    raise ValueError("资料格式与 PLC 寄存器宽度不一致。")
                return device, register.area, register.value
        if symbolic:
            if device == "Local HMI":
                raise ValueError("符号标签 address 须同时填写工程中已配置的 PLC 设备名称 device。")
            return device, None, address
        area, separator, number = address.rpartition("-")
        if not separator or not area.strip() or not number.strip() or ":" in address:
            raise ValueError("address 请使用寄存器类型-地址，例如 LW-200 或 4x-100。")
        area = area.strip()
        # Driver-specific area names, e.g. '4x', must match the editor's list.
        return device, area.upper() if device == "Local HMI" else area, number.strip()

    @staticmethod
    def _validate_label_tag(widget, widget_type):
        tag = widget["label_tag"]
        if not isinstance(tag, str) or not tag or tag != tag.strip() or not tag.isprintable():
            raise ValueError("label_tag 须填写工程文字标签库中的单行标签名，首尾不能有空白。")
        if widget.get("label"):
            raise ValueError("label_tag 与 label 不能同时填写。引用文字标签库时请仅填写 label_tag。")
        if widget_type is not None and widget_type not in LABEL_TAG_WIDGET_TYPES:
            raise ValueError(f"{widget_type} 暂不支持 label_tag 绑定文字标签库。")
        props = widget.get("blob_properties")
        if isinstance(props, dict) and any(isinstance(k, str) and k.startswith("label_state_") for k in props):
            raise ValueError("label_tag 与 label_state_* 不能同时设置，请在文字标签库中填写各状态的文字。")
        tabs = widget.get("properties")
        page = tabs.get("文字/批注" if widget_type == "text" else "标签") if isinstance(tabs, dict) else None
        if isinstance(page, dict) and any(
                value is not None and (key == "1546" or str(key).strip() in {"1545", "使用文字库"} and value is not True)
                for key, value in page.items()):
            raise ValueError("label_tag 与 properties 中的文字库设置冲突，请用 label_tag 指定标签名。")

    @staticmethod
    def validate_dialog_fields(changes, widget_type=None):
        supported = {"address", "device", "label", "label_tag", "mode", "description", "properties"}
        if not isinstance(changes, dict) or not changes:
            raise ValueError("请指定要修改的控件字段。")
        unknown = set(changes) - supported
        if unknown:
            raise ValueError(f"不支持的控件修改字段：{', '.join(map(str, sorted(unknown, key=str)))}。")
        for name in changes.keys() - {"properties"}:
            if not isinstance(changes[name], str):
                raise ValueError(f"{name} 必须为字符串。")
        if "address" in changes or "device" in changes:
            EBProExecutor.dialog_address(changes)
        if "label_tag" in changes:
            if "label" in changes:
                raise ValueError("请在 label 和 label_tag 中选择一项修改。")
            EBProExecutor._validate_label_tag(changes, widget_type)
        if "mode" in changes and not changes["mode"].strip():
            raise ValueError("mode 须填写属性窗口中的模式名称。")
        if "description" in changes:
            value = changes["description"]
            if not value.isprintable() or len(value.encode("utf-16-le")) > 128:
                raise ValueError("控件描述须为 1–64 个单行可显示字符。")
        if "properties" in changes:
            properties = changes["properties"]
            EBProExecutor._validate_property_tabs(properties)
            if not any(v is not None for fields in properties.values() for v in fields.values()):
                raise ValueError("properties 须至少指定一个要修改的属性值。")

    @staticmethod
    def _picture_asset_id(props):
        token = props.get("image_asset_id")
        if "image_asset_id" in props and (not isinstance(token, str) or not token.strip() or "image" in props):
            raise ValueError("image_asset_id 必须是素材 ID，且不能与 image 同时使用。")
        return token

    @staticmethod
    def validate_local_properties(widget, templates):
        """Exercise the same encoders without opening an editor or touching the clipboard."""
        kind = widget["type"]
        props = widget.get("blob_properties")
        if props is None:
            return
        if widget.get("device"):
            from .plc_styled import local_widget
            widget = local_widget(widget)
        if kind == "picture":
            static_picture_blob.validate_fields(widget)
            return
        token = EBProExecutor._picture_asset_id(props)
        if kind not in templates:
            schema = load_template_schema(kind, root=TEMPLATE_DIR)
            entry, = schema["formats"]
            raw = read_template_bytes(f"{kind}_{entry['id']}.bin", TEMPLATE_DIR)
            templates[kind] = entry, raw
        entry, raw = templates[kind]
        if kind == "text":
            widget = resolve_text_widget(widget)
        geometry = patch_schema_format(raw, entry, widget["x"], widget["y"], widget["width"], widget["height"])
        # A nonzero reference exercises the image-dependent field checks.
        # Generation resolves the actual reference inside the open project.
        BLOB_ENCODERS[kind](raw, geometry, widget, bitmap_reference=b"\x01" * 16 if token else None)

    @staticmethod
    def _has_business_properties(widget):
        return bool(widget.get("label_tag") or widget.get("device")) or (widget.get("blob_properties") is None
                and (widget.get("description") is not None
                     or any(widget.get(key) for key in ("address", "label", "mode", "properties"))))

    def _require_control(self, control, description):
        if not control.Exists(maxSearchSeconds=self.timeout, searchIntervalSeconds=0.1):
            raise RuntimeError(f"未找到{description}。")
        return control

    @staticmethod
    def _property_candidates(main_win):
        from comtypes import COMError
        import win32con
        import win32gui
        import win32process
        root, pid = main_win.NativeWindowHandle, main_win.ProcessId
        rows = {}
        def visit(h, _):
            try:
                if not win32gui.IsWindowVisible(h) or win32process.GetWindowThreadProcessId(h)[1] != pid:
                    return
                direct = win32gui.GetParent(h) == root
                if win32gui.GetClassName(h) == "#32770":
                    if direct or not win32gui.IsChild(root, h) and win32gui.GetAncestor(h, win32con.GA_ROOTOWNER) == root:
                        rows[h] = win32gui.GetWindowText(h)
                elif direct and "属性" in (title := win32gui.GetWindowText(h)):
                    import uiautomation as auto
                    if auto.ControlFromHandle(h).ControlTypeName == "WindowControl":
                        rows[h] = title
            except (OSError, COMError, win32gui.error):
                pass  # Sheets may be replaced between enumeration and inspection.
        win32gui.EnumWindows(visit, None)
        # Descendants other than direct children can never match the
        # ownership test above. Avoid walking all the controls of every tab.
        child = win32gui.FindWindowEx(root, 0, None, None)
        while child:
            visit(child, None)
            child = win32gui.FindWindowEx(root, child, None, None)
        return rows

    def _open_widget_dialog(self, main_win, *, selected_view=None):
        # Paste selects the new object. Re-clicking its nominal center may
        # select another layer when the view is zoomed, scrolled or overlapping.
        existing = set(self._property_candidates(main_win))
        if selected_view is None:
            self._blob_paste_target(main_win).SendKeys("{Enter}", waitTime=0.15)
        else:
            import win32con
            import win32gui
            win32gui.PostMessage(selected_view, win32con.WM_COMMAND, 26222, 0)  # Properties
        from comtypes import COMError
        import uiautomation as auto
        deadline = time.monotonic() + self.timeout
        appeared = False
        while True:
            candidates = self._property_candidates(main_win)
            matches = []
            for hwnd in candidates.keys() - existing:
                appeared = True
                try:
                    dlg = auto.ControlFromHandle(hwnd)
                    if ("属性" in candidates[hwnd] or
                            dlg.TabItemControl(Name="一般属性").Exists(maxSearchSeconds=0, searchIntervalSeconds=0)):
                        matches.append(dlg)
                except (COMError, OSError):
                    continue
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                raise RuntimeError("属性弹窗识别失败：当前工程出现多个新属性窗口，请核对选中的控件。")
            if time.monotonic() >= deadline:
                if appeared:
                    raise RuntimeError("属性弹窗识别失败：已出现新窗口，但无法确认是目标控件的属性窗口。")
                raise RuntimeError("等待属性弹窗超时：当前工程未出现目标控件的新弹窗。")
            time.sleep(.015 if selected_view is not None else .06)

    def _sample_register_dialog(self):
        batch = self._external_batch
        current = batch.current if batch and not batch.security_page else None
        return bool(self._batch_main_win is not None and current and (
            current.kind == "bit_lamp" and current.register_area in {"dbnbit", "DBnBit"}
            or current.kind in {"numeric", "bit_switch"} and current.register_area in {"DBn", "DBDn", "M"}
            and current.profile_key and re.fullmatch(r"[0-9a-f]{64}", current.profile_key)))

    def _select_dialog_tab(self, dlg, name):
        if name == "一般属性" and self._sample_register_dialog():
            from .plc_panels import general_register_control
            root = self._checked_editor_hwnd(self._batch_main_win)
            if general_register_control(root, dlg, self._external_batch.current.kind, "1646") is not None:
                # The owned, visible page already exposes the real device combo.
                return
        tab = self._require_control(dlg.TabItemControl(Name=name), f"“{name}”选项卡")
        # Real clicks are required by these MFC property sheets. UIA Select()
        # can change selection state without swapping the underlying page.
        if name == "一般属性" and self._sample_register_dialog():
            from .ebpro_change_editor import _verify_property_point
            _verify_property_point(dlg, tab)
            tab.Click(simulateMove=False, waitTime=.08)
        else:
            tab.Click()
        time.sleep(0.15)

    def _wait_value(self, control, kind, expected):
        deadline = time.monotonic() + self.timeout
        actual = None
        while True:
            actual, source, notes = read_value(control, kind)
            if isinstance(actual, str) and isinstance(expected, str):
                if kind == "EditControl" and "richedit" in (control.ClassName or "").lower():
                    actual = actual.removesuffix("\r")
                matches = actual.replace("\r\n", "\n") == expected.replace("\r\n", "\n")
            else:
                matches = type(actual) is type(expected) and actual == expected
            if matches:
                return
            if time.monotonic() >= deadline:
                raise _DialogValueMismatch(kind, expected, actual)
            time.sleep(0.05)

    def _write_dialog_control(self, control, kind, value, *, option_name=None):
        if not control.IsEnabled:
            raise RuntimeError(f"目标控件 {control.Name!r} 当前不可用，请先启用相关选项。")
        if kind == "EditControl":
            from comtypes import COMError
            import uiautomation as auto

            text = str(value)
            pattern = control.GetValuePattern()
            if pattern is None:
                raise RuntimeError("输入框不支持 ValuePattern，无法安全写入文字。")
            try:
                focused = control.SetFocus() is not False
            except (OSError, COMError):
                focused = False
            if not focused:
                _set_focus(control.NativeWindowHandle)
            if option_name == "地址" and self._sample_register_dialog():
                pattern.SetValue(text, waitTime=.03)
            else:
                pattern.SetValue(text)
            # Commit without interpreting user text as SendKeys expressions.
            if focused:
                control.SendKeys("{Tab}", waitTime=0.05)
            else:
                auto.SendKeys("{Tab}", waitTime=0.05)
            self._wait_value(control, kind, text)
        elif kind == "ComboBoxControl":
            text = str(value)
            if option_name is not None:
                if read_value(control, kind)[0] != text:
                    self._select_dialog_option(control, option_name, text)
                return
            if control.Select(text) is False:
                raise ValueError(f"下拉框 {control.Name!r} 中没有选项 {text!r}。")
            self._wait_value(control, kind, text)
        elif kind == "CheckBoxControl":
            if not isinstance(value, bool):
                raise ValueError("复选框值必须是 true 或 false。")
            for _ in range(3):
                state = control.GetTogglePattern().ToggleState
                if state == int(value):
                    return
                control.Click()
                time.sleep(0.15)
            self._wait_value(control, kind, value)
        elif kind == "RadioButtonControl":
            if not isinstance(value, bool):
                raise ValueError("单选框值必须是 true 或 false。")
            selected = bool(control.GetSelectionItemPattern().IsSelected)
            if selected == value:
                return
            if not value:
                raise ValueError("不能单独取消已选单选框；请把同组的目标单选框设为 true。")
            control.Click()
            self._wait_value(control, kind, True)
        else:
            raise ValueError(f"不支持写入控件类型：{kind}")

    @staticmethod
    def _visible_dialog_controls(dlg):
        import uiautomation as auto
        allowed = {"EditControl", "ComboBoxControl", "CheckBoxControl", "RadioButtonControl"}
        return [(control, control.ControlTypeName) for control, depth in auto.WalkControl(dlg, includeTop=False)
                if control.ControlTypeName in allowed and not control.IsOffscreen]

    def _find_property_control(self, dlg, identifier):
        deadline = time.monotonic() + self.timeout
        while True:
            controls = self._visible_dialog_controls(dlg)
            matches = [(c, kind) for c, kind in controls if c.AutomationId and c.AutomationId == identifier]
            if not matches:
                matches = [(c, kind) for c, kind in controls if c.Name == identifier]
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                raise ValueError(f"当前选项卡有多个匹配 {identifier!r} 的控件，请使用唯一的 AutomationId。")
            if time.monotonic() >= deadline:
                raise RuntimeError(f"当前选项卡未找到可见控件 {identifier!r}。")
            time.sleep(0.05)

    def _label_edit(self, dlg, *, existing=False):
        deadline = time.monotonic() + self.timeout
        while True:
            edits = [control for control, kind in self._visible_dialog_controls(dlg)
                     if kind == "EditControl" and control.IsEnabled]
            if len(edits) == 1 and not existing:
                return edits[0]
            if existing:
                named = [control for control in edits if control.AutomationId == "1283" or
                         (control.Name or "").strip(" :：").casefold() in
                         {"内容", "标签", "文字", "文本", "标签内容", "文字内容", "文本内容", "text", "content", "label"}]
            else:
                named = [control for control in edits if any(
                    word in (control.Name or "") for word in ("内容", "标签", "文字", "文本"))
                    and not any(word in (control.Name or "") for word in ("大小", "字号", "字体"))]
            if len(named) == 1:
                return named[0]
            rich = [control for control in edits if "richedit" in (control.ClassName or "").lower()]
            if len(rich) == 1:
                return rich[0]
            if len(edits) > 1:
                raise RuntimeError("标签页存在多个输入框，无法唯一定位文字内容；请通过 properties 指定内容输入框的 AutomationId。")
            if time.monotonic() >= deadline:
                raise RuntimeError("启用文字标签后未找到可见的文字内容输入框。")
            time.sleep(0.05)

    def _dialog_label_tag(self, dlg, kind, tag, *, write):
        from core import label_tag_binding

        self._select_dialog_tab(dlg, "文字/批注" if kind == "text" else "标签")
        check = self._dialog_field(dlg, "1545", "CheckBoxControl", "使用文字库")
        if write:
            self._write_dialog_control(check, "CheckBoxControl", True)
        self._wait_value(check, "CheckBoxControl", True)
        combo = self._dialog_field(dlg, "1546", "ComboBoxControl", "文字标签")
        if write:
            label_tag_binding.pick(self, dlg, combo, tag)
        display = read_value(combo, "ComboBoxControl")[0]
        label_tag_binding.verify(self, dlg, display, tag)

    def _dialog_field(self, dlg, identifier, kind, name, *, primary=None):
        batch = self._external_batch
        if ((primary or self._sample_register_dialog())
                and (identifier, name) in {("1646", "设备"), (" Down", "寄存器类型"), ("2510", "地址")}
                and type(getattr(dlg, "NativeWindowHandle", None)) is int):
            from .plc_panels import general_register_control
            # Numeric controls can have multiple visible device pickers (read,
            # write and notifications). Keep every read and write in the same
            # primary group, independently of any fast-batch eligibility.
            root, widget_type = primary or (self._checked_editor_hwnd(self._batch_main_win), batch.current.kind)
            control = general_register_control(root, dlg, widget_type, identifier)
            if control is not None:
                if control.ControlTypeName != kind:
                    raise ValueError(f"当前属性页的{name}类型不符，请核对。")
                return control
        try:
            try:
                control, found_kind = self._find_property_control(dlg, identifier)
            except ValueError:
                if identifier != " Down" or name != "寄存器类型":
                    raise
                # The format and address panes can both expose a " Down" combo.
                device = self._dialog_field(dlg, "1646", "ComboBoxControl", "设备", primary=primary)
                control, found_kind = self._find_property_control(device.GetParentControl(), identifier)
        except (ValueError, RuntimeError) as exc:
            raise ValueError(f"无法在当前页唯一定位{name}，请在保留的属性窗口中核对。") from exc
        if found_kind != kind:
            raise ValueError(f"当前属性页的{name}类型不符，请核对。")
        return control

    @staticmethod
    def _visible_register_option(combo, value):
        import uiautomation as auto
        import win32con
        import win32gui

        popup = auto.GetFocusedControl()
        while popup is not None and popup.ProcessId == combo.ProcessId and not popup.NativeWindowHandle:
            popup = popup.GetParentControl()
        if (popup is None or popup.ProcessId != combo.ProcessId or popup.ClassName != "Qt5QWindowIcon"
                or popup.IsOffscreen):
            return None
        panel = combo
        while panel is not None and panel.ProcessId == combo.ProcessId and not panel.NativeWindowHandle:
            panel = panel.GetParentControl()
        if panel is None or panel.ProcessId != combo.ProcessId:
            return None
        owner = win32gui.GetAncestor(panel.NativeWindowHandle, win32con.GA_ROOTOWNER)
        if not owner or win32gui.GetAncestor(popup.NativeWindowHandle, win32con.GA_ROOTOWNER) != owner:
            return None
        items = [c for c, _ in auto.WalkControl(popup, includeTop=False, maxDepth=22)
                 if c.ControlTypeName == "ListItemControl" and not c.IsOffscreen and c.IsEnabled and c.Name == value]
        return items[0] if len(items) == 1 else None

    def _select_dialog_option(self, combo, name, value):
        # UIA's generic Select() falls back to the first list on the desktop.
        # Resolve the list through this combo only, even if it is a popup.
        expand = combo.GetExpandCollapsePattern()
        sample = name in ("设备", "寄存器类型") and self._sample_register_dialog()
        if expand:
            if sample:
                expand.Expand(waitTime=.05)
            else:
                expand.Expand()
        else:
            combo.Click(x=-10, ratioY=0.5, simulateMove=False, **({"waitTime": .05} if sample else {}))
        try:
            listing = combo.ListControl()
            if not listing.Exists(0.3, 0.05):
                import uiautomation as auto

                class ComboInfo(ctypes.Structure):
                    _fields_ = [("size", wintypes.DWORD), ("item", wintypes.RECT), ("button", wintypes.RECT),
                                ("state", wintypes.DWORD), ("combo", wintypes.HWND),
                                ("edit", wintypes.HWND), ("list", wintypes.HWND)]

                info = ComboInfo()
                info.size = ctypes.sizeof(info)
                hwnd = combo.NativeWindowHandle
                if (not hwnd or not ctypes.windll.user32.GetComboBoxInfo(wintypes.HWND(hwnd), ctypes.byref(info))
                        or info.combo != hwnd or not info.list):
                    raise _DialogOptionMissing(f"无法读取{name}的可选项，请在属性窗口核对 {value!r}。")
                listing = auto.ControlFromHandle(info.list)
            item = listing.ListItemControl(Name=value)
            if not item.Exists(0.3, 0.05):
                raise _DialogOptionMissing(f"属性窗口的{name}没有可选项 {value!r}，请核对工程配置。")
            if listing.ListItemControl(Name=value, foundIndex=2).Exists(0, 0):
                raise ValueError(f"属性窗口的{name}有多个同名选项 {value!r}，请人工核对。")
            if item.IsOffscreen:
                scroll = item.GetScrollItemPattern()
                if scroll is None:
                    # This editor opens a separate Qt picker while its original list stays hidden.
                    item = self._visible_register_option(combo, value) if name == "寄存器类型" else None
                    if item is None:
                        raise RuntimeError(f"无法显示{name}的选项 {value!r}。")
                else:
                    scroll.ScrollIntoView()
            if sample:
                # The subsequent poll waits for the actual selected value.
                item.Click(simulateMove=False, waitTime=.05)
            else:
                item.Click(simulateMove=False)
            self._wait_value(combo, "ComboBoxControl", value)
        finally:
            if expand and expand.ExpandCollapseState == 1:
                expand.Collapse()

    def _change_dialog_address(self, dlg, fields, *, primary=None):
        # Changing the device can replace the area and address controls.
        for identifier, kind, name, value in fields:
            control = (self._symbolic_combo(dlg) if identifier is None
                       else self._dialog_field(dlg, identifier, kind, name, primary=primary))
            previous = read_value(control, kind)[0]
            if previous == value:
                batch = self._external_batch
                if (identifier is not None or batch is None or batch.current is None
                        or (fields[0][3], value) in batch.types):
                    continue
                # A remembered dropdown value has no type or access evidence.
                # Verify it once in this group's actual editor selector.
            if identifier is None:
                self._select_symbolic_tag(dlg, control, value)
            else:
                identity = ((getattr(dlg, "NativeWindowHandle", None), getattr(dlg, "ProcessId", None))
                            if name == "设备" else None)
                try:
                    self._write_dialog_control(control, kind, value, option_name=name)
                except _DialogValueMismatch as exc:
                    # A Qt combo can retain its original value after the first click.
                    # A different value, missing evidence or focus loss is ambiguous.
                    if (not identity or not previous or exc.actual != previous
                            or not _same_foreground_dialog(dlg, control, identity)):
                        raise
                    refreshed = self._dialog_field(dlg, identifier, kind, name, primary=primary)
                    if (read_value(refreshed, kind)[0] != previous
                            or not _same_foreground_dialog(dlg, refreshed, identity)):
                        raise
                    self._write_dialog_control(refreshed, kind, value, option_name=name)
                except _DialogOptionMissing:
                    if name != "设备":
                        raise
                    if dlg.SetActive() is False:
                        dlg.SetFocus()
                    time.sleep(0.15)
                    control = self._dialog_field(dlg, identifier, kind, name, primary=primary)
                    self._write_dialog_control(control, kind, value, option_name=name)

    def _symbolic_combo(self, dlg, *, required=True):
        # In 421s both General and Security embed the same address panel.
        # Security also has two unrelated combo boxes with the same UIA name.
        device = self._dialog_field(dlg, "1646", "ComboBoxControl", "设备")
        panel = device.GetParentControl()
        label = panel.TextControl(AutomationId="2138", searchDepth=1)
        if not label.Exists(.4) or (label.Name or "").strip(" :：").casefold() not in {"标签", "標籤", "tag"}:
            if not required:
                return None
            raise ValueError("当前设备没有显示 PLC 标签选择框，请核对工程中的驱动和标签表。")
        return self._dialog_field(panel, " Down", "ComboBoxControl", "PLC 标签")

    def _open_symbol_picker(self, dlg, combo):
        import uiautomation as auto
        import win32con
        import win32gui

        # The original 421s picker is an owned dialog. Its Tag field shows
        # the selected full path and does not accept SetValue.
        combo.Click(x=-9, ratioY=.5, simulateMove=False)
        owner = dlg.NativeWindowHandle
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            hwnd = get_related_window(owner, win32con.GW_ENABLEDPOPUP)
            if (hwnd != owner and hwnd and get_related_window(hwnd, win32con.GW_OWNER) == owner
                    and win32gui.IsWindowVisible(hwnd)):
                picker = auto.ControlFromHandle(hwnd)
                label = picker.TextControl(Name="Tag :")
                if label.Exists(.1):
                    break
            time.sleep(.05)
        else:
            raise ValueError("未打开设备标签选择窗口，请先在工程中为该设备导入标签。")
        row = label.GetParentControl()
        selected = self._require_control(row.EditControl(searchDepth=1), "已选 PLC 标签")
        confirm = self._require_control(row.ButtonControl(Name="Ok", searchDepth=1), "标签确定按钮")
        return picker, selected, confirm

    def _select_symbolic_tag(self, dlg, combo, tag):
        picker, selected, confirm = self._open_symbol_picker(dlg, combo)
        cell = self._pick_tag_path(picker, selected, tag)
        batch = self._external_batch
        if batch is not None and batch.current:
            from comtypes import COMError
            from .plc_batch import witness_picker
            try:
                device_combo = self._dialog_field(dlg, "1646", "ComboBoxControl", "设备")
                device = read_value(device_combo, "ComboBoxControl")[0]
            except (COMError, OSError, RuntimeError, ValueError):
                device = None
            if isinstance(device, str):
                try:
                    witness_picker(self, batch, device, picker, selected, confirm, tag, cell)
                except (COMError, OSError, RuntimeError, ValueError):
                    # The catalog may have navigated into another directory. Discard
                    # that choice, reopen this owned picker, and select only the original.
                    picker.SendKeys("{Esc}", waitTime=.12)
                    if not picker.Disappears(maxSearchSeconds=self.timeout, searchIntervalSeconds=.05):
                        raise ValueError("未能返回原绑定标签，请在保留的属性窗口中核对。")
                    picker, selected, confirm = self._open_symbol_picker(dlg, combo)
                    self._pick_tag_path(picker, selected, tag)
        if not confirm.IsEnabled or read_value(selected, "EditControl")[0] != tag:
            raise ValueError(f"设备标签 {tag!r} 未通过选择窗口核对，请检查标签及控件类型。")
        confirm.Click(simulateMove=False)
        if not picker.Disappears(maxSearchSeconds=self.timeout, searchIntervalSeconds=.05):
            raise ValueError(f"未能确认设备标签 {tag!r}，请在保留的属性窗口中核对。")
        self._wait_value(combo, "ComboBoxControl", tag)

    @staticmethod
    def _visible_tag_cell(table, name):
        # This Qt table exposes cells directly, including equal strings in the
        # name and data-type columns. It does not expose a GridItem column.
        children = table.GetChildren()
        headers = [c for c in children if c.ControlTypeName == "HeaderControl"
                   and c.Name.strip().casefold() in {"名称", "名稱", "name"}]
        if len(headers) != 1:
            raise ValueError("无法核对设备标签表的名称列，请在选择窗口中核对。")
        column = headers[0].BoundingRectangle
        from .plc_batch import complete_row
        viewport = getattr(table, "BoundingRectangle", None)
        matches = []
        for cell in children:
            if cell.ControlTypeName == "DataItemControl" and not cell.IsOffscreen and cell.Name == name:
                bounds = cell.BoundingRectangle
                if column.left <= (bounds.left + bounds.right) / 2 < column.right and complete_row(bounds, viewport, column):
                    matches.append(cell)
        if len(matches) > 1:
            raise _AmbiguousTagCell(f"设备标签表的名称列中有多个 {name!r}，请核对工程中的标签。")
        return matches[0] if matches else None

    def _filter_tag_table(self, selected, text):
        import uiautomation as auto
        # Only visible rows exist in the Qt accessibility tree. Its filter
        # accepts literal keyboard input, while ValuePattern supports reading.
        fields = [c for c, _ in auto.WalkControl(selected.GetParentControl(), includeTop=False, maxDepth=3)
                  if c.ControlTypeName == "EditControl" and not c.IsOffscreen and c.IsEnabled
                  and c.BoundingRectangle != selected.BoundingRectangle]
        if len(fields) != 1:
            raise ValueError("无法核对设备标签筛选框，请在选择窗口中核对。")
        field, = fields
        if read_value(field, "EditControl")[0] == text:
            return
        field.Click(simulateMove=False)
        auto.SendKeys("{Ctrl}a{Delete}", waitTime=.05)
        for unit in memoryview(text.encode("utf-16-le")).cast("H"):
            auto.SendUnicodeChar(chr(unit))
        self._wait_value(field, "EditControl", text)

    def _pick_tag_path(self, picker, selected, tag):
        try:
            return self._walk_tag_path(picker, selected, tag)
        except _AmbiguousTagCell:
            # Equal leaf names can occur under different structure instances.
            # Use the editor's full path and type columns before accepting a row.
            if "." in tag and not tag.endswith("]"):
                from .plc_batch import pick_filtered_tag
                ok = selected.GetParentControl().ButtonControl(Name="Ok", searchDepth=1)
                exact = pick_filtered_tag(self, picker, selected, ok, tag, tag.rsplit(".", 1)[1], one_page=True)
                if exact is not None:
                    return exact
            raise

    def _walk_tag_path(self, picker, selected, tag):
        if tag.startswith("VAR://"):
            # The NJ/NX picker displays controller symbols as fully qualified
            # names in a flat Name column, including dots inside the name.
            table = self._require_control(picker.TableControl(), "设备标签表")
            self._filter_tag_table(selected, tag)
            cell = self._visible_tag_cell(table, tag)
            if cell is not None:
                cell.Click(simulateMove=False)
                self._wait_value(selected, "EditControl", tag)
                return cell
            self._filter_tag_table(selected, "")
        # In the editor an array and each subscript are separate table rows.
        # A dot inside a quoted Siemens name belongs to that single name.
        parts = re.findall(r'"[^"]+"|\[-?\d+(?:,-?\d+)*\]|[^."\[\]]+', tag)
        table = self._require_control(picker.TableControl(), "设备标签表")
        tree = self._require_control(picker.TreeControl(), "设备标签目录")
        direct_root = None
        if len(parts) > 1:
            # TwinCAT imports may append " ( comment)" to a directory name.
            # Match the complete directory identifier, including case.
            root_name = parts[0]
            from .plc_batch import enter_root_row, scope_branches
            branches = scope_branches(tree, root_name)
            if len(branches) > 1:
                raise ValueError(f"设备标签目录中有多个 {root_name!r}，请核对工程中的设备标签。")
            if branches:
                branches[0].Click(simulateMove=False)
                parts = parts[1:]
                direct_root = root_name if len(parts) == 1 else None
                # Some Qt catalog roots focus a folder row without opening it.
                # Enter it before resolving the requested direct child.
                if direct_root:
                    enter_root_row(table, direct_root)
        for index, part in enumerate(parts):
            match = self._visible_tag_cell(table, part)
            filtered = match is None
            if filtered and direct_root:
                from comtypes import COMError
                from .plc_batch import _visible_typed_rows, scan_direct_tags
                try:
                    if _visible_typed_rows(table):
                        ok = selected.GetParentControl().ButtonControl(Name="Ok", searchDepth=1)
                        found = scan_direct_tags(self, picker, selected, ok, direct_root, {part: tag})
                        if tag in found:
                            return found[tag][0]
                        from .plc_batch import pick_filtered_tag
                        exact = pick_filtered_tag(self, picker, selected, ok, tag, part)
                        if exact is not None:
                            return exact
                except (COMError, OSError, RuntimeError, ValueError):
                    pass
            if filtered:
                self._filter_tag_table(selected, part)
                deadline = time.monotonic() + self.timeout
                while not (match := self._visible_tag_cell(table, part)) and time.monotonic() < deadline:
                    time.sleep(.05)
            if match is None:
                raise ValueError(f"设备标签表中未找到唯一的 {part!r}，请核对工程中的标签 {tag!r}。")
            if index == len(parts) - 1:
                match.Click(simulateMove=False)
            else:
                match.DoubleClick(simulateMove=False)
                if filtered:
                    self._filter_tag_table(selected, "")
        try:
            self._wait_value(selected, "EditControl", tag)
        except RuntimeError:
            if not direct_root:
                raise
            from .plc_batch import pick_filtered_tag
            ok = selected.GetParentControl().ButtonControl(Name="Ok", searchDepth=1)
            exact = pick_filtered_tag(self, picker, selected, ok, tag, parts[-1])
            if exact is None:
                raise
            return exact
        return match

    def _bind_dialog_address(self, dlg, widget, *, security=False, widget_type=None, primary=None):
        writing = not security and widget_type in {"bit_switch", "set_word"}
        device, area, value = self.dialog_address(widget, writing=writing)
        fields = [("1646", "ComboBoxControl", "设备", device)]
        if area is None and is_register_shorthand(value):
            # Bare names such as D20 and MW10 can also be real symbolic
            # tags. Select the exact device before inspecting its dialog.
            self._change_dialog_address(dlg, fields, primary=primary)
            self._verify_dialog_address(dlg, fields, primary=primary)
            if self._symbolic_combo(dlg, required=False) is None:
                from core.plc_tags import _control_kind
                _, area, value = self.dialog_address(widget, register_panel=True,
                                                     expected_kind="bit" if security else _control_kind(widget_type),
                                                     writing=writing)
        if area is None:
            fields.append((None, "ComboBoxControl", "PLC 标签", value))
        else:
            fields.extend(((" Down", "ComboBoxControl", "寄存器类型", area), ("2510", "EditControl", "地址", value)))
        batch = self._external_batch
        if batch is not None:
            batch.security_page = security
        try:
            self._change_dialog_address(dlg, fields, primary=primary)
        finally:
            if batch is not None:
                batch.security_page = False
        return fields

    def _verify_dialog_address(self, dlg, fields, *, primary=None):
        for identifier, kind, name, value in fields:
            control = (self._symbolic_combo(dlg) if identifier is None
                       else self._dialog_field(dlg, identifier, kind, name, primary=primary))
            self._wait_value(control, kind, value)

    def _static_text_edit(self, dlg, original_label):
        import uiautomation as auto

        def body_control():
            matches = []
            for control, kind in self._visible_dialog_controls(dlg):
                if kind != "EditControl" or not control.IsEnabled:
                    continue
                name = (control.Name or "").strip(" :：").casefold()
                rich = "richedit" in (control.ClassName or "").lower()
                if not rich and name not in {"文字", "文字内容", "文本", "文本内容", "正文", "内容",
                                             "text", "text content", "content"}:
                    continue
                value = read_value(control, kind)[0]
                if not isinstance(value, str):
                    continue
                if rich:
                    value = value.removesuffix("\r")
                if original_label is None or value.replace("\r\n", "\n") == original_label.replace("\r\n", "\n"):
                    matches.append(control)
            if len(matches) > 1:
                raise ValueError("文字属性页有多个正文输入框，请通过 properties 指定目标字段。")
            return matches[0] if matches else None

        # Text has its own content editor, independent of a button's label switch.
        pages = {"文字/批注", "一般属性", "文字", "文本", "内容", "文字内容", "标签", "general", "text", "content", "label"}
        tabs = [c for c, _ in auto.WalkControl(dlg, includeTop=False)
                if c.ControlTypeName == "TabItemControl" and not c.IsOffscreen and c.Name.casefold() in pages]
        for tab in tabs:
            self._select_dialog_tab(dlg, tab.Name)
            if (control := body_control()) is not None:
                return control
        if not tabs and (control := body_control()) is not None:
            return control
        raise ValueError("未能核对静态文字的正文输入框，请在保留的属性窗口中核对文字内容。")

    def _apply_dialog_properties(self, dlg, widget, *, widget_type=None, original_label=None,
                                 verify_before_ok=None, primary=None):
        existing = widget_type is not None
        text_style = {}
        if existing:
            self.validate_dialog_fields(widget, widget_type)
            if widget_type == "text" and widget.get("properties"):
                from . import static_text_changes
                text_style = static_text_changes.style(widget)
        address_fields = ()
        if widget.get("description") is not None or widget.get("mode") or widget.get("address"):
            self._select_dialog_tab(dlg, "一般属性")
            if widget.get("description") is not None:
                control = self._dialog_field(dlg, "1174", "EditControl", "描述")
                self._write_dialog_control(control, "EditControl", widget["description"])
            if widget.get("mode"):
                control = self._dialog_field(dlg, "1153", "ComboBoxControl", "模式")
                self._write_dialog_control(control, "ComboBoxControl", widget["mode"],
                                           option_name="模式" if existing else None)
            if (existing or widget.get("device")) and widget.get("address"):
                address_fields = self._bind_dialog_address(
                    dlg, widget, widget_type=widget_type or widget.get("type"), primary=primary)
            elif widget.get("address"):
                reg_type, reg_addr = widget["address"].split("-", 1)
                control = self._require_control(dlg.ComboBoxControl(Name=" Down"), "寄存器类型下拉框 ' Down'")
                self._write_dialog_control(control, "ComboBoxControl", reg_type.upper())
                control = self._require_control(dlg.EditControl(AutomationId="2510"), "寄存器地址输入框 2510")
                self._write_dialog_control(control, "EditControl", reg_addr)
        if text_style:
            from .ebpro_change_editor import _verify_property_point
            tab = self._require_control(dlg.TabItemControl(Name=static_text_changes.TAB), "文字/批注选项卡")
            _verify_property_point(dlg, tab)
            self._select_dialog_tab(dlg, static_text_changes.TAB)
            static_text_changes.write_style(self, dlg, text_style)
        if widget_type == "text" and "label" in widget:
            self._write_dialog_control(self._static_text_edit(dlg, original_label), "EditControl", widget["label"])
        elif widget.get("label") or existing and "label" in widget:
            self._select_dialog_tab(dlg, "标签")
            check = self._dialog_field(dlg, "1272", "CheckBoxControl", "使用文字标签")
            self._write_dialog_control(check, "CheckBoxControl", True)
            time.sleep(0.15)
            self._write_dialog_control(self._label_edit(dlg, existing=existing), "EditControl", widget["label"])
        # Explicit per-tab properties are applied last and override shorthand fields.
        for tab_name, fields in (widget.get("properties") or {}).items():
            if text_style and tab_name == static_text_changes.TAB:
                fields = {k: v for k, v in fields.items() if k not in text_style}
            if not fields:
                continue
            self._select_dialog_tab(dlg, tab_name)
            safety_binding = tab_name == "安全" and ("device" in fields or "address" in fields)
            if safety_binding:
                check = self._dialog_field(dlg, _SECURITY_CHECK, "CheckBoxControl", _SECURITY_CHECK)
                self._write_dialog_control(check, "CheckBoxControl", True)
            for identifier, value in fields.items():
                if value is not None and not (safety_binding and identifier in {"device", "address", _SECURITY_CHECK}):
                    control, kind = self._find_property_control(dlg, identifier)
                    self._write_dialog_control(control, kind, value, option_name=identifier if existing else None)
            if safety_binding:
                self._verify_dialog_address(dlg, self._bind_dialog_address(dlg, fields, security=True))
                self._wait_value(check, "CheckBoxControl", True)
        if widget.get("label_tag"):
            self._dialog_label_tag(dlg, widget_type or widget["type"], widget["label_tag"], write=True)
        if address_fields and ("label" in widget or widget.get("label_tag") or widget.get("properties")):
            self._select_dialog_tab(dlg, "一般属性")
        if verify_before_ok is not None:
            verify_before_ok(dlg)
        self._verify_dialog_address(dlg, address_fields, primary=primary)
        confirm = self._require_control(dlg.ButtonControl(AutomationId="1"), "确定按钮 1")
        sample = self._sample_register_dialog()
        if verify_before_ok is not None or sample or text_style:
            # Reading the three address controls can take several seconds.
            # A new owned popup must not receive the final physical click.
            from .ebpro_change_editor import _verify_property_point
            _verify_property_point(dlg, confirm)
        if sample:
            confirm.Click(simulateMove=False, waitTime=.08)
        else:
            confirm.Click()
            time.sleep(0.2)
        if not dlg.Disappears(maxSearchSeconds=self.timeout, searchIntervalSeconds=0.1):
            raise RuntimeError("点击确定后属性窗口未关闭，请检查输入校验提示。")

    def _compensated_position(self, widget, paste_index=None):
        index = self.paste_index if paste_index is None else paste_index
        return (widget["x"] - self.base_x - index * self.cascade_step,
                widget["y"] - self.base_y - index * self.cascade_step)

    def _stamp_unique_clipboard_id(self, data: bytes) -> bytes:
        """Assign a fresh copy timestamp/ID (0x02..0x05) and neutral source PID (0x0A..0x0B).

        EBPro triggers +20,+20 cascade offsets when consecutive pastes share the
        same 4-byte copy ID or match the current editor process/window. Giving
        every pasted EBClipboardObject a unique ID and neutral PID ensures
        0-pixel exact placement regardless of template order or target window.
        """
        if len(data) < 16 or data[:2] != b"\xff\xff":
            return data
        self._clipboard_nonce = (self._clipboard_nonce + 1) & 0xFFFFFFFF
        if self._clipboard_nonce == 0:
            self._clipboard_nonce = 1
        buf = bytearray(data)
        struct.pack_into("<I", buf, 0x02, self._clipboard_nonce)
        struct.pack_into("<H", buf, 0x0A, 0)
        return bytes(buf)

    @staticmethod
    def _payload_template(kind):
        schema = load_template_schema(kind, root=TEMPLATE_DIR)
        payloads = load_template_payloads(kind)
        # Register by name: numeric custom format IDs can change per session.
        clipboard = windows_clipboard()
        schema_by_id = {clipboard.RegisterClipboardFormat(entry["name"]): entry
                        for entry in schema["formats"]}
        return schema_by_id, payloads

    def _prepare_payloads(self, widget, paste_index=None, *, stamp_clipboard_id: bool = True,
                          absolute=False, template=None, picture_cache=None):
        if widget.get("device") and widget.get("blob_properties") is not None:
            from .plc_styled import local_widget
            widget = local_widget(widget)
        schema_by_id, payloads = template or self._payload_template(widget["type"])
        if widget["type"] == "text":
            widget = resolve_text_widget(widget)
        real_x, real_y = (widget["x"], widget["y"]) if absolute else self._compensated_position(widget, paste_index)
        blob_mode = widget.get("blob_properties") is not None
        if blob_mode and {entry["name"] for entry in schema_by_id.values()} != {"EBClipboardObject"}:
            raise ValueError("Blob 属性仅适用 EBClipboardObject。")
        patched, seen = [], set()
        for format_id, data in payloads:
            if format_id in schema_by_id:
                geometry = self.patch_binary_rect(data, real_x, real_y, widget["width"], widget["height"],
                                                  format_schema=schema_by_id[format_id])
                if blob_mode:
                    if widget["type"] == "picture":
                        static_picture_blob.validate_fields(widget)
                    if picture_cache is not None and widget["type"] == "picture":
                        token = widget["blob_properties"]["image_asset_id"]
                        if token not in picture_cache:
                            picture_cache[token] = self._native_picture(widget)
                        picture = picture_cache[token]
                    else:
                        picture = self._native_picture(widget)
                    encoder = BLOB_ENCODERS[widget["type"]]
                    if widget["type"] == "picture":
                        data = encoder(data, geometry, widget, native_picture=picture)
                    else:
                        data = encoder(data, geometry, widget,
                                       bitmap_reference=picture.reference if picture else None)
                        if picture:
                            data = picture.attach(data)
                elif (widget["type"] == "numeric" and schema_by_id[format_id]["name"] == "EBClipboardObject"
                      and schema_by_id[format_id].get("sha256") == NUMERIC_TEMPLATE_HASH):
                    # The display text has its own calibrated anchor. Leaving
                    # it at the template position can enlarge the pasted box.
                    data = patch_numeric_properties(data, geometry, {"blob_properties": {}})
                else:
                    data = geometry
                if stamp_clipboard_id and schema_by_id[format_id]["name"] == "EBClipboardObject":
                    data = self._stamp_unique_clipboard_id(data)
                seen.add(format_id)
            patched.append((format_id, data))
        if seen != schema_by_id.keys():
            raise ValueError(f"模板 {widget['type']!r} 缺少 schema 指定的剪贴板格式，请重新标定。")
        return patched

    @staticmethod
    def _picture_scope(window, title=None):
        # EBPro exposes the project title and window handle. Keep references
        # in this executor session, never treat them as cross-project IDs.
        name = (window.Name if title is None else title).rsplit(" - [", 1)[0]
        return window.ProcessId, window.NativeWindowHandle, name

    def _migrate_saved_scope(self, old, new):
        """Called under the editor lock after the destination and caption are verified."""
        if old == new or old[:2] != new[:2]:
            return
        from dataclasses import replace
        for token, asset in list(self._picture_assets.items()):
            if asset.scope == old:
                self._picture_assets[token] = replace(asset, scope=new)
            elif asset.scope == new:
                del self._picture_assets[token]
        for key in list(self._address_ledger):
            if key[:-1] == new:
                del self._address_ledger[key]
        for key in list(self._address_ledger):
            if key[:-1] == old:
                self._address_ledger[(*new, key[-1])] = self._address_ledger.pop(key)

    def _address_key(self, window, window_no=None):
        from comtypes import COMError
        from .ebpro_canvas_reader import _window_context
        try:
            context = _window_context(window.Name, require_page=True, main_win=window)
            return (*self._picture_scope(window), context['window_no'] if window_no is None else window_no)
        except (TypeError, ValueError, RuntimeError, AttributeError, OSError, COMError):
            return None

    def _register_addresses(self, widgets, window=None, window_no=None, *, key=None):
        from .address_allocation import occupied
        key = key if key is not None else self._address_key(window,window_no)
        if key is not None:
            ledger = self._address_ledger.setdefault(key,{})
            try:
                ranges = occupied(widgets)
            except ValueError:
                return  # Existing direct API calls keep their original address validation.
            for area,numbers in ranges.items():
                ledger.setdefault(area,set()).update(numbers)

    def _clear_address_ledger(self, window, window_no):
        self._address_ledger.pop(self._address_key(window,window_no),None)

    def _library_address_state(self, window_no):
        from .ebpro_canvas_reader import _editor, read_active_canvas, _window_context
        from .ebpro_native_bridge import can_use_native_bridge
        with _editor(self) as (_,window):
            key = self._address_key(window,window_no)
            observed = []
            context = _window_context(window.Name, require_page=True, main_win=window, executor=self)
            if (window_no in (None,context['window_no'])
                    and can_use_native_bridge(window,self.ebpro_executable)):
                try:
                    observed = read_active_canvas(self,include_archive_fields=True)['widgets']
                except (RuntimeError,ValueError):
                    pass
            return key,observed

    def allocate_library_addresses(self, widgets, window_no=None):
        from .address_allocation import occupied, remap
        if not occupied(widgets):
            self._thread_state.library_address_key = None
            return widgets,[]
        key,observed = self._library_address_state(window_no)
        self._register_addresses(observed,key=key)
        self._thread_state.library_address_key = key
        return remap(widgets,self._address_ledger.get(key,{}))

    def _record_library_addresses(self, widgets):
        self._register_addresses(widgets,key=getattr(self._thread_state,'library_address_key',None))

    def _native_picture(self, widget):
        token = self._picture_asset_id(widget["blob_properties"])
        if token is None:
            return None
        asset = self._picture_assets.get(token)
        embedded = self._embedded_assets.get(token)
        if asset is None and embedded is None:
            raise ValueError("找不到素材。图片素材 ID 仅在当前服务运行会话内有效，服务重启后请重新导入素材获取新 ID（不影响工程中已保存的图片）。")
        import uiautomation as auto
        with self._ui_context(auto):
            window = self._batch_main_win or self._main_window(auto)
            scope = self._picture_scope(window)
            if embedded is not None:
                project_title = scope[2].partition(" : ")[2].strip()
                if (project_title.casefold() != embedded.project.name.casefold()
                        or not embedded.project.is_file()):
                    raise ValueError(f"请先在 EBPro 打开素材对应的工程副本 {embedded.project}。")
                return embedded.picture
            if scope != asset.scope:
                raise ValueError(f"素材 {token!r} 属于另一个 EBPro 工程会话，请重新导入。")
        return asset.picture

    @serialized
    def import_bit_lamp_asset(self, off_png, on_png, project_file=None):
        """Import into the open editor, or write a new copy of a saved .emtp."""
        if self._batch_main_win is not None:
            raise RuntimeError("不能从正在生成的批次重入素材导入。")
        off, on = read_png(self.asset_inbox, off_png), read_png(self.asset_inbox, on_png)
        token = pair_id(off, on)
        if project_file is not None:
            root = self.project_inbox.resolve()
            source = (root / project_file).resolve()
            if not source.is_relative_to(root) or not source.is_file() or source.suffix.casefold() != ".emtp":
                raise ValueError("源工程必须是 .local/ebpro_projects 内的 .emtp 文件。")
            token = f"bitlamp_{uuid4().hex[:20]}"
            output = source.with_name(f"{source.stem[:36]}_{token}.emtp")
            asset = embed_lamp_asset(source, output, self.ebpro_executable, off, on, token)
            # Propagate previously embedded assets from the parent copy to the new copy
            # since embed_lamp_asset preserves all existing image groups verbatim.
            for prev_token, prev_asset in list(self._embedded_assets.items()):
                if prev_asset.project == source:
                    self._embedded_assets[prev_token] = type(prev_asset)(
                        prev_asset.asset_id, asset.project, prev_asset.picture,
                        prev_asset.width, prev_asset.height,
                    )
            self._embedded_assets[token] = asset
            return asset.public()

        from tempfile import TemporaryDirectory
        import uiautomation as auto
        if __package__:
            from .ebpro_native_bridge import NativeOperationUnavailable, can_use_native_bridge, import_picture_pair_native
            from .ebpro_picture_import import import_picture_pair
        else:
            from ebpro_native_bridge import NativeOperationUnavailable, can_use_native_bridge, import_picture_pair_native
            from ebpro_picture_import import import_picture_pair

        with self._ui_context(auto):
            window = self._main_window(auto)
            scope = self._picture_scope(window)
            cached = self._picture_assets.get(token)
            if cached and cached.scope == scope:
                return cached.public()
            picture = None
            if can_use_native_bridge(window, self.ebpro_executable):
                off_path = (self.asset_inbox / off_png).resolve()
                on_path = (self.asset_inbox / on_png).resolve()
                try:
                    picture = import_picture_pair_native(window.ProcessId, self.ebpro_executable, off_path, on_path)
                except NativeOperationUnavailable:
                    pass
            if picture is None:
                if self._picture_scope(window) != scope:
                    raise RuntimeError("导入中工程窗口已变化，素材未登记。")
                with TemporaryDirectory(prefix="ebpro_import_", dir=self.asset_inbox) as staging:
                    paths = tuple(Path(staging) / f"{token}_{state}.png" for state in (0, 1))
                    for path, png in zip(paths, (off, on)):
                        path.write_bytes(png.data)
                    picture = import_picture_pair(self, auto, window, paths, (off.width, off.height))
            if self._picture_scope(window) != scope:
                raise RuntimeError("导入中工程窗口已变化，素材未登记。")
            asset = PictureAsset(token, scope, picture, off.width, off.height)
            self._picture_assets[token] = asset
            return asset.public()

    @serialized
    def import_picture_assets_batch(self, pairs: list[dict], progress_callback=None) -> list[dict]:
        """Batch-import one or more (off_png, on_png) pairs directly into the open EBPro project."""
        if self._batch_main_win is not None:
            raise RuntimeError("不能从正在生成的批次重入素材导入。")
        if not isinstance(pairs, list) or not pairs:
            raise ValueError("pairs 必须是非空列表，每项包含 off_png 和 on_png。")
        log = progress_callback if callable(progress_callback) else (lambda _msg: None)
        parsed = []
        for idx, entry in enumerate(pairs):
            if not isinstance(entry, dict) or "off_png" not in entry or "on_png" not in entry:
                raise ValueError(f"pairs[{idx}] 必须包含 off_png 和 on_png。")
            off = read_png(self.asset_inbox, entry["off_png"])
            on = read_png(self.asset_inbox, entry["on_png"])
            token = pair_id(off, on)
            off_path = (self.asset_inbox / entry["off_png"]).resolve()
            on_path = (self.asset_inbox / entry["on_png"]).resolve()
            parsed.append((token, off, on, off_path, on_path))

        from tempfile import TemporaryDirectory
        import uiautomation as auto
        if __package__:
            from .ebpro_native_bridge import NativeOperationUnavailable, can_use_native_bridge, import_picture_pair_native
            from .ebpro_picture_import import import_picture_pairs_batch
        else:
            from ebpro_native_bridge import NativeOperationUnavailable, can_use_native_bridge, import_picture_pair_native
            from ebpro_picture_import import import_picture_pairs_batch

        with self._ui_context(auto):
            window = self._main_window(auto)
            scope = self._picture_scope(window)
            to_import = []
            seen_new = set()
            for token, off, on, off_path, on_path in parsed:
                cached = self._picture_assets.get(token)
                if cached and cached.scope == scope:
                    continue
                if token not in seen_new:
                    seen_new.add(token)
                    to_import.append((token, off, on, off_path, on_path))

            if to_import:
                pictures = []
                if can_use_native_bridge(window, self.ebpro_executable):
                    total = len(to_import)
                    for idx, (_token, off, _on, off_path, on_path) in enumerate(to_import, 1):
                        log(f"正在导入图库素材 [{idx}/{total}] ({off.width}x{off.height})…")
                        try:
                            picture = import_picture_pair_native(
                                window.ProcessId, self.ebpro_executable, off_path, on_path
                            )
                        except NativeOperationUnavailable:
                            break
                        pictures.append(picture)
                remaining = to_import[len(pictures):]
                if remaining:
                    if self._picture_scope(window) != scope:
                        raise RuntimeError("导入中工程窗口已变化，素材未登记。")
                    with TemporaryDirectory(prefix="ebpro_batch_import_", dir=self.asset_inbox) as staging:
                        batch_items = []
                        for idx, (token, off, on, _op, _np) in enumerate(remaining):
                            paths = tuple(Path(staging) / f"{idx:03d}_{token}_{state}.png" for state in (0, 1))
                            for path, png in zip(paths, (off, on)):
                                path.write_bytes(png.data)
                            batch_items.append((paths, (off.width, off.height)))
                        pictures.extend(import_picture_pairs_batch(
                            self, auto, window, batch_items, progress_callback=log
                        ))
                if self._picture_scope(window) != scope:
                    raise RuntimeError("导入中工程窗口已变化，素材未登记。")
                for (token, off, _on, _op, _np), picture in zip(to_import, pictures):
                    self._picture_assets[token] = PictureAsset(token, scope, picture, off.width, off.height)

            return [self._picture_assets[token].public() for token, *_ in parsed]

    def _activate(self, main_win):
        import win32con
        import win32gui

        hwnd = self._checked_editor_hwnd(main_win)
        try:
            _probe_window(hwnd)
            if win32gui.IsIconic(hwnd):
                restore = ctypes.windll.user32.ShowWindowAsync
                restore.argtypes = (wintypes.HWND, ctypes.c_int)
                restore.restype = wintypes.BOOL
                restore(hwnd, win32con.SW_RESTORE)
        except EditorWindowError:
            self._checked_editor_hwnd(main_win)
            raise
        except (OSError, win32gui.error) as exc:
            self._checked_editor_hwnd(main_win)
            if not editor_access.policy_denied(exc):
                raise window_failure(hwnd, "window_activation", exc) from exc
        if win32gui.GetForegroundWindow() == hwnd:
            return
        foreground_error = None
        try:
            win32gui.SetForegroundWindow(hwnd)
        except (OSError, win32gui.error) as exc:
            foreground_error = exc
        if win32gui.GetForegroundWindow() != hwnd:
            switch = ctypes.windll.user32.SwitchToThisWindow
            switch.argtypes = (wintypes.HWND, wintypes.BOOL)
            switch.restype = None
            self._checked_editor_hwnd(main_win)
            switch(hwnd, True)
        foreground = win32gui.GetForegroundWindow()
        if foreground and foreground != hwnd:
            with _attached_input(foreground):
                try:
                    self._checked_editor_hwnd(main_win)
                    win32gui.SetForegroundWindow(hwnd)
                except (OSError, win32gui.error) as exc:
                    foreground_error = exc
        for _ in range(10):
            self._checked_editor_hwnd(main_win)
            if win32gui.GetForegroundWindow() == hwnd:
                return
            time.sleep(0.05)
        if foreground_error is not None:
            raise window_failure(hwnd, "window_activation", foreground_error) from foreground_error
        raise EditorWindowError("activation_failed", "无法将 EasyBuilder Pro 切到前台，请激活编辑器后重试。",
                                "window_activation", hwnd)

    def _focus_canvas(self, main_win):
        from comtypes import COMError
        import uiautomation as auto
        import win32gui
        if __package__:
            from .ebpro_canvas_reader import _active_mdi_child
        else:
            from core.ebpro_canvas_reader import _active_mdi_child

        hwnd = self._checked_editor_hwnd(main_win)
        try:
            child = _active_mdi_child(main_win, require_access=True)
            if child and win32gui.IsChild(hwnd, child):
                _set_focus(child)
                return auto.ControlFromHandle(child)
        except (OSError, win32gui.error, COMError) as exc:
            self._checked_editor_hwnd(main_win)
            raise window_failure(hwnd, "canvas_focus", exc, uia=isinstance(exc, COMError)) from exc
        self._checked_editor_hwnd(main_win)
        raise RuntimeError("未识别到当前活动画布，请在 EasyBuilder Pro 中打开目标窗口。")

    @staticmethod
    def _require_no_modal(main_win):
        import win32gui
        from comtypes import COMError

        hwnd = 0
        try:
            hwnd = main_win.NativeWindowHandle
            blocked, title = modal_state(hwnd)
        except (OSError, win32gui.error, COMError) as exc:
            raise window_failure(hwnd, "modal_check", exc) from exc
        if blocked:
            raise modal_blocked(hwnd, title)

    def _blob_paste_target(self, main_win):
        import win32gui

        hwnd = self._checked_editor_hwnd(main_win)
        self._require_no_modal(main_win)
        if win32gui.GetForegroundWindow() != hwnd:
            raise RuntimeError("EasyBuilder Pro 未处于前台，无法确认粘贴的目标。")
        return self._focus_canvas(main_win)

    @staticmethod
    def _clipboard_sequence():
        import ctypes
        return ctypes.windll.user32.GetClipboardSequenceNumber()

    @serialized
    def reset_cascade_by_copy(self):
        """Copy the existing canvas selection; never select/delete widgets here.

        A successful copy resets the configured model to base=(20,20), index=0.
        The caller must ensure a widget is selected before invoking this method.
        """
        if self._batch_main_win is not None:
            raise RuntimeError("不能在批量生成过程中重置级联。")
        import uiautomation as auto
        with self._ui_context(auto):
            main_win = self._main_window(auto)
            self._activate(main_win)
            canvas = self._focus_canvas(main_win)
            clipboard = windows_clipboard()
            object_id = clipboard.RegisterClipboardFormat("EBClipboardObject")
            before = self._clipboard_sequence()
            canvas.SendKeys("{Ctrl}c", waitTime=0.15)
            deadline = time.monotonic() + self.timeout
            while self._clipboard_sequence() == before:
                if time.monotonic() >= deadline:
                    raise RuntimeError("Ctrl+C 未更新剪贴板，未重置计数；请先选中一个已有控件。")
                time.sleep(0.05)
            if not clipboard.IsClipboardFormatAvailable(object_id):
                raise RuntimeError("复制结果不含 EBClipboardObject，未重置计数。")
        self.base_x = self.base_y = 20
        self.paste_index = 0

    def _paste_snapshot(self):
        from comtypes import COMError
        from .ebpro_canvas_reader import read_active_canvas
        try:
            return read_active_canvas(self, geometry_only=True)
        except (RuntimeError, OSError, COMError):
            # The standard editor path remains usable without an object list.
            return None

    def _send_standard_paste(self, main_win, target, payloads, expected, window_no=None):
        from .canvas_changes import paste_identity
        ensure_editor_paste_cache(main_win.ProcessId)
        before = self._paste_snapshot()
        if before is not None and window_no is not None and before["window_no"] != window_no:
            raise RuntimeError("活动窗口与目标窗口不一致，已停止粘贴。")
        self._require_no_modal(main_win)
        write_clipboard_payloads(payloads)
        self._checked_editor_hwnd(main_win)
        view = None
        if any(self._uses_selected_dialog(w) for w in expected):
            from .canvas_drop import _active_view
            import win32con
            import win32gui
            view = _active_view(main_win)
            if not view or window_no is not None and view["window_no"] != window_no:
                raise RuntimeError("无法核对控件的目标画布，请重新选择工程窗口。")
        if self._batch_checkpoint:
            self._batch_checkpoint.check_target(main_win)
        if view is not None:
            # The frame and its MDI child both accept keyboard focus, but the
            # editor's Paste menu command is handled by its actual drawing view.
            if any(w.get("device") for w in expected):
                # Wait for the editor to finish processing this one command
                # before testing its modal state. A timeout is never retried.
                try:
                    win32gui.SendMessageTimeout(view["hwnd"], win32con.WM_COMMAND, 0xE125, 0,
                                                win32con.SMTO_ABORTIFHUNG | win32con.SMTO_BLOCK,
                                                max(1, int(self.timeout * 1000)))
                except (OSError, win32gui.error) as exc:
                    self.paste_index += 1  # Sent, not confirmed.
                    raise RuntimeError("外部首件粘贴回执不明，已停止，请核对现场，勿重复粘贴。") from exc
            else:
                win32gui.PostMessage(view["hwnd"], win32con.WM_COMMAND, 0xE125, 0)
        else:
            target.SendKeys("{Ctrl}v", waitTime=0.15)
        self.paste_index += 1
        self._require_no_modal(main_win)
        if before is None or not expected or any(not w.get("type") or w.get("x") is None for w in expected):
            return False

        # Compare multisets so pre-existing duplicates do not count as new widgets.
        combined = before["widgets"] + expected
        wanted = Counter(paste_identity(w, ()) for w in combined)
        label_points = {(w["x"], w["y"]) for w in expected if w.get("type") == "text" and w.get("label")}
        deadline = time.monotonic() + self.timeout
        while True:
            after = self._paste_snapshot()
            self._require_no_modal(main_win)
            if after is not None:
                if (after["scope"], after["window_no"]) != (before["scope"], before["window_no"]):
                    raise RuntimeError("粘贴后活动画布已变化，写入结果待确认。")
                current = Counter(paste_identity(w, ()) for w in after["widgets"])
                if current == wanted:
                    # Only use captions already exposed by a passive read.
                    # Exporting the canvas here can overwrite the editor's own copy data.
                    missing_labels = {(w["x"], w["y"]) for w in before["widgets"] + after["widgets"]
                                      if w["type"] == "text" and w.get("label") is None}
                    readable = label_points - missing_labels
                    if not readable or Counter(paste_identity(w, readable) for w in combined) == Counter(
                            paste_identity(w, readable) for w in after["widgets"]):
                        return True
            if time.monotonic() >= deadline:
                if after is None:
                    return False
                raise RuntimeError("画布未确认新增的控件类型、位置、文字或数量，请核对当前画布。")
            time.sleep(0.05)

    @staticmethod
    def _has_device_binding(widget):
        safety = (widget.get("properties") or {}).get("安全", {})
        return bool(widget.get("device") or "address" in safety)

    @classmethod
    def _uses_selected_dialog(cls, widget):
        return bool(widget.get("label_tag")) or cls._has_device_binding(widget)

    @staticmethod
    def _select_new_device_widget(port, widget, window_no):
        from . import canvas_changes
        snapshot = port.canvas()
        matches = [w for w in snapshot["widgets"]
                   if canvas_changes.paste_identity(w, ()) == canvas_changes.paste_identity(widget, ())]
        if len(matches) != 1 or window_no is not None and snapshot["window_no"] != window_no:
            raise ValueError("无法唯一核对新增控件的位置与类型。")
        target, = matches
        canvas_changes._lookup(snapshot, target["object_ref"])
        return target, port.select(snapshot, target)

    def _external_scope(self, *, checked_hwnd=None):
        from .ebpro_canvas_reader import _active_mdi_child
        if checked_hwnd is not None:
            # A local selection already checked this handle against its editor.
            # Read the live identity without querying the same UIA object again.
            import win32gui
            import win32process
            child = _active_mdi_child(checked_hwnd)
            title = win32gui.GetWindowText(checked_hwnd)
            if not child or not title:
                return None
            pid = win32process.GetWindowThreadProcessId(checked_hwnd)[1]
            return pid, checked_hwnd, title.rsplit(" - [", 1)[0], child
        main = self._batch_main_win
        child = _active_mdi_child(main)
        return (*self._picture_scope(main), child) if child else None

    def _resolve_register_widgets(self, widgets):
        # A short name may also be a real symbol. Inspect the project's driver
        # before converting it, including when the current page is blank.
        def needs_lookup(w):
            if not isinstance(w, dict):
                return False
            addr = w.get("address") or ""
            if not w.get("device") and ":" not in addr:
                return False
            if ":" in addr and not addr.startswith("VAR://"):
                addr = addr.partition(":")[2].strip()
            return bool(re.fullmatch(r"(?:H[MD]|HSC|U[BW]|[XYMD]|S[MD]|T_BIT|C_BIT|C_DOUBLE|[STCR])-?[0-9A-F]+"
                                     r"|%?(?:[IQM][BWD]?-?|DB(?:nBit|[BD]?n)-|DB[0-9]+[.]DB[XBWD])[0-9]+(?:[.][0-9]+)?"
                                     r"|[0134]x(?:_bit)?-[0-9]+",
                                     addr.removeprefix("VAR://"), re.I))

        styled = {w["device"] for w in widgets if w.get("device") and w.get("blob_properties") is not None}
        if not styled and not any(needs_lookup(w) or needs_lookup((w.get("properties") or {}).get("安全")) for w in widgets):
            return widgets
        from .ebpro_canvas_reader import read_active_canvas
        from .plc_address import resolve_widget, unverified_register_devices
        from .plc_devices import DeviceListUnavailable, settings_devices, xd_settings
        from .ebpro_native_bridge import is_native_bridge_available
        if not is_native_bridge_available():
            # Preserve ordinary clipboard-only placements. Extended I/O and
            # holding areas still require a verified device before pasting.
            if not styled and not any(unverified_register_devices(w, None) for w in widgets):
                return [resolve_widget(w, None) for w in widgets]
            catalog = None
        else:
            catalog = read_active_canvas(self, plc_devices=True).get("plc_devices")
        names = {name for w in widgets for name in unverified_register_devices(w, catalog)}
        if names:
            settings = xd_settings(self, catalog, names)
            catalog = settings if catalog is None else {**catalog, **{name: settings[name] for name in names}}
        elif catalog is None:
            try:
                catalog = settings_devices(self)
            except DeviceListUnavailable:
                if styled:
                    raise
                # Legacy, ordinary addresses may use the property dialog.
                # resolve_widget still rejects ambiguous types and driver-only areas.
                catalog = None
        if any((catalog or {}).get(name, {}).get("driver") != "s7" for name in styled):
            raise ValueError("外部样式须先确认当前工程中的 S7 绝对寻址设备。")
        return [resolve_widget(w, catalog) for w in widgets]

    @serialized
    def place_single_widget(self, widget: dict, *, window_no=None):
        widget = self._validate_widget(widget)
        if self._batch_main_win is None:
            widget, = self._resolve_register_widgets([widget])
        # The external-property path posts Paste to the drawing view with a
        # fresh copy identity. Its real placement matches the supplied rectangle
        # even after verifying a previous selection with Ctrl+C.
        selected_dialog = self._uses_selected_dialog(widget)
        payloads = (self._prepare_payloads(widget, absolute=True) if selected_dialog
                    else self._prepare_payloads(widget))
        import uiautomation as auto
        with self._ui_context(auto):
            main_win = self._batch_main_win
            if main_win is None:
                main_win = self._main_window(auto)
                self._activate(main_win)
                self._focus_canvas(main_win)
            self._checked_editor_hwnd(main_win)
            if self._has_business_properties(widget):
                existing = main_win.WindowControl(searchDepth=1, SubName="属性")
                if existing.Exists(maxSearchSeconds=0.1, searchIntervalSeconds=0.05):
                    raise RuntimeError("请先关闭现有属性弹窗，再生成控件。")
            paste_target = main_win
            if widget.get("blob_properties") is not None or selected_dialog:
                # Control.SendKeys focuses its receiver. Focusing the main
                # window here can move the shortcut out of the editing canvas.
                paste_target = self._blob_paste_target(main_win)
            expected = widget
            if widget["type"] == "text":
                label = (widget.get("label") or "文字") if widget.get("blob_properties") is not None else None
                expected = {**resolve_text_widget(widget), "label": label}
            confirmed = self._send_standard_paste(main_win, paste_target, payloads, [expected], window_no)
            if confirmed and selected_dialog:
                from .ebpro_change_editor import ChangeEditor
                port = ChangeEditor(self)
                try:
                    target, plain = self._select_new_device_widget(port, expected, window_no)
                    keys = (("label_tag",) if widget.get("blob_properties") is not None else
                            ("device", "address", "description", "label", "label_tag", "mode", "properties"))
                    styled = widget.get("device") and widget.get("blob_properties") is not None
                    if styled:
                        keys = ("device", "address")
                    fields = {k: widget[k] for k in keys
                              if widget.get(k) or k == "description" and widget.get(k) is not None}
                    if self._batch_checkpoint:
                        self._batch_checkpoint.check_target(main_win)
                    observation = port.edit_selected("update_object", fields, target)
                    if styled:
                        from . import plc_profile, plc_styled
                        p = plc_profile.match(widget, plc_profile.validate_resources())
                        if not p:
                            raise RuntimeError("首件样式标定已变化。")
                        _, sample = self._select_new_device_widget(port, widget, window_no)
                        plc_styled.confirm(p, sample, payloads[0][1], widget["device"], widget["address"].split("-")[1])
                    if self._label_batch is not None and widget.get("label_tag"):
                        self._label_batch.remember(self, widget, plain, observation)
                except Exception as exc:
                    error = RuntimeError(f"画布已确认新增控件，属性未全部写入：{public_text(exc)}")
                    error.widget_inserted = True
                    raise error from exc
                batch = self._external_batch
                if batch is not None and batch.needs_sample():
                    from comtypes import COMError
                    try:
                        if styled:
                            raw = sample
                        else:
                            _, raw = self._select_new_device_widget(port, widget, window_no)
                        batch.remember(self, widget, raw, self._external_scope())
                    except (COMError, OSError, RuntimeError, ValueError):
                        # The confirmed property edit is complete. This group may keep using dialogs.
                        pass
            elif confirmed and self._has_business_properties(widget):
                if self._batch_checkpoint:
                    self._batch_checkpoint.check_target(main_win)
                dlg = self._open_widget_dialog(main_win)
                self._apply_dialog_properties(dlg, widget)
            return confirmed

    @serialized
    def replay_library_clipboard(self, formats, *, x, y, envelope, window_no=None):
        import hashlib
        import uiautomation as auto
        from .ebpro_native_bridge import paste_blobs_native
        from .ebpro_canvas_reader import parse_clipboard_objects, switch_project_window, translate_clipboard_archive
        records = list(formats)
        translated = False
        if len(records)==1 and records[0][0]=='EBClipboardObject':
            moved=translate_clipboard_archive(records[0][1],x,y)
            if moved is not None:
                records=[('EBClipboardObject',moved)]
                translated=True
        # Only independently calibrated, exact template matches may be relocated.
        for kind in BLOB_ENCODERS:
            if translated: break
            schema = load_template_schema(kind, root=TEMPLATE_DIR)
            entries = schema["formats"]
            if {n for n, _ in records} != {e["name"] for e in entries}:
                continue
            by_name = dict(records)
            if not all(len(by_name[e["name"]]) == e["byte_length"]
                       and hashlib.sha256(by_name[e["name"]]).hexdigest() == e["sha256"] for e in entries):
                continue
            records = [(e["name"], self.patch_binary_rect(by_name[e["name"]], x, y,
                        envelope["width"], envelope["height"], format_schema=e)) for e in entries]
            translated = True
            break
        records = [(n, self._stamp_unique_clipboard_id(data) if n == "EBClipboardObject" else data)
                   for n, data in records]
        warnings = []
        with self._ui_context(auto):
            main = self._main_window(auto)
            self._require_no_modal(main)
            if not translated:
                from .library_selection import place_selection
                return place_selection(self, main, records, x, y, window_no)
            standard = len(records) != 1 or self._standard_paste_selected(main)
            if not standard:
                ensure_editor_paste_cache(main.ProcessId)
                try:
                    result = paste_blobs_native(main.ProcessId, self.ebpro_executable, [records[0][1]], window_no=window_no)
                except Exception as exc:
                    self.paste_index += getattr(exc, "pasted_count", 0)
                    if not self._can_fallback_paste(main.ProcessId, exc):
                        raise
                    warnings.append(f"{public_text(exc)} 已改用标准粘贴。".strip())
                    standard = True
            if standard:
                if window_no is not None:
                    switch_project_window(self, window_no, prefer_native=False)
                self._activate(main)
                self._focus_canvas(main)
                cb = windows_clipboard()
                payloads = [(cb.RegisterClipboardFormat(n), data) for n, data in records]
                archive = dict(records).get("EBClipboardObject", b"")
                try:
                    expected = parse_clipboard_objects(archive)["widgets"]
                except ValueError:
                    expected = []
                if not self._send_standard_paste(main, self._blob_paste_target(main), payloads, expected, window_no):
                    return {"ok": False, "state": "pending", "count": 0, "sent_count": 1, "confirmed_count": 0,
                            "paste_index": self.paste_index, "mode": "clipboard", "translated": translated,
                            "message": "收藏粘贴已发送，画布上的新增控件待确认。", "warnings": warnings,
                            "x": x if translated else envelope["x"], "y": y if translated else envelope["y"]}
                result = {}
            else:
                self.paste_index += 1
        return {**result, "count": 1, "translated": translated,
                "warnings": warnings,
                "x": x if translated else envelope["x"], "y": y if translated else envelope["y"]}

    def _extract_native_clipboard_blob(self, widget: dict, *, paste_index: int, template=None, absolute=False) -> bytes | None:
        if widget.get("label_tag"):
            return self._label_batch.encode(self, widget) if self._label_batch is not None else None
        if self._has_business_properties(widget):
            batch = self._external_batch
            if batch is not None and batch.seeds:
                return batch.encode(self, widget, self._external_scope())
            return None
        if template is None:
            formats = load_template_schema(widget["type"]).get("formats") or []
        else:
            formats = list(template[0].values())
        if len(formats) != 1 or formats[0].get("name") != "EBClipboardObject":
            return None
        payloads = self._prepare_payloads(widget, paste_index=paste_index, stamp_clipboard_id=True,
                                          template=template, absolute=absolute)
        if len(payloads) != 1:
            return None
        return payloads[0][1]

    def _prepare_layout(self, widgets, window_no, reset_first=False):
        """Normalize controls for placement and read-only checkpoint comparisons."""
        from core.plc_profile import batch_resources
        checked = []
        with batch_resources():
            for index, widget in enumerate(widgets):
                try:
                    checked.append(self._validate_widget(widget))
                except ValueError as exc:
                    raise item_error("widgets", index, widget, exc) from exc
        # Validate all files, lengths and int32 bounds before the first paste.
        local_runs = {}
        local_templates = {}
        if __package__ and window_no is not None and self.paste_mode != "clipboard":
            from . import local_part_batch
            local_runs = local_part_batch.prepare_runs(self, checked, templates=local_templates)
        prepared_until = 0
        for index, widget in enumerate(checked):
            if index in local_runs:
                prepared_until = index + len(local_runs[index])
            if index < prepared_until:
                checked[index] = dict(widget, blob_properties=widget.get("blob_properties") or {})
                continue
            future_index = (0 if reset_first else self.paste_index) + index
            if (widget["type"] in ("bit_switch", "bit_lamp") and not widget.get("properties") and not widget.get("device")
                    and widget.get("blob_properties") is None and self._has_business_properties(widget)):
                binary = {**widget, "blob_properties": {}}
                try:
                    self._prepare_payloads(binary, paste_index=future_index, stamp_clipboard_id=False)
                except ValueError:
                    pass
                else:
                    checked[index] = binary
                    continue
            try:
                # Keep only the source schema and bytes for this call. Ordinary
                # writes still encode each object and stamp a new ID at send time.
                if (window_no is not None and self.paste_mode != "clipboard"
                        and widget.get("blob_properties") is not None
                        and not self._has_device_binding(widget) and not widget.get("label_tag")):
                    kind = widget["type"]
                    if kind not in local_templates:
                        local_templates[kind] = self._payload_template(kind)
                    self._prepare_payloads(widget, paste_index=future_index, stamp_clipboard_id=False,
                                           template=local_templates[kind])
                else:
                    self._prepare_payloads(widget, paste_index=future_index, stamp_clipboard_id=False)
            except (ValueError, TypeError, FileNotFoundError) as exc:
                raise item_error("widgets", index, widget, exc) from exc
        return checked, local_runs, local_templates

    @serialized
    def place_widgets(
        self,
        widgets: list[dict],
        progress_callback=None,
        reset_first: bool = False,
        window_no: int | None = None,
        *,
        checkpoint_id: str | None = None,
        resume: bool = False,
        expected_layout_scope: str | None = None,
        checkpoint_progress=None,
    ):
        """Report logs separately from cooperative stops at durable checkpoint boundaries."""
        log = progress_callback if progress_callback is not None else print
        if not callable(log):
            raise TypeError("progress_callback 必须是可调用对象。")
        if checkpoint_progress is not None:
            if checkpoint_id is None:
                raise ValueError("断点进度回调必须提供 checkpoint_id。")
            if not callable(checkpoint_progress):
                raise TypeError("checkpoint_progress 必须是可调用对象。")
        if self._batch_main_win is not None:
            raise RuntimeError("同一执行器不能重入批量生成。")
        if window_no is not None and (type(window_no) is not int or not 0 <= window_no <= 65535):
            raise ValueError("window_no 必须是 0–65535 的整数。")
        if type(resume) is not bool or (resume or expected_layout_scope is not None) and checkpoint_id is None:
            raise ValueError("续建必须提供原 checkpoint_id。")
        if checkpoint_id is not None and (not widgets or window_no is None or self.paste_mode == "clipboard"
                                          or self.base_x or self.base_y or self.cascade_step):
            raise ValueError("断点生成需要指定窗口、非空布局、原生画布和无偏移的绝对坐标。")
        checked, local_runs, local_templates = self._prepare_layout(widgets, window_no, reset_first)
        if local_runs:
            from . import local_part_batch
        if reset_first:
            self.paste_index = 0
            log("本地 paste_index 已重置为 0；EasyBuilder Pro 的复制基准需预先同步。")
        total = len(checked)
        log(f"开始生成，共 {total} 个控件。")
        if not total:
            return {"count": 0, "paste_index": self.paste_index}
        import uiautomation as auto
        if __package__:
            from .ebpro_native_bridge import (
                NativeOperationUnavailable, paste_blobs_native, switch_window_native,
            )
            from .ebpro_canvas_reader import switch_project_window
        else:
            from ebpro_native_bridge import (
                NativeOperationUnavailable, paste_blobs_native, switch_window_native,
            )
            from ebpro_canvas_reader import switch_project_window

        with self._ui_context(auto):
            main_win = self._main_window(auto)
            self._checked_editor_hwnd(main_win)
            use_native = not self._standard_paste_selected(main_win)
            clipboard_start = 0
            target_window = window_no
            local_scope = None
            unconfirmed = 0
            pending_properties = 0
            label_total = sum(bool(w.get("label_tag")) for w in checked)
            label_fast_count = label_dialog_count = 0
            external_total = sum(self._has_device_binding(w) for w in checked)
            checked = self._resolve_register_widgets(checked)
            checkpoint = None
            skipped = 0
            if checkpoint_id is not None:
                from .layout_checkpoint import LayoutCheckpoint
                if not use_native:
                    raise RuntimeError("无法核对原生画布，未开始断点生成。")
                checkpoint = LayoutCheckpoint(self, checked, window_no, checkpoint_id, resume,
                                              expected_scope=expected_layout_scope)
                checkpoint.report_progress(checkpoint_progress)
                skipped = checkpoint.confirmed
                if skipped:
                    # Start a fresh sampling scope. Never reuse a previous run's seed.
                    checked = checked[skipped:]
                    total = len(checked)
                    local_runs.clear()
                    log(f"续建已复核前 {skipped} 件，剩余 {total} 件。")
                elif checkpoint_progress is not None:
                    # write_run may otherwise send several native selections before
                    # returning. Keep each background stop boundary at one receipt.
                    local_runs = {
                        offset + start: blobs[start:start + _MAX_PASTE_GROUP]
                        for offset, blobs in local_runs.items()
                        for start in range(0, len(blobs), _MAX_PASTE_GROUP)
                    }
                if not total:
                    return dict(count=skipped, paste_index=self.paste_index, mode="native",
                                checkpoint=checkpoint.summary(), external_fast_count=0, external_dialog_count=0)
            external_fast_count = external_dialog_count = 0
            local_selection_count = local_selection_batches = 0

            def paste_standard(index, widget):
                nonlocal unconfirmed, pending_properties, label_dialog_count, external_dialog_count
                real_x, real_y = ((widget["x"], widget["y"]) if self._uses_selected_dialog(widget)
                                  else self._compensated_position(widget))
                log(f"[{index}/{total}] {widget['type']}：x={widget['x']}, y={widget['y']}, width={widget['width']}, height={widget['height']}")
                log(f"[{index}/{total}] paste_index={self.paste_index}，预期偏移=({widget['x'] - real_x}, {widget['y'] - real_y})，有符号写入坐标=({real_x}, {real_y})。")
                previous_index = self.paste_index
                if local_scope:
                    local_part_batch.check_target(self, main_win, window_no, local_scope)
                if checkpoint:
                    checkpoint.check_target(main_win)
                try:
                    confirmed = self.place_single_widget(widget, window_no=target_window)
                except Exception as exc:
                    inserted = getattr(exc, "widget_inserted", False)
                    sent = index - 1 + int(inserted or self.paste_index > previous_index)
                    message = (f"第 {index}/{total} 个控件处理失败，已停止：{public_text(exc)} "
                               f"本批已发送 {sent} 个，画布已确认 {index - 1 - unconfirmed + int(inserted)} 个。")
                    log(message)
                    raise RuntimeError(message) from exc
                if local_scope:
                    local_part_batch.check_target(self, main_win, window_no, local_scope)
                    if not confirmed and index < total:
                        raise RuntimeError(f"第 {index}/{total} 件粘贴已发送但未确认，已停止。请先核对画布。")
                if confirmed:
                    if checkpoint:
                        checkpoint.record(skipped + index)
                    if widget.get("label_tag"):
                        label_dialog_count += 1
                    if self._has_device_binding(widget):
                        external_dialog_count += 1
                    self._register_addresses([widget], main_win, target_window)
                    if checkpoint:
                        checkpoint.report_progress(checkpoint_progress)
                    log(f"[{index}/{total}] 画布已确认新增控件。")
                else:
                    unconfirmed += 1
                    if checkpoint:
                        raise RuntimeError("断点生成的新增控件未确认，已停止。请核对当前画布。")
                    message = f"[{index}/{total}] 粘贴已发送，画布结果待确认。"
                    if self._has_business_properties(widget):
                        pending_properties += 1
                        message += "该控件的业务属性尚未写入。"
                    log(message)

            self._batch_main_win = main_win
            self._batch_checkpoint = checkpoint
            batch = None
            try:
                if use_native and label_total > 1:
                    from .label_tag_batch import LabelBatch
                    labels = LabelBatch(checked)
                    if labels.groups:
                        self._label_batch = labels
                if use_native and sum(bool(w.get("device")) for w in checked) > 1:
                    from .plc_batch import ExternalBatch
                    batch = ExternalBatch(checked)
                    if batch.groups:
                        self._external_batch = batch
                if use_native:
                    self._require_no_modal(main_win)
                    pid = main_win.ProcessId
                    # Match the absolute geometry used to select PLC samples,
                    # including decorations and links on the same page.
                    external_page = any(w.get("device") for w in checked)
                    # A checkpoint already proved the active page. Do not silently
                    # switch back if the user opened another page after that proof.
                    pending_window = None if checkpoint else window_no
                    activated_for_ui = False
                    idx = 0
                    previous_archive = None
                    if local_runs:
                        local_scope = local_part_batch.begin(self, main_win, window_no)
                        if not local_scope:
                            local_runs.clear()
                    while idx < total:
                        self._checked_editor_hwnd(main_win)
                        if idx in local_runs:
                            if unconfirmed or target_window != window_no:
                                raise RuntimeError("前段写入未确认或活动窗口已变化，已停止后续分组。")
                            blobs = local_runs[idx]
                            if checkpoint:
                                checkpoint.check_target(main_win)
                            previous_archive = local_part_batch.write_run(
                                self, main_win, window_no, checked, blobs, _MAX_PASTE_GROUP, log,
                                offset=idx, scope=local_scope, previous=previous_archive)
                            local_selection_count += len(blobs)
                            local_selection_batches += len(range(0, len(blobs), _MAX_PASTE_GROUP))
                            idx += len(blobs)
                            if checkpoint:
                                checkpoint.record(skipped + idx)
                                checkpoint.report_progress(checkpoint_progress)
                            pending_window = None
                            continue
                        # Keep each editor request short, including large all-binary pages.
                        run_blobs: list[bytes] = []
                        run_start = idx
                        while idx < total and idx not in local_runs and len(run_blobs) < _MAX_PASTE_GROUP:
                            blob = self._extract_native_clipboard_blob(
                                checked[idx], paste_index=self.paste_index + len(run_blobs),
                                template=local_templates.get(checked[idx]["type"]), absolute=external_page
                            )
                            if blob is None:
                                break
                            run_blobs.append(blob)
                            idx += 1
                        if run_blobs:
                            run_end = run_start + len(run_blobs)
                            win_hint = f"（目标窗口 {pending_window}）" if pending_window is not None else ""
                            log(f"[{run_start + 1}-{run_end}/{total}] 正在批量写入 {len(run_blobs)} 个控件{win_hint}…")
                            self._checked_editor_hwnd(main_win)
                            ensure_editor_paste_cache(pid)
                            if (self._label_batch is not None and any(w.get("label_tag") for w in checked[run_start:run_end])
                                    and self._label_batch.scope != self._external_scope()):
                                raise RuntimeError("批量写入前目标窗口已变化，请核对工程和文字标签。")
                            if local_scope:
                                local_part_batch.check_target(self, main_win, window_no, local_scope)
                            if checkpoint:
                                checkpoint.check_target(main_win)
                            try:
                                res = paste_blobs_native(
                                    pid, self.ebpro_executable, run_blobs, window_no=target_window
                                )
                            except Exception as exc:
                                pasted_so_far = int(getattr(exc, "pasted_count", 0) or 0)
                                self.paste_index += pasted_so_far
                                fallback = self._can_fallback_paste(pid, exc)
                                if pasted_so_far:
                                    self._register_addresses(checked[run_start:run_start+pasted_so_far], main_win,
                                                             getattr(exc, "active_window", pending_window))
                                if fallback:
                                    log(f"{public_text(exc)} 改用标准粘贴继续生成。".strip())
                                    clipboard_start = run_start
                                    use_native = False
                                    break
                                failed_index = getattr(exc, "failed_widget_index", None)
                                if type(failed_index) is int and 0 <= failed_index < len(run_blobs):
                                    absolute_index = run_start + failed_index
                                    failed_type = checked[absolute_index]["type"]
                                    log(f"第 {absolute_index + 1}/{total} 个控件（{failed_type}）写入失败。")
                                log(f"{public_text(exc)} 该批次已确认写入 {run_start + pasted_so_far - unconfirmed}/{total} 个控件。")
                                raise
                            if not editor_access.matches_paste_receipt(res, len(run_blobs), target_window):
                                raise RuntimeError(f"第 {run_start+1}–{run_end} 件原生回执数量或窗口不一致，"
                                                   "已停止。请先核对画布，不要重复写入。")
                            if local_scope:
                                local_part_batch.check_target(self, main_win, window_no, local_scope)
                            self.paste_index += res["pasted"]
                            completed = checked[run_start:run_start + res["pasted"]]
                            label_fast_count += sum(bool(w.get("label_tag")) for w in completed)
                            external = [w for w in completed if self._has_device_binding(w)]
                            self._register_addresses(checked[run_start:run_start+res['pasted']],main_win,res['active_window'])
                            target_window = res["active_window"]
                            if external:
                                from .ebpro_native_bridge import read_canvas_native
                                from .plc_batch import verify_fast_bindings
                                self._checked_editor_hwnd(main_win)
                                scope = self._external_scope()
                                owners = [self._label_batch if w.get("label_tag") else batch for w in external]
                                if (target_window is None or scope is None
                                        or any(owner is None or owner.scope != scope for owner in owners)):
                                    raise RuntimeError("外部 PLC 写入后目标窗口变化，未验证，已停止。")
                                try:
                                    archive = read_canvas_native(pid, self.ebpro_executable, target_window)
                                    if batch and batch.predictions:
                                        verify_fast_bindings(external, archive, batch=batch)
                                    else:
                                        verify_fast_bindings(external, archive)
                                except (RuntimeError, ValueError, OSError) as exc:
                                    raise RuntimeError(f"已写入 {run_end} 个控件，外部 PLC 回读失败，"
                                                       f"已停止后续写入。{public_text(exc)}") from exc
                                external_fast_count += len(external)
                            if checkpoint:
                                checkpoint.record(skipped + run_end)
                                checkpoint.report_progress(checkpoint_progress)
                            pending_window = None
                            log(f"[{run_start + 1}-{run_end}/{total}] 已完成写入：{res['pasted']} 个控件写入窗口 {res['active_window']}。")
                            continue

                        # Fallback for widgets requiring post-paste UIA property dialogs.
                        widget = checked[idx]
                        idx += 1
                        if pending_window is not None:
                            try:
                                switch_window_native(pid, self.ebpro_executable, pending_window)
                            except NativeOperationUnavailable as exc:
                                log(f"{public_text(exc)} 改用标准粘贴继续生成。".strip())
                                clipboard_start = idx - 1
                                use_native = False
                                break
                            pending_window = None
                        if not activated_for_ui:
                            self._activate(main_win)
                            self._focus_canvas(main_win)
                            activated_for_ui = True
                        if self._external_batch is not None:
                            batch.begin(widget, self._external_scope())
                        if self._label_batch is not None:
                            self._label_batch.begin(self, widget)
                        paste_standard(idx, widget)
                if not use_native:
                    if checkpoint:
                        raise RuntimeError("原生通道不可用，断点生成已停止，请核对当前画布。")
                    self._external_batch = None
                    self._label_batch = None
                    self._require_no_modal(main_win)
                    if local_scope:
                        local_part_batch.check_target(self, main_win, window_no, local_scope)
                    if target_window is not None:
                        switch_project_window(self, target_window, prefer_native=False)
                    self._activate(main_win)
                    self._focus_canvas(main_win)
                    for index, widget in enumerate(checked[clipboard_start:], start=clipboard_start + 1):
                        self._checked_editor_hwnd(main_win)
                        paste_standard(index, widget)
            finally:
                self._batch_main_win = None
                self._batch_checkpoint = None
                self._external_batch = None
                self._label_batch = None
        label_counts = ({"label_fast_count": label_fast_count, "label_dialog_count": label_dialog_count}
                        if label_total else {})
        external_counts = ({"external_fast_count": external_fast_count, "external_dialog_count": external_dialog_count}
                           if external_total else {})
        selection_counts = ({"local_selection_count": local_selection_count,
                             "local_selection_batches": local_selection_batches} if local_selection_count else {})
        if unconfirmed:
            message = f"本批已发送 {total} 个控件，已确认 {total - unconfirmed} 个，另有 {unconfirmed} 个待确认，请核对画布后再继续。"
            if pending_properties:
                message += f"其中 {pending_properties} 个控件的业务属性尚未写入。"
            log(message)
            return {"ok": False, "state": "pending", "sent_count": total, "confirmed_count": total - unconfirmed,
                    "count": total - unconfirmed, "paste_index": self.paste_index, "mode": "clipboard", "message": message,
                    **label_counts, **external_counts, **selection_counts}
        log(f"已确认写入 {total} 个控件。")
        return {"count": skipped + total, "paste_index": self.paste_index, "mode": "native" if use_native else "clipboard",
                **({"checkpoint": checkpoint.summary()} if checkpoint else {}),
                **label_counts, **external_counts, **selection_counts}


def main(argv=None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="二进制补丁与有符号级联偏移抵消。")
    parser.add_argument("--reset-cascade", action="store_true", help="先复制当前已选控件，将基准重置为 (20,20)；不删除控件")
    args = parser.parse_args(argv)
    widgets = [
        {"type": "bit_switch", "x": 50, "y": 50, "width": 120, "height": 60, "address": "LB-0", "label": "启动"},
        {"type": "bit_switch", "x": 220, "y": 50, "width": 160, "height": 80, "address": "LB-1", "label": "停止"},
        {"type": "bit_switch", "x": 50, "y": 180, "width": 330, "height": 70, "address": "LB-2", "label": "复位"},
    ]
    print("自测将覆盖剪贴板，并向 EasyBuilder Pro 当前画面粘贴三个二进制补丁控件。", flush=True)
    try:
        runner = EBProExecutor.from_config()
        if args.reset_cascade:
            runner.reset_cascade_by_copy()
            print("Ctrl+C 已更新控件剪贴板，基准重置为 (20,20)，paste_index=0。", flush=True)
        result = runner.place_widgets(widgets)
        if result.get("ok") is False:
            return 1
    except Exception as exc:
        print(f"生成失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
