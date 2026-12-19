"""Replay synthetic 421s UI Automation tables without opening an editor."""
from contextlib import ExitStack, nullcontext
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from core import canvas_changes, plc_devices
from core.ebpro_executor import EBProExecutor


HEADERS = ("", "名称", "位置", "设备类型", "界面", "通讯协议", "站号")
LOCAL = ("", "Local HMI", "本机", "Local HMI", "-", "", "")
PLC = ("", "PLC", "本机", "XINJE MTX XD/XL Series", "COM1", "RS232", "1")
POINTS = (("bit_lamp", "X10000", "X-10000"), ("bit_lamp", "Y10000", "Y-10000"),
          ("bit_lamp", "HM0", "HM-0"), ("numeric", "HD0", "HD-0"))


def children(width=7, *, visible=None, materialized=False, rows=(LOCAL, PLC)):
    visible = width if visible is None else visible

    def cell(kind, name, column):
        return SimpleNamespace(ControlTypeName=kind, Name=name, IsOffscreen=column >= visible)

    return ([cell("HeaderItemControl", name, i) for i, name in enumerate(HEADERS[:width])]
            + [cell("TreeItemControl", name, i) for row in rows
               for i, name in enumerate(row[:width if materialized else visible])])


def tree(items):
    return SimpleNamespace(ControlTypeName="TreeControl", IsEnabled=True, IsOffscreen=False,
                           GetChildren=Mock(return_value=items))


class DeviceColumns(TestCase):
    def test_ethernet_placeholder_is_not_a_station_number(self):
        s7 = ("", "BenchS7", "本机", "Siemens S7-1200/S7-1500 (Absolute Addressing) (Ethernet)",
              "Ethernet", "", "N/A")
        self.assertEqual(plc_devices._read_tree(tree(children(rows=(LOCAL, s7, PLC)))),
                         {"BenchS7": dict(driver="s7"), "PLC": dict(driver="xd", station="1")})

    def test_external_controls_explain_xd_binding_in_capabilities(self):
        from core import bit_lamp_blob, bit_switch_blob, numeric_blob
        for module, sample in [(bit_lamp_blob, "X10000"), (bit_switch_blob, "HM0"), (numeric_blob, "HD0")]:
            description = module.capabilities()["widget_fields"]["address"]
            for label in ("Local HMI", "device", sample):
                self.assertIn(label, description)

    def test_visible_prefix_and_offscreen_tail(self):
        for visible in range(4, 8):
            for width, materialized in ((visible, False), (7, False), (7, True)):
                with self.subTest(width=width, visible=visible, materialized=materialized):
                    items = children(width, visible=visible, materialized=materialized)
                    expected = dict(driver="xd")
                    if visible == 7:
                        expected["station"] = "1"
                    self.assertEqual(plc_devices._read_tree(tree(items)), {"PLC": expected})

    def test_ambiguous_or_clipped_rows_cannot_identify_a_driver(self):
        clipped = children()
        clipped[-4].IsOffscreen = True
        shifted = children(visible=5, materialized=True)
        shifted[-1].IsOffscreen = False
        wrong = children()
        wrong[5], wrong[6] = wrong[6], wrong[5]
        duplicate = ("", "plc", *PLC[2:])
        cases = (children(3), children(visible=3), children()[:-1],
                 children(visible=5, materialized=True)[:-1], clipped, shifted, wrong,
                 children(rows=(LOCAL, PLC, duplicate)), children(rows=(PLC, LOCAL)))
        for index, items in enumerate(cases):
            with self.subTest(case=index):
                self.assertIsNone(plc_devices._read_tree(tree(items)))


class SettingsLookup(TestCase):
    def setUp(self):
        self.ex = EBProExecutor(timeout=.5)
        self.table = tree(children())
        self.tab = Mock(ControlTypeName="TabItemControl", Name="设备", IsEnabled=True, IsOffscreen=False)
        self.selection = self.tab.GetSelectionItemPattern.return_value
        self.selection.IsSelected = True
        self.auto = Mock()
        self.auto.WalkControl.return_value = [(self.tab, 2), (self.table, 8)]
        self.port = Mock()
        self.port.session.return_value = nullcontext()
        self.header = None
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch("core.ebpro_change_editor.ChangeEditor", return_value=self.port))
        stack.enter_context(patch("core.ebpro_canvas_reader._editor",
                                  return_value=nullcontext((self.auto, object()))))
        self.dialog = stack.enter_context(patch("core.ebpro_change_editor.system_parameters",
                                                return_value=nullcontext(object())))
        self.bridge = stack.enter_context(patch("core.ebpro_native_bridge.is_native_bridge_available",
                                                return_value=True))
        stack.enter_context(patch("core.ebpro_canvas_reader.read_active_canvas",
                                  side_effect=lambda *_a, **_k: dict(plc_devices=self.header)))

    def plan(self, address, kind="bit_lamp"):
        target = dict(type=kind, x=120, y=100, width=80, height=40)
        self.port.canvas.return_value = canvas_changes.identify(
            dict(project="Demo", window_no=49, widgets=[target], count=1, plc_devices=self.header), "Demo")
        return self.ex.plan_hmi_change("update_object", object_ref=target["object_ref"],
                                       changes=dict(device="PLC", address=address))

    def batch(self, points):
        widgets = [self.ex._validate_widget(dict(type=kind, device="PLC", address=address,
                                                 x=120, y=50*i, width=80, height=40))
                   for i, (kind, address, _) in enumerate(points)]
        return self.ex._resolve_register_widgets(widgets)

    def test_settings_drive_both_plan_and_generation_when_header_is_missing(self):
        for kind, address, expected in POINTS:
            plan = self.plan(address, kind)
            self.assertEqual(plan["changes"], dict(device="PLC", address=expected))
        self.dialog.reset_mock()
        resolved = self.batch(POINTS)
        self.assertEqual([(w["device"], w["address"]) for w in resolved],
                         [("PLC", expected) for _, _, expected in POINTS])
        self.dialog.assert_called_once()
        self.port.select.assert_not_called()

    def test_wait_for_cells_then_read_twice_on_selected_tab(self):
        self.selection.IsSelected = False
        self.selection.Select.side_effect = lambda: setattr(self.selection, "IsSelected", True)
        self.table.GetChildren.side_effect = [children()[:-1], children(), children()]
        self.assertEqual(self.plan("HM0")["changes"]["address"], "HM-0")
        self.selection.Select.assert_called_once()
        self.assertEqual(self.table.GetChildren.call_count, 3)

    def test_local_row_can_appear_before_external_rows(self):
        self.table.GetChildren.side_effect = [children(rows=(LOCAL,)), children(), children()]
        self.assertEqual(self.plan("Y10000")["changes"]["address"], "Y-10000")
        self.assertGreaterEqual(self.table.GetChildren.call_count, 3)

    def test_unrelated_lists_do_not_shadow_the_device_tree(self):
        unrelated = SimpleNamespace(ControlTypeName="ListControl", IsEnabled=True, IsOffscreen=False)
        self.auto.WalkControl.return_value.insert(0, (unrelated, 4))
        self.assertEqual(self.plan("HD0", "numeric")["changes"]["address"], "HD-0")

    def test_stale_or_conflicting_tables_block_the_plan(self):
        other = children(rows=(LOCAL, (*PLC[:3], "XINJE XC Series", *PLC[4:])))
        self.table.GetChildren.side_effect = [children(), other]
        with self.assertRaisesRegex(ValueError, "变化"):
            self.plan("HM0")
        self.table.GetChildren.side_effect = None
        self.auto.WalkControl.return_value.append((tree(other), 5))
        with self.assertRaisesRegex(ValueError, "多个"):
            self.plan("HM0")
        self.assertFalse(self.ex._change_plans)

    def test_station_drift_stops_apply_before_selection(self):
        plan = self.plan("X10000")
        self.table.GetChildren.return_value = children(rows=(LOCAL, (*PLC[:-1], "2")))
        with self.assertRaisesRegex(canvas_changes.ChangeConflict, "变化"):
            self.ex.apply_hmi_change(plan["plan_id"])
        self.port.select.assert_not_called()

    def test_missing_settings_entrance_reports_which_evidence_failed(self):
        self.dialog.return_value = nullcontext(None)
        for header, expected in ((None, "画布设备表"), ({"PLC": dict(driver="unknown")}, "签名")):
            self.header = header
            for operation in (lambda: self.plan("Y10000"), lambda: self.batch(POINTS)):
                with self.assertRaisesRegex(ValueError, expected + ".*系统参数"):
                    operation()
        self.port.select.assert_not_called()

    def test_invalid_shortcuts_do_not_fall_through_to_a_tag_picker(self):
        self.dialog.return_value = nullcontext(None)
        for address in ("D0", "D-0", "HSC0", "VAR://X10000"):
            with self.subTest(address=address):
                with self.assertRaisesRegex(ValueError, "驱动"):
                    self.plan(address)
                for native in (True, False):
                    self.bridge.return_value = native
                    with self.assertRaisesRegex(ValueError, "驱动"):
                        self.batch([("bit_lamp", address, "")])
        self.assertFalse(self.ex._change_plans)
        self.port.select.assert_not_called()

    def test_invalid_shortcuts_on_a_known_xd_are_driver_errors(self):
        self.header = {"PLC": dict(driver="xd", signature="500200")}
        for address in ("D0", "HSC0", "VAR://X10000"):
            with self.subTest(address=address):
                with self.assertRaisesRegex(ValueError, "信捷 XD/XL"):
                    self.plan(address)
                with self.assertRaisesRegex(ValueError, "信捷 XD/XL"):
                    self.batch([("bit_lamp", address, "")])
        self.dialog.assert_not_called()

    def test_verified_symbols_are_preserved_even_when_they_look_like_registers(self):
        self.header = {"PLC": dict(driver="twincat")}
        addresses = ("D0", "HSC0", "HM0", "X10000", "RunFlag")
        for address in addresses:
            self.assertEqual(self.plan(address)["changes"]["address"], address)
        resolved = self.batch([("bit_lamp", address, "") for address in addresses])
        self.assertEqual([w["address"] for w in resolved], list(addresses))
        self.dialog.assert_not_called()
