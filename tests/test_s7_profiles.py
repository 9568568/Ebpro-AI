"""Real 421s property edits in isolated synthetic projects, replayed without a PLC."""
from contextlib import nullcontext
from copy import deepcopy
import hashlib
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile

from core.canvas_changes import ChangeConflict
from core.ebpro_canvas_reader import parse_clipboard_objects
from core.ebpro_change_editor import _selected_widget, _verify_numeric_display, _verify_switch
from core.ebpro_executor import EBProExecutor
from core.plc_registers import s7_register
from core.plc_tags import PLCTagStore
from core.s7_archive import identify_s7, s7_records
from core.s7_bindings import S7Preview, preview_s7_bindings
from core.s7_profiles import numeric_register
from core.s7_rebind import RebindMonitor, monitor_rebind


PAGE = dict(project="Demo.emtp", window_no=195)
# fixture prefix, tag, type, 1-based canvas index, first/second absolute address
SAMPLES = (
    ("mw", "ActualSpeed", "INT", 3, "MW20", "MW124"),
    ("db", "ActualSpeed", "INT", 3, "DB1.DBW2", "DB1.DBW124"),
    ("qw", "ActualSpeed", "INT", 3, "QW20", "QW124"),
    ("uint", "ActualSpeed", "UINT", 3, "MW20", "MW124"),
    ("sm", "StartCmd", "BOOL", 2, "M0.7", "M1.0"),
    ("on", "StartCmd", "BOOL", 2, "M0.7", "M1.0"),
    ("rw", "SetSpeed", "INT", 4, "MW20", "MW124"),
    ("rd", "SetSpeed", "INT", 4, "DB1.DBW2", "DB1.DBW124"),
)


class ProfileTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = {}
        for name in ("words", "unsigned", "float", "switch_m", "switch_q", "switch_db",
                     "switch_on", "switch_on_cross", "switch_stop", "inputs", "mixed"):
            with ZipFile(Path(__file__).parent / f"fixtures/421s_s7_{name}.zip") as z:
                for file in z.namelist():
                    assert file.endswith(".bin") and file[:-4] not in cls.data
                    cls.data[file[:-4]] = z.read(file)

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = PLCTagStore(tmp.name)
        self.ex = EBProExecutor()
        self.ex.asset_inbox = self.store.inbox
        self.port = Mock()
        self.port.session.return_value = nullcontext()
        editor = patch("core.ebpro_change_editor.ChangeEditor", return_value=self.port)
        editor.start()
        self.addCleanup(editor.stop)

    def table(self, plc, kind="INT", tag="ActualSpeed", access="RW", extra=""):
        path = self.store.inbox / "demo.csv"
        path.write_text("Name,Device,Address,Type,Access\n"
                        f"{tag},BenchS7,{plc},{kind},{access}\n" + extra, encoding="utf8")
        return self.store.import_file(path.name, address_mode="s7_absolute")["table_id"]

    def page(self, case, stage="reopen"):
        raw = self.data[f"{case}-{stage}"]
        canvas = dict(parse_clipboard_objects(raw, fields=True), **PAGE)
        result = identify_s7(canvas, "DemoScope", raw, native_count=8 if case.startswith("md") else 7)
        self.assertTrue(result["verified_objects"])
        return result

    def preview(self, page, table, index=3, tag="ActualSpeed", **kwargs):
        override = dict(object_ref=page["widgets"][index-1]["object_ref"], tag=tag)
        request = S7Preview(tag_table=table, device="BenchS7", addressing="absolute",
                            canvas=dict(**PAGE, overrides=[override]), **kwargs)
        report = preview_s7_bindings(self.store, request, read_canvas=lambda **kw: page)
        return next(r for r in report["rows"] if r["canvas_index"] == index)

    def request(self, page, table, plc, index=3, tag="ActualSpeed", *, short=True):
        selection = dict(binding_tag=tag, address=s7_register(plc).editor)
        request = dict(device="BenchS7", tag_table=table, bindings=[selection])
        if short:
            request.update(snapshot=page["snapshot"])
            selection.update(canvas_index=index)
        else:
            selection.update(object_ref=page["widgets"][index-1]["object_ref"])
        return request

    def test_mixed_short_batch_matches_individual_evidence_at_every_step(self):
        pages = [self.page("mixed", stage) for stage in ("before", "step1", "step2", "step3", "after")]
        self.assertEqual(pages[-1], self.page("mixed"))
        table = self.table("I3.5", "BOOL", "Feedback", "RO",
                           "StartCmd,BenchS7,M0.7,BOOL,RW\nActualSpeed,BenchS7,MW20,INT,RO\n"
                           "SetSpeed,BenchS7,DB1.DBW2,INT,RW\n")
        targets = (("Feedback", "I-35"), ("StartCmd", "M-7"), ("ActualSpeed", "MW-20"), ("SetSpeed", "DBn-10002"))
        request = dict(device="BenchS7", tag_table=table, snapshot=pages[0]["snapshot"],
                       bindings=[dict(canvas_index=i, binding_tag=tag, address=addr)
                                 for i, (tag, addr) in enumerate(targets, 1)])
        with ZipFile(Path(__file__).parent / "fixtures/421s_s7_lb_iq.zip") as lamps:
            witnesses = [lamps.read("first.bin")] + [self.data[k+"-reopen"] for k in ("sm1", "mw1", "rd1")]
        for index, witness in enumerate(witnesses):
            before, after = pages[index:index+2]
            _selected_widget(self.data[f"mixed-selected{index}"], before, before["widgets"][index])
            _, _, start, end = s7_records(witness, native_count=7)[0][index]
            self.assertEqual(after["widgets"][index]["object_ref"]["fingerprint"],
                             hashlib.sha256(witness[start:end]).hexdigest())
        self.port.canvas.side_effect = [pages[0], *pages]
        plan = self.ex.plan_s7_rebind(request)
        result = self.ex.apply_hmi_change(plan["plan_id"], confirm=True)
        self.assertEqual((result["state"], result["confirmed"]), ("applied", 4))
        self.assertEqual(result["result_snapshot"], pages[-1]["snapshot"])
        self.assertEqual(self.port.edit_selected.call_count, 4)

    def test_real_property_edits_only_move_primary_binding(self):
        for prefix, tag, kind, index, first, second in SAMPLES:
            for suffix, target in (("1", first), ("2", second), ("f", second), ("r", first)):
                case = prefix + suffix
                with self.subTest(case=case):
                    before, after = self.page(case, "before"), self.page(case, "after")
                    self.assertEqual(after, self.page(case))
                    self.assertEqual(self.data[case+"-after"][24:], self.data[case+"-reopen"][24:])
                    self.assertEqual(before["device_table_hash"], after["device_table_hash"])
                    original = before["widgets"][index-1]
                    _selected_widget(self.data[case+"-selected"], before, original)
                    for i, (a, b) in enumerate(zip(before["widgets"], after["widgets"], strict=True), 1):
                        old, new = a["object_ref"], b["object_ref"]
                        self.assertEqual(old["layer"], new["layer"])
                        self.assertEqual(old["fingerprint"] != new["fingerprint"], i == index)
                        if i == index:
                            self.assertEqual((b["device"], b["address"]), ("BenchS7", s7_register(target).editor))
                            self.assertEqual(old["s7_other_fields"], new["s7_other_fields"])
                            for field in ("description", "type_id", "mode", "blob_properties"):
                                self.assertEqual(a.get(field), b.get(field))
                    if suffix in ("f", "r"):
                        twin = prefix + ("2" if suffix == "f" else "1")
                        self.assertEqual(self.data[case+"-after"][24:], self.data[twin+"-after"][24:])

    def test_both_plan_forms_apply_and_reverse_lookup(self):
        for prefix, tag, kind, index, first, second in SAMPLES:
            for suffix, target in (("1", first), ("2", second), ("f", second), ("r", first)):
                case = prefix + suffix
                with self.subTest(case=case):
                    before, after = self.page(case, "before"), self.page(case)
                    table = self.table(target, kind, tag)
                    self.assertTrue(self.preview(before, table, index, tag)["can_plan_rebind"])
                    self.port.canvas.side_effect = [before, before, before, after]
                    plans = [self.ex.plan_s7_rebind(self.request(before, table, target, index, tag, short=s))
                             for s in (False, True)]
                    self.assertEqual(plans[0]["edits"], plans[1]["edits"])
                    self.ex.apply_hmi_change(plans[0]["plan_id"], cancel=True)
                    receipt = self.ex.apply_hmi_change(plans[1]["plan_id"], confirm=True)
                    self.assertEqual((receipt["state"], receipt["confirmed"]), ("applied", 1))
                    row = self.preview(after, table, index, tag)
                    self.assertTrue(row["same_binding"])
                    self.assertEqual(row["current_point"]["tag"], tag)
                    self.assertFalse(row["can_plan_rebind"])

    def test_comparison_covers_last_byte_without_aliasing_db_blocks(self):
        for case, original, target, byte in (
            ("mw2", "MW124", "MW20", "MB21"), ("db2", "DB1.DBW124", "DB1.DBW2", "DB1.DBB3"),
            ("qw2", "QW124", "QW20", "QB21"),
        ):
            with self.subTest(case=case):
                old = self.table(original)
                new = self.table(target, extra=f"Last,BenchS7,{byte},BYTE,RO\nOther,BenchS7,DB2.DBB3,BYTE,RO\n")
                row = self.preview(self.page(case), new, baseline_tag_table=old)
                self.assertEqual(row["table_change"]["shared_words"],
                                 [dict(side="target", version="current", tags=["Last"])])

    def test_cross_area_cross_db_and_odd_byte_rejected_before_selection(self):
        for case, destination in (("mw1", "QW20"), ("qw1", "IW20"), ("db1", "DB2.DBW2"),
                                  ("db1", "DB1.DBW3"), ("mw1", "MW21"), ("qw1", "QW23")):
            page = self.page(case)
            table = self.table(destination, access="RO")
            self.port.canvas.return_value = page
            with self.subTest(case=case, destination=destination), self.assertRaisesRegex(ValueError, "偶数"):
                self.ex.plan_s7_rebind(self.request(page, table, destination))
        self.port.select.assert_not_called()

    def test_switch_cross_area_is_directional_and_requires_explicit_rw(self):
        for case, target in (("sq1", "Q2.0"), ("sq2", "Q12.4"),
                             ("sd1", "DB1.DBX2.0"), ("sd2", "DB1.DBX12.4"),
                             ("oq1", "Q2.0"), ("oq2", "Q12.4"),
                             ("od1", "DB1.DBX2.0"), ("od2", "DB1.DBX12.4")):
            before, after = self.page(case, "before"), self.page(case)
            _selected_widget(self.data[case+"-selected"], before, before["widgets"][1])
            self.assertEqual(after, self.page(case, "after"))
            for access in ("RO", "WO", ""):
                table = self.table(target, "BOOL", "StartCmd", access)
                row = self.preview(before, table, 2, "StartCmd")
                self.assertFalse(row.get("can_plan_rebind"))
                self.port.canvas.return_value = before
                with self.assertRaises((ValueError, ChangeConflict)):
                    self.ex.plan_s7_rebind(self.request(before, table, target, 2, "StartCmd"))
            table = self.table(target, "BOOL", "StartCmd")
            self.port.canvas.side_effect = [before, before, after]
            plan = self.ex.plan_s7_rebind(self.request(before, table, target, 2, "StartCmd"))
            self.assertEqual(self.ex.apply_hmi_change(plan["plan_id"], confirm=True)["confirmed"], 1)
            reverse = self.preview(after, self.table("M3.0", "BOOL", "StartCmd"), 2, "StartCmd")
            self.assertFalse(reverse["can_plan_rebind"])
            self.port.canvas.side_effect = None

    def test_switch_input_security_separate_write_and_unverified_modes_blocked(self):
        before = self.page("sm1", "before")
        table = self.table("I0.7", "BOOL", "StartCmd", "RO")
        self.assertEqual(self.preview(before, table, 2, "StartCmd")["status"], "blocked")
        table = self.table("M0.7", "BOOL", "StartCmd")
        for key, value in (("mode", "切换开关"), ("security_address", "LB-8"),
                           ("write_address", "M-10"), ("write_device", "DemoA")):
            bad = deepcopy(before)
            bad["widgets"][1][key] = value
            self.port.canvas.return_value = bad
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "位开关"):
                self.ex.plan_s7_rebind(self.request(bad, table, "M0.7", 2, "StartCmd"))
        self.port.select.assert_not_called()

    def test_switch_confirm_guard_checks_mode_description_macro_and_visibility(self):
        dlg = Mock()
        target = self.page("sm1", "before")["widgets"][1]
        with (patch.object(self.ex, "_verify_dialog_address") as verify,
              patch.object(self.ex, "_bind_dialog_address", return_value=()),
              patch.object(self.ex, "_select_dialog_tab"),
              patch("core.ebpro_change_editor._verify_property_visibility",
                    side_effect=ChangeConflict("遮挡"))):
            with self.assertRaisesRegex(ChangeConflict, "遮挡"):
                self.ex._apply_dialog_properties(
                    dlg, dict(device="BenchS7", address="M-7"), widget_type="bit_switch",
                    verify_before_ok=lambda d: _verify_switch(self.ex, d, target))
            verify.assert_called_once_with(dlg, [
                ("1174", "EditControl", "描述", "启动命令"),
                ("1151", "ComboBoxControl", "开关类型", "复归型"),
                ("1855", "CheckBoxControl", "触发宏指令", False),
            ])
            dlg.ButtonControl.return_value.Click.assert_not_called()

    def test_switch_table_change_rejects_unverified_reverse_and_missing_access(self):
        before = self.page("sq1")
        old = self.table("Q2.0", "BOOL", "StartCmd")
        for access in ("", "RW"):
            new = self.table("M0.7", "BOOL", "StartCmd", access)
            row = self.preview(before, new, 2, "StartCmd", baseline_tag_table=old)
            self.assertEqual(row["table_change"]["status"], "moved")
            self.assertIn("位开关" if access else "RW", row["table_change"]["rebind_limit"])
            self.assertFalse(row["can_plan_rebind"])

    def test_stop_after_first_switch_repreview_only_remaining_and_resume(self):
        initial, partial, final = self.page("halt", "before"), self.page("halt"), self.page("resume")
        self.assertEqual(partial, self.page("resume", "before"))
        self.assertEqual(partial, self.page("halt", "after"))
        self.assertEqual(final, self.page("resume", "after"))
        _selected_widget(self.data["halt-selected"], initial, initial["widgets"][1])
        _selected_widget(self.data["resume-selected"], partial, partial["widgets"][5])
        table = self.table("M0.7", "BOOL", "StartCmd", extra="Running,BenchS7,M1.0,BOOL,RW\n")
        req = self.request(initial, table, "M0.7", 2, "StartCmd")
        req["bindings"].append(dict(canvas_index=6, binding_tag="Running", address="M-10"))
        self.port.canvas.side_effect = [initial, initial, partial, partial, partial, final]
        plan = self.ex.plan_s7_rebind(req)
        stop = Event()
        with monitor_rebind(RebindMonitor(plan["plan_id"], stop, lambda _, done, *args: stop.set() if done else None)):
            result = self.ex.apply_hmi_change(plan["plan_id"], confirm=True)
        self.assertEqual((result["state"], result["confirmed"]), ("stopped", 1))
        self.port.select.assert_called_once()
        self.assertTrue(self.preview(partial, table, 2, "StartCmd")["same_binding"])
        self.assertTrue(self.preview(partial, table, 6, "Running")["can_plan_rebind"])
        pending = self.ex.plan_s7_rebind(self.request(partial, table, "M1.0", 6, "Running"))
        receipt = self.ex.apply_hmi_change(pending["plan_id"], confirm=True)
        self.assertEqual(receipt["result_snapshot"], final["snapshot"])
        self.assertEqual(self.port.select.call_count, 2)

    def test_switch_readback_mode_change_stops_second_switch(self):
        before, after = self.page("sm1", "before"), self.page("sm1")
        table = self.table("M0.7", "BOOL", "StartCmd", extra="Running,BenchS7,M1.0,BOOL,RW\n")
        request = self.request(before, table, "M0.7", 2, "StartCmd")
        request["bindings"].append(dict(canvas_index=6, binding_tag="Running", address="M-10"))
        after["widgets"][1]["mode"] = "切换开关"
        self.port.canvas.side_effect = [before, before, after]
        plan = self.ex.plan_s7_rebind(request)
        with self.assertRaises(ChangeConflict) as exc:
            self.ex.apply_hmi_change(plan["plan_id"], confirm=True)
        self.assertEqual(exc.exception.details["state"], "needs_review")
        self.assertEqual(exc.exception.details["confirmed"], 0)
        self.port.edit_selected.assert_called_once()

    def test_input_ranges_precision_protection_and_single_address_are_exact(self):
        for case in ("rw1", "rw2", "rd1", "rd2"):
            page = self.page(case)
            w = page["widgets"][3]
            self.assertEqual(w["blob_properties"], dict(input_enabled=True, data_format="16-bit Signed"))
            self.assertEqual(w["object_ref"]["s7_other_fields"],
                             "37d5cf9908caf5f84a5e3f19c091c68fb44de276b9a3e6d099f0ee38037f5bac")
            raw = self.data[case+"-reopen"]
            model, offsets, start, end = s7_records(raw, native_count=7)[0][3]
            self.assertEqual(raw[start], 0x1D)
            origin = model["record_start"]
            self.assertEqual(struct.unpack_from("<BBdd", raw, offsets[0x18D-origin]), (4, 0, 0, 9999))
            for offset, bit in ((0x18D, 1), (0x18E, 1), (0x18F, 1), (0x197, 1),
                                (0xFB, 0x20), (0x150, 1), (0x151, 1), (0x16D, 1)):
                changed = bytearray(raw)
                changed[offsets[offset-origin]] ^= bit
                self.assertIsNone(s7_records(bytes(changed), native_count=7))

    def test_input_rejects_read_only_word_double_word_and_inferred_permissions(self):
        page = self.page("rw1", "before")
        self.port.canvas.return_value = page
        for plc, fmt, access in (("IW20", "INT", "RO"), ("ID20", "REAL", "RO"),
                                 ("MW20", "INT", "RO"), ("DB1.DBW2", "INT", "RO"),
                                 ("MW20", "INT", ""), ("MW20", "INT", "WO"),
                                 ("MW20", "UINT", "RW"), ("QW20", "INT", "RW")):
            with self.subTest(plc=plc, fmt=fmt, access=access):
                table = self.table(plc, fmt, "SetSpeed", access)
                row = self.preview(page, table, 4, "SetSpeed")
                if access == "RO":
                    self.assertEqual(row["status"], "blocked")
                self.assertFalse(row.get("can_plan_rebind"))
                with self.assertRaises((ValueError, ChangeConflict)):
                    self.ex.plan_s7_rebind(self.request(page, table, plc, 4, "SetSpeed"))
        self.port.select.assert_not_called()

    def test_input_precommit_rechecks_both_tabs_and_addresses(self):
        dlg = Mock()
        with (patch.object(self.ex, "_verify_dialog_address") as verify,
              patch.object(self.ex, "_select_dialog_tab"),
              patch("core.ebpro_change_editor._verify_property_visibility") as visible):
            _verify_numeric_display(self.ex, dlg, "Target", input_enabled=True)
            checks = {f[0]: f[3] for call in verify.call_args_list for f in call.args[1]}
            self.assertEqual(checks, {"1952": "16-bit Signed", "1204": False, "1196": "4", "1197": "0",
                                      "1875": True, "1876": False, "1200": "0", "1203": "9999",
                                      "1205": False, "1856": False, "1857": False, "1174": "Target", "1206": True})
            visible.assert_called_once_with(self.ex, dlg)

    def test_md_float_keeps_its_native_marker_and_uses_four_bytes(self):
        for case, other, old, target in (("mdf", "mdr", "MD20", "MD124"), ("mdr", "mdf", "MD124", "MD20")):
            before, after = self.page(case, "before"), self.page(case)
            self.assertEqual(after, self.page(case, "after"))
            self.assertEqual(after, self.page(other, "before"))
            widget = before["widgets"][7]
            _selected_widget(self.data[case+"-selected"], before, widget)
            self.assertEqual(widget["blob_properties"], dict(data_format="32-bit Float", input_enabled=False))
            self.assertEqual(widget["object_ref"]["s7_other_fields"],
                             "7a69951a77ae4a301092cd7eff8a1d20e168fd7596b2637af7f6dadb9eb6a560")
            last = int(target[2:]) + 3
            table = self.table(target, "REAL", "FlowRate", extra=f"Last,BenchS7,MB{last},BYTE,RO\n")
            row = self.preview(before, table, 8, "FlowRate", baseline_tag_table=self.table(old, "REAL", "FlowRate"))
            self.assertEqual(row["storage_bits"], 32)
            self.assertEqual(row["table_change"]["shared_words"][0]["tags"], ["Last"])
            self.port.canvas.side_effect = [before, before, after]
            plan = self.ex.plan_s7_rebind(self.request(before, table, target, 8, "FlowRate", short=case == "mdf"))
            self.assertEqual(self.ex.apply_hmi_change(plan["plan_id"], confirm=True)["confirmed"], 1)

    def test_float_lw_cross_area_and_unverified_width_rejected(self):
        for case, target in (("mdf", "ID20"), ("mdr", "DB1.DBD20"), ("mdf", "MD21")):
            page = self.page(case, "before")
            row = self.preview(page, self.table(target, "REAL", "FlowRate", "RO"), 8, "FlowRate")
            self.assertFalse(row["can_plan_rebind"])
        raw = self.data["mdf-before"]
        model, offsets, start, end = s7_records(raw, native_count=8)[0][7]
        for field in (124, 127, 275):
            changed = bytearray(raw)
            changed[offsets[field]] ^= 1
            self.assertIsNone(s7_records(bytes(changed), native_count=8))

    def test_word_and_uint_are_equivalent_only_for_the_verified_unsigned_profile(self):
        page = self.page("uint1", "before")
        for kind in ("WORD", "UINT"):
            row = self.preview(page, self.table("MW20", kind))
            self.assertTrue(row["can_plan_rebind"])
            self.assertEqual(row["data_type"], "16-bit Unsigned")
            for dst in ("QW20", "DB1.DBW20", "IW20"):
                blocked = self.preview(page, self.table(dst, kind, access="RO"))
                self.assertFalse(blocked["can_plan_rebind"])
                self.assertIn("MW", blocked["rebind_limit"])
        self.assertEqual(self.preview(page, self.table("MW20", "INT"))["status"], "blocked")

    def test_noncanonical_or_out_of_range_addresses_cannot_be_decoded(self):
        for area, value in (("DBn", "9998"), ("DBn", "1000020000"), ("DBn", "19999"),
                            ("MW", "020"), ("MW", "65534"), ("QW", "-2"), ("DBnW", "10002")):
            self.assertIsNone(numeric_register(area, value))
        raw = self.data["db1-reopen"]
        malformed = raw.replace("10002".encode("utf-16-le"), "00002".encode("utf-16-le"))
        self.assertIsNone(s7_records(malformed, native_count=7))

    def test_sibling_layers_cannot_swap_even_with_unchanged_fingerprints(self):
        before, after = self.page("sm1", "before"), self.page("sm1")
        left, right = (after["widgets"][i]["object_ref"] for i in (0, 4))
        left["layer"], right["layer"] = right["layer"], left["layer"]
        self.port.canvas.side_effect = [before, before, after]
        table = self.table("M0.7", "BOOL", "StartCmd")
        plan = self.ex.plan_s7_rebind(self.request(before, table, "M0.7", 2, "StartCmd"))
        with self.assertRaisesRegex(ChangeConflict, "图层"):
            self.ex.apply_hmi_change(plan["plan_id"], confirm=True)

    def test_digest_layer_and_sibling_drift_stop_immediately(self):
        before = self.page("mw1", "before")
        for field in ("s7_other_fields", "layer", "sibling"):
            after = deepcopy(self.page("mw1"))
            if field == "sibling":
                after["widgets"][0]["object_ref"]["fingerprint"] = "changed"
            else:
                after["widgets"][2]["object_ref"][field] = 0 if field == "layer" else "changed"
            self.port.canvas.side_effect = [before, before, after]
            plan = self.ex.plan_s7_rebind(self.request(before, self.table("MW20"), "MW20"))
            with self.subTest(field=field), self.assertRaises(ChangeConflict) as exc:
                self.ex.apply_hmi_change(plan["plan_id"], confirm=True)
            self.assertEqual(exc.exception.details["confirmed"], 0)
            self.assertEqual(exc.exception.details["state"], "needs_review")
