"""Independent 421s display samples. No editor, PLC or clipboard writes."""
from contextlib import nullcontext
from copy import deepcopy
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile

from core.canvas_changes import ChangeConflict
from core.clipboard_translation import exact_records, translate_clipboard_archive
from core.ebpro_canvas_reader import parse_clipboard_objects
from core.ebpro_change_editor import _selected_widget, _verify_numeric_display
from core.ebpro_executor import EBProExecutor
from core.external_plc_blob import _read_slots
from core.plc_tags import PLCTagStore
from core.s7_archive import identify_s7, s7_records
from core.s7_bindings import S7Preview, preview_s7_bindings

PAGE = dict(project="Demo.emtp", window_no=195)
CASES = (("iw20", "LW-344", "IW-20"), ("iw124", "LW-344", "IW-124"),
         ("forward", "IW-20", "IW-124"), ("reverse", "IW-124", "IW-20"))


class NumericEvidenceTests(TestCase):
    @classmethod
    def setUpClass(cls):
        with ZipFile(Path(__file__).parent / "fixtures/421s_s7_numeric.zip") as z:
            cls.data = {name[:-4]: z.read(name) for name in z.namelist()}

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = PLCTagStore(tmp.name)
        self.ex = EBProExecutor()
        self.ex.asset_inbox = self.store.inbox
        self.port = Mock()
        self.port.session.return_value = nullcontext()
        stub = patch("core.ebpro_change_editor.ChangeEditor", return_value=self.port)
        stub.start()
        self.addCleanup(stub.stop)

    def table(self, address="IW20", kind="INT", access="RO", extra=""):
        src = self.store.inbox / "demo.csv"
        src.write_text("Name,Device,Address,Type,Comment,Access\n"
                       f"ActualSpeed,BenchS7,{address},{kind},实际速度,{access}\n" + extra, encoding="utf8")
        return self.store.import_file(src.name, address_mode="s7_absolute")["table_id"]

    def page(self, name):
        raw = self.data[name]
        page = identify_s7(dict(parse_clipboard_objects(raw, fields=True), **PAGE), "DemoScope",
                           raw, native_count=7)
        self.assertTrue(page["verified_objects"])
        return page

    def preview(self, page, table, **options):
        req = S7Preview(device="BenchS7", addressing="absolute", tag_table=table, canvas=PAGE, **options)
        result = preview_s7_bindings(self.store, req, read_canvas=lambda **kw: page)
        return next(r for r in result["rows"] if r["canvas_index"] == 3)

    def request(self, page, address, *, short=True):
        req = dict(device="BenchS7", tag_table=self.table(address.replace("-", "")))
        binding = dict(binding_tag="ActualSpeed", address=address)
        if short:
            req["snapshot"] = page["snapshot"]
            binding["canvas_index"] = 3
        else:
            binding["object_ref"] = page["widgets"][2]["object_ref"]
        return dict(req, bindings=[binding])

    def test_independent_samples_and_saved_records(self):
        for case, source, dest in CASES:
            with self.subTest(case=case):
                before = self.page(case + "-before")
                _selected_widget(self.data[case + "-selected"], before, before["widgets"][2])
                after = self.page(case + "-after")
                self.assertEqual(after, self.page(case + "-reopen"))
                self.assertEqual(self.data[case + "-after"][24:], self.data[case + "-reopen"][24:])
                for stage, page, address in (("before", before, source), ("after", after, dest)):
                    raw = self.data[case + "-" + stage]
                    self.assertIsNone(exact_records(raw))
                    self.assertIsNone(translate_clipboard_archive(raw, 80, 90))
                    _, _, a, b = s7_records(raw, native_count=7)[0][2]
                    slots = _read_slots(raw, "numeric", a, b)
                    area, offset = address.split("-")
                    self.assertEqual((raw[a], raw[slots[6].end+3], raw[slots[-1].end]), (30, 1, 7))
                    self.assertEqual((raw[slots[4].start-3], slots[4].text), (106 if area == "IW" else 8, offset))
                    widget = page["widgets"][2]
                    self.assertEqual(widget["description"], "实际速度")
                    self.assertEqual(widget["device"], "BenchS7" if area == "IW" else "Local HMI")
                    self.assertEqual(widget["address"], address)
                    self.assertEqual(widget["blob_properties"], dict(input_enabled=False, data_format="16-bit Signed"))
                    self.assertTrue(widget["object_ref"]["s7_numeric_verified"])
                    self.assertEqual(widget["object_ref"]["s7_other_fields"],
                                     "3d3f62fca60aa800207ef0a0cf56b7bac47edec05bbdcae0483f9fd86c28a8af")
                    self.assertEqual(widget["object_ref"]["fingerprint"], hashlib.sha256(raw[a:b]).hexdigest())
                for i, (old, new) in enumerate(zip(before["widgets"], after["widgets"], strict=True)):
                    self.assertEqual(old["object_ref"]["fingerprint"] != new["object_ref"]["fingerprint"], i == 2)
                self.assertEqual(self.data[case + "-after"][24:], self.data[dest.lower().replace("-", "") + "-after"][24:])

    def test_changed_display_fields_are_not_verified(self):
        raw = self.data["iw20-reopen"]
        _, _, a, b = s7_records(raw, native_count=7)[0][2]
        slots = _read_slots(raw, "numeric", a, b)
        for offset in (a, slots[4].start-3, slots[-1].end, slots[6].end+3, b-1):
            bad = bytearray(raw)
            # 0x6a ^ 1 is now a verified QW selector. Corrupt a high bit
            # instead so this case continues to exercise an unknown area.
            bad[offset] ^= 0x80 if offset == slots[4].start-3 else 1
            with self.subTest(offset=offset):
                self.assertIsNone(s7_records(bytes(bad), native_count=7))
        for bad in (raw[:-1], raw.replace(b"BenchS7", b"Unknown"),
                    raw.replace(b"\xdd\x01\0", b"\x2b\x01\0"),
                    raw[:slots[4].start+4] + b"0\x000\x00" + raw[slots[4].end:]):
            self.assertIsNone(s7_records(bad, native_count=7))

    def test_valid_but_different_area_invalidates_old_selection(self):
        original = self.page("iw20-reopen")
        with ZipFile(Path(__file__).parent / "fixtures/421s_s7_words.zip") as z:
            raw = z.read("qw1-reopen.bin")
        current = identify_s7(dict(parse_clipboard_objects(raw, fields=True), **PAGE), "DemoScope",
                              raw, native_count=7)
        self.assertNotEqual(original["snapshot"], current["snapshot"])
        self.port.canvas.return_value = current
        for short in (True, False):
            with self.assertRaises(ChangeConflict):
                self.ex.plan_s7_rebind(self.request(original, "IW-124", short=short))
        self.port.select.assert_not_called()

    def test_contradictory_display_read_does_not_authorize_partial_page(self):
        raw = self.data["iw20-reopen"]
        canvas = dict(parse_clipboard_objects(raw, fields=True), **PAGE)
        canvas["widgets"][2]["blob_properties"]["input_enabled"] = True
        original = deepcopy(canvas)
        self.assertIsNone(identify_s7(canvas, "DemoScope", raw, native_count=7))
        self.assertEqual(canvas, original)

    def test_numeric_requires_visible_centre_and_fresh_table_before_selection(self):
        before = self.page("iw20-before")
        covered = deepcopy(before)
        covered["widgets"][6].update(x=290, y=188, width=40, height=15)
        self.port.canvas.return_value = covered
        with self.assertRaisesRegex(ChangeConflict, "重叠"):
            self.ex.plan_s7_rebind(self.request(covered, "IW-20", short=False))
        self.port.canvas.return_value = before
        plan = self.ex.plan_s7_rebind(self.request(before, "IW-20"))
        self.port.canvas.return_value = dict(before, device_table_hash="changed")
        with self.assertRaises(ChangeConflict):
            self.ex.apply_hmi_change(plan["plan_id"], confirm=True)
        self.port.select.assert_not_called()

    def test_wrong_index_static_text_and_unverified_input_cannot_be_rebound(self):
        page = self.page("iw20-before")
        self.port.canvas.return_value = page
        for index in (1, 4, 7):
            req = self.request(page, "IW-20")
            req["bindings"][0]["canvas_index"] = index
            with self.subTest(index=index), self.assertRaises(ChangeConflict):
                self.ex.plan_s7_rebind(req)
        self.port.select.assert_not_called()

    def test_audit_type_and_second_byte_conflict(self):
        page = self.page("iw20-reopen")
        old = self.table()
        row = self.preview(page, old)
        self.assertEqual(row["current_point"]["tag"], "ActualSpeed")
        self.assertTrue(row["same_binding"])
        self.assertFalse(row["can_plan_rebind"])
        self.assertEqual(row["storage_bits"], 16)
        row = self.preview(page, self.table("IW124", extra="Second,BenchS7,IB125,BYTE,Test,RO\n"),
                           baseline_tag_table=old)
        self.assertEqual(row["table_change"]["status"], "moved")
        self.assertEqual(row["table_change"]["shared_words"],
                         [dict(side="target", version="current", tags=["Second"])])
        row = self.preview(page, self.table(kind="UINT"))
        self.assertEqual(row["current_point"]["status"], "blocked")
        self.assertEqual(row["status"], "blocked")
        self.assertFalse(self.preview(self.page("iw20-before"), old).get("current_point"))

    def test_plan_and_apply_replay_both_reference_forms(self):
        for case, _, address in CASES:
            before, after = self.page(case + "-before"), self.page(case + "-after")
            self.port.canvas.side_effect = [before, before, before, after]
            full = self.ex.plan_s7_rebind(self.request(before, address, short=False))
            short = self.ex.plan_s7_rebind(self.request(before, address))
            self.assertEqual(full["edits"], short["edits"])
            self.ex.apply_hmi_change(full["plan_id"], cancel=True)
            result = self.ex.apply_hmi_change(short["plan_id"], confirm=True)
            self.assertEqual((result["state"], result["confirmed"]), ("applied", 1))
            self.assertEqual(result["edits"][0]["readback"]["object_ref"], after["widgets"][2]["object_ref"])

    def test_unsupported_sources_targets_and_input_are_blocked(self):
        page = self.page("iw20-before")
        for dst in ("MW-21", "QW-21", "IW-21"):
            self.port.canvas.return_value = page
            with self.subTest(dst=dst), self.assertRaisesRegex(ValueError, "偶数|目标区"):
                self.ex.plan_s7_rebind(self.request(page, dst))
        for field, value in (("input_enabled", True), ("data_format", "16-bit Unsigned")):
            changed = deepcopy(page)
            changed["widgets"][2]["blob_properties"][field] = value
            row = self.preview(changed, self.table("MW20", "UINT" if field == "data_format" else "INT", "RW"))
            self.assertFalse(row["can_plan_rebind"])
            self.assertIn("数值框", row["rebind_limit"])
        self.port.select.assert_not_called()

    def test_no_cross_device_or_alternate_display_style(self):
        page = self.page("iw20-reopen")
        page["widgets"][2]["device"] = "DemoA"
        self.assertFalse(self.preview(page, self.table("IW124"))["can_plan_rebind"])
        raw = self.data["iw20-before"]
        model, offsets, _, _ = s7_records(raw, native_count=7)[0][2]
        token = model["strings"][-1][0]
        start = offsets[token] + 4
        self.assertEqual(raw[start:start+2], b"#\x00")
        styled = raw[:start] + b"F\x00" + raw[start+2:]
        result = s7_records(styled, native_count=7)
        self.assertTrue(result is None or 2 not in result[2])

    def test_obscured_numeric_dialog_never_clicks_ok(self):
        dlg = Mock(NativeWindowHandle=18)
        gui = Mock()
        gui.GetForegroundWindow.return_value = dlg.NativeWindowHandle
        gui.WindowFromPoint.return_value = 25
        arrow, button = Mock(), dlg.ButtonControl.return_value
        for control in (arrow, button):
            control.BoundingRectangle = Mock(left=10, right=50, top=20, bottom=40)
        with (patch.dict("sys.modules", win32gui=gui, win32con=Mock(GA_ROOT=2)),
              patch.object(self.ex, "_select_dialog_tab"),
              patch.object(self.ex, "_verify_dialog_address") as verify,
              patch.object(self.ex, "_bind_dialog_address", return_value=()),
              patch.object(self.ex, "_dialog_field", return_value=arrow),
              patch.object(self.ex, "_require_control", return_value=button)):
            for roots in ([99], [18, 99], [18, 18, 99]):
                gui.GetAncestor.side_effect = roots
                with self.subTest(roots=roots), self.assertRaisesRegex(ChangeConflict, "遮挡"):
                    self.ex._apply_dialog_properties(
                        dlg, dict(device="BenchS7", address="IW-20"), widget_type="numeric",
                        verify_before_ok=lambda d: _verify_numeric_display(self.ex, d, "实际速度"))
                button.Click.assert_not_called()
                dlg.Disappears.assert_not_called()
            verify.assert_any_call(dlg, [("1952", "ComboBoxControl", "资料格式", "16-bit Signed")])
            verify.assert_any_call(dlg, [("1174", "EditControl", "描述", "实际速度"),
                                         ("1206", "CheckBoxControl", "启用输入功能", False)])

    def test_bad_first_readback_stops_following_lamp(self):
        before = self.page("iw20-before")
        request = self.request(before, "IW-20")
        request["tag_table"] = self.table(extra="Ready,BenchS7,M3.5,BOOL,准备,RO\n")
        request["bindings"].append(dict(canvas_index=1, binding_tag="Ready", address="M-35"))
        for field in ("description", "input_enabled", "data_format", "s7_other_fields", "device_table_hash"):
            bad = self.page("iw20-after")
            target = bad["widgets"][2]
            if field == "description":
                target[field] = "Changed"
            elif field == "device_table_hash":
                bad[field] = "changed"
            elif field == "s7_other_fields":
                target["object_ref"][field] = "changed"
            else:
                target["blob_properties"][field] = True if field == "input_enabled" else "16-bit Unsigned"
            self.port.reset_mock()
            self.port.canvas.side_effect = [before, before, bad]
            plan = self.ex.plan_s7_rebind(request)
            with self.subTest(field=field), self.assertRaises(ChangeConflict) as failure:
                self.ex.apply_hmi_change(plan["plan_id"], confirm=True)
            self.assertEqual(failure.exception.details["state"], "needs_review")
            self.assertEqual(failure.exception.details["confirmed"], 0)
            self.port.edit_selected.assert_called_once()
