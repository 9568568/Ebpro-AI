"""Import the two PNG states through the Chinese EBPro Picture Manager."""
from __future__ import annotations

from pathlib import Path
import re
import struct
import time

if __package__:
    from .ebpro_assets import NativePicture
    from .bit_lamp_blob import IMAGES
    from .bit_lamp_property_probe import LampProbe
    from .clipboard_sniffer import capture_custom_formats
else:
    from ebpro_assets import NativePicture
    from bit_lamp_blob import IMAGES
    from bit_lamp_property_probe import LampProbe
    from clipboard_sniffer import capture_custom_formats


class PictureImport:
    def __init__(self, runner, auto, window, gui, process, api):
        self.runner, self.auto, self.window = runner, auto, window
        self.gui, self.process, self.api = gui, process, api
        self.probe = LampProbe(auto, gui, process, window, (0, 0), (0, 0, 0, 0), Path("."))
        self.owned_dialogs = {}
        self.temp_placed = False
        self.temp_rect = None

    def foreground_dialog(self, name):
        for _ in range(25):
            hwnd = self.gui.GetForegroundWindow()
            if hwnd and self.process.GetWindowThreadProcessId(hwnd)[1] == self.window.ProcessId:
                control = self.auto.ControlFromHandle(hwnd)
                if control.Name == name:
                    self.owned_dialogs[hwnd] = control
                    return control
            time.sleep(.08)
        raise RuntimeError(f"未找到本次打开的 EBPro 窗口「{name}」。")

    def button(self, dialog, id_):
        self.probe.click(dialog, self.probe.require(dialog.ButtonControl(AutomationId=id_)))

    def objects(self):
        tree = self.probe.require(self.window.TreeControl(searchDepth=10))
        return {
            control.Name.split()[0]: control
            for control, _ in self.auto.WalkControl(tree, includeTop=False)
            if control.ControlTypeName == "TreeItemControl" and re.match(r"^BL_\d+\b", control.Name)
            and not control.IsOffscreen
        }

    def status(self):
        status = self.probe.require(self.window.StatusBarControl(searchDepth=6))
        return [c.Name for c, _ in self.auto.WalkControl(status, includeTop=False)
                if c.ControlTypeName == "TextControl" and not c.IsOffscreen]

    def projection(self, canvas):
        values = self.status()
        zoom = next((int(m[1]) / 100 for name in values
                     if (m := re.fullmatch(r"(\d+)\s*%", name))), None)
        if not zoom:
            raise RuntimeError("状态栏没有可确认的画布缩放。")
        bounds = canvas.BoundingRectangle
        point = ((bounds.left + bounds.right) // 2, (bounds.top + bounds.bottom) // 2)
        origins = []
        for shift in (0, 36):
            screen = point[0] + shift, point[1] + shift
            self.probe.point = screen
            self.probe.canvas_hit()
            self.api.SetCursorPos(screen)
            time.sleep(.2)
            values = self.status()
            coordinates = {m[1]: int(m[2]) for name in values
                           if (m := re.fullmatch(r"\s*([XY])\s*=\s*(-?\d+)\s*", name))}
            if coordinates.keys() != {"X", "Y"}:
                raise RuntimeError("状态栏没有鼠标所在的工程坐标。")
            origins.append(tuple(s - zoom * coordinates[k] for s, k in zip(screen, ("X", "Y"))))
        if any(abs(a - b) > max(2, 2 * zoom) for a, b in zip(*origins)):
            raise RuntimeError("画布缩放和鼠标坐标不一致。")
        self.probe.point = point
        return zoom, origins[-1]

    def copy_lamp(self):
        self.runner._activate(self.window)
        self.runner._focus_canvas(self.window)
        before = self.probe.sequence()
        self.auto.SendKeys("{Ctrl}c", waitTime=.25)
        seq = self.probe.sequence()
        owner = self.probe.clipboard_owner()
        if seq == before or not owner or self.process.GetWindowThreadProcessId(owner)[1] != self.window.ProcessId:
            raise RuntimeError("剪贴板未收到本次复制的 EBPro 对象。")
        data = next((data for _, name, data in capture_custom_formats() if name == "EBClipboardObject"), None)
        if seq != self.probe.sequence() or data is None or len(data) < 981:
            raise RuntimeError("临时灯的剪贴板格式或 Blob 长度不符合记录。")
        return data

    def _open_selected_dialog(self, canvas):
        """Open the selected temp lamp's property dialog via keyboard first, falling back to mouse."""
        self.runner._activate(self.window)
        self.runner._focus_canvas(self.window)
        for shortcut in ("{Enter}", "{Alt}{Enter}"):
            self.auto.SendKeys(shortcut, waitTime=.25)
            for _ in range(10):
                dlg = self.probe.dialog()
                if dlg is not None:
                    return dlg
                time.sleep(.05)
        # Fallback to mouse double-click via status-bar projection
        zoom, origin = self.projection(canvas)
        left, top, width, height = self.temp_rect
        self.probe.rect = self.temp_rect
        self.probe.point = (round(origin[0] + zoom * (left + width / 2)),
                            round(origin[1] + zoom * (top + height / 2)))
        return self.probe.open()

    def _verify_temp_selected(self):
        """Confirm via Ctrl+C that the current selection is still our temporary 71x73 lamp."""
        if self.temp_rect is None:
            return False
        try:
            data = self.copy_lamp()
        except Exception:
            return False
        if len(data) not in (981, 981 + (0xCE - 0x32)):
            return False
        left, top, right, bottom = struct.unpack_from("<4i", data, 0x18)
        return (left, top, right - left + 1, bottom - top + 1) == self.temp_rect

    def add_frame(self, manager, path):
        self.button(manager, "2511")
        chooser = self.foreground_dialog("打开")
        edit = self.probe.require(chooser.EditControl(AutomationId="1148"))
        edit.SetFocus()
        edit.GetValuePattern().SetValue(str(path))
        if edit.GetValuePattern().Value != str(path):
            raise RuntimeError("导入 PNG 路径与原厂文件框的回读不匹配。")
        self.probe.foreground(chooser)
        open_btn = chooser.ButtonControl(AutomationId="1")
        if open_btn.Exists(.2):
            self.probe.click(chooser, open_btn)
        else:
            self.auto.SendKeys("{Enter}", waitTime=.25)
        # EBPro may either open an intermediate 「编辑」 dialog or return straight to 「图片管理」.
        for _ in range(40):
            hwnd = self.gui.GetForegroundWindow()
            if hwnd and self.process.GetWindowThreadProcessId(hwnd)[1] == self.window.ProcessId:
                ctrl = self.auto.ControlFromHandle(hwnd)
                if ctrl.Name == "编辑":
                    self.owned_dialogs[hwnd] = ctrl
                    ok = ctrl.ButtonControl(Name="确定 Enter")
                    if not ok.Exists(.2):
                        ok = ctrl.ButtonControl(AutomationId="1")
                    self.probe.click(ctrl, self.probe.require(ok))
                    self.foreground_dialog("图片管理")
                    return
                if ctrl.Name == "图片管理":
                    return
            time.sleep(.08)
        raise RuntimeError("导入 PNG 后未回到「图片管理」或「编辑」窗口。")

    def groups(self, manager):
        groups = {}
        for c, _ in self.auto.WalkControl(manager, maxDepth=6, includeTop=False):
            if c.ControlTypeName == "GroupControl" and c.AutomationId == "2778" and not c.IsOffscreen:
                status = c.GetParentControl().TextControl(AutomationId="2775")
                if status.Exists(.1) and (match := re.search(r"(\d+)\s*$", status.Name)):
                    groups[c.Name] = int(match[1])
        return groups

    def import_slot(self, dialog, paths, dimensions):
        self.probe.tab(dialog, "图片")
        self.button(dialog, "1207")
        manager = self.foreground_dialog("图片管理")
        self.probe.tab(manager, "工程文件")
        before = self.groups(manager)
        self.button(manager, "2773")
        for _ in range(10):
            after = self.groups(manager)
            # The numbers are display indices. Inserting after the current
            # selection can shift existing groups and reuse a visible number.
            new = [name for name, count in after.items() if count == 0 and before.get(name) != 0]
            if len(new) == 1:
                break
            time.sleep(.08)
        if len(new) != 1:
            raise RuntimeError(f"无法唯一确认新建的空图片条目。新增前：{before}。新增后：{after}。")
        slot = new[0]
        for state, path in enumerate(paths, 1):
            self.add_frame(manager, path)
            if self.groups(manager).get(slot) != state:
                raise RuntimeError(f"PNG 没有进入同一个新条目 {slot}。")
        self.button(manager, "1")
        dialog = self.foreground_dialog(dialog.Name)
        expected = f"{dimensions[0]}x{dimensions[1]}"
        for button_id, state in (("1665", "0"), ("1666", "1")):
            self.button(dialog, button_id)
            mode = self.probe.require(dialog.ComboBoxControl(AutomationId="1208"))
            size = self.probe.require(dialog.TextControl(AutomationId="2417"))
            if mode.GetValuePattern().Value != state or size.Name.lower() != expected:
                raise RuntimeError(f"图片页状态 {state} 的回读尺寸与导入 PNG 不一致。")
        self.button(dialog, "1665")
        resize_cb = dialog.CheckBoxControl(AutomationId="1895")
        if resize_cb.Exists(.1) and resize_cb.GetTogglePattern().ToggleState:
            self.probe.click(dialog, resize_cb)
        self.probe.close(dialog, commit=True)

    def run_batch(self, items, progress_callback=None):
        """Import one or more (paths, dimensions) pairs into the currently open project.

        Uses a single temporary bit_lamp without requiring the left object tree
        to be expanded or pre-populated, then verifies and deletes only that
        temporary lamp on exit.
        """
        if not items:
            return []
        log = progress_callback if callable(progress_callback) else (lambda _msg: None)
        self.runner._activate(self.window)
        canvas = self.runner._blob_paste_target(self.window)
        widget = {"type": "bit_lamp", "x": 125, "y": 140, "width": 71, "height": 73,
                  "blob_properties": {}}
        results = []
        failed = False
        try:
            if not self.runner.place_single_widget(widget):
                raise RuntimeError("临时指示灯已发送，尚未确认放置，请核对画布后再导入图片。")
            self.temp_placed = True
            time.sleep(.25)
            baseline = self.copy_lamp()
            left, top, right, bottom = struct.unpack_from("<4i", baseline, 0x18)
            width, height = right - left + 1, bottom - top + 1
            if (width, height) != (71, 73) or len(baseline) != 981 or baseline[0x224:0x234] != IMAGES["lamp_standard"][0]:
                raise RuntimeError("自动生成的临时灯与测试模板不匹配。")
            self.temp_rect = (left, top, width, height)
            total = len(items)
            for idx, (paths, dimensions) in enumerate(items, 1):
                log(f"在线导入图库 [{idx}/{total}] ({dimensions[0]}x{dimensions[1]})...")
                dialog = self._open_selected_dialog(canvas)
                self.owned_dialogs[dialog.NativeWindowHandle] = dialog
                self.import_slot(dialog, paths, dimensions)
                time.sleep(.15)
                observed = self.copy_lamp()
                results.append(NativePicture.capture(baseline, observed))
            return results
        except Exception:
            failed = True
            raise
        finally:
            self.cleanup(suppress_errors=failed)

    def run(self, paths, dimensions):
        return self.run_batch([(paths, dimensions)])[0]

    def cleanup(self, *, suppress_errors: bool = False):
        # Only dismiss native dialogs opened by this operation, and only
        # delete the temporary lamp after verifying its exact rect/signature.
        try:
            for _ in range(5):
                hwnd = self.gui.GetForegroundWindow()
                dialog = self.owned_dialogs.get(hwnd)
                if dialog is None:
                    break
                cancel = dialog.ButtonControl(Name="取消")
                if not cancel.Exists(.2):
                    cancel = dialog.ButtonControl(AutomationId="2")
                if not cancel.Exists(.2):
                    if suppress_errors:
                        break
                    raise RuntimeError("导入中断，临时原厂对话框未能自动取消。")
                self.probe.click(dialog, cancel)
            if self.temp_placed and self.temp_rect is not None:
                if not self._verify_temp_selected():
                    if suppress_errors:
                        return
                    raise RuntimeError("临时指示灯的选择状态已变化，保留现场以免误删。")
                self.runner._blob_paste_target(self.window)
                self.auto.SendKeys("{Delete}", waitTime=.3)
                self.temp_placed = False
        except Exception:
            if not suppress_errors:
                raise


def import_picture_pair(runner, auto, window, paths, dimensions):
    import win32api
    import win32gui
    import win32process

    return PictureImport(runner, auto, window, win32gui, win32process, win32api).run(paths, dimensions)


def import_picture_pairs_batch(runner, auto, window, items, progress_callback=None):
    import win32api
    import win32gui
    import win32process

    return PictureImport(runner, auto, window, win32gui, win32process, win32api).run_batch(
        items, progress_callback=progress_callback
    )
