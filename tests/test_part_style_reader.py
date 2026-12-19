"""Read-only style evidence from stock templates and paired 421s captures."""
from pathlib import Path
import struct
import unittest
from zipfile import ZipFile

from core import ebpro_canvas_reader as reader, part_changes
from core.ebpro_executor import EBProExecutor
from core.external_plc_blob import _read_slots
from core.local_selection import selection
from core.plc_profile import batch_resources


ROOT = Path(__file__).resolve().parents[1]


def generate(kind, x, props, **fields):
    executor = EBProExecutor()
    item = dict(type=kind, x=x, y=25, width=180, height=50, blob_properties=props, **fields)
    return executor._prepare_payloads(executor._validate_widget(item), absolute=True,
                                      stamp_clipboard_id=False)[0][1]


def single(raw):
    row, = reader.parse_clipboard_objects(raw, fields=True)["widgets"]
    return row


class PartStyleReaderTests(unittest.TestCase):
    def test_anchors_follow_each_state_in_single_and_native_mixed_reads(self):
        lamp = generate("bit_lamp", 30, {}, address="LB-1")
        switch = generate("bit_switch", 240, dict(label_state_1="AlarmBit"),
                          label="RunFlag", address="LB-2", mode="切换开关")
        numeric = generate("numeric", 460, {}, address="LW-3")
        rows = [single(data) for data in (lamp, switch, numeric)]
        self.assertEqual(rows[0]["style_anchors"], [[30, 25], [30, 25]])
        self.assertEqual([len(w["style_anchors"]) for w in rows], [2, 2, 1])
        raw = selection([lamp, switch, numeric])
        page = reader.parse_clipboard_objects(raw)["widgets"]
        reader._add_archive_fields(page, raw)
        for expected, actual in zip(rows, page, strict=True):
            self.assertEqual(expected["style_anchors"], actual["style_anchors"])
            for x, y in actual["style_anchors"]:
                self.assertTrue(actual["x"] <= x < actual["x"] + actual["width"])
                self.assertTrue(actual["y"] <= y < actual["y"] + actual["height"])

        face = "仿宋".encode("utf-16-le")
        second = switch.index(face, switch.index(face) + len(face)) + len(face) + 1
        changed = bytearray(switch)
        struct.pack_into("<ii", changed, second, 250, 45)
        row = single(bytes(changed))
        self.assertEqual(row["style_anchors"], [rows[1]["style_anchors"][0], [250, 45]])
        self.assertNotEqual(row["style_anchors"], rows[1]["style_anchors"])
        self.assertEqual(row["style_guard_sha256"], rows[1]["style_guard_sha256"])

    def test_empty_or_out_of_range_anchor_never_grants_style_evidence(self):
        lamp = generate("bit_lamp", 30, {}, address="LB-1")
        number = generate("numeric", 60, {}, address="LW-3")
        for data, face, x, y in ((lamp, "仿宋", 31, 25), (lamp, "仿宋", 30, 26),
                                 (number, "Arial", 59, 25), (number, "Arial", 240, 25),
                                 (number, "Arial", 60, 24), (number, "Arial", 60, 75)):
            encoded = face.encode("utf-16-le")
            changed = bytearray(data)
            struct.pack_into("<ii", changed, data.index(encoded) + len(encoded) + 1, x, y)
            row = single(bytes(changed))
            self.assertEqual(row["address"], single(data)["address"])
            self.assertNotIn("style_guard_sha256", row)
            self.assertNotIn("style_anchors", row)

    def test_variable_strings_and_two_independent_states_on_mixed_page(self):
        props = dict(label_color="#1472AA", label_color_state_1="#9BD633", label_font="黑体",
                     label_size=18, label_state_1="AlarmBit", label_italic=True, label_underline=True)
        lamp = generate("bit_lamp", 10, props, label="RunFlag", description="BenchLamp", address="LB-303")
        switch = generate("bit_switch", 210, props, label="MotorCmd", mode="切换开关", address="LB-5")
        rows = [single(lamp), single(switch)]
        for row, label, state, address in zip(rows, ("RunFlag", "MotorCmd"), ("无", "切换开关"),
                                               ("LB-303", "LB-5"), strict=True):
            self.assertEqual((row["label"], row["mode"], row["address"]), (label, state, address))
            picture = dict(picture_color="default", picture_color_state_1="default") if state == "无" else {}
            self.assertEqual(row["blob_properties"], dict(
                props, label_color="#1472aa", label_color_state_1="#9bd633",
                label_enabled=True, label_font_state_1="仿宋", label_size_state_1=16, **picture))
        raw = selection([lamp, switch])
        self.assertEqual(reader.parse_clipboard_objects(raw, fields=True)["widgets"], rows)
        self.assertNotIn("blob_properties", reader.parse_clipboard_objects(lamp)["widgets"][0])

    def test_numeric_preview_font_and_frame_are_independent(self):
        for editing in (True, False):
            props = dict(input_enabled=editing, data_format="32-bit Float", font_family="微软雅黑",
                         font_size=18, font_color="#ac1301", interior_color="#ac1302", frame_color="#ac1303",
                         draw_interior=editing, draw_frame=not editing)
            data = generate("numeric", 35, dict(props, decimal_places=1), address="LW-164", description="TempPV")
            row = single(data)
            self.assertEqual(row["address"], "LW-164")
            self.assertEqual(row["blob_properties"], props)

    def test_corrupt_or_short_records_keep_no_editable_properties(self):
        for kind, field in (("bit_lamp", "label_color"), ("bit_switch", "label_color"), ("numeric", "font_color")):
            if kind == "bit_switch":
                raw = generate(kind, 10, {}, address="LB-55", label="RunFlag", mode="复归型")
            else:
                raw = next((ROOT / "templates").glob(kind + "_*.bin")).read_bytes()
            self.assertIn(field, single(raw)["blob_properties"])
            for changed in (raw[:-1], raw + b"!", raw[:-1] + b"_"):
                self.assertNotIn(field, single(changed).get("blob_properties", {}))

    def test_style_guard_detects_format_or_mode_change_without_hiding_address(self):
        with ZipFile(ROOT / "tests/fixtures/421s_s7_styles.zip") as samples, batch_resources():
            for path in samples.namelist():
                raw = samples.read(path)
                original = single(raw)
                switch = original["type"] == "bit_switch"
                color = "label_color_state_1" if switch else "font_color"
                old = bytes.fromhex(original["blob_properties"][color][1:])
                modified = bytearray(raw)
                pos = raw.rindex(old)
                modified[pos:pos + 3] = bytes.fromhex("57abf0")
                edited = single(bytes(modified))
                self.assertEqual(edited["blob_properties"][color], "#57abf0")
                self.assertEqual(edited["address"], original["address"])
                self.assertEqual(edited["device"], original["device"])
                self.assertEqual(edited["style_guard_sha256"], original["style_guard_sha256"])
                # A style change cannot also hide a flipped mode or format.
                start = raw.index(reader._PART_CLASS) + len(reader._PART_CLASS)
                slots = _read_slots(raw, original["type"], start, len(raw))
                offset = slots[6].end + 14 if switch else slots[-1].end
                modified[offset] ^= 1
                corrupt = single(bytes(modified))
                self.assertEqual(corrupt["address"], original["address"])
                self.assertNotEqual(corrupt.get("style_guard_sha256"), original["style_guard_sha256"])

    def test_rebind_requires_independently_matching_display_style(self):
        from core.s7_archive import identify_s7
        with ZipFile(ROOT / "tests/fixtures/421s_s7_numeric.zip") as samples:
            raw = samples.read("iw20-before.bin")
            # A stock external input retains its readable style without
            # acquiring any additional rebind permission.
            external = reader.parse_clipboard_objects(samples.read("iw20-reopen.bin"), fields=True)
            display = external["widgets"][2]
            self.assertIn("style_guard_sha256", display)
            self.assertEqual(display["address"], "IW-20")
            self.assertFalse(display["blob_properties"]["input_enabled"])
            self.assertEqual(display["blob_properties"]["data_format"], "16-bit Signed")
        page = dict(reader.parse_clipboard_objects(raw, fields=True), project="Bench", window_no=195)
        row = page["widgets"][2]
        self.assertIn("font_color", row["blob_properties"])
        self.assertTrue(identify_s7(page, "scope", raw, native_count=7)["verified_objects"])
        for key, value in (("font_color", "#abcdef"), ("foreign_option", 1), ("input_enabled", True)):
            original = row["blob_properties"]
            row["blob_properties"] = dict(original, **{key: value})
            self.assertIsNone(identify_s7(page, "scope", raw, native_count=7))
            row["blob_properties"] = original

    def test_register_and_symbolic_styles_share_the_same_dialog_checks(self):
        from tests.test_external_plc_blob import expected_archive, local_control
        from core.external_plc_blob import _NUMERIC_PROJECT_RECORD, _NUMERIC_STOCK_RECORD
        # The fixture helper replaces only the device, selector and address.
        for signature, selectors, addresses in (
            ("690000", (3, 3, 11), ("M-21", "M-22", "D-8020")),
            ("500200", (10, 10, 22), ("HM-21", "HM-22", "HD-12000")),
            ("e20100", (193, 193, 202), ("AlarmBit", "RunFlag", "TempPV")),
            ("150100", (193, 193, 202), ("AlarmBit", "RunFlag", "TempPV")),
            ("bd0100", (193, 193, 202), ("VAR://AlarmBit", "VAR://RunFlag", "VAR://TempPV")),
        ):
            for kind, selector, expected in zip(("bit_lamp", "bit_switch", "numeric"), selectors,
                                                addresses, strict=True):
                with self.subTest(signature=signature, kind=kind):
                    if kind == "numeric":
                        fmt = "32-bit Float" if selector == 202 else "16-bit Unsigned"
                        local = local_control(kind, props=dict(data_format=fmt, decimal_places=1))
                        field = "font_color"
                    else:
                        local = local_control(kind, label="RunFlag", props=dict(label_state_1="AlarmBit"))
                        field = "label_color"
                    raw = expected_archive(local, expected.split("-")[-1], source_code=selector,
                                           driver=bytes.fromhex(signature))
                    if kind == "numeric":
                        self.assertIn(_NUMERIC_STOCK_RECORD, raw)
                        raw = raw.replace(_NUMERIC_STOCK_RECORD, _NUMERIC_PROJECT_RECORD)
                    row = single(raw)
                    self.assertEqual(row["address"], expected)
                    patch = {"properties": {"外观": {field: "#3678AF"}}}
                    self.assertEqual(part_changes.normalize(patch, row), patch)

    def test_real_mixed_pages_have_style_evidence_for_all_register_drivers(self):
        from core.plc_devices import project_devices
        seen = set()
        with ZipFile(ROOT / "tests/fixtures/421s_plc_baton4.zip") as samples:
            for name in ("Words0.page", "Bits0.page", "Inov0.page", "XD0.page", "Word0.page"):
                raw = samples.read(name)
                rows = reader.parse_clipboard_objects(raw, fields=True)["widgets"]
                devices = project_devices(raw, len(rows))
                for row in rows:
                    if row["type"] not in ("numeric", "bit_lamp"):
                        continue
                    seen.add(devices[row["device"]]["driver"])
                    self.assertIn("style_guard_sha256", row)
                    self.assertIn("font_color" if row["type"] == "numeric" else "picture_color",
                                  row["blob_properties"])
        self.assertEqual(seen, {"fx3u", "q", "dvp", "xc", "xd", "h3u", "h5u", "s7", "modbus_tcp"})

    def test_variable_notification_and_write_slots_remain_protected(self):
        from tests.test_external_plc_blob import expected_archive, local_control
        def sample(color, write, alert):
            props = dict(write_address=write, secondary_bit_address=alert,
                         data_format="16-bit Unsigned", decimal_places=1, font_color=color)
            return single(expected_archive(local_control("numeric", props=props), "32",
                                           source_code=11, driver=bytes.fromhex("690000")))

        before = sample("#225599", "LW-1234", "LB-456")
        after = sample("#BB6622", "LW-1234", "LB-456")
        self.assertEqual(after["address"], "D-32")
        self.assertEqual(after["blob_properties"]["font_color"], "#bb6622")
        self.assertEqual(before["style_guard_sha256"], after["style_guard_sha256"])
        for write, alert in (("LW-4321", "LB-456"), ("LW-1234", "LB-5")):
            changed = sample("#BB6622", write, alert)
            self.assertEqual(changed["address"], before["address"])
            self.assertNotEqual(changed["style_guard_sha256"], before["style_guard_sha256"])

    def test_standard_lamp_picture_colors_are_distinct_from_labels(self):
        raw = generate("bit_lamp", 12, dict(label_color="#332211"), address="LB-55", label="RunFlag")
        start = raw.index(reader._PART_CLASS) + len(reader._PART_CLASS)
        base = _read_slots(raw, "bit_lamp", start, len(raw))[-1].end
        for state, rgb in ((0, "2468ad"), (0, "ac5318"), (1, "13ae53"), (1, "3483df")):
            sample = bytearray(raw)
            pos = base + 25 + state * 8
            sample[pos:pos + 2] = bytes.fromhex("01" + rgb)
            row = single(bytes(sample))
            expected = ["default", "default"]
            expected[state] = "#" + rgb
            props = row["blob_properties"]
            self.assertEqual([props["picture_color"], props["picture_color_state_1"]], expected)
            self.assertEqual(props["label_color"], "#332211")
            self.assertEqual((row["address"], row["label"]), ("LB-55", "RunFlag"))
            self.assertEqual(row["style_guard_sha256"], single(raw)["style_guard_sha256"])
            sample[pos] = 2
            self.assertNotIn("picture_color", single(bytes(sample)).get("blob_properties", {}))
        for image in ("none", "default_vector", "background_crystal"):
            other = generate("bit_lamp", 12, dict(image=image), address="LB-55")
            self.assertNotIn("picture_color", single(other)["blob_properties"])

    def test_custom_lamp_default_rgb_stays_distinct_from_reset(self):
        raw = generate("bit_lamp", 12, {}, address="LB-55")
        start = raw.index(reader._PART_CLASS) + len(reader._PART_CLASS)
        base = _read_slots(raw, "bit_lamp", start, len(raw))[-1].end
        original = single(raw)
        for first, second in (("18429f", "2cba35"), ("7231a3", "b12135"), ("80ddff", "80ddff")):
            sample = bytearray(raw)
            sample[base + 33:base + 35] = bytes.fromhex("01" + second)
            sample[base + 25:base + 27] = bytes.fromhex("01" + first)
            row = single(bytes(sample))
            self.assertEqual(row["blob_properties"]["picture_color"], "#" + first)
            self.assertEqual(row["blob_properties"]["picture_color_state_1"], "#" + second)
            self.assertEqual(row["style_guard_sha256"], original["style_guard_sha256"])
