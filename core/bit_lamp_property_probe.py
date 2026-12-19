"""Collect reversible, single-property Bit Lamp clipboard samples in EBPro."""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime
import hashlib
from pathlib import Path
import struct
import time

from .bin_diff_probe import changed_blocks
from .clipboard_sniffer import capture_custom_formats
from .template_schema import write_json_atomic


FIELDS = {
    "invert": ("CheckBoxControl", "1856"),
    "description": ("EditControl", "1174"),
    "lb_address": ("EditControl", "2510"),
    "hide_missing_image": ("CheckBoxControl", "1568"),
    "mode": ("ComboBoxControl", "1153"),
    "security_register": ("CheckBoxControl", "使用寄存器状态/数值"),
    "security_user": ("ComboBoxControl", "用户限制 Down"),
    "security_lb_address": ("EditControl", "2510"),
    "security_condition": ("ComboBoxControl", " Down"),
    "use_picture": ("CheckBoxControl", "1269"),
    "picture_native_size": ("CheckBoxControl", "1895"),
    "use_vector": ("CheckBoxControl", "1268"),
    "picture_state": ("ComboBoxControl", "1208"),
    "use_label": ("CheckBoxControl", "1272"),
    "label_library": ("CheckBoxControl", "1545"),
    "label_text": ("EditControl", "1283"),
    "label_size": ("ComboBoxControl", "1439"),
    "label_italic": ("CheckBoxControl", "1780"),
    "label_underline": ("CheckBoxControl", "1781"),
    "label_link_position": ("CheckBoxControl", "1273"),
    "label_font": ("ComboBoxControl", "1547"),
    "label_text_align": ("ComboBoxControl", "1051"),
    "label_blink": ("ComboBoxControl", "1782"),
    "label_horizontal_position": ("ComboBoxControl", "1317"),
    "label_vertical_position": ("ComboBoxControl", "2161"),
    "label_preview_size": ("CheckBoxControl", "2783"),
    "pin": ("CheckBoxControl", "1601"),
    "keep_aspect": ("CheckBoxControl", "1602"),
    "x": ("EditControl", "1050"),
    "y": ("EditControl", "1052"),
    "width": ("EditControl", "1045"),
    "height": ("EditControl", "1044"),
    "width_percent": ("EditControl", "1056"),
    "height_percent": ("EditControl", "1060"),
}
GEOMETRY = ("x", "y", "width", "height")
PERCENT_AXES = {"width_percent": "width", "height_percent": "height"}
PAGES = {
    "安全": ("security_register", "security_user", "security_lb_address", "security_condition"),
    "图片": ("use_picture", "picture_native_size", "use_vector", "picture_state"),
    "标签": ("use_label", "label_library", "label_text", "label_size", "label_italic",
            "label_underline", "label_link_position", "label_font", "label_text_align",
            "label_blink", "label_horizontal_position", "label_vertical_position", "label_preview_size"),
    "轮廓": ("pin", "keep_aspect", *GEOMETRY, "width_percent", "height_percent"),
}
FIELD_PAGES = {field: page for page, fields in PAGES.items() for field in fields}
DEFAULT_FIELDS = ("invert", "description", "lb_address", "hide_missing_image")
LABEL_CHILDREN = PAGES["标签"][2:]
SECURITY_CHILDREN = ("security_lb_address", "security_condition")
MODES = ("无", "状态为 0 时显示图片", "状态为 1 时显示图片", "状态为 0 时闪烁", "状态为 1 时闪烁")


class TrialSkipped(RuntimeError):
    """A field could not be isolated and the baseline remains intact."""


class GeometryMismatch(RuntimeError):
    def __init__(self, rect):
        self.rect = rect
        super().__init__(f"对象几何校验失败，实际 {rect}。")


def compare(before, after):
    return [
        {
            "start": start,
            "offset_hex": f"0x{start:04X}",
            "end_exclusive": end,
            "before_hex": before[start:end].hex(" "),
            "after_hex": after[start:end].hex(" "),
        }
        for start, end in changed_blocks(before, after)
    ]


def counted_utf16_matches(baseline, controls, samples, original, values, *, allow_suffix_changes=False):
    def packed(value):
        encoded = value.encode("utf-16-le")
        count = len(encoded) // 2
        return b"\xff\xfe\xff" + bytes([count]) + encoded if count < 255 else None

    before = packed(original)
    after = [packed(value) for value in values]
    if before is None or any(value is None for value in after):
        return []
    matches = []
    start = baseline.find(before)
    while start != -1:
        end = start + len(before)
        suffixes_match = all(data[start + len(value):] == baseline[end:]
                             for data, value in zip(samples, after))
        if (all(data[start:] == baseline[start:] for data in controls)
                and (suffixes_match or allow_suffix_changes)
                and all(data[start:start + len(value)] == value
                        and data.count(value) == 1 for data, value in zip(samples, after))):
            matches.append({
                "encoding": "utf-16-le",
                "prefix_offset": f"0x{start:04X}",
                "prefix_hex": "ff fe ff",
                "length_byte_offset": f"0x{start + 3:04X}",
                "text_offset": f"0x{start + 4:04X}",
                "original_code_units": before[3],
                "variant_code_units": [value[3] for value in after],
                "suffix_matches_baseline": suffixes_match,
            })
        start = baseline.find(before, start + 1)
    return matches


def analyze(report, directory):
    """Separate repeat-copy variance from repeatable property evidence."""
    def load(key):
        item = next(item for item in report["samples"][key]
                    if item["format"] == "EBClipboardObject")
        data = (directory / item["file"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != item["sha256"]:
            raise ValueError(f"样本哈希不匹配：{key}。")
        return data

    base1, base2 = load("baseline_1"), load("baseline_2")
    analysis = {"copy_variance": compare(base1, base2), "fields": {},
                "scope": "Current EBPro project and tested object. Differential evidence only."}
    if len(base1) != len(base2):
        return analysis
    for name in FIELDS:
        trials = [trial for trial in report["trials"] if trial["field"] == name
                  and trial["restored"] and "restored_diff" in trial]
        if len(trials) < 2:
            continue
        variants = [load(trial["sample"]) for trial in trials]
        restored = [load(trial["sample"] + "_restored") for trial in trials]
        entry = {"sample_lengths": [len(data) for data in variants],
                 "tested_values": [trial["after"] for trial in trials],
                 "matched_bytes": [], "text_matches": []}
        if any(trial.get("readback_unchanged") for trial in trials):
            entry["readback_unchanged"] = [bool(trial.get("readback_unchanged")) for trial in trials]
        coupled = [trial["coupled_changes"] for trial in trials if "coupled_changes" in trial]
        if coupled:
            entry["coupled_changes"] = coupled
        analysis["fields"][name] = entry
        if all(len(data) == len(base1) for data in (*variants, *restored)):
            for offset, original in enumerate(base1):
                if base2[offset] != original or any(data[offset] != original for data in restored):
                    continue
                values = [data[offset] for data in variants]
                if any(value != original for value in values):
                    entry["matched_bytes"].append({"offset": f"0x{offset:04X}",
                                                   "baseline": original, "variants": values})
        if name in ("description", "lb_address", "security_lb_address", "label_text", "label_font"):
            entry["counted_utf16_matches"] = counted_utf16_matches(
                base1, [base2, *restored], variants,
                trials[0]["before"], entry["tested_values"],
                allow_suffix_changes=name in ("label_text", "label_font"),
            )
        if name in GEOMETRY or name in PERCENT_AXES:
            axis = PERCENT_AXES.get(name, name)
            entry["rectangle_checks"] = check_rectangles(report["rect"], axis, variants, trials)
        if name in PERCENT_AXES:
            entry["percentage_readbacks"] = [
                {"input": trial["after"], "editor_value_after_reopen": trial.get("percentage_after_reopen"),
                 "saved_dimension": trial.get("saved_dimension")} for trial in trials
            ]
        if name in ("description", "label_text"):
            for encoding in ("ascii", "utf-16-le", "utf-16-be"):
                try:
                    markers = [trial["after"].encode(encoding) for trial in trials]
                    original_text = trials[0]["before"].encode(encoding)
                except UnicodeEncodeError:
                    continue
                offsets = [data.find(marker) for data, marker in zip(variants, markers)]
                if offsets[0] < 0 or len(set(offsets)) != 1:
                    continue
                if any(data.count(marker) != 1 for data, marker in zip(variants, markers)):
                    continue
                if any(marker in data for marker in markers for data in (base1, base2, *restored)):
                    continue
                offset = offsets[0]
                prefix = max(0, offset - 4)
                match = {
                    "encoding_compatible": encoding, "offset": f"0x{offset:04X}",
                    "preceding_bytes": [data[prefix:offset].hex(" ") for data in variants],
                    "payloads": [marker.hex(" ") for marker in markers],
                }
                unit = 2 if encoding.startswith("utf-16") else 1
                if (offset > 0 and base1[offset - 1] == len(original_text) // unit
                        and base1[offset:offset + len(original_text)] == original_text
                        and all(data[offset - 1] == len(marker) // unit
                                and data[offset + len(marker):] == base1[offset + len(original_text):]
                                for data, marker in zip(variants, markers))):
                    match["preceding_length_byte"] = {
                        "offset": f"0x{offset - 1:04X}",
                        "baseline": len(original_text) // unit,
                        "variants": [len(marker) // unit for marker in markers],
                    }
                entry["text_matches"].append(match)
    return analysis


def check_rectangles(original, field, variants, trials):
    """Check known Bit Lamp rectangle locations on each new sample."""
    checks = []
    for data, trial in zip(variants, trials):
        geometry = dict(zip(GEOMETRY, original))
        geometry[field] = int(trial.get("saved_dimension", trial["after"]))
        x, y, width, height = (geometry[key] for key in GEOMETRY)
        expected = (x, y, x + width - 1, y + height - 1)
        groups = []
        for offset in (0x18, 0x1AD):
            if len(data) >= offset + 16:
                rectangle = struct.unpack_from("<4i", data, offset)
                groups.append({"offset": f"0x{offset:04X}", "rectangle": rectangle,
                               "matches": rectangle == expected})
        checks.append({"sample": trial["sample"], "expected": expected, "groups": groups})
    return checks


class LampProbe:
    def __init__(self, auto, gui, process, main, point, rect, output):
        self.auto, self.gui, self.process = auto, gui, process
        self.main, self.point, self.rect, self.output = main, point, rect, output
        self.title = main.Name
        self.pid = main.ProcessId
        self.sequence = ctypes.windll.user32.GetClipboardSequenceNumber
        self.clipboard_owner = ctypes.windll.user32.GetClipboardOwner
        self.clipboard_owner.restype = wintypes.HWND
        self.last_canvas_click = 0.0
        self.undo_restore = False
        self.report = {"window": self.title, "screen_point": point, "rect": rect,
                       "samples": {}, "trials": []}

    def save(self):
        write_json_atomic(self.output / "report.json", self.report)

    def foreground(self, control):
        root = self.gui.GetAncestor(control.NativeWindowHandle, 2)
        if self.gui.IsIconic(root):
            self.gui.ShowWindow(root, 9)  # SW_RESTORE preserves the previous maximized state.
        if self.gui.GetForegroundWindow() != root:
            try:
                self.gui.SetForegroundWindow(root)
            except self.gui.error:
                pass
        if self.gui.GetForegroundWindow() != root:
            control.SetActive()
        if self.gui.GetForegroundWindow() != root:
            switch_window = ctypes.windll.user32.SwitchToThisWindow
            switch_window.argtypes = (wintypes.HWND, wintypes.BOOL)
            main_root = self.main.NativeWindowHandle
            if root != main_root:
                switch_window(main_root, True)
                time.sleep(0.1)
            switch_window(root, True)
            if self.gui.GetForegroundWindow() != root:
                try:
                    self.gui.SetForegroundWindow(root)
                except self.gui.error:
                    pass
        active = self.gui.GetForegroundWindow()
        if active and active != root:
            attach = ctypes.windll.user32.AttachThreadInput
            attach.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.BOOL)
            attach.restype = wintypes.BOOL
            current_thread = ctypes.windll.kernel32.GetCurrentThreadId()
            active_thread = self.process.GetWindowThreadProcessId(active)[0]
            if current_thread != active_thread and attach(current_thread, active_thread, True):
                try:
                    self.gui.SetForegroundWindow(root)
                except self.gui.error:
                    pass
                finally:
                    attach(current_thread, active_thread, False)
        for _ in range(10):
            if self.gui.GetForegroundWindow() == root:
                break
            time.sleep(0.05)
        actual = self.gui.GetForegroundWindow()
        if actual != root:
            title = self.gui.GetWindowText(actual) if actual else ""
            raise RuntimeError(f"前台窗口校验失败，期望 HWND={root}，实际 HWND={actual} {title!r}。")
        if self.main.Name != self.title:
            raise RuntimeError("当前工程或页面已切换。")
        return root

    def check_point(self, owner, point):
        root = self.foreground(owner)
        hit = self.gui.WindowFromPoint(point)
        if not hit or self.gui.GetAncestor(hit, 2) != root:
            label = self.gui.GetClassName(hit) if hit else ""
            raise RuntimeError(f"落点 {point} 已被其他窗口覆盖（HWND={hit}, {label}）。")
        return hit

    def click(self, owner, control):
        bounds = control.BoundingRectangle
        if control.IsOffscreen or not control.IsEnabled or bounds.width() <= 0 or bounds.height() <= 0:
            raise RuntimeError(f"控件当前不可点击：{control.Name!r}。")
        point = ((bounds.left + bounds.right) // 2, (bounds.top + bounds.bottom) // 2)
        self.click_at(owner, point, 0.15)

    def click_at(self, owner, point, wait):
        import win32api

        from .windows_input import INPUT

        self.check_point(owner, point)
        win32api.SetCursorPos(point)
        if self.gui.GetCursorPos() != point:
            raise RuntimeError(f"鼠标未到达目标落点 {point}。")
        self.check_point(owner, point)
        send_input = ctypes.windll.user32.SendInput
        send_input.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
        send_input.restype = wintypes.UINT
        events = (INPUT * 2)()
        events[0].mi.dwFlags = 0x0002
        events[1].mi.dwFlags = 0x0004
        if send_input(2, events, ctypes.sizeof(INPUT)) != 2:
            raise RuntimeError("Windows 未完整接收点击事件。")
        time.sleep(wait)

    def dialog(self):
        windows = [*self.main.GetChildren(), *self.auto.GetRootControl().GetChildren()]
        matches = {w.NativeWindowHandle: w for w in windows
                   if w.ProcessId == self.pid and w.ControlTypeName == "WindowControl"
                   and "位状态指示灯" in w.Name and "属性" in w.Name}
        if len(matches) > 1:
            raise RuntimeError("检测到多个指示灯属性窗口。")
        return next(iter(matches.values()), None)

    @staticmethod
    def require(control):
        if not control.Exists(0.8, 0.1):
            raise RuntimeError(f"未找到控件：{control.GetSearchPropertiesStr()}。")
        if control.IsOffscreen or not control.IsEnabled:
            raise RuntimeError(f"控件当前不可操作：{control.Name!r}。")
        return control

    def tab(self, dlg, name):
        tab = self.require(dlg.TabItemControl(Name=name))
        pattern = tab.GetSelectionItemPattern()
        if pattern is not None and pattern.IsSelected:
            return
        self.click(dlg, tab)
        if pattern is not None:
            for _ in range(8):
                if pattern.IsSelected:
                    break
                time.sleep(0.05)
            else:
                self.click(dlg, tab)
                if not pattern.IsSelected:
                    raise RuntimeError(f"选项卡 {name!r} 未激活。")

    def canvas_hit(self):
        canvas = self.require(self.main.WindowControl(searchDepth=2, SubName="WINDOW_"))
        hit = self.check_point(self.main, self.point)
        canvas_hwnd = canvas.NativeWindowHandle
        if hit != canvas_hwnd and not self.gui.IsChild(canvas_hwnd, hit):
            raise RuntimeError(f"落点 {self.point} 未命中当前编辑画布（HWND={hit}）。")
        return canvas

    def wait_for_new_click(self):
        interval = ctypes.windll.user32.GetDoubleClickTime() / 1000
        remaining = self.last_canvas_click + interval + 0.04 - time.monotonic()
        if remaining > 0:
            time.sleep(remaining)

    def click_canvas(self, wait):
        self.canvas_hit()
        self.click_at(self.main, self.point, wait)
        self.last_canvas_click = time.monotonic()

    def open(self):
        if self.dialog() is not None:
            raise RuntimeError("已有指示灯属性窗口打开，无法确认它属于本次自动选中的对象。")
        self.wait_for_new_click()
        for _ in range(2):
            self.click_canvas(0.045)
        for _ in range(20):
            dlg = self.dialog()
            if dlg is not None:
                return dlg
            time.sleep(0.1)
        raise RuntimeError("双击画布后没有打开位状态指示灯属性窗。")

    def field(self, dlg, name, *, writable=True, required=False):
        kind, selector = FIELDS[name]
        locator = {"AutomationId": selector} if selector.isdecimal() else {"Name": selector}
        if name == "security_condition":
            locator["foundIndex"] = 3
        control = getattr(dlg, kind)(**locator)
        if not writable:
            deadline = time.monotonic() + (1.0 if required else 0.15)
            while time.monotonic() < deadline:
                if control.Exists(0.1, 0.05) and not control.IsOffscreen:
                    return control
                time.sleep(0.05)
            if required:
                raise RuntimeError(f"选项卡未显示用于核对几何的字段 {name!r}。")
            return None
        return self.require(control)

    def value(self, control, name):
        if FIELDS[name][0] == "CheckBoxControl":
            toggle = control.GetTogglePattern().ToggleState
            if toggle not in (0, 1):
                raise RuntimeError(f"复选框 {name} 处于未知状态。")
            return bool(toggle)
        value = control.GetValuePattern().Value
        return value.removesuffix("\r") if name == "label_text" else value

    def snapshot(self, dlg, field="invert", allowed_rects=None):
        self.tab(dlg, "轮廓")
        geometry = tuple(int(self.value(self.field(dlg, name, writable=False, required=True), name))
                         for name in GEOMETRY)
        if geometry not in (allowed_rects or (self.rect,)):
            raise GeometryMismatch(geometry)
        self.tab(dlg, "一般属性")
        lamp = self.require(dlg.RadioButtonControl(AutomationId="1037"))
        if not lamp.GetSelectionItemPattern().IsSelected:
            raise RuntimeError("当前对象不是位状态指示灯。")
        device = self.require(dlg.ComboBoxControl(AutomationId="1646")).GetValuePattern().Value
        area = self.require(dlg.ComboBoxControl(Name=" Down")).GetValuePattern().Value
        if (device, area) != ("Local HMI", "LB"):
            raise RuntimeError(f"地址必须为 Local HMI / LB，当前为 {device} / {area}。")
        state = {name: self.value(self.field(dlg, name), name)
                 for name in (*DEFAULT_FIELDS, "mode")}
        state.update({name: str(value) for name, value in zip(GEOMETRY, geometry)})
        page = FIELD_PAGES.get(field)
        if page:
            self.tab(dlg, page)
            # Page selectors and percent fields are read only when they are the
            # subject. They may reflect the current view or a derived value.
            derived = {"picture_state", "width_percent", "height_percent"}
            for name in PAGES[page]:
                if name in GEOMETRY or (name in derived and name != field):
                    continue
                if name in LABEL_CHILDREN and field not in LABEL_CHILDREN:
                    continue
                if name in SECURITY_CHILDREN and field not in SECURITY_CHILDREN:
                    continue
                control = self.field(dlg, name, writable=False)
                if control is not None:
                    state[name] = self.value(control, name)
        return state

    def close(self, dlg, commit):
        button = self.require(dlg.ButtonControl(AutomationId="1" if commit else "2"))
        self.foreground(dlg)
        invoke = button.GetInvokePattern()
        if invoke is not None:
            invoke.Invoke(waitTime=0.12)
        elif not commit:
            self.auto.SendKeys("{Esc}", waitTime=0.12)
        else:
            self.click(dlg, button)
        for _ in range(10):
            if self.dialog() is None:
                return
            time.sleep(0.08)
        raise RuntimeError("属性窗口未关闭。")

    def update(self, dlg, name, expected):
        self.tab(dlg, FIELD_PAGES.get(name, "一般属性"))
        self.foreground(dlg)
        control = self.field(dlg, name)
        if FIELDS[name][0] == "CheckBoxControl":
            if bool(control.GetTogglePattern().ToggleState) != expected:
                self.click(dlg, control)
        elif FIELDS[name][0] == "ComboBoxControl":
            if self.value(control, name) != expected and not control.Select(expected, simulateMove=False):
                raise TrialSkipped(f"下拉框没有可选择的选项 {expected!r}。")
        else:
            control.GetValuePattern().SetValue(expected)
            control.SetFocus()
            self.foreground(dlg)
            self.auto.SendKeys("{Tab}", waitTime=0.06)

    def capture(self, key, *, select=True):
        if select:
            self.wait_for_new_click()
            self.click_canvas(0.12)
        self.canvas_hit()
        before = self.sequence()
        self.auto.SendKeys("{Ctrl}c", waitTime=0.2)
        seq = self.sequence()
        if before == seq:
            raise RuntimeError("Ctrl+C 后剪贴板没有更新。")
        owner = self.clipboard_owner()
        if not owner or self.process.GetWindowThreadProcessId(owner)[1] != self.pid:
            raise RuntimeError("剪贴板所有者不是当前 EBPro 进程。")
        formats = capture_custom_formats()
        if seq != self.sequence():
            raise RuntimeError("采样时剪贴板被其他进程更新。")
        blob = None
        records = []
        for format_id, name, data in formats:
            filename = f"{key}_{format_id}.bin"
            (self.output / filename).write_bytes(data)
            records.append({"format": name, "id": format_id, "file": filename,
                            "length": len(data), "sha256": hashlib.sha256(data).hexdigest()})
            if name == "EBClipboardObject":
                blob = data
        self.report["samples"][key] = records
        self.save()
        if blob is None:
            raise RuntimeError("新剪贴板数据中没有 EBClipboardObject。")
        print(f"{key}: EBClipboardObject {len(blob)} bytes", flush=True)
        return blob

    def run_trial(self, name, value, key, baseline, first):
        trial = {"field": name, "before": baseline[name], "after": value,
                 "sample": key, "restored": False}
        self.report["trials"].append(trial)
        self.save()
        dlg = self.open()
        dialog_handle = dlg.NativeWindowHandle
        expected = {**baseline, name: value}
        axis = PERCENT_AXES.get(name)
        if axis:
            expected[axis] = str((int(baseline[axis]) * int(value) + 50) // 100)
        geometry = tuple(int(expected[key]) for key in GEOMETRY)
        allowed_rects = (self.rect, geometry)
        attempted = False
        observed_after_commit = None
        try:
            if self.snapshot(dlg, name) != baseline:
                raise RuntimeError("实验前的属性与基准不同。")
            self.update(dlg, name, value)
            if axis:
                trial["input_readback"] = self.value(self.field(dlg, name), name)
            try:
                state = self.snapshot(dlg, name, allowed_rects)
            except GeometryMismatch as exc:
                raise TrialSkipped(f"编辑导致轮廓联动，已取消。{exc}") from exc
            possible_before = (expected,)
            if axis:
                possible_before += ({**expected, axis: baseline[axis]},
                                    {**expected, name: baseline[name]})
            if state not in possible_before:
                trial["observed_before_commit"] = state
                raise TrialSkipped("保存前属性发生联动或目标值未生效，已取消。")
            attempted = True
            self.close(dlg, commit=True)
            dlg = self.open()
            dialog_handle = dlg.NativeWindowHandle
            try:
                state = self.snapshot(dlg, name, allowed_rects)
            except GeometryMismatch as exc:
                if not (self.undo_restore and name in LABEL_CHILDREN and exc.rect[:2] == self.rect[:2]):
                    raise
                allowed_rects += (exc.rect,)
                state = self.snapshot(dlg, name, allowed_rects)
            if state == baseline:
                trial["readback_unchanged"] = True
                expected = baseline
            if axis and not trial.get("readback_unchanged") and state in (expected, {**expected, name: baseline[name]}):
                trial["saved_dimension"] = state[axis]
                trial["percentage_after_reopen"] = state[name]
                observed_after_commit = state
                expected = state
            if state != expected:
                observed_after_commit = state
                trial["observed_after_commit"] = state
                changes = {field: state.get(field) for field in set(state) | set(expected)
                           if state.get(field) != expected.get(field)}
                if ((name == "use_picture" and set(changes) == {"picture_native_size"})
                        or (name in LABEL_CHILDREN and self.undo_restore
                            and set(changes) <= {"width", "height"})):
                    trial["coupled_changes"] = changes
                else:
                    raise TrialSkipped(f"保存后出现联动字段：{changes}。")
            self.close(dlg, commit=False)
            trial["raw_diff"] = compare(first, self.capture(key))
        finally:
            current = self.dialog()
            if current is not None and current.NativeWindowHandle == dialog_handle:
                self.close(current, commit=False)
            if attempted:
                dlg = self.open()
                state = self.snapshot(dlg, name, allowed_rects)
                can_undo = (state == expected and self.undo_restore) or state == observed_after_commit
                if state != baseline and can_undo:
                    self.close(dlg, commit=False)
                    self.canvas_hit()
                    self.auto.SendKeys("{Ctrl}z", waitTime=0.45)
                    dlg = self.open()
                    state = self.snapshot(dlg, name)
                    if state != baseline:
                        self.close(dlg, commit=False)
                        time.sleep(0.2)
                        dlg = self.open()
                        state = self.snapshot(dlg, name)
                    trial["recovery"] = "undo"
                if state not in (baseline, expected):
                    raise RuntimeError(f"恢复前状态不符合预期，原始 {name}={baseline[name]!r}。")
                if state != baseline:
                    self.update(dlg, name, baseline[name])
                    if self.snapshot(dlg, name, allowed_rects) != baseline:
                        raise RuntimeError(f"无法恢复 {name}={baseline[name]!r}。")
                    self.close(dlg, commit=True)
                    dlg = self.open()
                if self.snapshot(dlg, name) != baseline:
                    raise RuntimeError("重新打开后原值验证失败。")
                self.close(dlg, commit=False)
                trial["restored"] = True
                self.save()
        trial["restored_diff"] = compare(first, self.capture(key + "_restored"))
        self.save()
        write_json_atomic(self.output / "property_analysis.json", analyze(self.report, self.output))

    def run(self, fields):
        dlg = self.open()
        try:
            baseline = self.snapshot(dlg)
        finally:
            self.close(dlg, commit=False)
        self.report["original_values"] = baseline
        self.save()
        first = self.capture("baseline_1")
        second = self.capture("baseline_2", select=False)
        self.report["repeat_copy_diff"] = compare(first, second)
        self.save()
        handlers = self.report.setdefault("field_baselines", {})
        for name in fields:
            dlg = self.open()
            try:
                baseline = self.snapshot(dlg, name)
                target = self.field(dlg, name, writable=False)
                if target is None or not target.IsEnabled:
                    self.report.setdefault("skipped", {})[name] = "当前基准下不可编辑。"
                    self.save()
                    continue
                values = self.trial_values(dlg, name, baseline[name])
                handlers[name] = baseline
            finally:
                self.close(dlg, commit=False)
            for index, value in enumerate(values, 1):
                try:
                    self.run_trial(name, value, f"{name}_{index}", baseline, first)
                except TrialSkipped as exc:
                    self.report.setdefault("skipped", {})[name] = str(exc)
                    self.save()
                    print(f"{name}: {exc}", flush=True)
                    break

    def trial_values(self, dlg, name, value):
        if isinstance(value, bool):
            return [not value] * 2
        if name == "mode":
            return [option for option in MODES if option != value]
        if name == "description":
            return ["LampProbe-A", "灯样本B"]
        if name == "label_text":
            return ["A1", "灯B"]
        if name == "label_size":
            return [option for option in ("18", "24", "20") if option != value][:2]
        if name in PERCENT_AXES:
            return [str(percent) for percent in (125, 150) if str(percent) != value]
        if name in LABEL_CHILDREN and FIELDS[name][0] == "ComboBoxControl":
            options = self.combo_options(dlg, name)
            self.report.setdefault("observed_options", {})[name] = options
            if name == "label_font":
                # Keep the Chinese label fixture renderable. Latin-only fonts
                # can open an EBPro warning dialog instead of applying cleanly.
                choices = [option for option in ("宋体", "黑体", "微软雅黑", "楷体")
                           if option in options and option != value]
            else:
                choices = [option for option in options if option != value]
            if not choices:
                self.report.setdefault("skipped", {})[name] = "没有读到可独立选择的其他选项。"
            return choices[:2] if len(choices) > 1 else choices * 2
        if name == "security_condition":
            if value not in ("ON", "OFF"):
                self.report.setdefault("skipped", {})[name] = "无法唯一定位 ON/OFF 条件。"
                return []
            return ["OFF" if value == "ON" else "ON"] * 2
        if name == "security_user":
            # The custom grid supplies a different dropdown provider. Inspect
            # its list separately before testing any named operation category.
            self.report.setdefault("skipped", {})[name] = "自定义下拉框的选项需先从控件读取。"
            return []
        if name == "picture_state":
            return ["1" if value == "0" else "0"] * 2
        offsets = (1, 256) if name in ("lb_address", "security_lb_address") else (2, 5)
        return [str(int(value) + offset) for offset in offsets]

    def combo_options(self, dlg, name):
        control = self.field(dlg, name)
        pattern = control.GetExpandCollapsePattern()
        if pattern is None:
            return []
        self.foreground(dlg)
        pattern.Expand(waitTime=0.15)
        try:
            roots = [control, *(w for w in self.auto.GetRootControl().GetChildren()
                               if w.ProcessId == self.pid and w.ClassName == "ComboLBox"
                               and not w.IsOffscreen)]
            return list(dict.fromkeys(
                item.Name for root in roots
                for item, _ in self.auto.WalkControl(root, includeTop=False)
                if item.ControlTypeName == "ListItemControl" and item.Name
            ))
        finally:
            pattern.Collapse(waitTime=0.1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--point", nargs=2, type=int, required=True, metavar=("SCREEN_X", "SCREEN_Y"))
    parser.add_argument("--rect", nargs=4, type=int, required=True, metavar=("X", "Y", "W", "H"))
    parser.add_argument("--output", type=Path, required=True, help="父级归档目录")
    parser.add_argument("--field", action="append", choices=FIELDS, help="默认采样一般属性基础字段")
    args = parser.parse_args(argv)

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        pass
    import uiautomation as auto
    import win32gui
    import win32process

    with auto.UIAutomationInitializerInThread():
        windows = [w for w in auto.GetRootControl().GetChildren()
                   if w.ClassName == "EasyBuilderPro" and "WINDOW_" in w.Name]
        if len(windows) != 1:
            parser.exit(1, "需要一个已打开目标画布的 EasyBuilder Pro 主窗口。\n")
        output = args.output.resolve() / ("bit_lamp_probe_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
        output.mkdir(parents=True)
        print(f"OUTPUT={output}", flush=True)
        probe = LampProbe(auto, win32gui, win32process, windows[0],
                          tuple(args.point), tuple(args.rect), output)
        try:
            probe.run(tuple(dict.fromkeys(args.field or DEFAULT_FIELDS)))
        except (Exception, KeyboardInterrupt) as exc:
            probe.report["error"] = str(exc) or type(exc).__name__
            probe.save()
            parser.exit(1, f"{probe.report['error']}\n")
        probe.save()


if __name__ == "__main__":
    main()
