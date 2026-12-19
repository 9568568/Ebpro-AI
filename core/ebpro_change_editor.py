"""Editor operations for checked change plans. A selected object must prove its identity."""
from collections import Counter
from contextlib import contextmanager, nullcontext
import hashlib
import re
import struct

from . import canvas_drop, drawing_changes, part_changes, static_text_changes
from . import ebpro_canvas_reader as reader
from .canvas_changes import ChangeConflict, _lookup, digest, geometry, record_info, selection_point
from .clipboard_translation import exact_records
from .editor_windows import get_related_window


@contextmanager
def _label_font_feedback(root):
    try:
        yield
    except Exception as error:
        import win32con
        import win32gui
        import win32process
        from .ebpro_table_import import _windows

        def font_notice(hwnd):
            if win32gui.GetClassName(hwnd) != "#32770" or win32gui.GetWindowText(hwnd) != "EasyBuilder Pro":
                return False
            if (win32gui.GetAncestor(hwnd, win32con.GA_ROOTOWNER) != root
                    and (get_related_window(hwnd, win32con.GW_OWNER) or win32gui.IsWindowEnabled(root)
                         or win32process.GetWindowThreadProcessId(hwnd) != win32process.GetWindowThreadProcessId(root))):
                return False
            try:
                return "某些文字可能无法使用所选的字体正确显示" in win32gui.GetDlgItemText(hwnd, 65535)
            except win32gui.error:
                return False

        try:
            visible_notice = _windows(font_notice)
        except win32gui.error:
            visible_notice = []
        if visible_notice:
            raise ChangeConflict("编辑器提示所选字体可能无法正确显示部分文字。请核对字体并处理提示窗口，"
                                 "再核对该控件的文字标签。") from error
        raise


def _macro_refs(number, source):
    refs = []
    dynamic = False
    # Deliberately small grammar. Never infer the absence of a reference from a
    # missing keyword in an arbitrary macro (including calls into libraries).
    local_names = set()
    for line in source.splitlines():
        text = line.partition("//")[0].strip()
        if not text or re.fullmatch(r"macro_command\s+main\s*\(\s*\)|end\s+macro_command", text, re.I):
            continue
        declaration = re.fullmatch(r"(?:short|int|float|bool|char)\s+(\w+)(?:\s*=\s*-?\d+)?", text, re.I)
        if declaration:
            local_names.add(declaration[1])
            continue
        assignment = re.fullmatch(r"(\w+)\s*=\s*-?\d+", text)
        if assignment and assignment[1] in local_names:
            continue
        literal = re.fullmatch(r"(?:OpenWindow|ChangeWindow|CloseWindow)\s*\(\s*(\d+)\s*\)", text, re.I)
        if literal:
            # Surface the literal target even if this is a project-defined function.
            # Its other effects cannot be ruled out from the call alone.
            dynamic = True
            refs.append({"source": f"宏 {number}", "target": int(literal[1])})
        else:
            dynamic = True
    complete_body = (re.search(r"(?im)^\s*macro_command\s+main\s*\(\s*\)\s*$", source)
                     and re.search(r"(?im)^\s*end\s+macro_command\s*$", source))
    return refs, dynamic or not complete_body


def _macro_evidence(main):
    from . import ebpro_macro_editor as macros
    manager = macros._open_manager(main)
    sources = {}
    try:
        for number, row in macros._rows(manager).items():
            editor = macros._show_editor(main, manager, row)
            try:
                if int(macros._text_field(editor, 1005).Value) != number:
                    raise ValueError("宏编号无法核对。")
                sources[number] = macros._source(editor).Name
            finally:
                macros._leave(editor, 1012, "关闭")
    finally:
        macros._leave(manager, 2, "离开")
    return sources


def _open_device_settings(executor, main):
    """421s custom ribbon. Only use the owned foreground editor and a unique command."""
    import win32gui as gui
    import win32process
    import time
    from . import ebpro_table_import as table
    root = main.NativeWindowHandle
    if gui.IsIconic(root) or not gui.IsWindowEnabled(root):
        return False
    executor._activate(main)
    for attempt in range(2):
        if gui.GetForegroundWindow() != root or not gui.IsWindowEnabled(root):
            return False
        rows = table._ocr_blocks(table._capture_client(root)[:185, :1450])
        point = table._target_point([r for r in rows if 30 < r[0].y < 142],
                                    {"系统参数设置", "系统参数"}, 0, 0)
        command = bool(point)
        if not command and not attempt:
            point = table._target_point([r for r in rows if r[0].y < 30], {"常用"}, 0, 0)
        if not point:
            return False
        executor._checked_editor_hwnd(main)
        hit = gui.WindowFromPoint(gui.ClientToScreen(root, point))
        if (gui.GetForegroundWindow() != root or not gui.IsWindowEnabled(root) or not hit
                or (hit != root and not gui.IsChild(root, hit))
                or win32process.GetWindowThreadProcessId(hit)[1] != main.ProcessId):
            return False
        table._post_click(root, point, asynchronous=command)
        if command:
            return True
        time.sleep(.35)
    return False


@contextmanager
def system_parameters(auto, main, timeout, *, device_lookup=None):
    """Use only explicitly labelled values in the editor's own settings."""
    buttons = [c for c, _ in auto.WalkControl(main, maxDepth=6)
               if c.ControlTypeName == "ButtonControl" and c.Name in ("系统参数设置", "System Parameter Settings")
               and not c.IsOffscreen and c.IsEnabled]
    if len(buttons) == 1:
        buttons[0].GetInvokePattern().Invoke()
    elif buttons or device_lookup is None or not _open_device_settings(device_lookup, main):
        yield None
        return
    def owned():
        hwnd = get_related_window(main.NativeWindowHandle, 6)  # GW_ENABLEDPOPUP
        if hwnd and get_related_window(hwnd, 4) == main.NativeWindowHandle:
            d = auto.ControlFromHandle(hwnd)
            if d.Name.strip() in ("系统参数设置", "System Parameter Settings"):
                return d
    dialog = reader._poll(timeout, owned)
    if dialog is None:
        raise RuntimeError("无法核对工程系统设置窗口。")
    try:
        yield dialog
    finally:
        cancel = dialog.ButtonControl(AutomationId="2")
        if not cancel.Exists(timeout, .1) or cancel.Name not in ("取消", "Cancel"):
            raise RuntimeError("请关闭工程设置并人工复核。")
        # 421s can still be rebuilding the active page after this sheet disappears.
        cancel.GetInvokePattern().Invoke()
        if not dialog.Disappears(timeout, .1):
            raise RuntimeError("请关闭工程设置并人工复核。")


def _startup_page(auto, main, timeout):
    with system_parameters(auto, main, timeout) as dialog:
        if dialog is None:
            return None
        tabs = [c for c, _ in auto.WalkControl(dialog, maxDepth=5)
                if c.ControlTypeName == "TabItemControl" and c.Name in ("一般", "一般设置", "General")
                and c.IsEnabled and not c.IsOffscreen]
        if len(tabs) == 1:
            tabs[0].GetSelectionItemPattern().Select()
        values = []
        for control, _ in auto.WalkControl(dialog, maxDepth=7):
            if control.ControlTypeName not in ("ComboBoxControl", "EditControl") or control.IsOffscreen:
                continue
            label = control.Name
            if not label:
                linked = control.Element.CurrentLabeledBy
                label = linked.CurrentName if linked else ""
            if label.strip(" :：").casefold() in ("启动窗口", "起始窗口", "start up window", "startup window"):
                value = control.GetValuePattern().Value
                match = re.fullmatch(r"\s*(\d+)(?:\s*[-:]\s*.+)?\s*", value or "")
                if match:
                    values.append(int(match[1]))
        return values[0] if len(values) == 1 else None


def _window_content(raw, entries, number):
    if not raw and not entries:
        return [], False, digest([])
    records = exact_records(raw)
    if not records or len(records) != len(entries):
        return [], True, None
    keys = [key for key, _ in record_info(raw, records)]
    observed = [(reader._DRAW_TYPES.get(t) or reader._PART_TYPES.get(t), x, y, r-x+1, b-y+1)
                for t, x, y, r, b in entries]
    if Counter(keys) != Counter(observed):
        return [], True, None
    refs = []
    dynamic = False
    for model, offsets, start, end in records:
        kind = model["kind"]
        if kind in ("function_key", "direct_window"):
            relative = (0x183 if kind == "function_key" else 377) - model["record_start"]
            pos = offsets.get(relative)
            if pos is None or offsets.get(relative + 1) != pos + 1:
                dynamic = True
            else:
                target = struct.unpack_from("<H", raw, pos)[0]
                if kind == "direct_window":
                    target &= 0x7fff
                refs.append({"source": f"{number} 号窗口的功能键或直接窗口", "target": target})
            # Function keys can invoke actions other than a fixed navigation.
            if kind == "function_key":
                from .function_key_blob import MODES
                mode_pos = offsets.get(0x181 - model["record_start"])
                if mode_pos is None or raw[mode_pos] not in {
                    v for k, v in MODES.items() if k in ("切换基本窗口", "弹出窗口")}:
                    dynamic = True
        elif kind not in ("text", "line", "ellipse", "rectangle"):
            dynamic = True
    return refs, dynamic, digest([hashlib.sha256(raw[s:e]).hexdigest() for _, _, s, e in records])


def _selected_widget(raw, before, target, *, style=False):
    try:
        selection = reader.parse_clipboard_objects(raw, fields=True) if style else reader.parse_clipboard_objects(raw)
    except (ValueError, struct.error):
        raise ChangeConflict("无法核对当前选中的单个控件。") from None
    if (selection["source_window"] != before["window_no"] or selection["count"] != 1
            or selection["object_count"] != 1 or len(selection["widgets"]) != 1):
        raise ChangeConflict("选中控件的数量或窗口与计划不一致。")
    picked = selection["widgets"][0]
    if before.get("device_table_hash"):
        from .s7_archive import s7_records
        checked = s7_records(raw)
        if not checked or checked[3] != before["device_table_hash"]:
            raise ChangeConflict("选中控件的设备表与计划不一致。")
        records = record_info(raw, checked[0])
    else:
        records = record_info(raw)
    bounds = records[0][0] if len(records) == 1 else geometry(picked)
    target_kind = target.get("type")
    kind_matches = (bounds[0] == target_kind or
                    target_kind in (None, "unknown") and bounds[0] in (None, "unknown"))
    if (not kind_matches or bounds[1:] != geometry(target)[1:] or picked["type_id"] != target["type_id"]
            or target.get("class_name") and picked.get("class_name") != target["class_name"]
            or (before.get("verified_objects") and (len(records) != 1
                or records[0][1]["fingerprint"] != target["object_ref"]["fingerprint"]))):
        raise ChangeConflict("实际选中的控件与计划不一致。")
    return picked


def _verify_numeric_display(executor, dlg, description, *, data_format="16-bit Signed", input_enabled=False):
    """A device change may rebuild the format and input panes on 421s."""
    executor._select_dialog_tab(dlg, "格式")
    executor._verify_dialog_address(dlg, [("1952", "ComboBoxControl", "资料格式", data_format)])
    if input_enabled:
        executor._verify_dialog_address(dlg, [
            ("1204", "CheckBoxControl", "密码", False),
            ("1196", "EditControl", "小数点以上位数", "4"),
            ("1197", "EditControl", "小数点以下位数", "0"),
            ("1875", "RadioButtonControl", "常数", True),
            ("1876", "RadioButtonControl", "动态限制", False),
            ("1200", "EditControl", "设备下限", "0"),
            ("1203", "EditControl", "设备上限", "9999"),
        ])
    executor._select_dialog_tab(dlg, "一般属性")
    if input_enabled:
        executor._verify_dialog_address(dlg, [
            ("1205", "CheckBoxControl", "读取/写入使用不同的地址", False),
            ("1856", "CheckBoxControl", "附加动作", False),
            ("1857", "CheckBoxControl", "附加动作", False),
        ])
    executor._verify_dialog_address(dlg, [
        ("1174", "EditControl", "描述", description),
        ("1206", "CheckBoxControl", "启用输入功能", input_enabled),
    ])
    _verify_property_visibility(executor, dlg)


def _verify_switch(executor, dlg, widget):
    """Only the verified single-address Set Bit dialog, before and after editing."""
    executor._verify_dialog_address(dlg, [
        ("1174", "EditControl", "描述", widget.get("description") or ""),
        ("1151", "ComboBoxControl", "开关类型", widget["mode"]),
        ("1855", "CheckBoxControl", "触发宏指令", False),
    ])
    _verify_property_visibility(executor, dlg)


def _verify_property_visibility(executor, dlg):
    _verify_property_point(dlg, executor._dialog_field(dlg, " Down", "ComboBoxControl", "寄存器类型"), arrow=True)
    _verify_property_point(dlg, executor._require_control(dlg.ButtonControl(AutomationId="1"), "确定按钮"))


def _verify_property_point(dlg, control, *, arrow=False):
    import win32con
    import win32gui

    # Even the same PID can own a separate top-level software update prompt.
    # Check the Qt drop arrow and OK button against the actual property window.
    box = control.BoundingRectangle
    point = (box.right - 10 if arrow else (box.left + box.right) // 2, (box.top + box.bottom) // 2)
    hit = win32gui.WindowFromPoint(point)
    if (not hit or win32gui.GetForegroundWindow() != dlg.NativeWindowHandle
            or win32gui.GetAncestor(hit, win32con.GA_ROOT) != dlg.NativeWindowHandle):
        raise ChangeConflict("属性窗口未在前台或被遮挡，请保留现场并重新核对。")


class ChangeEditor:
    def __init__(self, executor):
        self.executor = executor
        self.selected = None
        self.selected_page = None

    def session(self):
        return reader._editor(self.executor)

    def canvas(self, **options):
        return reader.read_active_canvas(self.executor, include_archive_fields=True, include_device_header=True, **options)

    def read_binding(self, canvas, index):
        """Reopen a proven selection after OK. Never treat the edit request as readback."""
        from .plc_panels import inspect_panel
        return inspect_panel(self.executor, canvas, index, prove_selection=True)

    def click_target(self, before, widget, auto, main, *, guarded=True, style=False):
        import win32gui
        self.executor._activate(main)
        target = self.executor._blob_paste_target(main)
        sample = self.executor._sample_register_dialog() is True
        quick = style or widget.get("type") in ("text", "line", "rectangle")
        if quick:
            target.SendKeys("{Escape}", interval=.002, waitTime=.008)
        else:
            target.SendKeys("{Escape}", waitTime=.035 if sample else .1)
        view = canvas_drop._active_view(main)
        if (not view or (view["project"], view["window_no"]) != (before["project"], before["window_no"])
                or reader._object_scope(main, view["project"]) != before["scope"]):
            raise ChangeConflict("活动画布已变化。")
        center = tuple((view[a]+view[b])//2 for a,b in (("left","right"),("top","bottom")))
        if guarded and win32gui.WindowFromPoint(center) != view["hwnd"]:
            raise ChangeConflict("画布中心被遮挡，无法核对缩放比例。请恢复画布可见状态并重新预检。")
        def probe():
            canvas_drop._canvas_coordinates(auto, main, view, *center, 1, 1)
            return view.get("_projection")

        # During a property-sheet close the Qt status labels can still be
        # empty. Retry just the read-only projection, never the actual edit.
        projection = reader._poll(.75, probe) if quick else probe()
        if not projection:
            raise ValueError("无法核实控件在可见画布中的位置。")
        origin, scale, _ = projection
        x, y = selection_point(widget)
        point = (round(view["left"] + origin[0] + scale*x), round(view["top"] + origin[1] + scale*y))
        for _ in range(3):
            if win32gui.WindowFromPoint(point) != view["hwnd"]:
                raise ValueError("目标控件不可见或位置无法核对。")
            observed = canvas_drop._canvas_coordinates(auto, main, view, *point, 1, 1)
            if observed == (x, y):
                break
            if observed is None:
                raise ValueError("目标控件不可见或位置无法核对。")
            point = (point[0] + round((x - observed[0]) * scale),
                     point[1] + round((y - observed[1]) * scale))
        else:
            raise ValueError("目标控件不可见或位置无法核对。")
        if (guarded or quick) and (
                win32gui.GetForegroundWindow() != view["root"]
                or win32gui.WindowFromPoint(point) != view["hwnd"]
                or reader._object_scope(main, view["project"]) != before["scope"]):
            raise ChangeConflict("选中前窗口、工程或控件可见性已变化，请重新预检。")
        if quick:
            from .windows_input import checked_click
            checked_click(point, owner=view["root"])
        else:
            auto.Click(*point, waitTime=.045 if sample else .1)
        return view, point

    def copy_selection(self, auto, main, view, *, quick=False):
        seq = self.executor._clipboard_sequence()
        # Confirm the actual owner, sequence change and single object below.
        delay = .025 if self.executor._sample_register_dialog() is True else .12
        target = auto.ControlFromHandle(view["hwnd"])
        if quick:
            target.SendKeys("{Ctrl}c", interval=.002, waitTime=.01)
        else:
            target.SendKeys("{Ctrl}c", waitTime=delay)
        copied = reader._poll(self.executor.timeout, lambda: self.executor._clipboard_sequence()
                              if self.executor._clipboard_sequence() != seq else None)
        if not copied:
            raise ChangeConflict("未能核对选中的单个控件。")
        payloads = [raw for _, name, raw in reader.capture_custom_formats() if name == "EBClipboardObject"]
        import win32clipboard
        import win32process
        owner = win32clipboard.GetClipboardOwner()
        if (not owner or win32process.GetWindowThreadProcessId(owner)[1] != main.ProcessId
                or self.executor._clipboard_sequence() != copied or len(payloads) != 1):
            raise ChangeConflict("实际选中的控件与计划不一致。")
        # Selection for identity checks does not begin a user paste sequence.
        return payloads[0], copied

    def check_selection(self, main, view, point, sequence):
        import win32gui
        current = canvas_drop._active_view(main)
        if (not current or any(view[k] != current[k] for k in ("root", "hwnd", "project", "window_no",
                                                              "left", "top", "right", "bottom"))
                or win32gui.WindowFromPoint(point) != view["hwnd"]
                or win32gui.GetForegroundWindow() != view["root"]
                or self.executor._clipboard_sequence() != sequence):
            raise ChangeConflict("目标选中核对失败：选区或活动窗口已变化。")

    def select_style(self, before, widget):
        return self.select(before, widget, style=True)

    def select(self, before, widget, *, style=False):
        with reader._editor(self.executor) as (auto, main):
            view, point = self.click_target(before, widget, auto, main,
                                            guarded=style or bool(before.get("device_table_hash")), style=style)
            if style or widget.get("type") in ("text", "line", "rectangle"):
                payload, copied = self.copy_selection(auto, main, view, quick=True)
            else:
                payload, copied = self.copy_selection(auto, main, view)
            picked = _selected_widget(payload, before, widget, style=style)
            if style:
                from .part_dialog import verify_selection
                verify_selection(widget, picked)
            self.selected = view, point, copied, picked
            self.selected_page = before["scope"], before.get("count")
            return payload

    def read_static_text(self, canvas, target):
        self.select(canvas, target)
        picked = self.selected[3]
        current = self.canvas()
        if any(current.get(k) != canvas.get(k) for k in ("project", "window_no", "scope", "snapshot")):
            raise ChangeConflict("核对静态文字期间画布已变化。")
        return picked

    def edit_selected(self, action, changes, widget):
        import win32gui
        view, point, sequence, picked = self.selected
        text_style = widget.get("type") == "text" and changes and static_text_changes.style(changes)
        drawing_style = (widget.get("type") in ("line", "rectangle") and changes and drawing_changes.style(changes))
        part_style = widget.get("type") in part_changes.FIELDS and part_changes.style(changes)
        if drawing_style and picked.get("blob_properties") != widget.get("blob_properties"):
            raise ChangeConflict("选中图形的外观与原值不一致。")
        if text_style:
            if not picked.get("label") or (widget.get("label") is not None and widget["label"] != picked["label"]):
                raise ChangeConflict("选中静态文字的正文无法核实。")
            if any((picked.get("blob_properties") or {}).get(k) != v
                   for k, v in (widget.get("blob_properties") or {}).items()):
                raise ChangeConflict("选中静态文字的外观与计划不一致。")
            static_text_changes.check_font(changes, picked)
            # The full-page archive may not decode this object's text fields.
            # Preserve this checked single-object baseline across a second copy.
            self.original_text = picked
        check_feedback = text_style or part_style or (changes and changes.get("label_tag"))
        font_feedback = _label_font_feedback(view["root"]) if check_feedback else nullcontext()
        with font_feedback, reader._editor(self.executor) as (auto, main):
            self.check_selection(main, view, point, sequence)
            if action == "delete_object":
                self.executor._blob_paste_target(main).SendKeys("{Delete}", waitTime=.15)
                return
            # Open properties on the selection just proved by Ctrl+C. Clicking
            # the canvas again could select a different overlapping layer.
            dlg = self.executor._open_widget_dialog(main, selected_view=view["hwnd"])
            if (get_related_window(dlg.NativeWindowHandle, 4) != view["root"] and
                    win32gui.GetAncestor(dlg.NativeWindowHandle, 3) != view["root"]):
                raise ChangeConflict("属性窗口与目标工程不一致。")
            if "description" in changes and widget.get("description") is not None:
                self.executor._select_dialog_tab(dlg, "一般属性")
                field = self.executor._require_control(dlg.EditControl(AutomationId="1174"), "描述")
                if field.GetValuePattern().Value != widget["description"]:
                    raise ChangeConflict("控件原描述与计划不一致。")
            try:
                guards = {}
                if part_style:
                    from .part_dialog import write
                    write(self.executor, main, dlg, picked, part_style)
                    return
                if changes.get("address") and widget.get("type") == "numeric":
                    guards["primary"] = (view["root"], widget["type"])
                if drawing_style or (text_style and changes == {"properties": {static_text_changes.TAB: text_style}}):
                    from .style_dialog import try_write
                    if try_write(self.executor, main, dlg, picked, drawing_style or text_style):
                        return
                    if drawing_style:
                        raise ChangeConflict("请核对 421s 版本及图形属性页，未执行颜色修改。")
                if action == "rebind_s7":
                    self.executor._select_dialog_tab(dlg, "一般属性")
                    if widget.get("type") == "numeric":
                        def verify_display(dialog):
                            props = widget["blob_properties"]
                            _verify_numeric_display(self.executor, dialog, widget["description"],
                                                    data_format=props["data_format"],
                                                    input_enabled=props["input_enabled"])
                        verify_display(dlg)
                        guards["verify_before_ok"] = verify_display
                    elif widget.get("type") == "bit_switch":
                        def verify_switch(dialog):
                            _verify_switch(self.executor, dialog, widget)
                        verify_switch(dlg)
                        guards["verify_before_ok"] = verify_switch
                    elif widget.get("type") == "bit_lamp":
                        def verify_lamp(dialog):
                            self.executor._verify_dialog_address(dialog, [
                                ("1174", "EditControl", "描述", widget.get("description") or ""),
                            ])
                            _verify_property_visibility(self.executor, dialog)
                        verify_lamp(dlg)
                        guards["verify_before_ok"] = verify_lamp
                    else:
                        raise ChangeConflict("没有可核实的西门子换绑属性窗口。")
                    device, area, value = self.executor.dialog_address(widget)
                    self.executor._verify_dialog_address(dlg, [
                        ("1646", "ComboBoxControl", "设备", device),
                        (" Down", "ComboBoxControl", "寄存器类型", area),
                        ("2510", "EditControl", "地址", value),
                    ])
                self.executor._apply_dialog_properties(dlg, changes, widget_type=widget.get("type") or "unknown",
                                                      original_label=picked.get("label", widget.get("label")), **guards)
            except (ValueError, RuntimeError) as exc:
                raise ChangeConflict(f"属性设置或回读未完成：{exc}") from exc
            if changes.get("label_tag"):
                # A longer caption may grow even a lamp or switch. Match the
                # unchanged anchor, then confirm the new bounds via a real copy.
                snapshot = self.canvas()
                if ((snapshot["scope"], snapshot["count"]) != self.selected_page
                        or (snapshot["project"], snapshot["window_no"]) != (view["project"], view["window_no"])):
                    raise ChangeConflict("工程窗口或控件数量已变化，无法核对保存后的文字标签。")
                matches = [w for w in snapshot["widgets"] if geometry(w)[:3] == geometry(widget)[:3]]
                if len(matches) != 1:
                    raise ChangeConflict("无法唯一核对文字标签控件的类型与起点位置。")
                target, = matches
                _lookup(snapshot, target["object_ref"])
                saved = self.select(snapshot, target)
                if any(self.selected[0][k] != view[k] for k in ("root", "hwnd", "project", "window_no")):
                    raise ChangeConflict("活动画布已变化，无法核对保存后的文字标签。")
                reopened = self.executor._open_widget_dialog(main, selected_view=view["hwnd"])
                if (get_related_window(reopened.NativeWindowHandle, 4) != view["root"] and
                        win32gui.GetAncestor(reopened.NativeWindowHandle, 3) != view["root"]):
                    raise ChangeConflict("无法核对文字标签的属性窗口与目标工程。")
                self.executor._dialog_label_tag(reopened, widget["type"], changes["label_tag"], write=False)
                self.executor._require_control(reopened.ButtonControl(AutomationId="2"), "取消按钮").Click()
                if not reopened.Disappears(maxSearchSeconds=self.executor.timeout, searchIntervalSeconds=.1):
                    raise ChangeConflict("文字标签已核对，属性窗口尚未关闭。")
                return target, saved

    def directory(self):
        with reader._editor(self.executor) as (_, main):
            data = reader.list_project_windows(self.executor)
            return {"scope": digest([data["project"], main.ProcessId, main.NativeWindowHandle]),
                    "active": data["window_no"], "project": data["project"],
                    "complete": data.get("mode") == "native",
                    "windows": sorted(({"window_no": w["window_no"], "name": w["name"]} for w in data["windows"]),
                                      key=lambda w: w["window_no"])}

    def switch(self, number):
        with reader._editor(self.executor) as (_, main):
            project = reader._window_context(reader._editor_title(main), main_win=main)["project"]
            reader.switch_project_window(self.executor, number)
            if reader._same_project(main, project)["window_no"] != number:
                raise ChangeConflict("未能确认切换后的活动窗口。")

    def window_audit(self, number=None):
        audit = self.directory()
        audit.update(startup=None, references=[], pages={})
        numbers = [w["window_no"] for w in audit["windows"]]
        if (not audit["complete"] or audit["active"] not in numbers or
                (number is not None and (number not in numbers or number < 10 or sum(n >= 10 for n in numbers) < 2))):
            audit["complete"] = False
            return audit
        with reader._editor(self.executor) as (auto, main):
            try:
                audit["startup"] = _startup_page(auto, main, self.executor.timeout)
                macros = _macro_evidence(main.NativeWindowHandle)
                audit["macros"] = digest(macros)
                for ident, code in macros.items():
                    refs, dynamic = _macro_refs(ident, code)
                    audit["references"].extend(refs)
                    audit["complete"] &= not dynamic
                for page in numbers:
                    reader._same_project(main, audit["project"])
                    props = reader.get_window_properties(self.executor, page)
                    for underlay in props["underlay_windows"]:
                        audit["references"].append({"source": f"{page} 号窗口的底层窗口", "target": underlay})
                    self.switch(page)
                    raw = reader._native_or_unavailable(self.executor, main, reader.read_canvas_native, page)
                    entries = reader._native_or_unavailable(self.executor, main, reader.enumerate_canvas_native, page)
                    if raw is reader._UNAVAILABLE or entries is reader._UNAVAILABLE:
                        audit["complete"] = False
                        break
                    refs, dynamic, checksum = _window_content(raw, entries, page)
                    audit["references"].extend(refs)
                    audit["pages"][page] = digest([props, checksum])
                    audit["complete"] &= not dynamic
            except Exception:
                audit["complete"] = False
            finally:
                if reader._same_project(main, audit["project"])["window_no"] != audit["active"]:
                    self.executor._require_no_modal(main)
                    self.switch(audit["active"])
        end = self.directory()
        if any(end[k] != audit[k] for k in ("project", "scope", "windows", "active")):
            raise ChangeConflict("检查期间工程窗口已变化。")
        return audit

    def delete_window(self, audit, number):
        import win32gui
        with reader._editor(self.executor) as (auto, main):
            project = audit["project"]
            if digest([project, main.ProcessId, main.NativeWindowHandle]) != audit["scope"]:
                raise ChangeConflict("当前工程与删除计划不一致。")
            if reader._same_project(main, project)["window_no"] in (number, None):
                raise ChangeConflict("不能删除当前活动页。")
            name = next(w["name"] for w in audit["windows"] if w["window_no"] == number)
            with reader._filtered_directory(self.executor, auto, main, project, number) as tree:
                node = reader._find_directory_row(auto, tree, number)
                match = reader._TREE_PAGE.fullmatch(node.Name) if node else None
                if not match or int(match["number"]) != number or match["name"] != name:
                    raise ChangeConflict("目录中的窗口与计划不一致。")
                auto.RightClick(*reader._checked_point(main, node, x_offset=30), waitTime=.15)
                menu = reader._poll(self.executor.timeout, lambda: reader._window_menu(auto, main, "删除"))
                if not menu:
                    raise ValueError("当前编辑器未提供可核对的删除窗口操作。")
                hwnd, item = menu
                auto.Click(*reader._checked_point(main, item, owner=hwnd), waitTime=.15)
                def confirmation():
                    popup = get_related_window(main.NativeWindowHandle, 6)
                    if popup and get_related_window(popup, 4) == main.NativeWindowHandle:
                        return auto.ControlFromHandle(popup)
                dlg = reader._poll(self.executor.timeout, confirmation)
                if not dlg:
                    raise ChangeConflict("请人工核对窗口删除结果。")
                texts = [c.Name for c, _ in auto.WalkControl(dlg, maxDepth=4) if c.ControlTypeName == "TextControl"]
                if not any("删除" in s and re.search(rf"(?<!\d){number}(?!\d)", s) and name in s for s in texts):
                    raise ChangeConflict("删除提示无法唯一核对目标，请人工复核。")
                yes = dlg.ButtonControl(AutomationId="6")
                if not yes.Exists(.3) or yes.Name not in ("是", "是(&Y)", "Yes"):
                    raise ChangeConflict("请人工核对窗口删除提示。")
                yes.GetInvokePattern().Invoke()
                if not dlg.Disappears(self.executor.timeout, .1):
                    raise ChangeConflict("请人工核对窗口删除结果。")
