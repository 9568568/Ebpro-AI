"""Property editing tests with simulated UIA controls; no real desktop mutation."""
from contextlib import nullcontext
import ctypes
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from core import ebpro_executor as module
from core import windows_input
from server.api_mcp_server import WidgetItem


class Control:
    def __init__(self, kind, aid="", name="", value="", items=None):
        self.ControlTypeName = kind
        self.AutomationId, self.Name, self.value = aid, name, value
        self.IsEnabled, self.IsOffscreen, self.ClassName = True, False, "Edit"
        self.items, self.keys, self.clicks = items or [], [], 0

    def Exists(self, **kwargs):
        return True

    def SetFocus(self):
        pass

    def SendKeys(self, keys, **kwargs):
        self.keys.append(keys)

    def GetValuePattern(self):
        return SimpleNamespace(Value=self.value, SetValue=lambda text: setattr(self, "value", text))

    def GetTogglePattern(self):
        return SimpleNamespace(ToggleState=int(self.value))

    def GetSelectionItemPattern(self):
        return SimpleNamespace(IsSelected=bool(self.value))

    def Click(self):
        self.clicks += 1
        if self.ControlTypeName == "CheckBoxControl":
            self.value = not self.value
        elif self.ControlTypeName == "RadioButtonControl":
            self.value = True

    def Select(self, value):
        if value not in self.items:
            return False
        self.value = value
        return True

    def GetExpandCollapsePattern(self):
        return SimpleNamespace(Expand=lambda: None, Collapse=lambda: None, ExpandCollapseState=0)

    def ListControl(self):
        def item(Name, foundIndex=1):
            return SimpleNamespace(Exists=lambda *args: self.items.count(Name) >= foundIndex,
                                   IsOffscreen=False, Click=lambda **kw: self.Select(Name))
        return SimpleNamespace(Exists=lambda *args: True, ListItemControl=item)


class Dialog:
    def __init__(self):
        self.current = "一般属性"
        self.visited = []
        self.fields = {
            "一般属性": [Control("EditControl", "1174", "描述"),
                Control("ComboBoxControl", "1153", "模式", "无", ["无", "切换开关"]),
                Control("ComboBoxControl", "", " Down", "LW", ["LB", "LW"]),
                Control("EditControl", "2510", "Static", "0"),
                Control("CheckBoxControl", "1856", "输出反向", False),
                Control("RadioButtonControl", "1038", "位状态切换开关", False)],
            "标签": [Control("CheckBoxControl", "1272", "使用文字标签", False),
                     Control("EditControl", "9000", "文字内容")],
        }
        self.confirm = Control("ButtonControl", "1", "确定")

    def SetActive(self):
        pass

    def TabItemControl(self, Name):
        def click():
            self.current = Name
            self.visited.append(Name)
        return SimpleNamespace(Exists=lambda **kwargs: Name in self.fields, Click=click)

    def find(self, kind, **kwargs):
        key, value = next(iter(kwargs.items()))
        return next(control for control in self.fields[self.current]
                    if control.ControlTypeName == kind and getattr(control, key) == value)

    def EditControl(self, **kwargs):
        return self.find("EditControl", **kwargs)

    def ComboBoxControl(self, **kwargs):
        return self.find("ComboBoxControl", **kwargs)

    def CheckBoxControl(self, **kwargs):
        return self.find("CheckBoxControl", **kwargs)

    def ButtonControl(self, **kwargs):
        return self.confirm

    def Disappears(self, **kwargs):
        return self.confirm.clicks == 1


class BusinessPropertiesTests(unittest.TestCase):
    def test_nj_nx_root_selection_confirms_full_name_including_namespace(self):
        executor = self.runner
        name = "VAR://Training.Cells[2].Ready"
        self.assertEqual(executor.dialog_address(dict(device="Demo", address=name)), ("Demo", None, name))
        with self.assertRaises(ValueError):
            executor.dialog_address(dict(address=name))
        picker, field, cell = MagicMock(), MagicMock(), MagicMock()
        with patch.object(executor, "_require_control"), patch.object(executor, "_filter_tag_table") as search, \
                patch.object(executor, "_visible_tag_cell", return_value=cell), patch.object(executor, "_wait_value") as read:
            self.assertIs(executor._pick_tag_path(picker, field, name), cell)
        search.assert_called_once_with(field, name)
        cell.Click.assert_called_once()
        read.assert_called_once_with(field, "EditControl", name)

    def setUp(self):
        self.runner = module.EBProExecutor()
        self.widget = {"type": "bit_switch", "x": 50, "y": 50, "width": 120, "height": 60}

    def test_validation_preserves_all_fields_and_copies_nested_dict(self):
        widget = {**self.widget, "address": "LB-10", "label": "电机启动", "mode": "切换开关",
                  "description": "", "properties": {"一般属性": {"1153": "切换开关"}, "标签": {"1272": True}}}
        result = self.runner._validate_widget(widget)
        self.assertEqual(result, widget)
        widget["properties"]["标签"]["1272"] = False
        self.assertTrue(result["properties"]["标签"]["1272"])
        model = WidgetItem.model_validate(result)
        self.assertEqual(model.model_dump()["mode"], "切换开关")
        self.assertEqual(model.model_dump()["description"], "")

    def test_invalid_business_fields_are_rejected_before_paste(self):
        for fields in ({"address": "LB-abc"}, {"address": "LB10"}, {"label": 5},
                       {"mode": ""}, {"properties": {"一般属性": []}},
                       {"properties": {"一般属性": {"1174": {"nested": 1}}}}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.runner._validate_widget({**self.widget, **fields})
        self.assertFalse(self.runner._has_business_properties(self.widget))
        self.assertTrue(self.runner._has_business_properties({**self.widget, "description": ""}))

    def test_label_tag_preflight_preserves_style_and_requires_a_dialog(self):
        from core.plc_batch import binding
        source = {**self.widget, "label_tag": "运行指示", "blob_properties": {"label_size": 16}}
        widget = self.runner._validate_widget(WidgetItem.model_validate(source).model_dump())
        self.runner.validate_local_properties(widget, {})
        self.assertEqual(widget["label_tag"], source["label_tag"])
        self.assertEqual(widget["blob_properties"], source["blob_properties"])
        self.assertTrue(self.runner._has_business_properties(widget))
        self.assertIsNone(self.runner._extract_native_clipboard_blob(widget, paste_index=0))
        self.assertIsNone(binding({**self.widget, "device": "测试设备", "address": "Bench.Lamp",
                                   "label_tag": "运行指示"}))
        for fields in ({"label_tag": ""}, {"label_tag": 3}, {"label_tag": " A"},
                       {"label_tag": "名称\n第二行"}, {"label_tag": "名称", "label": "固定标题"},
                       {"label_tag": "名称", "blob_properties": {"label_state_1": "固定文字"}},
                       {"label_tag": "名称", "properties": {"标签": {"1545": False}}}):
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, "label_tag"):
                self.runner._validate_widget({**self.widget, **fields})

    def test_confirmed_styled_control_writes_only_the_label_tag_in_the_dialog(self):
        from core.canvas_changes import identify
        self.runner._batch_main_win = main = MagicMock()
        main.WindowControl.return_value.Exists.return_value = False
        source = {**self.widget, "address": "LB-10", "label_tag": "试验文字", "blob_properties": {"label_size": 16}}
        snapshot = identify({"project": "试验", "window_no": 10, "widgets": [dict(self.widget)]}, "scope")
        target, = snapshot["widgets"]
        with (patch.object(self.runner, "_ui_context", return_value=nullcontext()),
              patch.object(self.runner, "_checked_editor_hwnd"), patch.object(self.runner, "_prepare_payloads") as prepare,
              patch.object(self.runner, "_blob_paste_target"),
              patch.object(self.runner, "_send_standard_paste", side_effect=[False, True]),
              patch("core.ebpro_change_editor.ChangeEditor") as change):
            self.assertFalse(self.runner.place_single_widget(source, window_no=10))
            change.assert_not_called()
            port = change.return_value
            port.canvas.return_value = snapshot
            self.assertTrue(self.runner.place_single_widget(source, window_no=10))
        prepare.assert_called_with(source, absolute=True)
        port.select.assert_called_once_with(snapshot, target)
        port.edit_selected.assert_called_once_with("update_object", {"label_tag": "试验文字"}, target)

    def test_label_tag_chooses_the_owned_list_entry_and_reads_its_name(self):
        from core.tool_catalog import LABEL_TAG_WIDGET_TYPES
        for kind in LABEL_TAG_WIDGET_TYPES:
            dlg = Dialog()
            dlg.NativeWindowHandle = 70
            tab = "文字/批注" if kind == "text" else "标签"
            flag = Control("CheckBoxControl", "1545", "使用文字库 ", False)
            combo = Control("ComboBoxControl", "1546", value="LampLong : Lamp")
            combo.Click = MagicMock()
            dlg.fields[tab] = [flag, combo]
            picker = MagicMock()
            other, row = MagicMock(), MagicMock()
            other.ControlTypeName = row.ControlTypeName = "ListItemControl"
            row.Name, other.Name = "Lamp : 状态", "LampLong : Lamp"
            row.IsOffscreen = False
            row.Click.side_effect = lambda **_: setattr(combo, "value", row.Name)
            picker.ListControl.return_value.GetChildren.return_value = [other, row]
            with (self.subTest(kind=kind), patch.object(module.time, "sleep"),
                  patch.object(self.runner, "_visible_dialog_controls", side_effect=lambda d:
                               [(c, c.ControlTypeName) for c in d.fields[d.current]]),
                  patch("core.ebpro_table_import._windows", side_effect=lambda match: [h for h in (30, 40) if match(h)]),
                  patch("core.label_tag_binding.get_related_window", side_effect=lambda h, flag: 70 if h == 40 else 80),
                  patch("win32gui.GetClassName", return_value="#32770"), patch("win32gui.GetWindowText", return_value="设置窗口"),
                  patch("uiautomation.ControlFromHandle", return_value=picker) as found):
                self.runner._dialog_label_tag(dlg, kind, "Lamp", write=True)
                self.runner._dialog_label_tag(dlg, kind, "Lamp", write=False)
                self.assertTrue(flag.value)
                row.Click.assert_called_once_with(simulateMove=False)
                other.Click.assert_not_called()
                found.assert_called_once_with(40)
                combo.value = other.Name
                with self.assertRaisesRegex(ValueError, "不一致"):
                    self.runner._dialog_label_tag(dlg, kind, "Lamp", write=False)
                picker.ListControl.return_value.GetChildren.return_value = [other, row, row]
                with self.assertRaisesRegex(ValueError, "唯一"):
                    self.runner._dialog_label_tag(dlg, kind, "Lamp", write=True)
                self.assertEqual(row.Click.call_count, 1)

    def test_label_names_and_text_can_each_contain_the_picker_separator(self):
        from core import label_tag_binding as picker
        rendered = "Test : A : text"
        for catalog, requested, expected in (({rendered: {"Test : A"}}, "Test", False),
                                               ({rendered: {"Test : A"}}, "Test : A", True),
                                               ({rendered: {"Test"}}, "Test", True)):
            with self.subTest(catalog=catalog, requested=requested):
                self.assertEqual(picker._matches(rendered, requested, catalog), expected)
        ambiguous = {rendered: {"Test", "Test : A"}}
        for tag in ("Test", "Test : A"):
            with self.assertRaisesRegex(ValueError, "唯一识别"):
                picker._matches(rendered, tag, ambiguous)
        shared_space = "Test : : text"
        self.assertFalse(picker._matches(shared_space, "Test", {shared_space: {"Test :"}}))

    def test_only_ambiguous_captions_read_the_project_catalog_once_per_operation(self):
        from core import label_tag_binding as picker
        ex = self.runner
        dlg = MagicMock(NativeWindowHandle=5)
        entries = [{"name": "Lamp : A", "states": [["text"]]}]
        with (patch.object(picker.gui, "GetAncestor", return_value=11),
              patch.object(picker.gui, "GetWindowText", return_value="测试工程"),
              patch.object(picker, "_owned", return_value=99),
              patch.object(picker.gui, "IsWindow", return_value=True), patch.object(picker, "_cancel_manager") as close,
              patch.object(picker, "_read_manager", return_value=(["语言"], entries)) as read):
            @module.serialized
            def use_tag(executor):
                picker.verify(executor, dlg, "Lamp : ordinary", "Lamp")
                picker.verify(executor, dlg, "Lamp : A : text", "Lamp : A")
                with self.assertRaisesRegex(ValueError, "不一致"):
                    picker.verify(executor, dlg, "Lamp : A : text", "Lamp")

            use_tag(ex)
            self.assertEqual(read.call_count, 1)
            self.assertIsNone(ex._thread_state.label_catalog)
            use_tag(ex)
            self.assertEqual(read.call_count, 2)
            self.assertEqual(close.call_count, 2)

    def test_properties_open_on_selection_without_clicking_screen_coordinates(self):
        main = MagicMock()
        canvas = MagicMock()
        with (patch.object(self.runner, "_blob_paste_target", return_value=canvas),
              patch.object(self.runner, "_property_candidates", side_effect=[{}, {70: "位开关属性"}]),
              patch("uiautomation.ControlFromHandle") as resolve):
            self.assertIs(self.runner._open_widget_dialog(main), resolve.return_value)
        canvas.SendKeys.assert_called_once_with("{Enter}", waitTime=0.15)
        resolve.assert_called_once_with(70)

    def test_shorthand_and_generic_fields_use_scanned_ids_and_save(self):
        dlg = Dialog()
        widget = {**self.widget, "address": "LB-10", "label": "启动{Enter}", "description": "描述{Ctrl}x",
                  "mode": "切换开关", "properties": {"一般属性": {"1856": True, "1038": True, "1174": "覆盖描述"}}}
        with (patch.object(module.time, "sleep"),
              patch.object(self.runner, "_visible_dialog_controls", side_effect=lambda dialog:
                           [(control, control.ControlTypeName) for control in dialog.fields[dialog.current]])):
            self.runner._apply_dialog_properties(dlg, widget)
        dlg.current = "一般属性"
        self.assertEqual(dlg.EditControl(AutomationId="1174").value, "覆盖描述")
        self.assertEqual(dlg.EditControl(AutomationId="2510").value, "10")
        self.assertEqual(dlg.ComboBoxControl(Name=" Down").value, "LB")
        self.assertEqual(dlg.ComboBoxControl(AutomationId="1153").value, "切换开关")
        self.assertTrue(dlg.CheckBoxControl(AutomationId="1856").value)
        self.assertTrue(dlg.fields["一般属性"][-1].value)
        self.assertEqual(dlg.fields["标签"][1].value, "启动{Enter}")
        self.assertEqual(dlg.fields["标签"][1].keys, ["{Tab}"])
        self.assertEqual(dlg.confirm.clicks, 1)
        self.assertEqual(dlg.visited, ["一般属性", "标签", "一般属性"])

    def test_generic_name_lookup_and_checkbox_false(self):
        dlg = Dialog()
        check = dlg.fields["一般属性"][4]
        check.value = True
        with patch.object(module.time, "sleep"), patch.object(self.runner, "_visible_dialog_controls", return_value=[(check, "CheckBoxControl")]):
            self.runner._apply_dialog_properties(dlg, {**self.widget, "properties": {"一般属性": {"输出反向": False}}})
        self.assertFalse(check.value)
        self.assertEqual(check.clicks, 1)

    def test_missing_combo_item_and_selected_radio_false_do_not_claim_success(self):
        combo = Control("ComboBoxControl", "1153", "模式", "无", ["无"])
        with self.assertRaisesRegex(ValueError, "没有选项"):
            self.runner._write_dialog_control(combo, "ComboBoxControl", "不存在")
        radio = Control("RadioButtonControl", "1037", "模式", True)
        with self.assertRaisesRegex(ValueError, "不能单独取消"):
            self.runner._write_dialog_control(radio, "RadioButtonControl", False)

    def test_update_existing_selects_device_before_resolving_register(self):
        dlg = Dialog()
        general = dlg.fields["一般属性"]
        device = Control("ComboBoxControl", "1646", "设备 :", "Local HMI", ["Local HMI", "MODBUS RTU"])
        general.append(device)
        local_area = dlg.ComboBoxControl(Name=" Down")
        plc_area = Control("ComboBoxControl", name=" Down", value="0x", items=["0x", "4x"])
        select = device.Select

        def select_device(name):
            if not select(name):
                return False
            general[general.index(local_area if name == "MODBUS RTU" else plc_area)] = (
                plc_area if name == "MODBUS RTU" else local_area)
            return True

        device.Select = select_device
        with (patch.object(module.time, "sleep"),
              patch.object(self.runner, "_visible_dialog_controls",
                           side_effect=lambda d: [(c, c.ControlTypeName) for c in d.fields[d.current]])):
            self.runner._apply_dialog_properties(dlg, {"address": "MODBUS RTU:4x-100", "mode": "切换开关",
                                                       "label": "进水阀"}, widget_type="bit_switch")
            self.assertEqual((device.value, plc_area.value, general[3].value), ("MODBUS RTU", "4x", "100"))
            self.assertEqual(general[1].value, "切换开关")
            self.assertEqual(dlg.fields["标签"][1].value, "进水阀")
            self.assertEqual(dlg.confirm.clicks, 1)
            dlg.confirm.clicks = 0
            self.runner._apply_dialog_properties(dlg, {"address": "LB-10"}, widget_type="bit_switch")
            self.assertEqual((device.value, local_area.value, general[3].value), ("Local HMI", "LB", "10"))
            self.assertEqual(dlg.confirm.clicks, 1)

    def test_update_missing_plc_or_register_preserves_dialog_and_address(self):
        for change, error in (({"device": "未知设备", "address": "D-100"}, "未知设备"),
                              ({"device": "MODBUS RTU", "address": "D-100"}, "寄存器类型")):
            with self.subTest(change=change):
                dlg = Dialog()
                general = dlg.fields["一般属性"]
                general.append(Control("ComboBoxControl", "1646", "设备 :", "Local HMI", ["Local HMI", "MODBUS RTU"]))
                with (patch.object(module.time, "sleep"),
                      patch.object(self.runner, "_visible_dialog_controls",
                                   return_value=[(c, c.ControlTypeName) for c in general]),
                      self.assertRaisesRegex(ValueError, error)):
                    self.runner._apply_dialog_properties(dlg, change, widget_type="bit_switch")
                self.assertEqual(dlg.confirm.clicks, 0)
                self.assertEqual(general[3].value, "0")

    def test_device_list_refreshes_once_before_selecting(self):
        for initial, refreshed, expected, activations in (
                ([], ["PLC"], True, 1), (["Other"], ["PLC"], True, 1),
                ([], [], False, 1), (["PLC"], [], True, 0),
                (["PLC", "PLC"], ["PLC"], False, 0)):
            with self.subTest(initial=initial, refreshed=refreshed):
                dlg = Dialog()
                device = Control("ComboBoxControl", "1646", "设备", "Local HMI", initial)
                updated = Control("ComboBoxControl", "1646", "设备", "Local HMI", refreshed)
                with (patch.object(dlg, "SetActive", return_value=False) as activate,
                      patch.object(dlg, "SetFocus", create=True) as focus,
                      patch.object(self.runner, "_dialog_field", side_effect=[device, updated]) as lookup,
                      patch.object(module.time, "sleep")):
                    fields = [("1646", "ComboBoxControl", "设备", "PLC")]
                    if expected:
                        self.runner._change_dialog_address(dlg, fields)
                        self.assertEqual((updated if activations else device).value, "PLC")
                    else:
                        with self.assertRaisesRegex(ValueError, "设备.*PLC"):
                            self.runner._change_dialog_address(dlg, fields)
                        self.assertEqual((device.value, updated.value), ("Local HMI", "Local HMI"))
                    self.assertEqual(activate.call_count, activations)
                    self.assertEqual(focus.call_count, activations)
                    self.assertEqual(lookup.call_count, 1 + activations)
                    self.assertEqual(dlg.confirm.clicks, 0)

    def test_missing_register_and_failed_device_confirmation_are_not_retried(self):
        dlg = Dialog()
        combo = Control("ComboBoxControl", value="Other", items=["PLC"])
        with (patch.object(dlg, "SetActive") as activate,
              patch.object(self.runner, "_dialog_field", return_value=combo),
              patch.object(self.runner, "_wait_value", side_effect=RuntimeError("读回失败"))):
            with self.assertRaisesRegex(ValueError, "寄存器类型"):
                self.runner._change_dialog_address(dlg, [(" Down", "ComboBoxControl", "寄存器类型", "4x")])
            with self.assertRaisesRegex(RuntimeError, "读回失败"):
                self.runner._change_dialog_address(dlg, [("1646", "ComboBoxControl", "设备", "PLC")])
            activate.assert_not_called()
            self.assertEqual(dlg.confirm.clicks, 0)

    def test_duplicate_device_names_are_not_selected(self):
        dlg = Dialog()
        general = dlg.fields["一般属性"]
        device = Control("ComboBoxControl", "1646", "设备 :", "Local HMI", ["Local HMI", "PLC", "PLC"])
        general.append(device)
        with (patch.object(module.time, "sleep"), patch.object(self.runner, "_visible_dialog_controls",
              return_value=[(c, c.ControlTypeName) for c in general]), self.assertRaisesRegex(ValueError, "同名")):
            self.runner._apply_dialog_properties(dlg, {"device": "PLC", "address": "D-10"}, widget_type="bit_switch")
        self.assertEqual((device.value, general[3].value, dlg.confirm.clicks), ("Local HMI", "0", 0))

    def test_update_rechecks_device_after_address_committed(self):
        dlg = Dialog()
        general = dlg.fields["一般属性"]
        device = Control("ComboBoxControl", "1646", "设备 :", "PLC", ["PLC"])
        general.append(device)
        general[3].SendKeys = lambda *a, **kw: setattr(device, "value", "另一台设备")
        self.runner.timeout = 0
        with (patch.object(module.time, "sleep"),
              patch.object(self.runner, "_visible_dialog_controls", return_value=[(c, c.ControlTypeName) for c in general]),
              self.assertRaisesRegex(RuntimeError, "写入未生效")):
            self.runner._apply_dialog_properties(dlg, {"device": "PLC", "address": "LW-20"}, widget_type="numeric")
        self.assertEqual(dlg.confirm.clicks, 0)

    def test_device_requires_address_and_prefix_must_match(self):
        for change in ({"device": "PLC"}, {"address": "PLC:D-100", "device": "另一台设备"},
                       {"address": ":D-10"}, {"device": "", "address": "D-10"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.runner.validate_dialog_fields(change)
        self.assertEqual(self.runner.dialog_address({"address": "产线PLC:D-100"}), ("产线PLC", "D", "100"))

    def test_symbolic_bindings_survive_layout_and_generation_validation(self):
        for kind in ("bit_switch", "bit_lamp", "numeric", "word_lamp", "set_word"):
            for tag in ("DemoRig.BenchOutput", "MAIN.stCyl[0].bOut", "DB10.Motor.Run"):
                data = {**self.widget, "type": kind, "device": "产线PLC", "address": tag}
                with self.subTest(kind=kind, tag=tag):
                    item = WidgetItem.model_validate(data).model_dump()
                    checked = self.runner._validate_widget(item)
                    self.assertEqual((checked["device"], checked["address"]), ("产线PLC", tag))
                    self.assertNotIn("blob_properties", checked)
                    self.runner.validate_local_properties(checked, {})
                    self.assertEqual(self.runner.dialog_address(checked), ("产线PLC", None, tag))
                    self.runner.validate_dialog_fields({"address": "产线PLC:" + tag})
        for fields in ({"address": "DemoRig.b"},
                       {"device": "PLC", "address": "X[abc]"},
                       {"device": "PLC", "address": "MAIN..bOut"},
                       {"device": "PLC", "address": "Other:MAIN.bOut"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.runner._validate_widget({**self.widget, **fields})
        for fields in ({"device": "PLC", "address": "LB-10"}, {"address": "PLC:Demo.Ready"}):
            with self.subTest(fields=fields):
                checked = self.runner._validate_widget({**self.widget, **fields, "blob_properties": {}})
                self.assertEqual(checked["device"], "PLC")
                self.assertIsNone(checked.get("blob_properties"))
        with self.assertRaises(ValueError):
            self.runner._validate_widget({**self.widget, "address": "Demo.Ready", "blob_properties": {}})

    def test_external_properties_keep_primary_and_safety_binding_on_fallback(self):
        props = {"plc_device": "Bench", "address": "Demo.Counter",
                 "security_device": "Guard", "security_address": "Demo.Permit"}
        original = {**self.widget, "blob_properties": props}
        before = props.copy()
        checked = self.runner._validate_widget(original)
        self.assertEqual((checked["device"], checked["address"]), ("Bench", "Demo.Counter"))
        self.assertEqual(checked["properties"]["安全"], {"device": "Guard", "address": "Demo.Permit"})
        self.assertTrue(self.runner._has_business_properties(checked))
        self.assertEqual(original["blob_properties"], before)
        with self.assertRaisesRegex(ValueError, "properties.安全"):
            self.runner._validate_widget({**self.widget, "blob_properties": {"security_address": "Demo.Permit"}})
        with self.assertRaisesRegex(ValueError, "不一致"):
            self.runner._validate_widget({**original, "device": "Other"})
        with self.assertRaisesRegex(ValueError, "不一致"):
            self.runner._validate_widget({**original, "properties": {"安全": {"address": "Demo.Other"}}})
        fields = {"properties": {"安全": {"device": "Bench", "address": "Demo.Permit",
                                         "使用寄存器状态/数值": False}}}
        with self.assertRaisesRegex(ValueError, "绑定安全地址"):
            self.runner.validate_dialog_fields(fields)
        with self.assertRaisesRegex(ValueError, "绑定安全地址"):
            self.runner._validate_widget({**self.widget, **fields})

    def test_device_bound_numeric_moves_its_sampled_text_anchor_without_embedding_the_tag(self):
        from core.numeric_blob import TEXT_ANCHOR_OFFSET
        schema = module.load_template_schema("numeric", root=module.TEMPLATE_DIR)["formats"][0]
        raw = module.read_template_bytes(f"numeric_{schema['id']}.bin", module.TEMPLATE_DIR)
        runner = module.EBProExecutor(base_x=0, base_y=0)
        old_x, old_y, old_right, old_bottom = struct.unpack_from("<4i", raw, 24)
        widget = {"type": "numeric", "x": 126, "y": 146, "width": old_right-old_x+1,
                  "height": old_bottom-old_y+1, "device": "Bench", "address": "Fixture.Value"}
        cb = MagicMock()
        cb.RegisterClipboardFormat.return_value = schema["id"]
        with (patch.object(module, "load_template_payloads", return_value=[(schema["id"],raw)]),
              patch.object(module, "windows_clipboard", return_value=cb)):
            moved = runner._prepare_payloads(runner._validate_widget(widget), stamp_clipboard_id=False)[0][1]
        outer = module.patch_schema_format(raw, schema, 126, 146, widget["width"], widget["height"])
        old_ax, old_ay = struct.unpack_from("<2i", raw, TEXT_ANCHOR_OFFSET)
        expected = bytearray(outer)
        struct.pack_into("<2i", expected, TEXT_ANCHOR_OFFSET, 126+old_ax-old_x, 146+old_ay-old_y)
        self.assertEqual(moved, expected)

    def test_symbolic_dialog_writes_only_the_tag_panel_in_general_and_security(self):
        device_name = "MaiiOfflineTag"
        for existing in (True, False):
            dlg = Dialog()
            check = Control("CheckBoxControl", name="使用寄存器状态/数值", value=False)
            dlg.fields["安全"] = [check]
            for tab in ("一般属性", "安全"):
                panel = Dialog()
                device = Control("ComboBoxControl", "1646", "设备 :", "Local HMI", ["Local HMI", device_name])
                combo = Control("ComboBoxControl", name=" Down", value="0")
                device.GetParentControl = lambda p=panel: p
                panel.TextControl = lambda **kw: SimpleNamespace(Exists=lambda *a: True, Name="标签 :")
                panel.fields[panel.current] = [device, combo]
                dlg.fields[tab].append(device)
                dlg.fields[tab].append(combo)
            safety_behavior = Control("ComboBoxControl", name=" Down", value="关闭时隐藏")
            dlg.fields["安全"].append(safety_behavior)
            changes = {"device": device_name, "address": "DemoRig.BenchOutput",
                       "properties": {"安全": {"device": device_name, "address": "DemoRig.PermitQA"}}}
            def visible(d):
                fields = d.fields[d.current]
                if d is dlg and d.current == "安全" and not check.value:
                    fields = [check]
                return [(c, c.ControlTypeName) for c in fields]
            with (patch.object(module.time, "sleep"),
                  patch.object(self.runner, "_visible_dialog_controls", side_effect=visible),
                  patch.object(self.runner, "_select_symbolic_tag", side_effect=lambda d,c,v: setattr(c,"value",v))):
                self.runner._apply_dialog_properties(dlg, changes, widget_type="bit_switch" if existing else None)
            self.assertEqual(dlg.fields["一般属性"][-1].value, "DemoRig.BenchOutput")
            self.assertEqual(dlg.fields["安全"][-2].value, "DemoRig.PermitQA")
            self.assertEqual(safety_behavior.value, "关闭时隐藏")
            self.assertTrue(check.value)
            self.assertEqual(check.clicks, 1)
            self.assertEqual(dlg.confirm.clicks, 1)

    def test_picker_checks_qualified_path_before_confirmation(self):
        picker = MagicMock()
        tree, table = picker.TreeControl.return_value, picker.TableControl.return_value
        selected = Control("EditControl")
        path = []
        def entry(name):
            def click(**kwargs):
                path.append(name)
                selected.value = ".".join(path).replace(".[", "[")
            return SimpleNamespace(ControlTypeName="DataItemControl", Name=name, IsOffscreen=False,
                                   BoundingRectangle=SimpleNamespace(left=5,right=85),
                                   Click=click, DoubleClick=click)
        branch = entry("MAIN")
        branch.ControlTypeName = "TreeItemControl"
        branch.Name = "MAIN ( 测试分组\n含第二行说明 )"
        other = SimpleNamespace(ControlTypeName="TreeItemControl", Name="MAIN_EXT ( 其他 )",
                                Click=MagicMock(side_effect=AssertionError("wrong directory")))
        tree.GetChildren.return_value = [other, branch]
        cells = [entry(n) for n in ("stCyl", "[0]", "[-2]", "[-2,1]", "bOut")]
        heading = SimpleNamespace(ControlTypeName="HeaderControl", Name="名称",
                                  BoundingRectangle=SimpleNamespace(left=0,right=90))
        # The data type and the name are often identical in imported PLC structures.
        duplicate = entry("stCyl")
        duplicate.BoundingRectangle = SimpleNamespace(left=100,right=180)
        table.GetChildren.return_value = [heading, duplicate, *cells]
        for subscript in ("[0]", "[-2]", "[-2,1]"):
            with self.subTest(subscript=subscript):
                path.clear()
                tag = f"MAIN.stCyl{subscript}.bOut"
                self.runner._pick_tag_path(picker, selected, tag)
                self.assertEqual(selected.value, tag)
                self.assertEqual(path, ["MAIN", "stCyl", subscript, "bOut"])
        self.runner.timeout = 0
        with patch.object(self.runner, "_filter_tag_table"), self.assertRaisesRegex(ValueError, "不存在"):
            self.runner._pick_tag_path(picker, selected, "MAIN.不存在")
        # Only a small visible page is exposed. Filtering reveals the missing leaf.
        path.clear()
        table.GetChildren.return_value = [heading, duplicate]
        def filter_leaf(control, text):
            self.assertIs(control, selected)
            table.GetChildren.return_value = [heading, entry(text)]
        with patch.object(self.runner, "_filter_tag_table", side_effect=filter_leaf) as search:
            self.runner._pick_tag_path(picker, selected, "MAIN.远端标签")
        search.assert_called_once_with(selected, "远端标签")
        self.assertEqual(selected.value, "MAIN.远端标签")
        tree.GetChildren.return_value = [branch, SimpleNamespace(ControlTypeName="TreeItemControl", Name="MAIN")]
        with self.assertRaisesRegex(ValueError, "多个"):
            self.runner._pick_tag_path(picker, selected, "MAIN.stCyl[0].bOut")

    def test_tag_filter_types_literal_utf16_only_into_the_distinct_search_edit(self):
        import uiautomation as auto
        selected = MagicMock(ControlTypeName="EditControl", IsOffscreen=False, IsEnabled=True)
        search = MagicMock(ControlTypeName="EditControl", IsOffscreen=False, IsEnabled=True)
        payload = "测试𠀀{Tab}"
        with (patch.object(auto, "WalkControl", return_value=[(selected,1), (search,2)]),
              patch.object(auto, "SendKeys") as keys, patch.object(auto, "SendUnicodeChar") as chars,
              patch.object(self.runner, "_wait_value") as readback):
            self.runner._filter_tag_table(selected, payload)
        selected.Click.assert_not_called()
        search.Click.assert_called_once()
        keys.assert_called_once_with("{Ctrl}a{Delete}", waitTime=.05)
        self.assertEqual(b"".join(ord(call.args[0]).to_bytes(2,"little") for call in chars.call_args_list),
                         payload.encode("utf-16-le"))
        readback.assert_called_once_with(search, "EditControl", payload)

    def test_static_text_edits_confirmed_body_not_description(self):
        import uiautomation as auto
        dlg = Dialog()
        body = Control("EditControl", name="正文", value="旧标题")
        general = dlg.fields["一般属性"]
        general[0].value = "旧标题"
        general.append(body)
        with (patch.object(module.time, "sleep"), patch.object(auto, "WalkControl", return_value=[]),
              patch.object(self.runner, "_visible_dialog_controls",
                           return_value=[(c, c.ControlTypeName) for c in general])):
            self.runner._apply_dialog_properties(dlg, {"label": "新标题"}, widget_type="text", original_label="旧标题")
            self.assertEqual((body.value, general[0].value), ("新标题", "旧标题"))
            self.assertEqual(dlg.confirm.clicks, 1)
            with self.assertRaisesRegex(ValueError, "正文"):
                self.runner._apply_dialog_properties(dlg, {"label": "另一个标题"}, widget_type="text", original_label="旧标题")
            self.assertEqual(dlg.confirm.clicks, 1)

    def test_ambiguous_label_edit_is_not_guessed(self):
        edits = [Control("EditControl", "100"), Control("EditControl", "101")]
        with patch.object(self.runner, "_visible_dialog_controls", return_value=[(control, "EditControl") for control in edits]):
            with self.assertRaisesRegex(RuntimeError, "多个输入框"):
                self.runner._label_edit(Dialog())

    def test_hidden_label_editor_does_not_overwrite_font_size(self):
        size = Control("EditControl", "100", "字号", "18")
        self.runner.timeout = 0
        with (patch.object(self.runner, "_visible_dialog_controls", return_value=[(size, "EditControl")]),
              self.assertRaisesRegex(RuntimeError, "文字内容输入框")):
            self.runner._label_edit(Dialog(), existing=True)
        self.assertEqual(size.value, "18")

    def test_post_paste_failure_keeps_cascade_increment(self):
        main = MagicMock()
        main.WindowControl.return_value.Exists.return_value = False
        self.runner._batch_main_win = main
        auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext)
        with (patch.dict("sys.modules", {"uiautomation": auto}),
              patch.object(self.runner, "_prepare_payloads", return_value=[]),
              patch.object(self.runner, "_checked_editor_hwnd", return_value=100),
              patch.object(self.runner, "_paste_snapshot", side_effect=[
                  dict(scope="test", window_no=10, widgets=[]), dict(scope="test", window_no=10, widgets=[self.widget])]),
              patch.object(self.runner, "_require_no_modal"),
              patch.object(module, "write_clipboard_payloads"),
              patch.object(self.runner, "_open_widget_dialog", side_effect=RuntimeError("dialog failed"))):
            with self.assertRaisesRegex(RuntimeError, "dialog failed"):
                self.runner.place_single_widget({**self.widget, "label": "启动"})
        self.assertEqual(self.runner.paste_index, 1)

    def test_unconfirmed_paste_does_not_edit_an_existing_object(self):
        main = MagicMock()
        main.WindowControl.return_value.Exists.return_value = False
        self.runner._batch_main_win = main
        with (patch.object(self.runner, "_ui_context", return_value=nullcontext()),
              patch.object(self.runner, "_checked_editor_hwnd"), patch.object(self.runner, "_prepare_payloads"),
              patch.object(self.runner, "_send_standard_paste", return_value=False),
              patch.object(self.runner, "_open_widget_dialog") as dialog):
            self.assertFalse(self.runner.place_single_widget({**self.widget, "label": "启动"}))
        dialog.assert_not_called()

    def test_external_placement_checks_new_selection_before_binding_and_reports_partial_failure(self):
        from core.canvas_changes import identify
        main = MagicMock()
        main.WindowControl.return_value.Exists.return_value = False
        self.runner._batch_main_win = main
        snapshot = identify({"project": "测试", "window_no": 101, "widgets": [self.widget.copy()]}, "scope")
        target = snapshot["widgets"][0]
        binding = {"device": "PLC", "address": "MAIN.stCyl[0].bOut"}
        for fields in (binding, {"properties": {"安全": binding}}):
            with (self.subTest(fields=fields), patch.object(self.runner, "_ui_context", return_value=nullcontext()),
                  patch.object(self.runner, "_checked_editor_hwnd"), patch.object(self.runner, "_prepare_payloads"),
                  patch.object(self.runner, "_blob_paste_target"),
                  patch.object(self.runner, "_send_standard_paste", return_value=True),
                  patch("core.ebpro_change_editor.ChangeEditor") as port_type):
                port = port_type.return_value
                port.canvas.return_value = snapshot
                self.assertTrue(self.runner.place_single_widget({**self.widget, **fields}, window_no=101))
                port.select.assert_called_once_with(snapshot, target)
                port.edit_selected.assert_called_once_with("update_object", fields, target)
                port.reset_mock()
                port.select.side_effect = ValueError("选区发生变化")
                with self.assertRaisesRegex(RuntimeError, "画布已确认新增控件，属性未全部写入") as failed:
                    self.runner.place_single_widget({**self.widget, **fields}, window_no=101)
                self.assertTrue(failed.exception.widget_inserted)
                port.edit_selected.assert_not_called()

    def test_sendinput_uses_native_struct_and_two_click_pairs(self):
        api = SimpleNamespace(SetCursorPos=MagicMock(), GetCursorPos=lambda: (210, 280))
        send = MagicMock(return_value=2)
        user32 = SimpleNamespace(SendInput=send)
        with (patch.dict("sys.modules", {"win32api": api}),
              patch.object(windows_input.ctypes, "WinDLL", return_value=user32),
              patch.object(windows_input.time, "sleep")):
            windows_input.double_click_screen(210, 280)
        self.assertEqual(send.call_count, 2)
        count, events, size = send.call_args.args
        self.assertEqual(count, 2)
        self.assertEqual([event.mi.dwFlags for event in events], [2, 4])
        self.assertEqual(size, 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)


if __name__ == "__main__":
    unittest.main()
