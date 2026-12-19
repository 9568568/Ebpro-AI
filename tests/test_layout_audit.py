"""Request-scoped checks must not grant generic editing rights or change the editor."""
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
import struct
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile

from core import ebpro_canvas_reader as reader
from core.ebpro_executor import EBProExecutor
from core.layout_audit import audit_layout
from core.local_selection import PLAIN, header_size, local_export, selection
from core.plc_styled import available_styles


class LayoutAuditTests(TestCase):
    def setUp(self):
        self.executor = EBProExecutor()
        self.widgets = [
            dict(type="rectangle", x=0, y=0, width=800, height=450),
            dict(type="text", x=40, y=10, width=120, height=36, label="TempPV"),
            dict(type="numeric", x=70, y=55, width=144, height=39, address="LW-12",
                 blob_properties={"data_format": "32-bit Float", "input_enabled": False}),
            dict(type="bit_switch", x=70, y=120, width=130, height=42, address="LB-23",
                 mode="复归型", blob_properties={}),
            dict(type="function_key", x=50, y=245, width=95, height=50, mode="切换基本窗口",
                 blob_properties={"window_no": 12}),
            dict(type="date_time", x=50, y=330, width=200, height=38),
        ]
        self.blobs = [self.executor._prepare_payloads(self.executor._validate_widget(w), absolute=True,
                                                     stamp_clipboard_id=False)[0][1] for w in self.widgets]
        self.simulate(self.blobs)
        self.props = dict(window_no=10, width=800, height=450)
        self.directory = dict(active_window=10, windows=[{"window_no": 10}, {"window_no": 12}])
        self.main = Mock(NativeWindowHandle=None, Name="EasyBuilder Pro : Bench.emtp - [10 - Demo]")
        for name, value in (
                ("_editor", lambda ex: nullcontext((None, self.main))),
                ("_object_scope", lambda *_: "scope"),
                ("_native_or_unavailable", self.native),
                ("_copy_active_archive", Mock(side_effect=AssertionError("unexpected clipboard read")))):
            mock = patch.object(reader, name, value)
            mock.start()
            self.addCleanup(mock.stop)

    def simulate(self, blobs):
        self.entries = [(b[120], *struct.unpack_from("<4i", b, 24)) for b in blobs]
        combined = selection(blobs)
        self.raw = combined[:14] + struct.pack("<H", 10) + combined[16:]

    def native(self, ex, editor, operation, *args):
        self.assertIs(ex, self.executor)
        self.assertIs(editor, self.main)
        self.assertEqual(args, () if operation == reader.list_windows_native else (10,))
        return {reader.enumerate_canvas_native: self.entries, reader.read_canvas_native: self.raw,
                reader.list_windows_native: self.directory, reader.get_window_properties_native: self.props}[operation]

    def check(self):
        return audit_layout(self.executor, self.widgets, 10)

    def test_complete_layout_proof_leaves_general_editing_authority_unchanged(self):
        before = deepcopy(self.widgets)
        self.executor.paste_index = 73
        with patch.object(self.executor, "_stamp_unique_clipboard_id", side_effect=AssertionError):
            result = self.check()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["matched_count"], 6)
        self.assertEqual(result["matched_navigation_count"], 1)
        self.assertIn("date_time.internal_state", result["unchecked"])
        self.assertIn("runtime_behavior", result["unchecked"])
        self.assertIn("visual_rendering", result["unchecked"])
        self.assertEqual(result["quality"]["navigation_target_count"], 1)
        self.assertNotIn("verified_objects", result)
        self.assertNotIn("object_ref", repr(result))
        self.assertEqual(self.widgets, before)
        self.assertEqual(self.executor.paste_index, 73)

    def test_quality_risks_never_change_the_structural_verdict(self):
        self.widgets[1].update(x=78, y=55)
        self.blobs[1] = self.executor._prepare_payloads(self.executor._validate_widget(self.widgets[1]),
                                                       absolute=True, stamp_clipboard_id=False)[0][1]
        self.simulate(self.blobs)
        result = self.check()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["quality"]["state"], "needs_review")
        self.assertIn(dict(code="control_overlap", index=2, other_index=3), result["quality"]["issues"])
        self.assertNotIn("TempPV", repr(result))
        with patch("core.layout_audit.assess_quality", side_effect=OSError("TempPV")):
            result = self.check()
        self.assertTrue(result["ok"])
        self.assertEqual(result["quality"]["state"], "unavailable")
        self.assertNotIn("TempPV", repr(result))

    def test_field_changes_report_indices_without_echoing_contents(self):
        self.widgets[1]["label"] = "AlarmBit"
        self.widgets[2]["blob_properties"] = {"input_enabled": True, "data_format": "16-bit Signed"}
        self.widgets[3].update(address="LB-30", mode="切换开关")
        self.widgets[4]["blob_properties"]["window_no"] = 10
        self.widgets[5]["blob_properties"] = {"show_weekday": False}
        result = self.check()
        self.assertEqual(result["state"], "mismatch")
        self.assertEqual(result["matched_count"], 1)
        self.assertTrue({(2, "label"), (3, "input_enabled"), (3, "data_format"), (4, "address"),
                         (4, "mode"), (5, "window_no"), (6, "record")}
                        <= {(e["index"], e["field"]) for e in result["issues"]})
        for value in ("AlarmBit", "TempPV", "Bench.emtp"):
            self.assertNotIn(value, repr(result))

    def test_local_address_shorthand_and_normalized_text_size(self):
        self.widgets[3].pop("blob_properties")
        self.widgets[1].update(width=150, height=50)
        self.assertTrue(self.check()["ok"])
        self.widgets[1]["blob_properties"] = {"color": "#12BAAB"}
        self.assertEqual(self.check()["state"], "mismatch")

    def test_live_dimensions_and_directory_matter_as_well_as_expected_values(self):
        self.props["width"] = 790
        self.directory["windows"].pop()
        result = self.check()
        self.assertEqual(result["state"], "mismatch")
        self.assertEqual([e["reason"] for e in result["issues"]], ["out_of_bounds", "missing_target"])

    def test_missing_extra_duplicate_and_shifted_objects(self):
        self.simulate(self.blobs + self.blobs[:1])
        result = self.check()
        self.assertEqual(result["count"], 7)
        self.assertEqual(result["state"], "mismatch")
        self.assertIn("duplicate", {e["reason"] for e in result["issues"]})
        self.simulate(self.blobs[:-1])
        self.assertEqual(self.check()["state"], "mismatch")
        self.simulate(self.blobs)
        self.widgets[1]["y"] += 1
        self.assertIn(dict(index=2, field="geometry", reason="different"), self.check()["issues"])
        self.entries, self.raw = [], b""
        self.assertEqual(self.check()["state"], "mismatch")

    def test_wrong_page_stale_scope_unsupported_archive_and_native_disagreement(self):
        self.assertEqual(audit_layout(self.executor, self.widgets, 12)["issues"][0]["reason"], "wrong_page")
        with patch.object(reader, "_object_scope", side_effect=["a", "b"]):
            self.assertEqual(self.check()["issues"][0]["reason"], "canvas_changed")
        self.entries[0] = (4, 1, 0, 799, 449)
        self.assertEqual(self.check()["state"], "needs_review")
        self.raw = self.raw[:14] + b"\x0b\x00" + self.raw[16:]
        self.assertEqual(self.check()["issues"][0]["field"], "archive")
        self.raw = reader._UNAVAILABLE
        self.assertEqual(self.check()["state"], "needs_review")

    def test_mixed_live_styles_match_the_requested_signature_and_device(self):
        styles = available_styles({"numeric", "bit_switch"})
        with ZipFile(Path(__file__).parent / "fixtures" / "421s_s7_styles.zip") as z:
            samples = [z.read(f"sample-0-{i}.raw") for i in range(9)]
        for sample in samples:
            row, = reader.parse_clipboard_objects(sample, fields=True)["widgets"]
            keys = (("data_format", "input_enabled", "font_size") if row["type"] == "numeric"
                    else ("label_size", "label_font", "label_state_1"))
            style, = [s["widget"] for s in styles if s["widget"]["type"] == row["type"]
                      and s["widget"]["width"] == row["width"] and s["widget"]["height"] == row["height"]
                      and s["widget"].get("mode") == row.get("mode")
                      and all(s["widget"]["blob_properties"][k] == row["blob_properties"][k] for k in keys)]
            self.widgets.append(dict(style, **{k: row[k] for k in ("x", "y", "device", "address")}))
        self.simulate(self.blobs + [local_export(sample) for sample in samples])
        self.raw = self.raw[:82] + samples[0][82:header_size(samples[0])-2] + self.raw[PLAIN-2:]
        self.props.update(width=1024, height=600)
        result = self.check()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["matched_plc_count"], 9)
        self.widgets[6]["device"] = "OtherPLC"
        self.widgets[7]["address"] = "DBDn-10012"
        result = self.check()
        self.assertEqual(result["matched_plc_count"], 7)
        self.assertEqual(result["state"], "mismatch")
        self.raw = self.raw[:-1] + bytes([self.raw[-1] ^ 1])
        self.assertLess(self.check()["matched_plc_count"], 7)

    def test_s7_default_lamps_require_reproducible_records(self):
        with ZipFile(Path(__file__).parent / "fixtures" / "421s_s7_local_hmi_lamps.zip") as z:
            samples = [z.read(name) for name in z.namelist()]
        self.widgets = []
        for sample in samples:
            row, = reader.parse_clipboard_objects(sample, fields=True)["widgets"]
            self.widgets.append({k: row[k] for k in ("type", "x", "y", "width", "height", "device", "address")})
        self.simulate([local_export(sample) for sample in samples])
        self.raw = self.raw[:82] + samples[0][82:header_size(samples[0])-2] + self.raw[PLAIN-2:]
        self.props.update(width=1024, height=600)
        self.assertEqual(self.check()["matched_plc_count"], 8)
        self.raw = self.raw[:-1] + bytes([self.raw[-1] ^ 1])
        self.assertEqual(self.check()["matched_plc_count"], 7)

    def test_duplicate_geometry_never_grants_authority_and_limits_output(self):
        self.widgets = self.widgets[:1] * 30
        self.simulate(self.blobs[:1] * 30)
        result = self.check()
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], "needs_review")
        self.assertNotIn("quality", result)
        self.assertEqual((len(result["issues"]), result["issue_count"]), (20, 30))
