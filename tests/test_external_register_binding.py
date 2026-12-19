import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from core.ebpro_executor import EBProExecutor
from core.plc_tags import apply_tag_properties, bind_plc_tags, parse_plc_tags
from server.api_mcp_server import create_app


class ExternalRegisterBindingTests(unittest.TestCase):
    def test_primary_group_is_reselected_for_each_field_and_final_verification(self):
        executor = EBProExecutor()
        dialog = Mock(NativeWindowHandle=8)
        request = {"device": "BenchFX", "address": "D-122"}
        controls = {key: Mock(ControlTypeName=kind) for key, kind in (
            ("1646", "ComboBoxControl"), (" Down", "ComboBoxControl"), ("2510", "EditControl"))}
        values = ["BenchFX", "D", "120"]
        with (patch("core.plc_panels.general_register_control",
                    side_effect=lambda root, dlg, kind, key: controls[key]) as locate,
              patch.object(executor, "_find_property_control", side_effect=AssertionError("ambiguous")),
              patch("core.ebpro_executor.read_value", side_effect=[(value, None, None) for value in values]),
              patch.object(executor, "_write_dialog_control") as write, patch.object(executor, "_wait_value")):
            fields = executor._bind_dialog_address(dialog, request, widget_type="numeric", primary=(7, "numeric"))
            executor._verify_dialog_address(dialog, fields, primary=(7, "numeric"))
        self.assertEqual([call.args for call in locate.call_args_list],
                         [(7, dialog, "numeric", key) for key in list(controls) * 2])
        write.assert_called_once_with(controls["2510"], "EditControl", "122", option_name="地址")

    def test_external_register_uses_unique_visible_row_of_focused_editor_picker(self):
        combo = Mock(ProcessId=17, NativeWindowHandle=8)
        window = Mock(ProcessId=17, NativeWindowHandle=7, ClassName="Qt5QWindowIcon", IsOffscreen=False)
        focus = Mock(ProcessId=17, NativeWindowHandle=0)
        focus.GetParentControl.return_value = window
        row = Mock(ControlTypeName="ListItemControl", IsOffscreen=False, IsEnabled=True, Name="4x")
        hidden = Mock(ControlTypeName="ListItemControl", IsOffscreen=True, IsEnabled=True, Name="4x")
        with patch("uiautomation.GetFocusedControl", return_value=focus), patch("uiautomation.WalkControl") as walk, \
                patch("win32gui.GetAncestor", return_value=9) as root_owner:
            walk.return_value = [(row, 13), (hidden, 12)]
            self.assertIs(EBProExecutor._visible_register_option(combo, "4x"), row)
            walk.return_value = [(row, 13), (row, 14)]
            self.assertIsNone(EBProExecutor._visible_register_option(combo, "4x"))
            walk.return_value = [(row, 13)]
            root_owner.side_effect = [9, 10]
            self.assertIsNone(EBProExecutor._visible_register_option(combo, "4x"))
            window.ProcessId = 23
            self.assertIsNone(EBProExecutor._visible_register_option(combo, "4x"))

    def test_numeric_format_alias_preserves_the_external_device_and_conflicts(self):
        fields = dict(type="numeric", x=0, y=0, width=100, height=40, device="LabPLC",
                      address="Monitor.Current", blob_properties={"data_format": "32-bit Float"})
        item = EBProExecutor._validate_widget(fields)
        self.assertEqual(item["address"], fields["address"])
        self.assertEqual(item["properties"]["格式"]["1952"], "32-bit Float")
        with self.assertRaisesRegex(ValueError, "资料格式不一致"):
            EBProExecutor._validate_widget({**fields, "properties": {"格式": {"1952": "16-bit Signed"}}})

    def test_external_unsigned_display_preserves_both_aliases_on_dialog_fallback(self):
        from core.plc_preflight import performance_plan
        raw = dict(type="numeric", x=0, y=0, width=164, height=52, device="BenchFX", address="D-8020",
                   blob_properties={"data_format": "16-bit Unsigned", "input_enabled": False})
        item = EBProExecutor._validate_widget(raw)
        self.assertIsNone(item.get("blob_properties"))
        self.assertEqual(item["properties"], {"格式": {"1952": "16-bit Unsigned"}, "一般属性": {"1206": False}})
        self.assertEqual(performance_plan([raw, dict(raw, y=70)])["dialog_count"], 2)
        for key in ("1206", "启用输入功能"):
            with self.assertRaisesRegex(ValueError, "input_enabled"):
                EBProExecutor._validate_widget(dict(raw, properties={"一般属性": {key: True}}))
        with self.assertRaises(ValueError):
            EBProExecutor._validate_widget(dict(raw, blob_properties=dict(raw["blob_properties"], input_enabled=0)))

    def test_ambiguous_register_picker_is_scoped_to_the_active_device(self):
        executor = EBProExecutor()
        dialog, device, address_panel, selector = Mock(), Mock(), Mock(), Mock()
        device.GetParentControl.return_value = address_panel
        fields = {(dialog, "1646"): device, (address_panel, " Down"): selector}
        def find(parent, field):
            if (parent, field) not in fields:
                raise ValueError("同页有多个下拉框")
            return fields[parent, field], "ComboBoxControl"
        with patch.object(executor, "_find_property_control", side_effect=find):
            actual = executor._dialog_field(dialog, " Down", "ComboBoxControl", "寄存器类型")
        self.assertIs(actual, selector)

    def test_explicit_device_uses_register_from_point_table(self):
        tags = parse_plc_tags(
            b"name,device,address,type\n"
            b"DemoCoil,TrainingDevice,0x-12,BOOL\n"
            b"DemoWord,,4x34,UINT\n"
        )
        widgets = [dict(type="bit_switch", tag="DemoCoil"),
                   dict(type="numeric", device="TrainingDevice", tag="DemoWord")]
        result = bind_plc_tags(widgets, table={"tags": tags})
        for widget, binding, expected in zip(result["widgets"], result["tag_bindings"], ("0x-12", "4x-34")):
            self.assertEqual(widget["address"], expected)
            self.assertEqual(binding["address"], expected)
            self.assertEqual(widget["device"], "TrainingDevice")
            self.assertFalse(binding["symbolic"])
            self.assertNotIn("blob_properties", widget)
        self.assertEqual(result["widgets"][1]["properties"]["格式"]["1952"], "16-bit Unsigned")

    def test_external_numeric_point_type_and_explicit_format(self):
        tags = parse_plc_tags(b"name,device,address,type\nLevel,ExampleRack,4x-71,REAL\n")
        table = {"tags": tags}
        widgets = [dict(type="numeric", tag="Level"), dict(type="numeric", tag="Level",
                   properties={"格式": {"1952": "32-bit Signed"}})]
        result = bind_plc_tags(widgets, table=table)
        bound = apply_tag_properties(result["widgets"], table, result["tag_bindings"])
        self.assertEqual([w["properties"]["格式"]["1952"] for w in bound], ["32-bit Float", "32-bit Signed"])
        self.assertTrue(all("blob_properties" not in w for w in bound))

    def test_demo_without_a_device_keeps_existing_local_allocation(self):
        tags = parse_plc_tags(b"name,address,type\nDemoCoil,0X-12,BOOL\n")
        result = bind_plc_tags([dict(type="bit_lamp", tag="DemoCoil")], table={"tags": tags})
        self.assertEqual(result["widgets"][0]["address"], tags[0]["weintek_address"])
        self.assertNotIn("device", result["widgets"][0])

    def test_both_addresses_survive_public_preflight_and_generation(self):
        with TemporaryDirectory() as folder:
            executor = EBProExecutor()
            executor.asset_inbox = Path(folder)
            app = create_app(executor, "test-binding")
            widget = dict(type="bit_switch", x=20, y=30, width=66, height=40,
                          blob_properties={"plc_device": "TrainingDrive", "address": "0x-12",
                                           "security_device": "TrainingSafety", "security_address": "Demo.Permit"})
            request = {"widgets": [widget]}
            with TestClient(app, base_url="http://127.0.0.1", headers={"X-API-Key": "test-binding"}) as client:
                response = client.post("/api/layout/validate", json=request)
                self.assertEqual(response.status_code, 200, response.text)
                with patch.object(executor, "place_widgets", return_value={
                        "count": 1, "external_fast_count": 0, "external_dialog_count": 1}) as place:
                    response = client.post("/api/generate", json=request)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["external_dialog_count"], 1)
                item = executor._validate_widget(place.call_args.args[0][0])
                self.assertEqual((item["device"], item["address"]), ("TrainingDrive", "0x-12"))
                self.assertEqual(item["properties"]["安全"], dict(device="TrainingSafety", address="Demo.Permit"))
