"""Independent 421s readback, including damaged and extended in-memory variants."""
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from core.ebpro_canvas_reader import _PART_CLASS, parse_clipboard_objects
from core.external_plc_blob import _read_slots, read_part_fields
from core.plc_driver_registry import checked_profiles
from core.plc_profile import checked_offset
from tests.test_external_plc_blob import encode_string, expected_archive, local_control


def fields(raw, kind="numeric", end=None):
    marker = raw.index(_PART_CLASS)
    return read_part_fields(raw, marker + len(_PART_CLASS), end or len(raw), kind, marker)


def slots(raw, kind="numeric"):
    return _read_slots(raw, kind, raw.index(_PART_CLASS) + len(_PART_CLASS), len(raw))


def numeric():
    frame = local_control("numeric", props={"decimal_places": 2, "data_format": "16-bit Signed"})
    return expected_archive(frame, "8020", driver=bytes.fromhex("690000"), source_code=11)


def guarded_numeric(signature, selector, value, *, enabled=True):
    """FX primary and an independent guard device. Only used for in-memory decoding."""
    frame = local_control("numeric", props={"security_address": "LB-0"} if enabled else {})
    raw = expected_archive(frame, "32", driver=bytes.fromhex("690000"), source_code=11,
                           guard=value, guard_code=selector)
    guard = slots(raw)[3]
    raw = raw[:guard.start] + encode_string("BenchGuard") + raw[guard.end:]
    marker = raw.index(_PART_CLASS)
    entry = b"\x0a\x00BenchGuard" + bytes.fromhex(signature)
    return raw[:82] + (3).to_bytes(4, "little") + raw[86:marker-3] + entry + raw[marker-3:]


class ReadbackTests(TestCase):
    def test_local_guard_selector_does_not_hide_the_external_register(self):
        for kind, props, code, address in (
            ("numeric", dict(security_address="LW-0", security_condition=">", security_value=27), 11, "D-32"),
            ("bit_switch", dict(security_address="RW_Bit-0"), 3, "M-32"),
            ("bit_lamp", dict(security_address="LB-0"), 3, "M-32"),
        ):
            raw = expected_archive(local_control(kind, props=props), "32", source_code=code,
                                   driver=bytes.fromhex("690000"))
            self.assertEqual(fields(raw, kind)["address"], address)
            self.assertEqual(fields(raw, kind)["security_address"], props["security_address"])
            for delta in (1, 2):
                pos = slots(raw, kind)[4].start - delta
                damaged = fields(raw[:pos] + b"\xff" + raw[pos+1:], kind)
                self.assertEqual(damaged["address"], address)
                self.assertEqual(damaged.get("security_address"), props["security_address"] if delta == 2 else None)

    def test_safety_uses_its_own_device_signature_and_register_syntax(self):
        for signature, bit, word in (
            ("690000", (1, "X-17"), (11, "D-8020")),
            ("170000", (2, "Y-37"), (11, "D-80")),
            ("7a0000", (156, "X-1AFF"), (168, "D-30")),
            ("2b0100", (7, "X-17"), (9, "D-201")),
            ("560200", (1, "UB-140"), (11, "UW-64")),
            ("420000", (2, "X-70"), (7, "D-800")),
            ("500200", (10, "HM-21"), (22, "HD-12000")),
            ("3a0000", (2, "0x-43"), (9, "3x-150")),
            ("dd0100", (111, "DBnBit-5000207"), (105, "DBDn-500020")),
        ):
            for code, address in (bit, word):
                with self.subTest(signature=signature, address=address):
                    raw = guarded_numeric(signature, code, address.partition("-")[2])
                    row = fields(raw)
                    self.assertEqual((row["device"], row["address"]), ("Demo Bench", "D-32"))
                    self.assertEqual((row["security_device"], row["security_address"]), ("BenchGuard", address))
                    pos = slots(raw)[4].start - 3
                    damaged = fields(raw[:pos] + b"\xff" + raw[pos+1:])
                    self.assertNotIn("address", damaged)
                    self.assertEqual(damaged["security_address"], address)

    def test_unknown_or_inactive_guard_never_substitutes_a_primary(self):
        for signature, code, value in (
            ("ffffff", 3, "10"), ("690000", 1, "18"), ("3a0000", 2, "0"),
            ("500200", 255, "10"), ("dd0100", 111, "5000008"),
        ):
            row = fields(guarded_numeric(signature, code, value))
            self.assertEqual(row["address"], "D-32")
            self.assertNotIn("security_address", row)
        raw = guarded_numeric("500200", 10, "14")
        inactive = guarded_numeric("500200", 10, "14", enabled=False)
        for sample in (fields(inactive), fields(raw, end=slots(raw)[10].end + 32)):
            self.assertEqual(sample["address"], "D-32")
            self.assertNotIn("security_device", sample)
            self.assertNotIn("security_address", sample)

    def test_lamp_safety_flag_follows_variable_state_colors(self):
        raw = expected_archive(local_control("bit_lamp", props={"security_address": "LB-0"}),
                               "57", source_code=3, guard="33", guard_code=1, driver=bytes.fromhex("690000"))
        base = slots(raw, "bit_lamp")[6].end
        for positions in ((), (25,), (33,), (33, 25)):
            sample = bytearray(raw)
            for relative in positions:
                pos = base + relative
                sample[pos:pos+2] = bytes.fromhex("012468ad")
            row = fields(bytes(sample), "bit_lamp")
            self.assertEqual((row["address"], row["security_address"]), ("M-57", "X-33"))
            sample[base + 100 + 2*len(positions)] &= 0xfe
            row = fields(bytes(sample), "bit_lamp")
            self.assertEqual(row["address"], "M-57")
            self.assertNotIn("security_address", row)

    def test_symbol_and_security_reads_have_no_write_grants(self):
        switch = local_control("bit_switch", props={"security_address": "LB-0"})
        symbol = expected_archive(switch, "RunFlag", guard="AlarmBit")
        wrong = expected_archive(switch, "SpeedSP", source_code=0xc3)
        modbus = expected_archive(switch, "17", source_code=2, guard="31", guard_code=2,
                                  driver=bytes.fromhex("3a0000"))
        with (patch("core.external_plc_blob.QUALIFIED_TYPES", {}),
              patch("core.external_plc_blob.register_target", side_effect=AssertionError)):
            for raw, main, guard in ((symbol, "RunFlag", "AlarmBit"), (modbus, "0x-17", "0x-31")):
                row = fields(raw, "bit_switch")
                self.assertEqual((row["address"], row["security_address"]), (main, guard))
            self.assertNotIn("address", fields(wrong, "bit_switch"))

    def test_reading_real_pages_needs_no_write_profiles(self):
        with (ZipFile(Path(__file__).parent / "fixtures" / "421s_nonstandard.zip") as z,
              patch("core.plc_profile.validate_resources", side_effect=AssertionError),
              patch("core.plc_profile.template", side_effect=AssertionError)):
            for key, device, second, bit in (("fx", "BenchFX", "D", "M"), ("xd", "BenchXD", "HD", "HM")):
                for version, delta in (("before", 0), ("edited", 2)):
                    raw = z.read(f"{key}-{version}.page")
                    rows = parse_clipboard_objects(raw, fields=True)["widgets"]
                    self.assertEqual([w["device"] for w in rows], [device]*6 + ["BenchS7"]*2)
                    self.assertEqual([w["address"] for w in rows], [
                        f"D-{120+delta}", f"{second}-{130+delta}", f"D-{140+delta}", "D-150",
                        f"{bit}-{50+delta}", f"{bit}-{51+delta}", "DBn-500020", "DBDn-500040"])
                    self.assertEqual(rows[5]["mode"], "切换开关")
                    self.assertTrue(all(r.get("style_guard_sha256") for r in rows))
                    numbers = [w["blob_properties"] for w in rows if w["type"] == "numeric"]
                    self.assertEqual([w["input_enabled"] for w in numbers], [True, True, False, False, True, False])
                    self.assertEqual([w["data_format"] for w in numbers], [
                        "16-bit Signed", "16-bit Unsigned", "32-bit Float", "16-bit Signed",
                        "16-bit Signed", "32-bit Float"])
                    self.assertEqual(numbers[0]["font_size"], 17 if delta else 16)

    def test_real_fx_interlocks_notifications_separate_write_and_dynamic_limits(self):
        from core.plc_active_batch import page_records

        with ZipFile(Path(__file__).parent / "fixtures" / "421s_nonstandard.zip") as archive:
            for suffix, delta in (("", 0), ("-edited", 4)):
                raw = archive.read(f"fx-auxiliary{suffix}.page")
                _, rows, bodies = page_records(raw, 49)
                for i, main in ((0, f"D-{100+delta}"), (1, f"D-{130+delta}"), (5, f"M-{51+delta}")):
                    row, body = rows[i], bodies[i]
                    self.assertEqual((row["device"], row["address"]), ("BenchFX", main))
                    self.assertIn("style_guard_sha256", row)
                    if i != 1:
                        self.assertEqual((row["security_device"], row["security_address"]), ("BenchFX", "M-10"))
                    else:
                        self.assertNotIn("security_address", row)
                    if i == 5:
                        self.assertEqual(row["mode"], "切换开关")
                        continue
                    props = row["blob_properties"]
                    self.assertIs(props["input_enabled"], True)
                    self.assertEqual(props["data_format"], ("16-bit Signed", "16-bit Unsigned")[i])
                    s = _read_slots(body, "numeric", 0, len(body), partial=True)
                    if i == 0:
                        self.assertEqual([v.text for v in s[5:7]], ["12", "10"])
                        self.assertIn(encode_string("200"), body[s[11].end:])
                    else:
                        self.assertEqual(s[1].text, "BenchFX")
                        self.assertTrue(body.startswith(encode_string("300"), s[11].end + 37))

    def test_variable_header_and_extended_description(self):
        raw = numeric()
        desc, first = slots(raw)[:2]
        for pos in (desc.end+4, desc.end+8, first.start, first.end):
            for text in ("TempPV", "模拟数值"):
                change = raw[:pos] + encode_string(text) + raw[pos:]
                self.assertIsNone(slots(change))
                obj = fields(change)
                self.assertEqual((obj["device"], obj["address"]), ("Demo Bench", "D-8020"))
                self.assertEqual(obj["blob_properties"]["data_format"], "16-bit Signed")
        long_text = "TempPV"*50
        extended = b"\xff\xfe\xff\xff" + len(long_text).to_bytes(2, "little") + long_text.encode("utf-16-le")
        obj = fields(raw[:desc.start] + extended + raw[desc.end:])
        self.assertEqual((obj["description"], obj["address"]), (long_text, "D-8020"))

    def test_never_read_past_one_part_or_infer_a_default(self):
        raw = numeric()
        s = slots(raw)
        for i in range(1, 12):
            row = fields(raw, end=s[i].start)
            self.assertIs(row["blob_properties"]["input_enabled"], True)
            self.assertNotIn("data_format", row["blob_properties"])
            self.assertEqual("device" in row, i >= 3)
            self.assertEqual("address" in row, i >= 5)
        for i in (5, 7, 8, 10, 11):
            raw2 = raw[:s[i].start] + b"\x00" + raw[s[i].start:]
            row = parse_clipboard_objects(raw2, fields=True)["widgets"][0]
            self.assertEqual(row["address"], "D-8020")
            self.assertNotIn("data_format", row["blob_properties"])
        for pos in (s[-1].end, s[6].end+3):
            changed = raw[:pos] + b"\xff" + raw[pos+1:]
            self.assertEqual(fields(changed)["address"], "D-8020")
            self.assertNotIn("data_format", fields(changed)["blob_properties"])

    def test_bit_action_survives_later_unrecognized_options(self):
        raw = expected_archive(local_control("bit_switch"), "22", source_code=3, driver=bytes.fromhex("690000"))
        s = slots(raw, "bit_switch")
        pos = s[6].end + 14
        raw = raw[:pos] + b"\x02" + raw[pos+1:]
        for i in (4, 5, 7, 10):
            pos = s[i].end
            row = fields(raw[:pos]+encode_string("TempPV")+raw[pos:], "bit_switch")
            self.assertEqual(row["address"], "M-22")
            self.assertEqual(row.get("mode"), "切换开关" if i >= 7 else None)

    def test_register_syntax_is_independent_of_sample_limits(self):
        profiles, _ = checked_profiles()
        db = next(p for p in profiles if p["area"] == "DBn")
        for area, code, offset, ok in [
            ("DBn", 104, "30020", True), ("DBn", 104, "500020", True),
            ("DBDn", 105, "655359996", True), ("DBn", 104, "655360000", False),
            ("DBn", 104, "12", False), ("DBn", 104, "1000a", False),
            ("DBn", 111, "500020", False),
        ]:
            src = expected_archive(local_control("numeric"), offset, source_code=code, driver=bytes.fromhex("dd0100"))
            self.assertEqual(fields(src).get("address"), area+"-"+offset if ok else None)
            with self.assertRaises(ValueError):
                checked_offset(db, offset)
        for driver, code, offset, address in [
            ("690000", 1, "108", None), ("500200", 2, "77777", "X-77777"),
            ("7a0000", 156, "1AFF", "X-1AFF"), ("420000", 2, "18", None),
            ("3a0000", 2, "0", None), ("3a0000", 2, "65535", "0x-65535"),
            ("dd0100", 111, "6553599997", "DBnBit-6553599997"),
            ("dd0100", 111, "5000208", None), ("ffffff", 1, "7", None),
        ]:
            src = expected_archive(local_control("bit_lamp"), offset, source_code=code, driver=bytes.fromhex(driver))
            self.assertEqual(fields(src, "bit_lamp").get("address"), address)

    def test_all_signed_profile_selectors_have_independent_read_rules(self):
        for p in checked_profiles()[0]:
            shape = p["shape"]
            val = p["verified_offsets"][-1]
            kind = p["kind"]
            frame = local_control(kind)
            raw = expected_archive(frame, val, source_code=int(shape["selector"][:2], 16),
                                   driver=bytes.fromhex(shape["signature"]))
            start = raw.index(_PART_CLASS) + len(_PART_CLASS)
            raw = raw[:start] + bytes([shape["part"]]) + raw[start+1:]
            self.assertEqual(fields(raw, kind).get("address"), p["area"] + "-" + val, p["driver"])
