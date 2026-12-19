import asyncio
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
import struct
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from core import canvas_changes as changes
from core import ebpro_canvas_reader as reader
from core import ebpro_change_editor as ui
from core.clipboard_translation import exact_records, translate_clipboard_archive
from core.ebpro_executor import EBProExecutor
from core.public_messages import public_text
from core.tool_catalog import TOOL_ROUTES


EditorPort = ui.ChangeEditor
TEMPLATES = Path(__file__).resolve().parents[1] / "templates"


def template(kind):
    return next(TEMPLATES.glob(kind + "_*.bin")).read_bytes()


class Editor:
    """Use actual single-control records; emulate only editor state and user actions."""
    def __init__(self):
        self.objects = [template("bit_switch"), translate_clipboard_archive(template("bit_switch"), 20, 50)]
        self.info = {"scope": "project-session", "project": "工程.emtp", "active": 12,
                     "windows": [{"window_no": n, "name": str(n)} for n in (3, 10, 12)],
                     "startup": 10, "complete": True, "references": [], "pages": {10:"a", 12:"b"}}
        self.events = []
        self.after_edit = None

    def session(self):
        return nullcontext()

    def canvas(self):
        entries = []
        for raw in self.objects:
            (kind, x, y, w, h), _ = changes.record_info(raw)[0]
            entries.append((0x19, x, y, x+w-1, y+h-1))
        cv = reader._canvas_from_entries({"project": self.info["project"], "window_no": 12}, entries)
        if self.objects:
            archive = bytearray(self.objects[0])
            for raw in self.objects[1:]:
                _, _, start, end = exact_records(raw)[0]
                archive.extend(b"\x01\x80" + raw[start:end])
            struct.pack_into("<H", archive, 101, len(entries))
        return changes.identify(cv, self.info["scope"], bytes(archive) if self.objects else b"")

    def select(self, before, target):
        self.i = before["widgets"].index(target)
        self.events.append("select")

    def edit_selected(self, action, fields, target):
        self.events.append(action)
        if action == "delete_object":
            self.objects.pop(self.i)
        else:
            raw = self.objects[self.i]
            text = fields["description"].encode("utf-16-le")
            self.objects[self.i] = raw[:0x7c] + bytes([len(text)//2]) + text + raw[0x7d+2*raw[0x7c]:]
        if self.after_edit:
            self.after_edit()

    def window_audit(self, number=None):
        return deepcopy(self.info)

    def directory(self):
        return deepcopy(self.info)

    def switch(self, number):
        self.events.append(("switch", number))
        self.info["active"] = number

    def delete_window(self, audit, number):
        assert self.info["active"] != number
        self.events.append(("delete_window", number))
        self.info["windows"] = [w for w in self.info["windows"] if w["window_no"] != number]
        self.info["pages"].pop(number, None)


class LegacyPage(Editor):
    """Native canvas enumeration remains available on a mixed hand-built page."""
    def __init__(self):
        super().__init__()
        self.rows = [
            dict(type="rectangle", type_id=4, x=0, y=0, width=1024, height=600),
            dict(type="bit_switch", type_id=25, x=50, y=60, width=60, height=40, address="LB-10"),
            dict(type="bit_switch", type_id=25, x=160, y=60, width=60, height=40, address="LB-11"),
            dict(type="unknown", type_id=201, x=80, y=200, width=200, height=80),
        ]

    def canvas(self):
        return changes.identify(dict(project=self.info["project"], window_no=135, count=len(self.rows),
                                     widgets=deepcopy(self.rows)), self.info["scope"])

    def edit_selected(self, action, fields, target):
        self.events.append(action)
        if action == "delete_object":
            self.rows.pop(self.i)
        else:
            self.rows[self.i].update(fields)
            if target["type"] == "text" and "label" in fields:
                self.rows[self.i]["width"] += 25


class ChangeTests(unittest.TestCase):
    def setUp(self):
        self.executor = EBProExecutor()
        self.port = Editor()
        mock = patch.object(ui, "ChangeEditor", return_value=self.port)
        mock.start()
        self.addCleanup(mock.stop)

    def plan(self, action="delete_object", **options):
        if action != "delete_window" and "object_ref" not in options:
            options["object_ref"] = self.port.canvas()["widgets"][0]["object_ref"]
        return self.executor.plan_hmi_change(action, **options)

    def apply(self, p, **opts):
        return self.executor.apply_hmi_change(p["plan_id"], **opts)

    def test_real_record_identity_update_preserves_sibling_and_order(self):
        before = self.port.objects[1]
        p = self.plan("update_object", changes={"description": "水温"})
        with patch.object(self.port, "after_edit", lambda: self.assertTrue(self.executor.is_busy)):
            self.assertEqual(self.apply(p)["confirmed"], 1)
        self.assertEqual(self.port.canvas()["widgets"][0]["description"], "水温")
        self.assertEqual(before, self.port.objects[1])

    def test_editor_checks_property_owner_and_original_description(self):
        main, dlg = Mock(), Mock()
        main.WindowControl.return_value = dlg
        exec_mock = Mock()
        exec_mock._open_widget_dialog.return_value = dlg
        exec_mock._clipboard_sequence.return_value = 18
        exec_mock._require_control.side_effect = lambda c, _: c
        field = dlg.EditControl.return_value.GetValuePattern.return_value
        field.Value = "旧值"
        port = EditorPort(exec_mock)
        view = {"hwnd":4, "root":1, "window_no":12, "project":"工程",
                "left":0,"top":0,"right":800,"bottom":480}
        port.selected = view, (150,100), 18, {}
        with (patch.object(reader, "_editor", side_effect=lambda _: nullcontext((Mock(), main))),
              patch.object(ui.canvas_drop, "_active_view", return_value=view),
              patch("win32gui.GetForegroundWindow", return_value=1),
              patch("win32gui.WindowFromPoint", return_value=4),
              patch("core.ebpro_change_editor.get_related_window", return_value=1)):
            with self.assertRaises(changes.ChangeConflict):
                port.edit_selected("update_object", {"description":"新值"}, {"type":"bit_switch","description":"不同的值"})
            exec_mock._apply_dialog_properties.assert_not_called()
            port.edit_selected("update_object", {"description":"新值"}, {"type":"bit_switch","description":"旧值"})
            exec_mock._open_widget_dialog.assert_called_with(main, selected_view=view["hwnd"])
            exec_mock._apply_dialog_properties.assert_called_once_with(
                dlg, {"description":"新值"}, widget_type="bit_switch", original_label=None)

    def test_label_binding_reopens_selected_object_and_leaves_mismatch_for_review(self):
        main, dlg, opened = Mock(), Mock(), Mock()
        view = {"hwnd": 4, "root": 1, "window_no": 10, "project": "试验",
                "left": 0, "top": 0, "right": 800, "bottom": 480}
        options = {"label_tag": "照明"}
        original = {"type": "bit_lamp", "x": 40, "y": 50, "width": 90, "height": 40}
        resized = changes.identify({"project": "试验", "window_no": 10, "count": 1,
                                    "widgets": [{**original, "width": 133}]}, "test")
        for mismatch in (False, True):
            ex = Mock(timeout=2)
            port = EditorPort(ex)
            port.selected = view, (100, 100), 18, {}
            port.selected_page = "test", 1
            ex._clipboard_sequence.return_value = 18
            ex._open_widget_dialog.side_effect = [dlg, opened]
            ex._require_control.side_effect = lambda control, name: control
            if mismatch:
                ex._dialog_label_tag.side_effect = ValueError("重开后的标签名不匹配")
            opened.reset_mock()
            with (self.subTest(mismatch=mismatch),
                  patch.object(port, "canvas", return_value=resized),
                  patch.object(port, "select") as select,
                  patch.object(reader, "_editor", return_value=nullcontext((Mock(), main))),
                  patch.object(ui.canvas_drop, "_active_view", return_value=view),
                  patch("win32gui.GetForegroundWindow", return_value=1),
                  patch("win32gui.WindowFromPoint", return_value=4), patch("core.ebpro_change_editor.get_related_window", return_value=1)):
                if mismatch:
                    with self.assertRaisesRegex(ValueError, "标签名"):
                        port.edit_selected("update_object", options, original)
                    opened.ButtonControl.assert_not_called()
                else:
                    port.edit_selected("update_object", options, original)
                    opened.ButtonControl.assert_called_once_with(AutomationId="2")
                    opened.ButtonControl.return_value.Click.assert_called_once_with()
            ex._dialog_label_tag.assert_called_once_with(opened, "bit_lamp", options["label_tag"], write=False)
            select.assert_called_once_with(resized, resized["widgets"][0])

    def test_font_notice_is_reported_without_dismissing_it(self):
        with (patch("core.ebpro_table_import._windows", side_effect=lambda check: [9] if check(9) else []),
              patch("win32gui.GetClassName", return_value="#32770"),
              patch("win32gui.GetWindowText", return_value="EasyBuilder Pro"),
              patch("win32gui.GetAncestor", return_value=1),
              patch("win32gui.GetDlgItemText", return_value="某些文字可能无法使用所选的字体正确显示. 请考虑其他字体."),
              patch("win32gui.PostMessage") as send, self.assertRaisesRegex(changes.ChangeConflict, "字体")):
            with ui._label_font_feedback(1):
                raise ValueError("未找到属性窗口")
        send.assert_not_called()

    def test_overlap_rejected_before_selection(self):
        self.port.objects[1] = self.port.objects[0]
        with self.assertRaises(changes.ChangeConflict):
            self.plan()
        self.assertEqual(self.port.events, [])

    def test_confirm_cancel_and_duplicate_apply(self):
        p = self.plan()
        with self.assertRaisesRegex(ValueError, "确认"):
            self.apply(p)
        self.assertEqual(self.apply(p, confirm=True)["state"], "applied")
        with self.assertRaises(changes.ChangeConflict):
            self.apply(p, confirm=True)
        self.assertEqual(self.port.events.count("delete_object"), 1)
        q = self.plan()
        self.assertEqual(self.apply(q, cancel=True)["state"], "cancelled")
        with self.assertRaises(changes.ChangeConflict):
            self.apply(q, confirm=True)

    def test_simultaneous_confirmations_only_write_once(self):
        p = self.plan()
        def submit(_):
            try:
                return self.apply(p, confirm=True)["state"]
            except changes.ChangeConflict:
                return "conflict"
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(submit, range(2)), ["applied", "conflict"])
        self.assertEqual(self.port.events.count("delete_object"), 1)

    def test_stale_content_project_and_order(self):
        for mutate in (lambda: self.port.objects.reverse(), lambda: self.port.info.update(scope="另一个工程")):
            p = self.plan()
            mutate()
            with self.assertRaises(changes.ChangeConflict):
                self.apply(p, confirm=True)
        self.assertEqual(self.port.events, [])

    def test_unrecognized_field(self):
        with self.assertRaisesRegex(ValueError, "字段"):
            self.plan("update_object", changes={"font": "Arial"})
        self.assertEqual(self.port.events, [])

    def test_legacy_page_changes_and_removal_without_replacing_controls(self):
        page = LegacyPage()
        with patch.object(ui, "ChangeEditor", return_value=page):
            for index, fields in ((1, {"device": "MODBUS RTU", "address": "4x-100",
                                       "label": "上升", "mode": "切换开关"}),
                                  (2, {"address":"LB-200"})):
                current = page.canvas()
                self.assertFalse(current["verified_objects"])
                p = self.executor.plan_hmi_change("update_object", object_ref=current["widgets"][index]["object_ref"],
                                                  changes=fields)
                self.assertEqual(self.apply(p)["confirmed"], 1)
                for key, value in fields.items():
                    self.assertEqual(page.rows[index][key], value)
            ref = page.canvas()["widgets"][1]["object_ref"]
            p = self.executor.plan_hmi_change("delete_object", object_ref=ref)
            self.assertEqual(self.apply(p, confirm=True)["confirmed"], 1)
        self.assertEqual([w["type"] for w in page.rows], ["rectangle", "bit_switch", "unknown"])
        self.assertEqual(page.rows[1]["address"], "LB-200")

    def test_legacy_text_label_may_resize_without_moving_its_origin(self):
        page = LegacyPage()
        page.rows[1].update(type="text", type_id=21, label="a")
        with patch.object(ui, "ChangeEditor", return_value=page):
            p = self.executor.plan_hmi_change("update_object", object_ref=page.canvas()["widgets"][1]["object_ref"],
                                              changes={"label":"温度设定"})
            self.assertEqual(self.apply(p)["confirmed"], 1)
        self.assertEqual((page.rows[1]["width"], page.rows[1]["label"]), (85, "温度设定"))

    def test_update_existing_label_tag_plans_and_checks_the_requested_name(self):
        page = LegacyPage()
        page.rows[1]["label_tag"] = "原标签"
        with patch.object(ui, "ChangeEditor", return_value=page):
            target = page.canvas()["widgets"][1]["object_ref"]
            options = {"object_ref": target, "changes": {"label_tag": "新标签"}}
            plan = self.executor.plan_hmi_change("update_object", **options)
            with patch.object(page, "edit_selected"), self.assertRaisesRegex(changes.ChangeConflict, "label_tag"):
                self.apply(plan)
            plan = self.executor.plan_hmi_change("update_object", **options)
            self.assertEqual(self.apply(plan)["confirmed"], 1)
        self.assertEqual(page.rows[1]["label_tag"], "新标签")

    def test_legacy_center_conflict_is_rejected_before_editing(self):
        page = LegacyPage()
        page.rows[-1].update(x=80, y=80)
        with patch.object(ui, "ChangeEditor", return_value=page):
            ref = page.canvas()["widgets"][1]["object_ref"]
            for action, fields in (("delete_object", None), ("update_object", {"address":"LB-12"})):
                with self.assertRaisesRegex(changes.ChangeConflict, "中心"):
                    self.executor.plan_hmi_change(action, object_ref=ref, changes=fields)
        self.assertEqual(page.events, [])

    def test_numeric_type_without_display_name_requires_exact_class_and_explicit_fields(self):
        page = LegacyPage()
        page.rows[-1]["class_name"] = "CPartObject"
        before = page.canvas()
        target = before["widgets"][-1]
        fields = {"properties":{"一般属性":{"说明":"示例"}}}
        # An unfamiliar class member can have a concrete numeric type and
        # measured bounds without being assigned a friendly control name.
        selection = {"source_window":135, "count":1, "object_count":1,
                     "widgets":[{**target, "type":None}]}
        with (patch.object(reader, "parse_clipboard_objects", return_value=selection),
              patch.object(ui, "record_info", return_value=[])):
            self.assertEqual(ui._selected_widget(b"sample", before, target)["type_id"], 201)
            for different in ({"class_name":"CDrawObject"}, {"type_id":202}, {"width":201}):
                with self.assertRaises(changes.ChangeConflict):
                    ui._selected_widget(b"sample", before, {**target, **different})
        ref = target["object_ref"]
        with patch.object(ui, "ChangeEditor", return_value=page):
            with self.assertRaisesRegex(ValueError, "properties"):
                self.executor.plan_hmi_change("update_object", object_ref=ref, changes={"mode":"开关"})
            p = self.executor.plan_hmi_change("update_object", object_ref=ref, changes=fields)
            self.assertEqual(self.apply(p)["state"], "applied")
            p = self.executor.plan_hmi_change("delete_object", object_ref=page.canvas()["widgets"][-1]["object_ref"])
            self.assertEqual(self.apply(p, confirm=True)["state"], "applied")

    def test_local_address_disagreement_is_reported_and_external_uses_dialog_readback(self):
        page = LegacyPage()
        with patch.object(ui, "ChangeEditor", return_value=page):
            ref = page.canvas()["widgets"][1]["object_ref"]
            p = self.executor.plan_hmi_change("update_object", object_ref=ref, changes={"address":"LB-13"})
            with patch.object(page, "edit_selected"), self.assertRaisesRegex(changes.ChangeConflict, "address"):
                self.apply(p)
            # Legacy mixed-page readback omits the external address.
            p = self.executor.plan_hmi_change("update_object", object_ref=ref,
                                              changes={"address":"BenchA:M-100"})
            def write(*args):
                del page.rows[1]["address"]
                page.rows[1]["device"] = "BenchA"
            page.read_binding = Mock(return_value=dict(device="BenchA", primary_write_address="M-00100"))
            with patch.object(page, "edit_selected", side_effect=write):
                receipt = self.apply(p)
            self.assertEqual(receipt["confirmed"], 1)
            self.assertEqual(receipt["readback"], dict(device="BenchA", address="M-00100", source="property_dialog"))
            page.read_binding.assert_called_once_with(page.canvas(), 2)

    def test_external_address_requires_independent_evidence_after_ok(self):
        for observation in (None, {}, dict(device="BenchS7"), dict(device="Local HMI", primary_read_address="LW-12"),
                            dict(device="BenchS7", primary_read_address="DBDn-20012", data_format="32-bit Float")):
            page = LegacyPage()
            page.rows[1].update(type="numeric", type_id=30, address="LW-12")
            page.read_binding = Mock(return_value=observation)
            def write(*args):
                del page.rows[1]["address"]
                page.rows[1]["device"] = "BenchS7"
            with (self.subTest(observation=observation), patch.object(ui, "ChangeEditor", return_value=page),
                  patch.object(page, "edit_selected", side_effect=write) as edit):
                ref = page.canvas()["widgets"][1]["object_ref"]
                plan = self.executor.plan_hmi_change("update_object", object_ref=ref, changes={
                    "device": "BenchS7", "address": "DBDn-20008", "properties": {"格式": {"1952": "32-bit Float"}}})
                with self.assertRaises(changes.ChangeConflict) as failed:
                    self.apply(plan)
                self.assertEqual(failed.exception.details["state"], "needs_review")
                self.assertEqual(failed.exception.details["confirmed"], 0)
                with self.assertRaises(changes.ChangeConflict):
                    self.apply(plan)
                edit.assert_called_once()

    def test_external_readback_checks_device_and_address_despite_properties(self):
        page = LegacyPage()
        page.rows[1]["mode"] = "复归型"
        page.read_binding = Mock()
        fields = dict(device="BenchA", address="M-100", properties={"一般属性": {"1151": "复归型"}})
        with patch.object(ui, "ChangeEditor", return_value=page):
            ref = page.canvas()["widgets"][1]["object_ref"]
            receipt = self.apply(self.executor.plan_hmi_change("update_object", object_ref=ref, changes=fields))
            self.assertEqual(receipt["readback"], dict(device="BenchA", address="M-100", mode="复归型", source="canvas"))
            for change in (dict(device="BenchB"), dict(address="M-101")):
                with self.subTest(change=change), patch.object(page, "edit_selected"):
                    ref = page.canvas()["widgets"][1]["object_ref"]
                    plan = self.executor.plan_hmi_change("update_object", object_ref=ref, changes={**fields, **change})
                    with self.assertRaisesRegex(changes.ChangeConflict, "PLC"):
                        self.apply(plan)
        page.read_binding.assert_not_called()

    def test_rebinding_preserves_input_permission_and_numeric_format(self):
        page = LegacyPage()
        defaults = dict(input_enabled=False, data_format="32-bit Float")
        page.rows[1].update(type="numeric", type_id=30, blob_properties=defaults)
        fields = dict(device="BenchS7", address="DBDn-20008")
        def write(*args):
            page.rows[1].update(fields, blob_properties={**defaults, **mutation})
        with patch.object(ui, "ChangeEditor", return_value=page), patch.object(page, "edit_selected", side_effect=write):
            for mutation in ({}, dict(input_enabled=True), dict(data_format="32-bit Signed")):
                page.rows[1]["blob_properties"] = defaults
                ref = page.canvas()["widgets"][1]["object_ref"]
                plan = self.executor.plan_hmi_change("update_object", object_ref=ref, changes=fields)
                if mutation:
                    with self.assertRaisesRegex(changes.ChangeConflict, next(iter(mutation))):
                        self.apply(plan)
                else:
                    self.assertEqual(self.apply(plan)["readback"], dict(source="canvas", **fields, **defaults))

    def test_changed_page_during_property_readback_blocks_confirmation(self):
        page = LegacyPage()
        page.rows[1].pop("address")
        def read(*args):
            page.rows[-1]["x"] += 1
            return dict(device="BenchA", primary_write_address="M-100")
        page.read_binding = read
        with patch.object(ui, "ChangeEditor", return_value=page), patch.object(page, "edit_selected"):
            ref = page.canvas()["widgets"][1]["object_ref"]
            plan = self.executor.plan_hmi_change("update_object", object_ref=ref,
                                                 changes=dict(device="BenchA", address="M-100"))
            with self.assertRaisesRegex(changes.ChangeConflict, "核对 PLC 属性期间"):
                self.apply(plan)

    def test_address_only_change_checks_known_display_settings_and_unverified_siblings(self):
        for location, field, value in ((1, "decimal_places", 2), (1, "device_max", 450),
                                       (1, "font_size", 26), (2, "label_enabled", True)):
            page = LegacyPage()
            page.rows[1].update(type="numeric", type_id=29, device="BenchFX", address="D-120",
                                blob_properties=dict(input_enabled=True, data_format="16-bit Signed",
                                                     decimal_places=1, device_max=400, font_size=18))
            page.rows[2]["blob_properties"] = dict(label_enabled=False)
            fields = dict(device="BenchFX", address="D-122")
            def edit(*args):
                page.rows[1].update(fields)
                page.rows[location]["blob_properties"][field] = value
            with (self.subTest(field=field), patch.object(ui, "ChangeEditor", return_value=page),
                  patch.object(page, "edit_selected", side_effect=edit)):
                ref = page.canvas()["widgets"][1]["object_ref"]
                plan = self.executor.plan_hmi_change("update_object", object_ref=ref, changes=fields)
                with self.assertRaisesRegex(changes.ChangeConflict, field if location == 1 else "其他控件"):
                    self.apply(plan)

    def test_primary_and_safety_bindings_must_both_be_read_back(self):
        page = LegacyPage()
        fields = dict(device="BenchA", address="M-100",
                      properties={"安全": {"device": "BenchB", "address": "M-200"}})
        page.read_binding = Mock(return_value=dict(device="BenchA", primary_write_address="M-100",
                                                   safety_device="BenchB", safety_address="M-200"))
        with patch.object(ui, "ChangeEditor", return_value=page):
            ref = page.canvas()["widgets"][1]["object_ref"]
            receipt = self.apply(self.executor.plan_hmi_change("update_object", object_ref=ref, changes=fields))
            self.assertEqual(receipt["readback"], dict(device="BenchA", address="M-100", security_device="BenchB",
                                                       security_address="M-200", source="property_dialog"))
            page.read_binding.return_value["safety_address"] = "M-201"
            ref = page.canvas()["widgets"][1]["object_ref"]
            pending = self.executor.plan_hmi_change("update_object", object_ref=ref, changes=fields)
            with self.assertRaisesRegex(changes.ChangeConflict, "PLC 地址"):
                self.apply(pending)

    def test_unavailable_device_diagnostic_survives_plan_error(self):
        page = LegacyPage()
        with (patch.object(ui, "ChangeEditor", return_value=page),
              patch.object(page, "edit_selected", side_effect=ValueError("设备没有可选项 'PLC A'。"))):
            ref = page.canvas()["widgets"][1]["object_ref"]
            p = self.executor.plan_hmi_change("update_object", object_ref=ref, changes={"address":"PLC A:M-1"})
            with self.assertRaisesRegex(changes.ChangeConflict, "设备没有可选项 'PLC A'") as caught:
                self.apply(p)
            self.assertEqual(caught.exception.details["confirmed"], 0)

    def test_selection_proves_one_object_without_changing_paste_configuration(self):
        raw = template("bit_switch")
        before = {"project":"工程", "scope":"scope", "window_no":10, "verified_objects":False}
        widget = reader.parse_clipboard_objects(raw)["widgets"][0]
        x = widget["x"] + widget["width"] // 2
        y = widget["y"] + widget["height"] // 2
        main, auto = Mock(ProcessId=123), Mock()
        view = dict(project="工程", window_no=10, hwnd=7, left=0, top=0, right=1024, bottom=600,
                    _projection=((0,0), 1.25, None))
        executor = Mock(base_x=3, base_y=7, paste_index=2)
        executor._clipboard_sequence.side_effect = [10, 11, 11, 11]
        port = EditorPort(executor)
        with (patch.object(reader, "_editor", return_value=nullcontext((auto, main))),
              patch.object(reader, "_object_scope", return_value="scope"),
              patch.object(reader, "_poll", side_effect=lambda _, fn:fn()),
              patch.object(ui.canvas_drop, "_active_view", return_value=view),
              patch.object(ui.canvas_drop, "_canvas_coordinates", side_effect=[(0,0), (x-1,y), (x,y)]),
              patch("win32gui.WindowFromPoint", return_value=7),
              patch("win32clipboard.GetClipboardOwner", return_value=27),
              patch("win32process.GetWindowThreadProcessId", return_value=(1,123)),
              patch.object(reader, "capture_custom_formats", return_value=[(5,"EBClipboardObject",raw)]),
              patch.object(ui, "record_info", return_value=[])):
            port.select(before, widget)
            auto.Click.assert_called_once_with(round(1.25*x)+1,round(1.25*y),waitTime=.1)
            auto.ControlFromHandle.return_value.SendKeys.assert_called_once_with("{Ctrl}c", waitTime=.12)
            self.assertEqual((executor.base_x,executor.base_y,executor.paste_index), (3,7,2))
            for changed in ({"type_id":29}, {"x":widget["x"] + 1}, {"width":widget["width"] - 1}):
                with self.assertRaises(changes.ChangeConflict):
                    ui._selected_widget(raw, before, {**widget,**changed})
            with self.assertRaises(changes.ChangeConflict):
                ui._selected_widget(raw,{**before,"window_no":135},widget)
            multi = bytearray(raw)
            struct.pack_into("<H",multi,101,2)
            with self.assertRaises(changes.ChangeConflict):
                ui._selected_widget(bytes(multi),before,widget)

    def test_uncertain_result_requires_review_and_never_retries(self):
        def interrupted():
            raise OSError("unknown")
        self.port.after_edit = interrupted
        p = self.plan()
        with self.assertRaises(changes.ChangeConflict) as failed:
            self.apply(p, confirm=True)
        self.assertEqual(failed.exception.details["state"], "needs_review")
        self.assertEqual(failed.exception.details["confirmed"], 0)
        self.assertEqual(len(self.port.objects), 1)
        with self.assertRaises(changes.ChangeConflict):
            self.apply(p, confirm=True)
        self.assertEqual(self.port.events.count("delete_object"), 1)

    def test_sibling_change_after_write_requires_review(self):
        self.port.after_edit = lambda: self.port.objects.reverse()
        with self.assertRaises(changes.ChangeConflict) as failed:
            self.apply(self.plan("update_object", changes={"description": "压力"}))
        self.assertEqual(failed.exception.details["state"], "needs_review")

    def test_permission_error_does_not_block_a_new_plan(self):
        p = self.plan()
        with patch.object(self.port, "select", side_effect=PermissionError()), self.assertRaises(PermissionError):
            self.apply(p, confirm=True)
        self.assertEqual(self.port.events, [])
        self.assertEqual(self.apply(self.plan(), confirm=True)["state"], "applied")

    def test_protect_startup_reserved_and_last_usable(self):
        for n in (3, 10):
            with self.assertRaises(ValueError):
                self.plan("delete_window", window_no=n)
        self.port.info.update(windows=[{"window_no":12, "name":"唯一页"}])
        with self.assertRaisesRegex(ValueError, "至少"):
            self.plan("delete_window", window_no=12)

    def test_navigation_underlay_direct_macro_and_unknown_refs(self):
        for source in ("功能键", "直接窗口", "底层窗口", "宏 2"):
            self.port.info["references"] = [{"source":source, "target":12}]
            p = self.plan("delete_window", window_no=12)
            self.assertEqual(p["state"], "needs_review")
            self.assertIn(source, p["message"])
            with self.assertRaises(changes.ChangeConflict):
                self.apply(p, confirm=True)
        self.assertEqual(ui._macro_refs(2, "OpenWindow(12)")[0][0]["target"], 12)
        self.assertTrue(ui._macro_refs(2, "OpenWindow(var)")[1])
        self.assertFalse(ui._macro_refs(2, "macro_command main()\nshort v\nv=1\nend macro_command")[1])
        self.assertTrue(ui._macro_refs(2, "macro_command main()\nexternal=1\nend macro_command")[1])
        self.port.info.update(references=[], complete=False)
        self.assertEqual(self.plan("delete_window", window_no=12)["state"], "needs_review")
        self.assertEqual(self.port.events, [])

    def test_extract_real_navigation_and_direct_window_targets(self):
        def sample(kind):
            raw = template(kind)
            (_, x, y, w, h), _ = changes.record_info(raw)[0]
            return raw, [(raw[exact_records(raw)[0][2]], x, y, x+w-1, y+h-1)], 10
        for kind in ("function_key", "direct_window"):
            refs, _, checksum = ui._window_content(*sample(kind))
            self.assertIsInstance(refs[0]["target"], int)
            self.assertTrue(checksum)
        self.assertTrue(ui._window_content(*sample("indirect_window"))[1])

    def test_delete_active_window_switches_and_checks_directory(self):
        p = self.plan("delete_window", window_no=12)
        self.assertEqual(self.apply(p, confirm=True)["state"], "applied")
        self.assertEqual(self.port.events, [("switch", 10), ("delete_window", 12)])

    def test_window_removed_but_other_page_changed_is_partial(self):
        p = self.plan("delete_window", window_no=12)
        sibling_plan = self.plan()
        remove = self.port.delete_window
        def remove_and_change(audit, number):
            remove(audit, number)
            self.port.info["pages"][10] = "其他页面已改变"
        with patch.object(self.port, "delete_window", side_effect=remove_and_change):
            with self.assertRaises(changes.ChangeConflict) as err:
                self.apply(p, confirm=True)
        self.assertEqual(err.exception.details["confirmed"], 1)
        self.assertEqual(err.exception.details["state"], "needs_review")
        with self.assertRaises(changes.ChangeConflict):
            self.apply(sibling_plan, confirm=True)

    def test_window_cancel_and_stale_reference(self):
        p = self.plan("delete_window", window_no=12)
        self.assertEqual(self.apply(p, cancel=True)["state"], "cancelled")
        q = self.plan("delete_window", window_no=12)
        self.port.info["references"].append({"source":"宏 1","target":12})
        with self.assertRaises(changes.ChangeConflict):
            self.apply(q, confirm=True)
        self.assertEqual(self.port.events, [])

    def test_rest_mcp_cli_contract(self):
        from server.api_mcp_server import create_app, MCP_INSTRUCTIONS
        import mcp_cli
        app = create_app(self.executor, "change-test", lambda _: None)
        headers = {"X-API-Key":"change-test"}
        client = TestClient(app, base_url="http://127.0.0.1")
        self.addCleanup(client.close)
        req = {"action":"delete_object", "object_ref":self.port.canvas()["widgets"][0]["object_ref"]}
        plan_url = TOOL_ROUTES["plan_hmi_change"][1]
        apply_url = TOOL_ROUTES["apply_hmi_change"][1]
        self.assertEqual(client.post(plan_url, json=req).status_code, 401)
        p = client.post(plan_url, headers=headers, json=req).json()
        self.port.objects.reverse()
        self.assertEqual(client.post(apply_url, headers=headers, json={"plan_id":p["plan_id"],"confirm":True}).status_code, 409)
        req.update(object_ref=self.port.canvas()["widgets"][0]["object_ref"],action="update_object",changes={"x":0})
        self.assertEqual(client.post(plan_url, headers=headers, json=req).status_code, 422)
        args = {"action":"delete_window","window_no":12}
        reply = asyncio.run(app.state.mcp.call_tool("plan_hmi_change", args))
        p = json.loads(reply[0].text)
        reply = asyncio.run(app.state.mcp.call_tool("apply_hmi_change", {"plan_id":p["plan_id"],"cancel":True}))
        self.assertEqual(json.loads(reply[0].text)["state"], "cancelled")
        with (patch.object(mcp_cli, "_ensure_service_endpoint"), patch.object(mcp_cli, "_resolve_api_key", return_value="test"),
              patch.object(mcp_cli, "_http_json", return_value={}) as http):
            mcp_cli.invoke_tool("plan_hmi_change", args)
            self.assertTrue(http.call_args.args[1].endswith(plan_url))
            self.assertEqual(http.call_args.kwargs["body"], args)
        with patch.object(mcp_cli, "_ensure_service_endpoint") as connect:
            with self.assertRaises(ValueError):
                mcp_cli.invoke_tool("apply_hmi_change", {"plan_id":p["plan_id"], "confirm":"yes"})
            connect.assert_not_called()
        self.assertTrue(350 <= len(MCP_INSTRUCTIONS) <= 500)
        self.assertEqual(public_text(MCP_INSTRUCTIONS), MCP_INSTRUCTIONS)
