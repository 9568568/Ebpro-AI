"""421s switch audit and strict transition checks, separate from clipboard paste."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock
from zipfile import ZipFile

from core.clipboard_translation import exact_records, translate_clipboard_archive
from core.ebpro_canvas_reader import parse_clipboard_objects
from core.ebpro_executor import EBProExecutor
from core.external_plc_blob import _address_records, _read_slots, register_target
from core.plc_batch import binding
from core.plc_tags import PLCTagStore
from core.s7_archive import identify_s7, s7_records
from core.s7_bindings import S7Preview, preview_s7_bindings
from core.s7_rebind import S7Rebind, plan_rebind


POINTS = {
    "M-7": "M0.7", "M-10": "M1.0", "Q-7": "Q0.7", "Q-10": "Q1.0",
    "DBnBit-100007": "DB1.DBX0.7", "DBnBit-200010": "DB2.DBX1.0",
}


def canvas(raw, *, native_count=None):
    page = int.from_bytes(raw[14:16], "little")
    widgets = parse_clipboard_objects(raw, fields=True)
    return identify_s7(dict(widgets, project="Training.emtp", window_no=page), "Test", raw,
                       native_count=native_count)


class S7SwitchTests(TestCase):
    @classmethod
    def setUpClass(cls):
        with ZipFile(Path(__file__).parent / "fixtures" / "421s_s7_switches.zip") as z:
            cls.samples = {name[:-4]: z.read(name) for name in z.namelist()}

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = PLCTagStore(temp.name)
        self.table = self.load("old.csv", "".join(f"Cmd{i},BenchS7,{a},BOOL,RW\n"
                                                   for i, a in enumerate(POINTS.values())))

    def load(self, name, rows):
        (self.store.inbox / name).write_text("Name,Device,Address,Type,Access\n" + rows, encoding="utf8")
        return self.store.import_file(name, address_mode="s7_absolute")["table_id"]

    def test_six_reopened_pages_independent_from_the_placement_path(self):
        self.assertEqual(set(self.samples), set(POINTS))
        for i, (address, plc) in enumerate(POINTS.items()):
            with self.subTest(address=address):
                raw = self.samples[address]
                self.assertIsNone(exact_records(raw))
                self.assertIsNone(translate_clipboard_archive(raw, 10, 10))
                self.assertIsNone(register_target("bit_switch", address))
                self.assertIsNone(binding(dict(type="bit_switch", device="BenchS7", address=address)))
                page = canvas(raw)
                self.assertEqual(page["window_no"], 202+i)
                request = S7Preview(tag_table=self.table, addressing="absolute", device="BenchS7",
                                    canvas=dict(project="Training.emtp", window_no=202+i))
                report = preview_s7_bindings(self.store, request, read_canvas=Mock(return_value=page))
                self.assertEqual(report["canvas"]["current_point_counts"], {"matched": 1})
                row, = report["rows"]
                self.assertEqual(row["current"]["mode"], "设为 ON")
                self.assertEqual(row["current"]["address"], address)
                self.assertEqual(row["current_point"]["tag"], f"Cmd{i}")
                self.assertEqual(row["current_point"]["plc_address"], plc)
                self.assertTrue(row["object_ref"]["s7_switch_verified"])
                self.assertEqual(len(row["object_ref"]["s7_other_fields"]), 64)
                self.assertNotIn("binding_tag", row)

    def test_unverified_reverse_switch_plan_rejected_even_for_rw_target(self):
        page = canvas(self.samples["Q-7"])
        obj = page["widgets"][0]["object_ref"]
        new = self.load("new.csv", "Cmd2,BenchS7,M2.0,BOOL,RW\n")
        args = dict(tag_table=new, device="BenchS7")
        request = S7Preview(**args, addressing="absolute", baseline_tag_table=self.table,
                            canvas=dict(project="Training.emtp", window_no=204,
                                        overrides=[dict(object_ref=obj, tag="Cmd2")]))
        port = Mock()
        port.canvas.return_value = page
        result = preview_s7_bindings(self.store, request, read_canvas=port.canvas)
        row, = result["rows"]
        self.assertEqual(row["table_change"]["target_register"], "M-20")
        self.assertFalse(row["can_plan_rebind"])
        self.assertTrue(row["writing"])
        executor = EBProExecutor()
        executor.asset_inbox = self.store.inbox
        selection = S7Rebind(**args, bindings=[dict(object_ref=obj, binding_tag="Cmd2", address="M-20")])
        with self.assertRaisesRegex(ValueError, "位开关"):
            plan_rebind(executor, port, selection)
        self.assertFalse(executor._change_plans)
        port.select.assert_not_called()
        port.edit_selected.assert_not_called()

    def test_revoked_permission_blocks_switch_candidate_and_version_change(self):
        page = canvas(self.samples["Q-7"])
        target = self.load("new.csv", "Cmd2,BenchS7,M2.0,BOOL,RO\n")
        obj = page["widgets"][0]["object_ref"]
        request = S7Preview(device="BenchS7", addressing="absolute", tag_table=target,
                            baseline_tag_table=self.table, canvas=dict(project="Training.emtp", window_no=204,
                            overrides=[dict(object_ref=obj, tag="Cmd2")]))
        row, = preview_s7_bindings(self.store, request, read_canvas=Mock(return_value=page))["rows"]
        self.assertEqual(row["status"], "blocked")
        self.assertEqual(row["table_change"]["status"], "blocked")
        self.assertNotIn("binding_tag", row)

    def test_mixed_page_uses_separate_lamp_and_switch_evidence(self):
        from tests.test_s7_rebind import two_lamps
        # Synthetic combined selection, keeping both recorded bodies intact.
        with ZipFile(Path(__file__).parent / "fixtures" / "421s_s7_local_hmi_lamps.zip") as archive:
            mixed = two_lamps(self.samples["M-10"], archive.read("single-Q-7.bin"))
        page = canvas(mixed)
        switch, lamp = page["widgets"]
        self.assertEqual(switch["object_ref"]["s7_switch_mode"], "设为 ON")
        self.assertNotIn("s7_switch_verified", lamp["object_ref"])
        request = S7Preview(device="BenchS7", addressing="absolute", tag_table=self.table,
                            canvas=dict(project="Training.emtp", window_no=203, overrides=[
                                dict(object_ref=lamp["object_ref"], tag="Cmd4"),
                                dict(object_ref=switch["object_ref"], tag="Cmd5")]))
        report = preview_s7_bindings(self.store, request, read_canvas=Mock(return_value=page))
        self.assertEqual(report["canvas"]["current_point_counts"], {"matched": 2})
        self.assertEqual([r["current_point"]["tag"] for r in report["rows"]], ["Cmd1", "Cmd2"])
        self.assertEqual([r["can_plan_rebind"] for r in report["rows"]], [True, True])

    def test_momentary_switch_on_each_reopened_mixed_page_retains_description_and_action(self):
        folder = Path(__file__).parent / "fixtures"
        with ZipFile(folder / "421s_s7_lb_iq.zip") as z:
            baseline = z.read("before.bin")
        originals = s7_records(baseline, native_count=7)[0]
        table = self.load("moment.csv", "启动命令,BenchS7,M0.7,BOOL,RW\nRunning,BenchS7,M1.0,BOOL,RW")
        request = S7Preview(device="BenchS7", addressing="absolute", tag_table=table,
                            canvas=dict(project="Training.emtp", window_no=195))

        def unchanged_bytes(data, record):
            _, _, start, end = record
            slots = _read_slots(data, "bit_switch", start, end)
            return (data[24:slots[2].start], data[slots[2].end:slots[4].start-3],
                    data[slots[4].start-2:slots[4].start], data[slots[4].end:])

        with ZipFile(folder / "421s_s7_momentary.zip") as z:
            for addr, layer, desc in (("M-7", 1, "启动命令"), ("M-10", 5, "Running")):
                raw = z.read(addr+".bin")
                changed = s7_records(raw, native_count=7)[0]
                self.assertEqual(unchanged_bytes(baseline, originals[layer]), unchanged_bytes(raw, changed[layer]))
                self.assertIsNone(canvas(raw))
                page = canvas(raw, native_count=7)
                report = preview_s7_bindings(self.store, request, read_canvas=Mock(return_value=page))
                self.assertEqual(report["canvas"]["count"], 7)
                self.assertEqual(report["canvas"]["current_point_counts"], {"matched": 1})
                row, = [r for r in report["rows"] if r.get("current_point")]
                self.assertEqual(row["current"]["description"], desc)
                self.assertEqual(row["current"]["mode"], "复归型")
                self.assertEqual(row["current"]["address"], addr)
                self.assertEqual(row["current_point"]["tag"], desc)
                self.assertEqual(row["matched_from"], "description")
                self.assertTrue(row["same_binding"])
                self.assertFalse(row["can_plan_rebind"])
                self.assertEqual(len(row["object_ref"]["s7_other_fields"]), 64)
                self.assertIsNone(exact_records(raw))

    def test_text_disagrees_with_current_address_without_overriding_explicit_selection(self):
        with ZipFile(Path(__file__).parent / "fixtures" / "421s_s7_momentary.zip") as z:
            page = canvas(z.read("M-10.bin"), native_count=7)
        table = self.load("commands.csv", "Running,BenchS7,M2.0,BOOL,RW\nIdle,BenchS7,M1.0,BOOL,RW")
        target = dict(project="Training.emtp", window_no=195)
        for manual in (False, True):
            if manual:
                target["overrides"] = [dict(object_ref=page["widgets"][5]["object_ref"], tag="Running")]
            request = S7Preview(device="BenchS7", addressing="absolute", tag_table=table, canvas=target)
            report = preview_s7_bindings(self.store, request, read_canvas=Mock(return_value=page))
            row, = [r for r in report["rows"] if r.get("current_point")]
            self.assertEqual(row["current_point"]["tag"], "Idle")
            self.assertEqual(row["tag"], "Running")
            self.assertEqual(row.get("caption_mismatch", False), not manual)
            self.assertTrue(row["can_plan_rebind"])

    def test_momentary_signature_does_not_authorize_other_modes_areas_or_security(self):
        with ZipFile(Path(__file__).parent / "fixtures" / "421s_s7_momentary.zip") as z:
            raw = z.read("M-7.bin")
        _, _, start, end = s7_records(raw, native_count=7)[0][1]
        slots = _read_slots(raw, "bit_switch", start, end)
        for pos, value in ((slots[4].start-3, 4), (slots[4].start-3, 1),
                           (slots[6].end+14, 0), (slots[6].end+14, 2), (slots[10].end+32, 1),
                           (slots[0].start+4, 0), (slots[0].start+3, 255)):
            altered = bytearray(raw)
            altered[pos] = value
            if pos == slots[0].start+4:
                altered[pos+1] = 0
            self.assertIsNone(s7_records(bytes(altered), native_count=7))

    def test_bad_selector_mode_guard_driver_anchor_or_width_is_not_evidence(self):
        raw = self.samples["M-7"]
        _, slots = _address_records(raw, "bit_switch")
        model, offsets, _, _ = s7_records(raw)[0][0]
        for pos, value in ((slots[4].start-3, 1), (slots[6].end+14, 2), (slots[10].end+32, 1),
                           (slots[4].start+4, ord("8")), (slots[2].start+4, ord("A")),
                           (offsets[model["anchors"][0][0]], 0)):
            with self.subTest(pos=pos):
                self.assertNotEqual(raw[pos], value)
                self.assertIsNone(s7_records(raw[:pos] + bytes([value]) + raw[pos+1:]))
        self.assertIsNone(s7_records(raw.replace(b"\xdd\x01\x00", b"\xde\x01\x00", 1)))
        self.assertIsNone(s7_records(raw[:-1]))
        self.assertIsNone(s7_records(raw, native_count=2))
        db = self.samples["DBnBit-100007"]
        self.assertIsNone(s7_records(db.replace("100007".encode("utf-16le"), "000007".encode("utf-16le"))))
