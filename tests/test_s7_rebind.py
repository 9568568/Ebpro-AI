"""421s copies for readback and simulated property edits. No live editor writes."""
import asyncio
from contextlib import contextmanager, nullcontext
from copy import deepcopy
import json
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile

from fastapi.testclient import TestClient

from core import ebpro_canvas_reader as reader
from core.canvas_changes import ChangeConflict, _lookup
from core.clipboard_translation import exact_records, translate_clipboard_archive
from core.ebpro_canvas_reader import _PART_CLASS, parse_clipboard_objects
from core.ebpro_change_editor import ChangeEditor, _selected_widget
from core.ebpro_executor import EBProExecutor
from core.external_plc_blob import rebind_register_frame
from core.plc_batch import ExternalBatch, binding
from core.plc_tags import PLCTagStore
from core.s7_archive import identify_s7, s7_records
from core.s7_bindings import S7Preview, preview_s7_bindings
from core.s7_rebind import RebindMonitor, _check_targets, monitor_rebind


TARGET = dict(project="Demo.emtp", window_no=11)
DEVICE = "BenchS7"


def read_page(raw):
    return identify_s7(dict(parse_clipboard_objects(raw, fields=True), **TARGET), "DemoScope", raw)


def two_lamps(first, second):
    # Synthetic multi-selection, preserving the two complete original bodies.
    marker = first.index(_PART_CLASS)
    header = bytearray(first[:marker])
    header[6:8] = header[-2:] = b"\x02\x00"
    header[32:40] = second[32:40]
    return bytes(header) + first[marker:] + b"\x01\x80" + second[marker+len(_PART_CLASS):]


class S7RebindTests(TestCase):
    @classmethod
    def setUpClass(cls):
        with ZipFile(Path(__file__).parent / "fixtures" / "421s_s7_lamps.zip") as files:
            cls.samples = {name[8:-4]: files.read(name) for name in files.namelist()}

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = PLCTagStore(tmp.name)
        source = Path(tmp.name) / "signals.csv"
        source.write_text("Name,Device,Address,Type,Access\n"
                          "Running,BenchS7,I1.0,BOOL,RO\nReady,BenchS7,M1.0,BOOL,RO\n", encoding="utf8")
        self.table = self.store.import_file(source.name, address_mode="s7_absolute")["table_id"]
        self.executor = EBProExecutor()
        self.executor.asset_inbox = self.store.inbox
        self.port = Mock()
        self.port.session.return_value = nullcontext()
        mock = patch("core.ebpro_change_editor.ChangeEditor", return_value=self.port)
        mock.start()
        self.addCleanup(mock.stop)
        self.first, self.second = self.samples["I-7"], self.samples["M-7"]
        self.before = read_page(two_lamps(self.first, self.second))
        self.port.canvas.return_value = self.before
        self.request = dict(device=DEVICE, tag_table=self.table, bindings=[
            dict(object_ref=w["object_ref"], binding_tag=tag, address=address)
            for w, tag, address in zip(self.before["widgets"], ("Running", "Ready"), ("I-10", "M-10"))])

    def changed(self, area, x):
        lamp = dict(type="bit_lamp", device=DEVICE, address=area+"-10", x=x, y=45, width=60, height=44)
        local = ExternalBatch.local_frame(self.executor, lamp, binding(lamp), None)
        seed = self.samples[area+"-7"]
        raw = rebind_register_frame("bit_lamp", local, seed=seed, device=DEVICE,
                                    seed_address=area+"-7", address=lamp["address"])
        return seed[:24] + raw[24:]

    def steps(self):
        changed = self.changed("I", 45)
        return [self.before, read_page(two_lamps(changed, self.second)),
                read_page(two_lamps(changed, self.changed("M", 385)))]

    def test_all_paired_copies_are_readable_only_in_specialized_reader(self):
        self.assertEqual(len(self.samples), 8)
        for address, raw in self.samples.items():
            with self.subTest(address=address):
                self.assertIsNone(exact_records(raw))
                self.assertIsNone(translate_clipboard_archive(raw, 50, 100))
                canvas = read_page(raw)
                self.assertTrue(canvas["verified_objects"])
                self.assertEqual(canvas["s7_absolute_devices"], [DEVICE])
                widget, = canvas["widgets"]
                self.assertEqual((widget["address"], widget["device"]), (address, DEVICE))
                self.assertIn("s7_other_fields", widget["object_ref"])
                _selected_widget(raw, canvas, widget)

    def test_malformed_header_bad_area_or_changed_fixed_bytes_are_not_verified(self):
        raw = self.first
        for bad in (raw[:-1], raw + b"x", raw.replace(b"BenchH3U", b"benchS7 "),
                    raw.replace(b"\xdd\x01\x00", b"\x2b\x01\x00"),
                    raw[:-1] + bytes([raw[-1] ^ 1]),
                    raw.replace(b"\x01\x00\x00\xff\xfe\xff\x017\x00",
                                b"\x01\x00\x00\xff\xfe\xff\x018\x00")):
            self.assertNotEqual(raw, bad)
            self.assertIsNone(s7_records(bad))
        self.assertIsNone(read_page(raw[:14]+b"\x0c\x00"+raw[16:]))

    def test_device_inventory_changes_the_snapshot_and_selection_proof(self):
        changed = self.first.replace(b"BenchH3U", b"DemoH3U1")
        self.assertNotEqual(read_page(self.first)["snapshot"], read_page(changed)["snapshot"])
        with self.assertRaises(ChangeConflict):
            _selected_widget(changed, self.before, self.before["widgets"][0])

    def test_native_geometry_and_421s_selection_use_opt_in_reader_only(self):
        main = SimpleNamespace(Name="EasyBuilder Pro : Demo.emtp - [11 - Demo]",
                               NativeWindowHandle=0, ProcessId=42)
        entries = [(23, 385, 45, 444, 88), (23, 45, 45, 104, 88)]
        with (patch.object(reader, "_editor", return_value=nullcontext((None, main))),
              patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "enumerate_canvas_native", return_value=entries),
              patch.object(reader, "read_canvas_native", return_value=two_lamps(self.first, self.second)),
              patch.object(reader, "_copy_active_archive") as copy):
            self.assertFalse(reader.read_active_canvas(self.executor)["verified_objects"])
            canvas = reader.read_active_canvas(self.executor, s7_evidence=True)
            self.assertTrue(canvas["verified_objects"])
            self.assertEqual([w["address"] for w in canvas["widgets"]], ["M-7", "I-7"])
            self.assertEqual([w["object_ref"]["layer"] for w in canvas["widgets"]], [1, 0])
            copy.assert_not_called()

    def test_explicit_preview_and_confirm_each_real_record_in_sequence(self):
        overrides = [dict(object_ref=b["object_ref"], tag=b["binding_tag"]) for b in self.request["bindings"]]
        result = preview_s7_bindings(self.store, S7Preview(device=DEVICE, tag_table=self.table,
                                     addressing="absolute", canvas=dict(**TARGET, overrides=overrides)),
                                     read_canvas=self.port.canvas)
        self.assertEqual(result["canvas"]["s7_absolute_devices"], [DEVICE])
        self.assertTrue(all(r["can_plan_rebind"] for r in result["rows"]))
        self.assertEqual(result["canvas"]["current_point_counts"], {"not_listed": 2})
        self.assertEqual([r["address"] for r in result["rows"]], ["I-10", "M-10"])
        plan = self.executor.plan_s7_rebind(self.request)
        plan["edits"][0]["changes"]["address"] = "I-11"
        with self.assertRaises(ValueError):
            self.executor.apply_hmi_change(plan["plan_id"])
        self.port.select.assert_not_called()
        steps = self.steps()
        self.port.canvas.side_effect = steps
        applied = self.executor.apply_hmi_change(plan["plan_id"], confirm=True)
        self.assertEqual(applied["confirmed"], 2)
        self.assertEqual(applied["state"], "applied")
        self.assertEqual(applied["result_snapshot"], steps[-1]["snapshot"])
        self.assertTrue(all(e["readback"]["object_ref"]["snapshot"] == applied["result_snapshot"]
                            for e in applied["edits"]))
        self.assertEqual([e["readback"]["address"] for e in applied["edits"]], ["I-10", "M-10"])
        self.assertEqual(self.port.select.call_count, 2)
        for call in self.port.edit_selected.call_args_list:
            self.assertEqual(call.args[0], "rebind_s7")
            self.assertEqual(set(call.args[1]), {"address", "device"})
        with self.assertRaises(ChangeConflict):
            self.executor.apply_hmi_change(plan["plan_id"], confirm=True)

    def test_native_english_device_table_and_saved_page_have_matching_evidence(self):
        main = SimpleNamespace(Name="EasyBuilder Pro : Demo.emtp - [196 - S7 Lamps]",
                               NativeWindowHandle=0, ProcessId=42)
        geometry = [(23, x, 56, x+59, 99) for x in (40, 140, 240, 340, 440)]
        with (ZipFile(Path(__file__).parent / "fixtures" / "421s_s7_rebind.zip") as archive,
              patch.object(reader, "_editor", return_value=nullcontext((None, main))),
              patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "enumerate_canvas_native", return_value=geometry) as enumerate_items,
              patch.object(reader, "read_canvas_native") as read,
              patch.object(reader, "_copy_active_archive") as copy):
            def page(name):
                read.return_value = archive.read(name + ".bin")
                return reader.read_active_canvas(self.executor, s7_evidence=True)

            before, after, reopened = [page(k) for k in ("before", "after", "reopened")]
            for canvas in (before, after, reopened):
                self.assertTrue(canvas["verified_objects"])
                self.assertEqual(canvas["s7_absolute_devices"], ["BenchS7"])
                self.assertEqual(canvas["count"], 5)
            self.assertEqual(after["snapshot"], reopened["snapshot"])
            self.assertNotEqual(after["snapshot"], before["snapshot"])
            self.assertEqual(after["widgets"], reopened["widgets"])
            self.assertEqual([w["address"] for w in before["widgets"]],
                             ["M-7", "M-10", "I-7", "Q-7", "DBnBit-100007"])
            self.assertEqual([w["address"] for w in after["widgets"]],
                             ["M-23", "M-10", "I-7", "Q-7", "DBnBit-200010"])
            for i, (a, b) in enumerate(zip(before["widgets"], after["widgets"], strict=True)):
                self.assertEqual(a["object_ref"]["s7_other_fields"], b["object_ref"]["s7_other_fields"])
                self.assertEqual(a["object_ref"]["fingerprint"] != b["object_ref"]["fingerprint"], i in (0, 4))
            enumerate_items.return_value = geometry[:-1]
            self.assertFalse(page("after")["verified_objects"])
            enumerate_items.return_value = [(23, 41, 56, 100, 99), *geometry[1:]]
            self.assertFalse(page("after")["verified_objects"])
            copy.assert_not_called()

    def test_native_copy_count_exception_requires_enumeration_and_known_complete_records(self):
        with ZipFile(Path(__file__).parent / "fixtures" / "421s_s7_rebind.zip") as archive:
            raw = archive.read("before.bin")
        self.assertEqual(int.from_bytes(raw[6:8], "little"), 1)
        self.assertIsNone(s7_records(raw))
        for wrong in (0, 1, 4, 6, True, 5.0):
            self.assertIsNone(s7_records(raw, native_count=wrong))
        self.assertIsNone(s7_records(raw[:6]+b"\x02\x00"+raw[8:], native_count=5))
        self.assertIsNone(s7_records(raw.replace(b"Local HMI", b"Other HMI"), native_count=5))
        self.assertIsNone(s7_records(raw[:-1], native_count=5))
        self.assertIsNone(exact_records(raw))
        self.assertIsNone(translate_clipboard_archive(raw, 200, 300))

    def lb_pages(self, fixture="421s_s7_lb_lamps.zip"):
        main = SimpleNamespace(Name="EasyBuilder Pro : Demo.emtp - [195 - S7 Preview]",
                               NativeWindowHandle=0, ProcessId=42)
        entries = [(kind, 240, y, 383, y+41) for kind, y in zip(
            (23, 25, 30, 29, 23, 25), (30, 102, 174, 246, 318, 390))]
        entries.append((21, 126, 326, 215, 348))
        pages = []
        with (ZipFile(Path(__file__).parent / "fixtures" / fixture) as z,
              patch.object(reader, "_editor", return_value=nullcontext((None, main))),
              patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "enumerate_canvas_native", return_value=entries),
              patch.object(reader, "read_canvas_native") as read):
            for name in ("before", "first", "second", "reopened"):
                read.return_value = z.read(name + ".bin")
                pages.append(reader.read_active_canvas(self.executor, s7_evidence=True))
            _selected_widget(z.read("selected1.bin"), pages[0], pages[0]["widgets"][0])
            _selected_widget(z.read("selected2.bin"), pages[1], pages[1]["widgets"][4])
        return pages

    def lb_request(self, page):
        source = self.store.inbox / "lb.csv"
        source.write_text("Name,Device,Address,Type,Access\nFeedback,BenchS7,M3.5,BOOL,RO\n"
                          "Sensor,BenchS7,DB3.DBX1.2,BOOL,RO\nInput,BenchS7,I3.5,BOOL,RO\n"
                          "Output,BenchS7,Q4.2,BOOL,RW\n", encoding="utf8")
        table = self.store.import_file(source.name, address_mode="s7_absolute")["table_id"]
        return dict(device=DEVICE, tag_table=table, bindings=[
            dict(object_ref=page["widgets"][i]["object_ref"], binding_tag=t, address=a)
            for i, t, a in [(0, "Feedback", "M-35"), (4, "Sensor", "DBnBit-300012")]])

    def test_two_lb_lamps_to_s7_replay_preserves_remaining_widgets_and_style(self):
        before, first, second, reopened = self.lb_pages()
        self.assertEqual(second["widgets"], reopened["widgets"])
        self.port.canvas.return_value = before
        plan = self.executor.plan_s7_rebind(self.lb_request(before))
        self.assertEqual([e["current"]["address"] for e in plan["edits"]], ["LB-341", "LB-345"])
        self.port.canvas.side_effect = [before, first, second]
        result = self.executor.apply_hmi_change(plan["plan_id"], confirm=True)
        self.assertEqual(result["confirmed"], 2)
        self.assertEqual(result["result_snapshot"], reopened["snapshot"])
        for i, old in enumerate(before["widgets"]):
            new = reopened["widgets"][i]
            if i in (0, 4):
                self.assertEqual(new["device"], DEVICE)
                self.assertEqual(old["object_ref"]["s7_other_fields"], new["object_ref"]["s7_other_fields"])
            else:
                self.assertEqual(old["object_ref"]["fingerprint"], new["object_ref"]["fingerprint"])
                if i == 2:
                    self.assertTrue(old["object_ref"]["s7_numeric_verified"])
                    self.assertEqual(old["object_ref"]["s7_other_fields"], new["object_ref"]["s7_other_fields"])
                elif i in (1, 5):
                    self.assertEqual(old["object_ref"]["s7_switch_mode"], "复归型")
                    self.assertEqual(old["object_ref"]["s7_other_fields"], new["object_ref"]["s7_other_fields"])
                else:
                    self.assertNotIn("s7_other_fields", old["object_ref"])

    def test_lb_to_input_and_output_uses_verified_read_only_lamps(self):
        before, first, second, reopened = self.lb_pages("421s_s7_lb_iq.zip")
        self.port.canvas.return_value = before
        request = self.lb_request(before)
        targets = [("Input", "I-35"), ("Output", "Q-42")]
        for item, (tag, address) in zip(request["bindings"], targets):
            item.update(binding_tag=tag, address=address)
        preview = S7Preview(device=DEVICE, addressing="absolute", tag_table=request["tag_table"],
                            canvas=dict(project=before["project"], window_no=195, overrides=[
                                dict(object_ref=b["object_ref"], tag=b["binding_tag"]) for b in request["bindings"]]))
        rows = preview_s7_bindings(self.store, preview, read_canvas=self.port.canvas)["rows"]
        candidates = [r for r in rows if r.get("can_plan_rebind")]
        self.assertEqual([(r["binding_tag"], r["address"]) for r in candidates], targets)
        self.assertTrue(all(r["status"] == "candidate" and not r["writing"] for r in candidates))
        plan = self.executor.plan_s7_rebind(request)
        self.port.edit_selected.assert_not_called()
        self.port.canvas.side_effect = [before, first, second]
        receipt = self.executor.apply_hmi_change(plan["plan_id"], confirm=True)
        self.assertEqual(receipt["confirmed"], 2)
        self.assertEqual(receipt["result_snapshot"], reopened["snapshot"])
        self.assertEqual([e["readback"]["address"] for e in receipt["edits"]], ["I-35", "Q-42"])
        self.assertEqual(second["widgets"], reopened["widgets"])
        for i, old in enumerate(before["widgets"]):
            field = "s7_other_fields" if i in (0, 4) else "fingerprint"
            self.assertEqual(old["object_ref"][field], reopened["widgets"][i]["object_ref"][field])

    def test_lb_conversion_refuses_same_binding_on_resume(self):
        _, first, _, _ = self.lb_pages()
        self.port.canvas.return_value = first
        req = self.lb_request(first)
        with self.assertRaisesRegex(ValueError, "已经绑定"):
            self.executor.plan_s7_rebind(req)
        req["bindings"] = req["bindings"][1:]
        self.assertEqual(len(self.executor.plan_s7_rebind(req)["edits"]), 1)
        self.port.edit_selected.assert_not_called()

    def test_current_address_audit_is_independent_of_proposed_bindings(self):
        source = self.store.inbox / "audit.csv"
        source.write_text("Name,Device,Address,Type,Access,Comment\n"
                          "Active,BenchS7,%I0.7,BOOL,RO,当前反馈\n"
                          "Other,OtherPLC,I0.7,BOOL,RO,另一台设备\n"
                          "Memory,,M0.7,BOOL,RW,当前状态\n"
                          "Target,BenchS7,Q0.1,BOOL,RO,目标\n", encoding="utf8")
        table = self.store.import_file(source.name, address_mode="s7_absolute")["table_id"]
        request = S7Preview(device=DEVICE, addressing="absolute", tag_table=table, canvas=TARGET)
        result = preview_s7_bindings(self.store, request, read_canvas=self.port.canvas)
        self.assertEqual(result["canvas"]["current_point_counts"], {"matched": 2})
        a, b = result["rows"]
        self.assertEqual(a["current_point"], dict(status="matched", tag="Active", plc_address="%I0.7",
                                                  comment="当前反馈", access="read_only", device_source="table"))
        self.assertEqual(b["current_point"]["device_source"], "request")
        self.assertEqual(b["current_point"]["tag"], "Memory")
        for row in (a, b):
            self.assertNotIn("binding_tag", row)
            self.assertNotIn("can_plan_rebind", row)
        overrides = [dict(object_ref=r["object_ref"], tag=t) for r, t in zip((a, b), ("Missing", "Target"))]
        req = S7Preview(device=DEVICE, addressing="absolute", tag_table=table, canvas=dict(**TARGET, overrides=overrides))
        first, second = preview_s7_bindings(self.store, req, read_canvas=self.port.canvas)["rows"]
        self.assertEqual(first["status"], "unmatched")
        self.assertNotIn("binding_tag", first)
        self.assertEqual(first["current_point"], a["current_point"])
        self.assertEqual(second["address"], "Q-1")
        self.assertEqual(second["current_point"], b["current_point"])
        self.assertFalse(second["same_binding"])
        plan = self.executor.plan_s7_rebind(dict(device=DEVICE, tag_table=table, bindings=[
            {key: second[key] for key in ("object_ref", "binding_tag", "address")}]))
        edit, = plan["edits"]
        self.assertEqual(edit["current_point"], b["current_point"])
        self.assertEqual(edit["device_source"], "table")
        self.assertEqual(edit["changes"], {"device": DEVICE, "address": "Q-1"})
        self.port.edit_selected.assert_not_called()

    def test_current_address_audit_refuses_ambiguous_or_unreadable_points(self):
        source = self.store.inbox / "audit.csv"
        source.write_text("Name,Device,Address,Type,Access\n"
                          "Actual,BenchS7,I0.7,BOOL,RO\nOther,,I0.7,BOOL,RO\n"
                          "Command,BenchS7,M0.7,BOOL,WO\n", encoding="utf8")
        table = self.store.import_file(source.name, address_mode="s7_absolute")["table_id"]
        def inspect(device=DEVICE, addressing="absolute"):
            req = S7Preview(device=device, tag_table=table, addressing=addressing, canvas=TARGET)
            return preview_s7_bindings(self.store, req, read_canvas=self.port.canvas)
        result = inspect()
        self.assertEqual(result["canvas"]["current_point_counts"], {"ambiguous": 1, "blocked": 1})
        self.assertEqual(result["rows"][0]["current_point"]["candidates"], ["Actual", "Other"])
        self.assertIn("只写", result["rows"][1]["current_point"]["reason"])
        for r in (inspect("OtherPLC"), inspect(addressing="symbolic")):
            self.assertNotIn("current_point_counts", r["canvas"])
            self.assertTrue(all("current_point" not in row for row in r["rows"]))
        self.port.canvas.return_value = dict(self.before, verified_objects=False)
        self.assertNotIn("current_point_counts", inspect()["canvas"])

    def test_421s_cross_area_audit_restores_all_eight_names_after_reopen(self):
        main = SimpleNamespace(Name="EasyBuilder Pro : Demo.emtp - [198 - Bench 198]",
                               NativeWindowHandle=0, ProcessId=42)
        geometry = [(23, x, y, x+59, y+43) for y in (38, 136) for x in (570, 648, 726, 804)]
        with (ZipFile(Path(__file__).parent / "fixtures" / "421s_s7_audit.zip") as archive,
              patch.object(reader, "_editor", return_value=nullcontext((None, main))),
              patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "enumerate_canvas_native", return_value=geometry),
              patch.object(reader, "read_canvas_native") as read):
            source = self.store.inbox / "audit.csv"
            source.write_bytes(archive.read("audit.csv"))
            table = self.store.import_file(source.name, address_mode="s7_absolute")["table_id"]
            request = S7Preview(device=DEVICE, addressing="absolute", tag_table=table,
                                canvas=dict(project="Demo.emtp", window_no=198))
            reports = []
            for phase in ("before", "after", "reopened"):
                read.return_value = archive.read(phase + ".bin")
                self.port.canvas.return_value = reader.read_active_canvas(self.executor, s7_evidence=True)
                report = preview_s7_bindings(self.store, request, read_canvas=self.port.canvas)
                self.assertEqual(report["canvas"]["current_point_counts"], {"matched": 8})
                self.assertTrue(all("binding_tag" not in row for row in report["rows"]))
                reports.append(report)
        before, after, reopened = reports
        self.assertEqual(after, reopened)
        for i, target in enumerate((8, 1, 9, 3, 10, 5, 11, 7)):
            a, b = before["rows"][i], after["rows"][i]
            self.assertEqual(a["current_point"]["tag"], f"Bench{i}")
            self.assertEqual(b["current_point"]["tag"], f"Bench{target}")
            self.assertEqual(a["object_ref"]["s7_other_fields"], b["object_ref"]["s7_other_fields"])
            self.assertEqual(a["object_ref"]["fingerprint"] == b["object_ref"]["fingerprint"], i == target)

    def test_local_lamp_variant_cannot_hide_changes_to_style_or_device_code(self):
        from core.external_plc_blob import _read_slots
        with ZipFile(Path(__file__).parent / "fixtures" / "421s_s7_lb_lamps.zip") as z:
            for name, wrong in (("selected1", 4), ("first", 2)):
                data = z.read(name+".bin")
                count = 1 if name == "selected1" else 7
                records, _, _, _ = s7_records(data, native_count=count)
                model, offsets, start, end = records[0]
                pos = _read_slots(data, "bit_lamp", start, end)[6].end
                invalid = data[:pos] + bytes([wrong]) + data[pos+1:]
                self.assertIsNone(s7_records(invalid, native_count=count))
                if count == 1:
                    # Variable label strings remain recognized on a page but
                    # the local-to-S7 transition requires the default style.
                    token = next(left for left, right in model["strings"] if left > model["rectangles"][0][-1])
                    offset = offsets[token]
                    stop = offset + 4 + data[offset+3]*2
                    styled = data[:offset] + b"\xff\xfe\xff\x01Z\x00" + data[stop:]
                    self.assertFalse(s7_records(styled, native_count=1)[2])

    def test_unknown_device_stale_selector_wrong_address_and_duplicate_stop_before_plan(self):
        for update in (dict(device="BenchH3U"), dict(address="I-12"), dict(binding_tag="Ready"),
                       dict(snapshot="stale"), dict(duplicate=True)):
            req = deepcopy(self.request)
            item = req["bindings"][0]
            if "device" in update:
                req.update(update)
            elif "duplicate" in update:
                req["bindings"].append(item)
            elif "snapshot" in update:
                item["object_ref"].update(update)
            else:
                item.update(update)
            with self.assertRaises(ValueError):
                self.executor.plan_s7_rebind(req)
        self.assertFalse(self.executor._change_plans)
        self.port.select.assert_not_called()

    def test_multi_target_sweep_matches_single_lookup_at_edges_and_mixed_layers(self):
        from tests.test_s7_canvas import page
        rng = Random(421)
        kinds = ["bit_lamp", "text", "rectangle", "ellipse", "polygon", "line", "numeric"]
        for _ in range(20):
            widgets = [dict(type=rng.choice(kinds), x=rng.randrange(-40, 120), y=rng.randrange(-40, 120),
                            width=rng.randrange(1, 35), height=rng.randrange(1, 35)) for _ in range(48)]
            widgets += [dict(type="bit_lamp", x=200, y=200, width=2, height=3),
                        dict(type="text", x=200, y=201, width=1, height=5),
                        dict(type="text", x=201, y=200, width=5, height=1)]
            canvas = page(*widgets)
            good = []
            for i, widget in enumerate(canvas["widgets"]):
                if widget["type"] != "bit_lamp":
                    continue
                ref = widget["object_ref"]
                edit = dict(index=i, object_ref=ref)
                try:
                    self.assertEqual(_lookup(canvas, ref), i)
                except ChangeConflict:
                    with self.assertRaisesRegex(ChangeConflict, "重叠"):
                        _check_targets(canvas, [*good, edit])
                else:
                    good.append(edit)
            self.assertEqual(good[-1]["index"], 48)
            _check_targets(canvas, good[::-1])

    def test_entire_batch_rechecked_before_any_edit_even_if_snapshot_token_is_reused(self):
        for problem in ("overlap", "geometry", "identity", "layer", "order"):
            with self.subTest(problem=problem):
                self.port.canvas.return_value = self.before
                plan = self.executor.plan_s7_rebind(self.request)
                changed = deepcopy(self.before)
                widgets = changed["widgets"]
                if problem == "overlap":
                    # The first lamp covers the second centre only.
                    widgets[0]["width"] = widgets[1]["x"] - widgets[0]["x"] + widgets[1]["width"] // 2 + 1
                elif problem == "geometry":
                    widgets[1]["x"] = True
                elif problem == "identity":
                    widgets[1]["object_ref"]["fingerprint"] = "changed"
                elif problem == "layer":
                    widgets[1]["object_ref"]["layer"] = widgets[0]["object_ref"]["layer"]
                else:
                    widgets.reverse()
                self.port.canvas.return_value = changed
                with self.assertRaises(ChangeConflict):
                    self.executor.apply_hmi_change(plan["plan_id"], confirm=True)
                self.port.select.assert_not_called()
                self.port.edit_selected.assert_not_called()

    def test_cancel_and_stale_snapshot_do_not_touch_editor_properties(self):
        plan = self.executor.plan_s7_rebind(self.request)
        self.assertEqual(self.executor.apply_hmi_change(plan["plan_id"], cancel=True)["state"], "cancelled")
        plan = self.executor.plan_s7_rebind(self.request)
        self.port.canvas.return_value = self.steps()[1]
        with self.assertRaises(ChangeConflict):
            self.executor.apply_hmi_change(plan["plan_id"], confirm=True)
        self.port.select.assert_not_called()

    def test_view_obstruction_or_focus_loss_before_selection_cannot_click(self):
        from core import canvas_drop
        main, auto = Mock(), Mock()
        editor = ChangeEditor(Mock())
        widget = self.before["widgets"][0]
        view = dict(**TARGET, hwnd=18, root=19, left=0, top=0, right=1024, bottom=600,
                    _projection=((0, 0), 1, (1024, 600)))
        for hits, foreground, message in [([21], 19, "遮挡"), ([18, 18], 22, "选中前"),
                                          ([18, 18, 21], 19, "选中前")]:
            with (self.subTest(hits=hits), patch.object(reader, "_editor", return_value=nullcontext((auto, main))),
                  patch.object(reader, "_object_scope", return_value=self.before["scope"]),
                  patch.object(canvas_drop, "_active_view", return_value=view),
                  patch.object(canvas_drop, "_canvas_coordinates", side_effect=[(512, 300), (75, 67)]),
                  patch("win32gui.GetForegroundWindow", return_value=foreground),
                  patch("win32gui.WindowFromPoint", side_effect=hits),
                  self.assertRaisesRegex(ChangeConflict, message)):
                editor.select(self.before, widget)
            auto.Click.assert_not_called()
            self.assertIsNone(editor.selected)

    def test_inconclusive_readback_never_continues_to_second_object(self):
        for field in ("address", "device", "s7_other_fields", "verified_objects", "device_table_hash", "sibling"):
            with self.subTest(field=field):
                self.port.reset_mock(side_effect=True)
                plan = self.executor.plan_s7_rebind(self.request)
                steps = self.steps()
                after = steps[1]
                if field in ("address", "device"):
                    after["widgets"][0].pop(field)
                elif field == "s7_other_fields":
                    after["widgets"][0]["object_ref"][field] = "changed"
                elif field == "sibling":
                    after["widgets"][1]["object_ref"]["fingerprint"] = "changed"
                else:
                    after.pop(field)
                self.port.canvas.side_effect = steps
                with self.assertRaises(ChangeConflict) as err:
                    self.executor.apply_hmi_change(plan["plan_id"], confirm=True)
                self.assertEqual(err.exception.details["state"], "needs_review")
                self.assertEqual(err.exception.details["confirmed"], 0)
                self.assertEqual(self.port.edit_selected.call_count, 1)

    def test_stop_before_first_write_or_after_selection_never_opens_properties(self):
        for stage in ("waiting", "step", "selected"):
            with self.subTest(stage=stage):
                self.port.reset_mock(side_effect=True)
                plan = self.executor.plan_s7_rebind(self.request)
                stop = Event()
                if stage == "waiting":
                    stop.set()
                if stage == "selected":
                    self.port.select.side_effect = lambda *_: stop.set()
                monitor = RebindMonitor(plan["plan_id"], stop, lambda *_: stop.set() if stage == "step" else None)
                with monitor_rebind(monitor):
                    receipt = self.executor.apply_hmi_change(plan["plan_id"], confirm=True)
                self.assertEqual(receipt["state"], "stopped")
                self.assertTrue(receipt["stop_requested"])
                self.assertEqual((receipt["confirmed"], receipt["attempted"]), (0, 0))
                self.assertEqual(self.port.select.call_count, int(stage == "selected"))
                self.port.edit_selected.assert_not_called()
                with self.assertRaises(ChangeConflict):
                    self.executor.apply_hmi_change(plan["plan_id"], confirm=True)

    def test_stop_during_edit_checks_readback_and_retains_only_completed_refs(self):
        plan = self.executor.plan_s7_rebind(self.request)
        pages = self.steps()
        self.port.canvas.side_effect = pages
        stop, events = Event(), []
        monitor = RebindMonitor(plan["plan_id"], stop, lambda *args: events.append(args))
        self.port.edit_selected.side_effect = lambda *_: stop.set()
        with monitor_rebind(monitor):
            receipt = self.executor.apply_hmi_change(plan["plan_id"], confirm=True)
        self.assertEqual(events, [(plan["plan_id"], 0, 2, 1)])
        self.assertEqual(receipt["state"], "stopped")
        self.assertEqual((receipt["attempted"], receipt["confirmed"]), (1, 1))
        self.assertEqual(receipt["result_snapshot"], pages[1]["snapshot"])
        self.assertEqual(receipt["edits"][0]["readback"]["object_ref"], pages[1]["widgets"][0]["object_ref"])
        self.assertNotIn("readback", receipt["edits"][1])
        self.port.select.assert_called_once()
        self.port.edit_selected.assert_called_once()
        self.assertFalse(self.executor.is_busy)

    def test_readback_failure_takes_priority_over_stop_and_monitor_is_scoped(self):
        plan = self.executor.plan_s7_rebind(self.request)
        monitor = RebindMonitor(plan["plan_id"], Event(), Mock())
        self.port.edit_selected.side_effect = lambda *_: monitor.stop.set()
        with monitor_rebind(monitor), self.assertRaises(ChangeConflict) as err:
            self.executor.apply_hmi_change(plan["plan_id"], confirm=True)
        self.assertEqual(err.exception.details["state"], "needs_review")
        self.assertEqual(err.exception.details["confirmed"], 0)
        self.port.edit_selected.assert_called_once()
        self.port.edit_selected.side_effect = None
        another = self.executor.plan_s7_rebind(self.request)
        self.port.canvas.side_effect = self.steps()
        result = self.executor.apply_hmi_change(another["plan_id"], confirm=True)
        self.assertEqual(result["confirmed"], 2)
        monitor.on_step.assert_called_once()

    def test_late_stop_during_final_edit_preserves_success(self):
        plan = self.executor.plan_s7_rebind(self.request)
        stop, events = Event(), []
        monitor = RebindMonitor(plan["plan_id"], stop, lambda *args: events.append(args))
        self.port.canvas.side_effect = self.steps()
        self.port.edit_selected.side_effect = lambda *_: stop.set() if len(events) == 2 else None
        with monitor_rebind(monitor):
            receipt = self.executor.apply_hmi_change(plan["plan_id"], confirm=True)
        self.assertTrue(stop.is_set())
        self.assertEqual(events[-1], (plan["plan_id"], 1, 2, 2))
        self.assertEqual(receipt["state"], "applied")
        self.assertEqual(receipt["confirmed"], 2)
        self.assertNotIn("stop_requested", receipt)

    def test_second_dialog_failure_keeps_confirmed_count_and_stops_other_plans(self):
        plan, other = [self.executor.plan_s7_rebind(self.request) for _ in range(2)]
        self.port.canvas.side_effect = self.steps()
        self.port.edit_selected.side_effect = [None, RuntimeError("dialog")]
        with self.assertRaises(ChangeConflict) as err:
            self.executor.apply_hmi_change(plan["plan_id"], confirm=True)
        self.assertEqual(err.exception.details["confirmed"], 1)
        self.assertEqual(self.executor._change_plans[other["plan_id"]]["state"], "stopped")

    def short_request(self):
        return dict(device=DEVICE, tag_table=self.table, snapshot=self.before["snapshot"],
                    bindings=[dict(canvas_index=i, binding_tag=b["binding_tag"], address=b["address"])
                              for i, b in enumerate(self.request["bindings"], 1)])

    def test_short_indices_recover_full_references_in_requested_order(self):
        short = self.short_request()
        short["bindings"].reverse()
        plan = self.executor.plan_s7_rebind(short)
        self.port.canvas.assert_called_once_with(s7_evidence=True)
        self.assertEqual(plan["edits"], self.executor.plan_s7_rebind(self.request)["edits"][::-1])
        self.port.select.assert_not_called()
        self.port.edit_selected.assert_not_called()

    def test_fifty_short_handles_keep_native_order_distinct_from_layers(self):
        lamps = [self.changed("I", 10 + 65*i) for i in range(50)]
        marker = lamps[0].index(_PART_CLASS)
        header = bytearray(lamps[0][:marker])
        header[6:8] = header[-2:] = (50).to_bytes(2, "little")
        header[32:40] = lamps[-1][32:40]
        body = b"\x01\x80".join(raw[marker+len(_PART_CLASS):] for raw in lamps)
        raw = bytes(header) + _PART_CLASS + body
        native = parse_clipboard_objects(raw, fields=True)
        native["widgets"].reverse()
        page = identify_s7(dict(native, **TARGET), "DemoScope", raw, native_count=50)
        self.port.canvas.return_value = page
        request = dict(device=DEVICE, tag_table=self.table, snapshot=page["snapshot"], bindings=[
            dict(canvas_index=i, binding_tag="Ready", address="M-10") for i in range(1, 51)])
        plan = self.executor.plan_s7_rebind(request)
        self.assertEqual([e["object_ref"]["layer"] for e in plan["edits"]], list(reversed(range(50))))
        self.assertEqual([e["index"] for e in plan["edits"]], list(range(50)))
        self.port.canvas.assert_called_once()
        self.port.select.assert_not_called()

    def test_short_rejects_stale_or_inconsistent_native_evidence(self):
        for key, value in (("layer", 1), ("fingerprint", "changed"), ("scope", "other"),
                           ("window_no", 99), ("project", "Other.emtp")):
            changed = deepcopy(self.before)
            changed["widgets"][0]["object_ref"][key] = value
            self.port.canvas.return_value = changed
            with self.subTest(key=key), self.assertRaises(ChangeConflict):
                self.executor.plan_s7_rebind(self.short_request())
        changed = deepcopy(self.before)
        self.port.canvas.return_value = changed
        changed["widgets"].reverse()
        with self.assertRaises(ChangeConflict):
            self.executor.plan_s7_rebind(self.short_request())
        self.port.select.assert_not_called()

    def test_short_service_conflicts_and_unambiguous_schema(self):
        from core.tool_catalog import TOOL_ROUTES
        from server.api_mcp_server import create_app
        route = TOOL_ROUTES["plan_s7_rebind"]
        routes = Path(__file__).parents[1] / "packaging/deepseek-folder/MCP/tool-routes.json"
        self.assertEqual(list(route), json.loads(routes.read_text(encoding="utf8"))["plan_s7_rebind"])
        method, url, query = route
        self.assertFalse(query)
        app = create_app(self.executor, "demo-key")
        with TestClient(app, base_url="http://127.0.0.1", headers={"X-API-Key": "demo-key"}) as client:
            req = self.short_request()
            for index in (0, -1, 3, 2, True, "1", 1.0, None):
                bad = deepcopy(req)
                bad["bindings"][0]["canvas_index"] = index
                result = client.request(method, url, json=bad)
                with self.subTest(index=index):
                    self.assertEqual(result.status_code, 409 if type(index) is int else 422, result.text)
            self.assertEqual(client.post(url, json=dict(req, snapshot="expired")).status_code, 409)
            self.assertEqual(client.post(url, json=dict(req, snapshot=None)).status_code, 422)
            mixed = [req["bindings"][0], self.request["bindings"][1]]
            self.assertEqual(client.post(url, json=dict(req, bindings=mixed)).status_code, 422)
            both = {**req["bindings"][0], **self.request["bindings"][0]}
            self.assertEqual(client.post(url, json=dict(req, bindings=[both])).status_code, 422)
            result = client.post(url, json=req)
            self.assertEqual(result.status_code, 200, result.text)
            reply = asyncio.run(app.state.mcp.call_tool("plan_s7_rebind", req))
            self.assertEqual(result.json()["edits"], json.loads(reply[0].text)["edits"])
            self.port.select.assert_not_called()

    @contextmanager
    def loopback_tools(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import os
        import shutil
        import subprocess
        import sys
        from threading import Thread
        from uuid import uuid4
        from server.api_mcp_server import create_app

        key = uuid4().hex
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def forward(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.command == "POST":
                    calls.append((self.path, json.loads(raw)))
                response = client.request(self.command, self.path, content=raw, headers={
                    "X-API-Key": self.headers.get("X-API-Key", ""), "Content-Type": "application/json"})
                self.send_response(response.status_code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(response.content)))
                self.end_headers()
                self.wfile.write(response.content)

            do_GET = do_POST = forward

            def log_message(self, *args):
                pass

        root = Path(__file__).parents[1]
        folder = self.store.inbox
        shutil.copytree(root / "packaging/deepseek-folder/MCP", folder / "MCP")
        args = folder / "request.json"
        with (ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server,
              TestClient(create_app(self.executor, key), base_url="http://127.0.0.1") as client):
            env = dict(os.environ, MAII_API_KEY=key, MAII_MCP_URL=f"http://127.0.0.1:{server.server_port}/mcp/",
                       MAII_RUNTIME_DIR=str(folder), NO_PROXY="127.0.0.1")
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            def invoke(tool, payload, portable):
                args.write_text(json.dumps(payload), encoding="utf8")
                if portable:
                    cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                           str(folder / "MCP/Invoke-MaiiTool.ps1"), "-Tool", tool, "-ArgsFile", str(args)]
                else:
                    cmd = [sys.executable, str(root / "mcp_cli.py"), "--call", tool, "--args-file", str(args)]
                result = subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=45)
                self.assertEqual(result.returncode, 0, result.stderr)
                return json.loads(result.stdout)

            try:
                yield invoke, calls, client.app.state.mcp
            finally:
                server.shutdown()
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())

    def test_read_only_plc_inventory_via_cli_portable_and_mcp(self):
        payload = dict(project="Demo.emtp", window_no=195, driver="s7", canvas_index=3)
        report = dict(read_only=True, objects=[], gaps=["native_unavailable"])
        with (patch.object(self.executor, "inspect_plc_bindings", return_value=report) as inspect,
              self.loopback_tools() as (invoke, calls, mcp)):
            for portable in (False, True):
                self.assertEqual(invoke("inspect_plc_bindings", payload, portable), report)
            reply = asyncio.run(mcp.call_tool("inspect_plc_bindings", payload))
            self.assertEqual(json.loads(reply[0].text), report)
            self.assertEqual(calls, [("/api/tags/inspect-plc", payload)] * 2)
            self.assertEqual(inspect.call_count, 3)
            for call in inspect.call_args_list:
                self.assertEqual(call.args[0].model_dump(), payload)

    def test_cli_and_portable_short_plan_pass_through_authenticated_loopback(self):
        payload = self.short_request()
        with self.loopback_tools() as (invoke, calls, _):
            for portable in (False, True):
                plan = invoke("plan_s7_rebind", payload, portable)
                self.assertEqual(plan["state"], "planned")
                self.assertEqual([e["object_ref"] for e in plan["edits"]],
                                 [w["object_ref"] for w in self.before["widgets"]])
        self.assertEqual(calls, [("/api/tags/plan-s7-rebind", payload)] * 2)
        self.port.select.assert_not_called()

    def test_profile_preview_plan_apply_via_cli_portable_and_mcp(self):
        # Only the editor I/O is replayed. Both command line processes use
        # the actual authenticated REST routes with live, one-use plan IDs.
        from tests.test_s7_switches import canvas
        with self.loopback_tools() as (invoke, calls, mcp):
            for via, name, case, index, line in (
                ("cli", "switch_m", "sm1", 2, "StartCmd,BenchS7,M0.7,BOOL,启动命令,RW"),
                ("portable", "words", "db1", 3, "ActualSpeed,BenchS7,DB1.DBW2,INT,实际速度,RO"),
                ("mcp", "inputs", "rw1", 4, "SetSpeed,BenchS7,MW20,INT,Target,RW"),
            ):
                def call(tool, payload):
                    if via == "mcp":
                        reply = asyncio.run(mcp.call_tool(tool, payload))
                        return json.loads(reply[0].text)
                    return invoke(tool, payload, via == "portable")

                source = self.store.inbox / "demo.csv"
                source.write_text("Name,Device,Address,Type,Comment,Access\n" + line + "\n", encoding="utf8")
                table = self.store.import_file(source.name, address_mode="s7_absolute")["table_id"]
                with ZipFile(Path(__file__).parent / "fixtures" / f"421s_s7_{name}.zip") as z:
                    before, after = [canvas(z.read(case + suffix + ".bin"), native_count=7)
                                     for suffix in ("-before", "-reopen")]
                self.port.canvas.side_effect = [before, before, after]
                with patch.object(reader, "read_active_canvas", return_value=before):
                    report = call("preview_s7_bindings", dict(device=DEVICE, tag_table=table, addressing="absolute",
                                  canvas=dict(project=before["project"], window_no=195)))
                row, = [r for r in report["rows"] if r.get("can_plan_rebind")]
                self.assertEqual(row["canvas_index"], index)
                ref = "object_ref" if via == "portable" else "canvas_index"
                payload = dict(device=DEVICE, tag_table=table,
                               bindings=[{k: row[k] for k in (ref, "binding_tag", "address")}])
                if ref == "canvas_index":
                    payload["snapshot"] = report["canvas"]["snapshot"]
                plan = call("plan_s7_rebind", payload)
                self.assertEqual(plan["edits"][0]["object_ref"], row["object_ref"])
                result = call("apply_hmi_change", dict(plan_id=plan["plan_id"], confirm=True))
                self.assertEqual((result["state"], result["confirmed"]), ("applied", 1))
                self.assertEqual(result["result_snapshot"], after["snapshot"])
            self.assertEqual([path for path, _ in calls], [
                "/api/tags/preview-s7", "/api/tags/plan-s7-rebind", "/api/changes/apply"] * 2)

    def test_plan_and_confirmation_over_service_boundaries(self):
        from mcp_cli import invoke_tool
        from server.api_mcp_server import create_app
        app = create_app(self.executor, "demo-key")
        url = "/api/tags/plan-s7-rebind"
        with TestClient(app, base_url="http://127.0.0.1") as client:
            self.assertEqual(client.post(url, json=self.request).status_code, 401)
            client.headers["X-API-Key"] = "demo-key"
            self.assertEqual(client.post(url, json=dict(self.request, confirm=True)).status_code, 422)
            self.assertEqual(client.post(url, json=dict(self.request, bindings=[])).status_code, 422)
            self.port.canvas.assert_not_called()
            result = client.post(url, json=self.request)
            self.assertEqual(result.status_code, 200, result.text)
            plan = result.json()
            reply = asyncio.run(app.state.mcp.call_tool("plan_s7_rebind", self.request))
            self.assertEqual(plan["edits"], json.loads(reply[0].text)["edits"])
            with (patch("mcp_cli._ensure_service_endpoint"),
                  patch("mcp_cli._resolve_api_key", return_value="demo-key"),
                  patch("mcp_cli._http_json", side_effect=lambda method, url, key, body, **kw:
                        client.request(method, url, json=body).json())):
                cli = invoke_tool("plan_s7_rebind", self.request)
                self.assertEqual(cli["edits"], plan["edits"])
            apply = "/api/changes/apply"
            body = {"plan_id": plan["plan_id"]}
            self.assertEqual(client.post(apply, json=body).status_code, 422)
            self.assertEqual(client.post(apply, json=dict(body, confirm=1)).status_code, 422)
            self.port.select.assert_not_called()
            self.port.canvas.side_effect = self.steps()
            result = client.post(apply, json=dict(body, confirm=True))
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["confirmed"], 2)
            self.assertEqual(client.post(apply, json=dict(body, confirm=True)).status_code, 409)
