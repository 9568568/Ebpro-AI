"""Explicit, one-at-a-time changes using verified Chinese 421s panels."""
from uuid import uuid4

from . import ebpro_canvas_reader as reader
from .canvas_changes import ChangeConflict, remember_plan
from .ebpro_change_editor import ChangeEditor, _verify_property_point, _verify_property_visibility
from .plc_baseline import expected_mw, expected_lamp, offset, verify_page
from .plc_driver_registry import registry
from .plc_panels import cancel, guard, read_numeric, unobstructed, read_bit, _TITLES
from .plc_reconcile import geometry


def check_fields(fields):
    required = dict(primary_read="confirmed", area="MW", data_format="16-bit Signed", input_enabled=False,
                    primary_write="absent", safety="absent", restriction="无",
                    notification="absent", password=False, alarm=False, constant=True,
                    dynamic=False, dynamic_lower="absent", dynamic_upper="absent", conversion="无")
    for key, expected in required.items():
        value = fields.get(key)
        if type(value) is not type(expected) or value != expected:
            raise ChangeConflict(f"只允许无联锁、无比例转换、固定限制的只读 MW，未核实 {key}")
    if any(not fields.get(k) for k in ("description", "lower", "upper", "integer_digits", "decimals", "device")):
        raise ChangeConflict("缺少描述、设备、固定上下限或显示位数")
    if fields.get("primary_read_address") != "MW-" + offset(fields.get("offset")):
        raise ChangeConflict("偏移与主读址不一致")


def _capture(executor, main, page):
    if not reader._editor_title(main).startswith("EasyBuilder Pro V6.10.02.421s :"):
        raise ChangeConflict("仅验证中文 421s 版本")
    canvas = geometry(executor, page)
    if not canvas:
        raise ChangeConflict("原生枚举不可用，仅支持盘点")
    raw = reader._native_or_unavailable(executor, main, reader.read_canvas_native, page[1])
    if (not isinstance(raw, bytes) or int.from_bytes(raw[10:14], "little") != main.NativeWindowHandle
            or geometry(executor, page) != canvas):
        raise ChangeConflict("整页来源或几何未能核实")
    return canvas, verify_page(raw, canvas)


def read_page(executor, project, window_no):
    with reader._editor(executor) as (_, main):
        canvas, proof = _capture(executor, main, (project, window_no))
        return dict(project=project, window_no=window_no, snapshot=proof.snapshot,
                    widgets=[dict(w, object_ref=proof.ref(canvas, i)) for i, w in enumerate(canvas["widgets"], 1)])


def _open(executor, main, auto, canvas, index, part=30):
    import win32gui as g
    widget = unobstructed(canvas, index)
    if widget["type_id"] != part:
        raise ChangeConflict("原位换绑控件类型不符")
    editor = ChangeEditor(executor)
    view, point = editor.click_target(canvas, widget, auto, main)
    selection, seq = editor.copy_selection(auto, main, view)
    # No page capture here. It would discard the proven selection.
    if (g.GetForegroundWindow() != view["root"] or g.WindowFromPoint(point) != view["hwnd"]
            or reader._object_scope(main, canvas["project"]) != canvas["scope"]
            or executor._clipboard_sequence() != seq):
        raise ChangeConflict("单选、前台或可见性已变化")
    return selection, executor._open_widget_dialog(main, selected_view=view["hwnd"])


def _expected(page, index, selection, fields, new):
    check_fields(fields)
    return expected_mw(page, index, selection, device=fields["device"], description=fields["description"],
                       old=fields["offset"], new=new)


def plan(executor, **options):
    return _plan(executor, 30, **options)


def plan_lamp(executor, **options):
    return _plan(executor, 23, **options)


def _plan(executor, part, *, project, window_no, device, old_offset, new_offset,
         object_ref=None, snapshot=None, canvas_index=None):
    if part == 30:
        offset(old_offset)
        offset(new_offset)
    with reader._editor(executor) as (auto, main):
        canvas, page = _capture(executor, main, (project, window_no))
        index = page.resolve(canvas, snapshot=snapshot, canvas_index=canvas_index, object_ref=object_ref)
        selection, dlg = _open(executor, main, auto, canvas, index, part)
        try:
            fields = (read_bit(main.NativeWindowHandle, dlg, 23) if part == 23
                      else read_numeric(main.NativeWindowHandle, dlg))
            if fields["device"] != device or fields["offset"] != old_offset:
                raise ChangeConflict("设备或原地址与请求不符")
            if part == 23:
                expected_lamp(page, index, selection, fields, new_offset, executor)
            else:
                _expected(page, index, selection, fields, new_offset)
        finally:
            cancel(main.NativeWindowHandle, dlg, _TITLES[part])
        action = "rebind_plc_lamp" if part == 23 else "rebind_plc_mw"
        return remember_plan(executor, dict(plan_id=uuid4().hex, action=action, confirmed=0,
                                            project=project, window_no=window_no, state="planned",
                                            object_ref=page.ref(canvas, index), before=fields, new_offset=new_offset,
                                            device_table_hash=page.device_hash, rules=registry()[1]))


def execute(executor, entry):
    with reader._editor(executor) as (auto, main):
        root = main.NativeWindowHandle
        target = entry["project"], entry["window_no"]
        canvas, page = _capture(executor, main, target)
        index = page.resolve(canvas, object_ref=entry["object_ref"])
        if entry["device_table_hash"] != page.device_hash or entry["rules"] != registry()[1]:
            raise ChangeConflict("设备表或规则已变化")
        part = 23 if entry["action"] == "rebind_plc_lamp" else 30
        def read(dialog):
            return read_bit(root, dialog, part) if part == 23 else read_numeric(root, dialog)
        def predict(base, single, attrs, value):
            if part == 23:
                return expected_lamp(base, index, single, attrs, value, executor)
            return _expected(base, index, single, attrs, value)
        selection, dlg = _open(executor, main, auto, canvas, index, part)
        fields = read(dlg)
        if fields != entry["before"]:
            raise ChangeConflict("属性与预检不一致")
        new = entry["new_offset"]
        proof = predict(page, selection, fields, new)
        desired = dict(fields, offset=new, primary_read_address=fields["area"]+"-"+new)
        edit = executor._require_control(dlg.EditControl(AutomationId="2510"), "主偏移")
        _verify_property_point(dlg, edit)
        entry["attempted"] = True
        executor._write_dialog_control(edit, "EditControl", new)
        if read(dlg) != desired or reader._object_scope(main, target[0]) != canvas["scope"]:
            raise ChangeConflict("确定前业务字段或页面不一致")
        _verify_property_visibility(executor, dlg)
        button = executor._require_control(dlg.ButtonControl(AutomationId="1"), "确定")
        guard(root, dlg, _TITLES[part])
        if button.Name != "确定" or not button.IsEnabled:
            raise ChangeConflict("确定按钮不可用")
        _verify_property_point(dlg, button)
        button.Click()
        if not dlg.Disappears(maxSearchSeconds=executor.timeout, searchIntervalSeconds=.1):
            raise ChangeConflict("确定后属性窗口未关闭")
        after, current = _capture(executor, main, target)
        proof.verify(current.raw)
        if after != canvas or current.device_hash != page.device_hash:
            raise ChangeConflict("几何、设备表或图层变化")
        again, reopened = _open(executor, main, auto, after, index, part)
        actual = read(reopened)
        if actual != desired:
            raise ChangeConflict("重开属性核对失败")
        # Verify the new single record against the already checked page.
        predict(current, again, actual, fields["offset"]).verify(page.raw)
        cancel(root, reopened, _TITLES[part])
        entry["verified"] = actual
