"""Use the native-reader path with independent archives and enumerated rows."""
from contextlib import nullcontext
from copy import deepcopy
import json
import unittest
from unittest.mock import Mock, patch

from core import canvas_changes as changes, ebpro_canvas_reader as reader, part_style_evidence as evidence
from core.ebpro_executor import EBProExecutor
from core.local_selection import selection
from tests.test_part_style_reader import generate, single


def page(raw, objects):
    entries = [(w["type_id"], w["x"], w["y"], w["x"] + w["width"] - 1, w["y"] + w["height"] - 1)
               for w in map(single, objects)]
    context = dict(window_no=10, window_name="BenchPage", project="Bench")
    with (patch.object(reader, "_editor", return_value=nullcontext((None, Mock()))),
          patch.object(reader, "_object_scope", return_value="session"),
          patch.object(reader, "_editor_title", return_value="Bench"),
          patch.object(reader, "_window_context", return_value=context),
          patch.object(reader, "_native_or_unavailable", side_effect=[entries, raw])):
        return reader.read_active_canvas(Mock(), include_device_header=True)


class PartEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.number = generate("numeric", 10, {}, address="LW-120")
        self.changed = generate("numeric", 10, dict(font_family="黑体"), address="LW-120")
        self.lamp = generate("bit_lamp", 240, {}, address="LB-1")

    def test_comparison_preserves_real_public_identity_after_font_edit(self):
        first = page(self.number, [self.number])
        second = page(self.changed, [self.changed])
        self.assertTrue(first["verified_objects"])
        self.assertFalse(second["verified_objects"])
        public = deepcopy(second)
        before, after = evidence.view(first), evidence.view(second)
        self.assertEqual(second, public)
        self.assertEqual(first, before)
        self.assertEqual(json.loads(json.dumps(second)), dict(second))
        self.assertIsNone(second["widgets"][0]["object_ref"]["layer"])
        self.assertEqual(after["widgets"][0]["object_ref"]["layer"], 0)
        self.assertTrue(after["verified_objects"])
        self.assertNotEqual(before["widgets"][0]["object_ref"]["fingerprint"],
                            after["widgets"][0]["object_ref"]["fingerprint"])
        self.assertNotIn("_style_records", second)
        with self.assertRaises(changes.ChangeConflict):
            evidence.view(dict(second))

    def test_layer_order_is_independent_of_native_enumeration_order(self):
        # Both views enumerate the numeric first. The second archive
        # actually changed its layer, so a style-only edit must fail.
        before = page(selection([self.lamp, self.number]), [self.number, self.lamp])
        after = page(selection([self.lamp, self.changed]), [self.changed, self.lamp])
        moved = page(selection([self.changed, self.lamp]), [self.changed, self.lamp])
        self.assertEqual([r["object_ref"]["layer"] for r in evidence.view(after)["widgets"]], [1, 0])
        self.assertEqual([r["object_ref"]["layer"] for r in evidence.view(moved)["widgets"]], [0, 1])
        entry = dict(action="update_object", expected={"count": 2}, part_snapshot="checked",
                     changes={"properties": {"外观": {"font_family": "黑体"}}})
        changes._check_object_result(EBProExecutor(), before, after, 0, entry)
        with self.assertRaises(changes.ChangeConflict):
            changes._check_object_result(EBProExecutor(), before, moved, 0, entry)

    def test_unverified_or_missing_sibling_cannot_enter_a_local_plan(self):
        raw = selection([self.changed, self.lamp])
        for bad in (raw[:-1], raw + b"?", raw[:14] + b"\x0b\0" + raw[16:]):
            with self.subTest(length=len(bad)):
                canvas = page(bad, [self.changed, self.lamp])
                row = canvas["widgets"][0]
                self.assertIn("style_guard_sha256", row)
                port = Mock()
                port.canvas.return_value = canvas
                with self.assertRaises(changes.ChangeConflict):
                    changes.plan(EBProExecutor(), port, "update_object", object_ref=row["object_ref"],
                                 changes={"properties": {"外观": {"font_color": "#186839"}}})
                port.select.assert_not_called()
        canvas = page(raw, [self.changed])
        with self.assertRaises(changes.ChangeConflict):
            evidence.view(canvas)

    def test_ambiguous_layers_or_different_geometry_are_not_assigned(self):
        raw = selection([self.changed, self.lamp, self.lamp])
        with self.assertRaises(changes.ChangeConflict):
            evidence.view(page(raw, [self.changed, self.lamp, self.lamp]))
        moved = generate("bit_lamp", 260, {}, address="LB-1")
        with self.assertRaises(changes.ChangeConflict):
            evidence.view(page(selection([self.changed, self.lamp]), [self.changed, moved]))

    def test_localized_hmi_header_verifies_external_lamp_layers(self):
        from tests.test_external_plc_blob import h3u_lamp_pairs, s7_lamp_pairs
        for pair in (*h3u_lamp_pairs(), *s7_lamp_pairs()):
            for expected, raw in pair:
                parsed = reader.parse_clipboard_objects(raw, fields=True)
                parsed.update(mode="native", project="Bench", window_no=parsed["source_window"])
                canvas = changes.identify(parsed, "scope", raw)
                self.assertFalse(canvas["verified_objects"])
                checked = evidence.view(canvas)
                lamp, = checked["widgets"]
                self.assertEqual(lamp["address"], expected["address"])
                self.assertEqual(lamp["object_ref"]["layer"], 0)
                self.assertEqual(lamp["blob_properties"]["picture_color"], "default")
                with self.assertRaises(changes.ChangeConflict):
                    evidence.view(dict(canvas))

    def test_mixed_page_ignores_only_verified_clock_volatility(self):
        from core.layout_checkpoint import _spans
        clock = generate("date_time", 220, {})
        raw = selection([self.changed, clock])
        start, _ = _spans(raw, [(29,), (74,)])[1]

        def proof(data):
            canvas = evidence.view(page(data, [self.changed, clock]))
            return canvas["widgets"][1]["object_ref"]["fingerprint"]

        changed = bytearray(raw)
        changed[start + 179:start + 182] = b"\x11\x22\x33"
        changed[start + 184:start + 186] = b"\x44\x55"
        self.assertEqual(proof(bytes(changed)), proof(raw))
        changed[start + 201] ^= 1
        self.assertNotEqual(proof(bytes(changed)), proof(raw))
        changed[start + 183] ^= 1
        with self.assertRaises(changes.ChangeConflict):
            proof(bytes(changed))

    def test_offset_check_is_independent_of_label_or_style_availability(self):
        from tests.test_external_plc_blob import expected_archive

        def switch(offset, mode="设为 ON"):
            local = generate("bit_switch", 10, {}, address="LB-0", mode=mode)
            raw = expected_archive(local, offset, source_code=3, driver=bytes.fromhex("690000"))
            canvas = page(raw, [raw])
            self.assertNotIn("style_guard_sha256", canvas["widgets"][0])
            return canvas

        before = switch("50")
        evidence.check_offset_change(before, switch("120"), 0, "Demo Bench", "M")
        with self.assertRaises(changes.ChangeConflict):
            evidence.check_offset_change(before, switch("120", "切换开关"), 0, "Demo Bench", "M")

    def test_style_changes_protect_both_auxiliary_selectors_and_guard_offset(self):
        from tests.test_plc_readback import guarded_numeric, slots

        raw = guarded_numeric("500200", 10, "21")
        s = slots(raw)

        def canvas(data):
            parsed = reader.parse_clipboard_objects(data, fields=True)
            parsed.update(mode="native", project="Bench", window_no=parsed["source_window"])
            return changes.identify(parsed, "scope", data)

        before = canvas(raw)
        font = "Arial".encode("utf-16-le")
        color = raw.index(font) + len(font) + 9
        edited = raw[:color] + bytes.fromhex("2374aa") + raw[color+3:]
        entry = dict(action="update_object", expected={"count": 1}, part_snapshot="checked",
                     changes={"properties": {"外观": {"font_color": "#2374AA"}}})
        changes._check_object_result(EBProExecutor(), before, canvas(edited), 0, entry)
        for pos in (s[4].start - 2, s[4].start - 1, s[5].end - 2, s[6].end - 2):
            altered = bytearray(edited)
            altered[pos] ^= 1
            after = canvas(bytes(altered))
            self.assertEqual(after["widgets"][0]["address"], "D-32")
            self.assertNotEqual(before["widgets"][0]["style_guard_sha256"], after["widgets"][0]["style_guard_sha256"])
            with self.assertRaises(changes.ChangeConflict):
                changes._check_object_result(EBProExecutor(), before, after, 0, entry)

    def test_archives_without_identified_bindings_keep_the_existing_path(self):
        canvas = {"mode": "native", "widgets": [dict(type="numeric", device="BenchS7",
                                                    style_guard_sha256="a" * 64)]}
        self.assertIs(evidence.attach(canvas, b"unknown"), canvas)
        self.assertIs(evidence.view(canvas), canvas)
