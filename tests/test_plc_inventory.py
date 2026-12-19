from contextlib import nullcontext
from dataclasses import asdict
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from core import ebpro_native_bridge as bridge
from core.canvas_changes import ChangeConflict
from core.ebpro_canvas_reader import parse_clipboard_objects
from core.plc_address import decode, editor_spelling
from core.plc_driver_registry import registry
from core.plc_evidence import Level, level
from core.plc_inventory import InspectPLC, inspect, inventory
from core.plc_object_tree import collect, parse_row
from core.plc_reconcile import archive_hints, reconcile


class Addresses(unittest.TestCase):
    def address(self, raw, driver="s7", **kw):
        return decode(driver, raw, **dict({"station": "1", "endpoint": "DemoA"}, **kw))

    def test_intersections(self):
        for left, right in [("MW-20", "MB21"), ("DB1.DBW2", "DB1.DBB3"),
                            ("DBn-10002", "DBnBit-100037"), ("MD20", "M23.7")]:
            self.assertTrue(self.address(left).overlaps(self.address(right)))
        self.assertFalse(self.address("DB1.DBW2").overlaps(self.address("DB2.DBW2")))

    def test_scope(self):
        a = self.address("MW20")
        self.assertIsNone(a.overlaps(decode("s7", "MW20")))
        self.assertFalse(a.overlaps(self.address("MW20", station="2")))
        self.assertFalse(a.overlaps(self.address("MW20", endpoint="DemoB")))

    def test_h3u(self):
        self.assertEqual(self.address("X-10", "h3u").start, 8)
        self.assertTrue(self.address("X-10", "h3u").read_only)
        with self.assertRaises(ValueError):
            self.address("X-18", "h3u")

    def test_editor_spelling(self):
        self.assertEqual(editor_spelling("s7", "DB1.DBW2"), "DBn-10002")
        self.assertEqual(editor_spelling("h3u", "X10"), "X-10")
        self.assertEqual(editor_spelling("unknown", "D10.5"), "D10.5")

    def test_real_h3u_address_replay(self):
        with ZipFile(Path(__file__).parent / "fixtures" / "421s_h3u_lamps.zip") as z:
            for name in z.namelist():
                w, = parse_clipboard_objects(z.read(name), fields=True)["widgets"]
                self.assertEqual(w["device"], "BenchH3U")
                self.assertEqual(editor_spelling("h3u", w["address"]), w["address"])

    def test_modbus(self):
        self.assertTrue(self.address("4x_bit-115", "modbus_tcp").overlaps(self.address("4x-1", "modbus_tcp")))
        for address in ("4x_bit-116", "4x-0", "4x-1#3"):
            with self.assertRaises(ValueError):
                self.address(address, "modbus_tcp")

    def test_symbol_and_unknown(self):
        for driver in ("TwinCAT", "CODESYS"):
            self.assertEqual(self.address("DemoA.FlowRate", driver).symbol, "DemoA.FlowRate")
        self.assertIsNone(self.address("D10.5", "Demo").bits)
        self.assertIsNone(self.address("D10.5", "Demo").read_only)

    def test_no_implicit_authorization(self):
        self.assertEqual(level(candidate=True, verified=True), Level.L1)
        self.assertEqual(level(candidate=True, verified=True, known=True, operation_verified=True), Level.L2)
        with self.assertRaises(TypeError):
            registry()[0]["s7"]["areas"]["MW"] = 8


class Inventory(unittest.TestCase):
    def setUp(self):
        self.w = dict(type="numeric", type_id=30, x=0, y=0, width=42, height=42,
                      object_ref={"fingerprint": "unused"})
        self.rows = [parse_row("[ActualSpeed] ND_0 (MW-20)")]
        self.request = InspectPLC(project="Demo.emtp", window_no=195, driver="s7", canvas_index=1)

    def test_overlap_and_boundary(self):
        chunks = iter([["195 : Demo", "BL_0 (I-35)", "BL_1 (M-7)"],
                       ["BL_1 (M-7)", "196 : Test", "ND_0 (LW-2)"]])
        rows, gap = collect(195, lambda: next(chunks), lambda: True)
        self.assertIsNone(gap)
        self.assertEqual([r["name"] for r in rows], ["BL_0", "BL_1"])

    def test_no_overlap(self):
        chunks = iter([["195 : Demo", "BL_0"], ["BL_2", "196"]])
        self.assertEqual(collect(195, lambda: next(chunks), lambda: True)[1], "tree_overlap_unproven")

    def test_repeat_scan_from_below_title_reacquires_the_same_page(self):
        frames = [["195 : Demo", "BL_0", "BL_1"], ["BL_1", "BL_2", "BL_3"],
                  ["BL_3", "196 : Demo", "BL_4"]]
        pos = 0

        def move(offset):
            nonlocal pos
            pos += offset
            return 0 <= pos < len(frames)

        for _ in range(2):
            rows, gap = collect(195, lambda: frames[pos], lambda: move(1), scroll_up=lambda: move(-1))
            self.assertIsNone(gap)
            self.assertEqual([r["name"] for r in rows], ["BL_0", "BL_1", "BL_2", "BL_3"])
            self.assertEqual(pos, 2)

    def test_seeking_does_not_reuse_unanchored_rows_or_skip_deadlines(self):
        down = Mock()
        read = lambda: ["BL_0 (X-10000)", "196"]
        self.assertEqual(collect(195, read, down, scroll_up=lambda: False), ([], "tree_scroll_unavailable"))
        self.assertEqual(collect(195, read, down, scroll_up=lambda: True), ([], "tree_stalled"))
        self.assertEqual(collect(195, read, down, scroll_up=lambda: True, limit=1), ([], "tree_limit"))
        self.assertEqual(collect(195, read, down, scroll_up=lambda: True, timeout=0), ([], "tree_timeout"))
        down.assert_not_called()

    def test_deadline_and_stall(self):
        self.assertEqual(collect(195, lambda: ["195"], lambda: True, timeout=0)[1], "tree_timeout")
        self.assertEqual(collect(195, lambda: ["195"], lambda: True)[1], "tree_stalled")

    def test_missing_geometry(self):
        report = inventory(self.request, None, self.rows)
        self.assertIn("native_unavailable", report.gaps)
        self.assertEqual(report.tree_rows, self.rows)

    def test_no_tokens(self):
        result = asdict(inventory(self.request, dict(widgets=[self.w], snapshot="unused"), self.rows))
        for key in ("object_ref", "snapshot", "fingerprint", "scope"):
            self.assertNotIn(key, json.dumps(result))
        self.assertEqual(result["objects"][0]["level"], "L1")

    def test_duplicate_descriptions_do_not_identify(self):
        objects, gaps = reconcile(dict(widgets=[self.w]*2), self.rows+[dict(self.rows[0], name="ND_1")])
        self.assertFalse(gaps)
        self.assertTrue(all("ambiguous_family" in o["risks"] for o in objects))

    def test_drawing_rows_align_without_becoming_plc_candidates(self):
        rect = dict(self.w, type="rectangle", type_id=4)
        lamp = dict(self.w, type="bit_lamp", type_id=23)
        canvas = dict(widgets=[rect] * 92 + [lamp])
        rows = [parse_row(f"DW_{i}") for i in range(92)] + [parse_row("BL_0 (X-10000)")]
        objects, gaps = reconcile(canvas, rows)
        self.assertFalse(gaps)
        self.assertEqual([o["candidate"] for o in objects if o["candidate"]], [rows[-1]])
        single, _ = reconcile(dict(widgets=[rect]), rows[:1])
        self.assertIsNone(single[0]["candidate"])
        for wrong in (rows[-1:] + rows[:-1], [parse_row("TX_0")] + rows[1:]):
            items, gaps = reconcile(canvas, wrong)
            self.assertIn("order_or_type_mismatch", gaps)
            self.assertFalse(any(o["candidate"] for o in items))

    def test_mismatch(self):
        objects, gaps = reconcile(dict(widgets=[self.w]*2), self.rows)
        self.assertIn("count_mismatch", gaps)
        self.assertFalse(any(o["candidate"] for o in objects))

    def test_panel_conflict(self):
        result = inventory(self.request, dict(widgets=[self.w]), self.rows,
                           panel=dict(description="FlowRate", primary_read_address="MW-20"))
        self.assertEqual(result.objects[0]["level"], "L0")

    def test_partial_panel_fills_only_missing_values_without_claiming_write_access(self):
        widget = dict(self.w, device="BenchFX", blob_properties=dict(input_enabled=False))
        panel = dict(device="BenchFX", area="D", primary_read_address="D-20",
                     data_format="16-bit Unsigned", unverified_fields=["安全", "description"])
        report = inventory(self.request.model_copy(update={"driver": "fx3u"}),
                           dict(widgets=[widget], plc_devices={"BenchFX": dict(driver="fx3u")}), [], panel=panel)
        obj, = report.objects
        self.assertEqual(obj["properties"], panel)
        self.assertIn("panel_partial", obj["risks"])
        self.assertEqual(obj["level"], "L2")
        self.assertEqual(obj["references"][1]["state"], "unknown")
        self.assertEqual(obj["readback"], dict(
            device="BenchFX", address="D-20", input_enabled=False, data_format="16-bit Unsigned",
            sources=dict(device="both", address="property_dialog", input_enabled="canvas",
                         data_format="property_dialog"), conflicts=[], missing=[]))

    def test_missing_general_never_substitutes_secondary_or_tree_address(self):
        panel = dict(data_format="32-bit Float", separate_write=True, primary_write_address="D-40",
                     primary_write_device="BenchXD", unverified_fields=["primary_read"])
        obj, = inventory(self.request, dict(widgets=[self.w]), self.rows, panel=panel).objects
        self.assertEqual(obj["readback"]["data_format"], "32-bit Float")
        self.assertEqual(obj["readback"]["missing"], ["device", "address", "input_enabled"])
        self.assertNotIn("address", obj["readback"])
        self.assertNotIn("panel_tree_conflict", obj["risks"])
        self.assertNotIn("interpretation", obj)
        self.assertEqual(obj["references"][1]["device"], "BenchXD")

    def test_conflicting_fields_never_elevated_or_silently_overwritten(self):
        widget = dict(self.w, device="BenchS7", address="MW-12", blob_properties={"input_enabled": False})
        panel = dict(area="MW", device="BenchS7", primary_read_address="MW-20", data_format="16-bit Signed")
        obj, = inventory(self.request, dict(widgets=[widget]), self.rows, panel=panel).objects
        self.assertIn("panel_canvas_conflict", obj["risks"])
        self.assertEqual(obj["level"], "L0")
        self.assertEqual(obj["readback"]["conflicts"], ["address"])
        self.assertNotIn("address", obj["readback"])
        self.assertEqual(obj["readback"]["data_format"], panel["data_format"])
        self.assertTrue(all(r["state"] == "unknown" for r in obj["references"]))

    def test_unknown_numeric_width_is_not_assumed_to_be_one_word(self):
        canvas = dict(widgets=[self.w], plc_devices={"BenchS7": dict(driver="s7")})
        panel = dict(area="MW", device="BenchS7", primary_read_address="MW-20", unverified_fields=["格式"])
        obj, = inventory(self.request, canvas, self.rows, panel=panel).objects
        self.assertNotIn("interpretation", obj)
        self.assertIn("width_unverified", obj["risks"])
        self.assertIn("data_format", obj["readback"]["missing"])
        self.assertEqual(obj["readback"]["address"], "MW-20")

    def test_single_inspection_proves_page_and_never_exports_identity_tokens(self):
        canvas = dict(widgets=[self.w, dict(self.w, x=50)], scope="Demo")
        observed = dict(canvas, widgets=[self.w, dict(self.w, x=50, address="MW-20")])
        request = self.request.model_copy(update={"canvas_index": 2})
        executor = Mock()
        with (patch("core.plc_inventory._editor", return_value=nullcontext((None, Mock()))),
              patch("core.plc_inventory.geometry", return_value=canvas),
              patch("core.plc_inventory.read_tree", return_value=([], None)),
              patch("core.plc_inventory.inspect_panel", return_value={"data_format": "32-bit Float"}) as panel,
              patch("core.ebpro_canvas_reader.read_active_canvas", return_value=observed)):
            result = inspect(executor, request)
            panel.assert_called_once_with(executor, canvas, 2, partial=True)
            self.assertNotIn("readback", result["objects"][0])
            self.assertEqual(result["objects"][1]["readback"]["address"], "MW-20")
            self.assertNotIn("object_ref", json.dumps(result))
            observed["widgets"].reverse()
            with self.assertRaises(ChangeConflict):
                inspect(executor, request)

    def test_no_symbol_or_unknown_driver_elevation(self):
        for driver, raw, area in [("TwinCAT", "DemoA.FlowRate", None),
                                  ("CODESYS", "DemoA.FlowRate", None),
                                  ("fx", "D-10", "D")]:
            request = self.request.model_copy(update={"driver": driver})
            result = inventory(request, dict(widgets=[self.w]), [dict(self.rows[0], address=raw)],
                               panel=dict(description="ActualSpeed", area=area, primary_read_address=raw))
            self.assertEqual(result.objects[0]["level"], "L1")

    def test_five_driver_421s_replay(self):
        items = json.loads((Path(__file__).parent/"fixtures"/"421s_plc_inventory.json").read_text(encoding="utf8"))
        canvas = dict(widgets=[i["geometry"] for i in items],
                      plc_devices={i["panel"]["device"]: {"driver": i["driver"]} for i in items})
        rows = [i["tree"] for i in items]
        self.assertEqual(rows[3]["address"], rows[4]["address"])
        self.assertNotEqual(items[3]["panel"]["device"], items[4]["panel"]["device"])
        for index, item in enumerate(items, 1):
            request = InspectPLC(project="Demo.emtp", window_no=212, canvas_index=index, driver=item["driver"])
            result = inventory(request, canvas, rows, panel=item["panel"])
            self.assertEqual(result.coverage["ambiguous"], 5)
            self.assertEqual(result.coverage["properties"], 1)
            observed = result.objects[index-1]
            self.assertEqual(observed["level"], "L2" if index < 3 else "L1")
            self.assertEqual(observed["references"][0]["device"], item["panel"]["device"])
            alone = inventory(request.model_copy(update={"canvas_index": 1}),
                              dict(widgets=[item["geometry"]]), [item["tree"]], panel=item["panel"])
            self.assertEqual(alone.objects[0]["properties"], item["panel"])

    def test_appearance_no_template_dependency(self):
        for variant in ("default", "color", "gallery", "decimals", "limits", "scaling",
                        "dynamic", "safety", "empty", "duplicate"):
            w = dict(self.w, style=variant)
            result = inventory(self.request, dict(widgets=[w]), self.rows)
            self.assertEqual(result.coverage["native"], 1)
            self.assertEqual(result.objects[0]["level"], "L1")


class MissingTree(unittest.TestCase):
    def setUp(self):
        self.main = Mock(NativeWindowHandle=1234)
        self.request = InspectPLC(project="Demo", window_no=10)
        self.executor = Mock()
        self.widget = dict(type="bit_lamp", type_id=23, x=20, y=40, width=60, height=44)
        self.canvas = dict(widgets=[self.widget], scope="Demo")

    def inspect_page(self, canvas, raw=None, *, gap=None, after=None, error=None):
        with (patch("core.plc_inventory._editor", return_value=nullcontext((None, self.main))),
              patch("core.plc_inventory.geometry", side_effect=[canvas, canvas, after or canvas]),
              patch("core.plc_inventory.read_tree", return_value=([], gap)),
              patch("core.plc_inventory.inspect_panel") as panel,
              patch("core.plc_inventory._native_or_unavailable", return_value=raw, side_effect=error) as native):
            result = inspect(self.executor, self.request)
            panel.assert_not_called()
            if canvas["widgets"]:
                native.assert_called_once_with(self.executor, self.main, bridge.active_archive_native, 10)
            else:
                native.assert_not_called()
            return result

    def test_missing_tree_exact_xd_archive_by_geometry_no_promotion(self):
        with ZipFile(Path(__file__).parent / "fixtures" / "421s_plc_baton4.zip") as z:
            for sample, raw_addresses in (("XD1.page", {"X-10000", "Y-10000"}), ("XD0.page", {"HM-0", "HD-0"})):
                data = bytearray(z.read(sample))
                # The fixture's original editor handle was scrubbed.
                data[10:14] = self.main.NativeWindowHandle.to_bytes(4, "little")
                raw = bytes(data)
                items = parse_clipboard_objects(raw, fields=True)["widgets"][::-1]
                widgets = [{k: w[k] for k in self.widget} for w in items]
                result = self.inspect_page(dict(widgets=widgets), raw)
                self.assertEqual(result["tree_issue"]["code"], "tree_rows_missing")
                self.assertEqual(result["tree_rows"], [])
                self.assertIn("tree_rows_missing", result["gaps"])
                self.assertIn("count_mismatch", result["gaps"])
                self.assertEqual(result["coverage"]["archive_hints"], len(items))
                self.assertEqual(result["coverage"]["candidates"], 0)
                self.assertEqual(result["coverage"]["properties"], 0)
                self.assertTrue(raw_addresses <= {w["archive_hint"]["address"] for w in result["objects"]})
                for obj, part in zip(result["objects"], items, strict=True):
                    self.assertIsNone(obj["candidate"])
                    self.assertEqual(obj["level"], "L0")
                    self.assertNotIn("interpretation", obj)
                    self.assertEqual(obj["archive_hint"], dict(device=part["device"], address=part["address"],
                                                               driver="xd" if part["device"] == "BenchXD" else "s7"))
                    self.assertTrue(all(r["state"] == "unknown" for r in obj["references"]))
                for token in ("object_ref", "snapshot", "fingerprint", "scope", "signature"):
                    self.assertNotIn(token, json.dumps(result))

    def test_reject_other_editor_page_geometry_and_duplicate_slots(self):
        with ZipFile(Path(__file__).parent / "fixtures" / "421s_h3u_lamps.zip") as z:
            raw = z.read("lamp-X-7.bin")
        hwnd = int.from_bytes(raw[10:14], "little")
        parts = parse_clipboard_objects(raw, fields=True)["widgets"]
        objects, _ = reconcile(dict(widgets=parts), [])
        self.assertEqual(archive_hints(raw, hwnd, 10, objects)[1]["address"], "X-7")
        for label, expected in (("BL_0", True), ("BL_0 (X-7)", False)):
            rows = [parse_row(label)]
            items, _ = reconcile(dict(widgets=parts), rows)
            self.assertEqual(bool(archive_hints(raw, hwnd, 10, items)), expected)
            self.assertEqual(items[0]["candidate"], rows[0])
        self.assertIsNone(archive_hints(raw, hwnd+1, 10, objects))
        self.assertIsNone(archive_hints(raw, hwnd, 11, objects))
        self.assertIsNone(archive_hints(raw, hwnd, 10, [dict(objects[0], x=55)]))
        self.assertIsNone(archive_hints(raw, hwnd, 10, objects*2))
        with (patch("core.plc_reconcile.project_devices", return_value={"BenchH3U": dict(driver="h3u")}),
              patch("core.plc_reconcile.parse_clipboard_objects", return_value=dict(widgets=parts*2))):
            self.assertEqual(archive_hints(raw, hwnd, 10, objects*2), {})

    def test_occupied_selection_and_changed_scope(self):
        result = self.inspect_page(self.canvas, gap="tree_unavailable", error=RuntimeError("unavailable"))
        self.assertEqual(result["tree_issue"]["code"], "tree_unavailable")
        self.assertEqual(result["archive_issue"]["code"], "archive_unverified")
        self.assertNotIn("archive_hint", result["objects"][0])
        with self.assertRaises(ChangeConflict):
            self.inspect_page(self.canvas, after=dict(self.canvas, scope="Other"))
        with self.assertRaises(bridge._EditorSessionStopped):
            self.inspect_page(self.canvas, error=bridge._EditorSessionStopped())
        with self.assertRaises(bridge.EditorPolicyDenied):
            self.inspect_page(self.canvas, error=bridge.EditorPolicyDenied())
        self.assertNotIn("tree_issue", self.inspect_page(dict(widgets=[])))

    def test_full_driver_name_matches_only_verified_device(self):
        panel = dict(device="PLC", area="X", primary_read_address="X-10000", restriction="无", safety="absent")
        for driver in ("xd", "XINJE MTX XD/XL Series", "XINJE XC Series", "PLC"):
            request = self.request.model_copy(update=dict(canvas_index=1, driver=driver))
            for verified in (False, True):
                canvas = dict(self.canvas, plc_devices={"PLC": dict(driver="xd")} if verified else None)
                obj, = inventory(request, canvas, [], panel=panel).objects
                if not verified or driver in {"XINJE XC Series", "PLC"}:
                    self.assertEqual(obj["level"], "L1")
                    self.assertIn("driver_conflict" if verified else "driver_unverified", obj["risks"])
                    self.assertNotIn("interpretation", obj)
                else:
                    self.assertNotIn("driver_conflict", obj["risks"])
                    self.assertEqual(obj["level"], "L2")
                    self.assertEqual(obj["interpretation"]["start"], 4096)
