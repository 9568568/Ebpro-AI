from pathlib import Path
import struct
import unittest
from zipfile import ZipFile

from core import bit_lamp_blob, bit_switch_blob, numeric_blob, set_word_blob, word_lamp_blob
from core.ebpro_canvas_reader import _PART_CLASS
from core.ebpro_executor import EBProExecutor
from core.external_plc_blob import (
    matches_register_seed, matches_seed_frame, rebind_register_frame, rebind_symbolic_frame,
    register_target,
)
from core.template_schema import load_template_schema, patch_schema_format


TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
DEVICE = "Demo Bench"
SOURCE = "Bench.IO.A"
TARGET = "Bench.IO.SecondChannel"
H3U_LAMP_SAMPLES = Path(__file__).parent / "fixtures" / "421s_h3u_lamps.zip"
S7_LAMP_SAMPLES = Path(__file__).parent / "fixtures" / "421s_s7_lamps.zip"
S7_ENGLISH_SAMPLES = Path(__file__).parent / "fixtures" / "421s_s7_local_hmi_lamps.zip"


def h3u_lamp_pairs():
    with ZipFile(H3U_LAMP_SAMPLES) as archive:
        for i, (first, second) in enumerate((("X-7", "X-10"), ("Y-7", "Y-10"), ("M-20", "M-21"))):
            yield tuple(
                (dict(type="bit_lamp", device="BenchH3U", x=45 + 85*(2*i+n), y=45,
                      width=60, height=44, address=address), archive.read(f"lamp-{address}.bin"))
                for n, address in enumerate((first, second))
            )


def s7_lamp_pairs(*, english=False):
    pairs = (("I-7", "I-10"), ("Q-7", "Q-10"), ("M-7", "M-10"), ("DBnBit-100007", "DBnBit-200010"))
    with ZipFile(S7_ENGLISH_SAMPLES if english else S7_LAMP_SAMPLES) as archive:
        for i, (first, second) in enumerate(pairs):
            yield tuple(
                (dict(type="bit_lamp", device="BenchS7", x=570+78*(2*(i%2)+n) if english else 45+85*(2*i+n),
                      y=38+98*(i//2) if english else 45, width=60, height=44, address=address),
                 archive.read(("single-" if english else "s7-lamp-") + address + ".bin"))
                for n, address in enumerate((first, second))
            )


def encode_string(text):
    data = text.encode("utf-16-le")
    return b"\xff\xfe\xff" + bytes([len(data) // 2]) + data


def local_control(kind, *, props=None, pos=(32, 52), label=None):
    fmt = load_template_schema(kind, root=TEMPLATES)["formats"][0]
    raw = (TEMPLATES / f"{kind}_{fmt['id']}.bin").read_bytes()
    x, y = pos
    geom = patch_schema_format(raw, fmt, x, y, 100, 60)
    widget = dict(type=kind, x=x, y=y, width=100, height=60, blob_properties=props or {})
    if label:
        widget["label"] = label
    encoders = {"numeric": numeric_blob, "bit_switch": bit_switch_blob, "bit_lamp": bit_lamp_blob,
                "word_lamp": word_lamp_blob, "set_word": set_word_blob}
    return encoders[kind].patch_properties(raw, geom, widget)


def expected_archive(local, address, *, source_code=0xc1, guard=None, guard_code=0xc1,
                     project=DEVICE.encode("ascii"), driver=b"\xe2\x01\x00"):
    # Independent fixture at calibrated offsets after the stock description.
    # Captions follow the device and address fields.
    marker = local.index(_PART_CLASS)
    obj = bytearray(local[marker + len(_PART_CLASS):])
    assert obj[1:4] == b"\xff\xfe\xff"
    extra = 2 * obj[4]
    assert obj[39 + extra:61 + extra] == obj[61 + extra:83 + extra] == encode_string("Local HMI")
    assert obj[106 + extra:112 + extra] == obj[118 + extra:124 + extra] == encode_string("0")
    obj[103 + extra] = source_code
    if guard:
        obj[105 + extra] = guard_code
        obj[118 + extra:124 + extra] = encode_string(guard)
    obj[106 + extra:112 + extra] = encode_string(address)
    if guard:
        obj[61 + extra:83 + extra] = encode_string(DEVICE)
    obj[39 + extra:61 + extra] = encode_string(DEVICE)
    if project:
        # Test the opaque project settings with a second synthetic device entry.
        head = bytearray(local[:marker])
        assert head[82:84] == b"\x01\x00"
        head[82:84] = b"\x02\x00"
        record = struct.pack("<H", len(project)) + project + driver
        head[-3:-3] = record
    else:
        head = local[:marker]
    return bytes(head + _PART_CLASS + obj)


class ExternalSymbolFrameTests(unittest.TestCase):
    def test_s7_local_hmi_lamps_require_matching_table_and_unmodified_style(self):
        from core import external_plc_blob as plc
        from core.plc_batch import ExternalBatch, binding

        ex = EBProExecutor()
        for (first, seed), (second, expected) in s7_lamp_pairs(english=True):
            with self.subTest(area=first["address"]):
                frame = ExternalBatch.local_frame(ex, first, binding(first), None)
                args = dict(device=first["device"], seed_address=first["address"])
                self.assertTrue(matches_register_seed("bit_lamp", frame, seed=seed, **args))
                reverse = rebind_register_frame("bit_lamp", frame, seed=expected, device=first["device"],
                                                seed_address=second["address"], address=first["address"])
                self.assertEqual(reverse[24:], seed[24:])
                marker, slots = plc._address_records(seed, "bit_lamp")
                tail = slots[6].end
                for offset in (88, 97, slots[1].start+4, slots[4].start-3, tail, tail+382, tail+736):
                    changed = bytearray(seed)
                    changed[offset] ^= 1
                    self.assertFalse(matches_register_seed("bit_lamp", frame, seed=bytes(changed), **args))
                duplicate = bytearray(seed)
                duplicate[82:86] = struct.pack("<I", 3)
                duplicate[marker-3:marker-3] = b"\x07\x00benchs7\xdd\x01\x00"
                self.assertFalse(matches_register_seed("bit_lamp", frame, seed=bytes(duplicate), **args))

    def test_h3u_lamps_reproduce_original_copies_and_decline_unsupported_bindings(self):
        from core.plc_batch import ExternalBatch, binding

        ex = EBProExecutor()
        for (first, source), (second, expected) in (*h3u_lamp_pairs(), *s7_lamp_pairs(), *s7_lamp_pairs(english=True)):
            with self.subTest(area=first["address"]):
                frame = ExternalBatch.local_frame(ex, second, binding(second), None)
                fields = dict(seed=source, device=first["device"], seed_address=first["address"], address=second["address"])
                self.assertEqual(rebind_register_frame("bit_lamp", frame, **fields)[24:], expected[24:])
                self.assertIsNone(rebind_register_frame("bit_lamp", frame, **{**fields, "device": "OtherBench"}))
                self.assertIsNone(rebind_register_frame("bit_lamp", frame, **fields, security_address="M-20"))
                if first["address"].startswith("M-"):
                    invalid = "M-7680" if first["device"] == "BenchH3U" else "M-19"
                    self.assertIsNone(rebind_register_frame("bit_lamp", frame, **{**fields, "address": invalid}))
        for area in ("X-8", "Y-400", "T_Bit-1", "I-8", "Q-655360", "DBnBit-100008", "DBnBit-6553600000"):
            self.assertIsNone(register_target("bit_lamp", area))
        self.assertEqual(register_target("bit_lamp", "DBnBit-6553599997"), ("dbnbit", "6553599997"))
        self.assertIsNone(register_target("bit_switch", "Y-10"))
        self.assertIsNone(register_target("numeric", "D-2000"))

    def test_vendor_frames_require_project_driver_address_namespace_and_type(self):
        for driver, prefix in ((bytes.fromhex("15 01 00"), ""), (bytes.fromhex("bd 01 00"), "VAR://")):
            with self.subTest(driver=driver):
                source, dest = prefix + "Training.Input[1]", prefix + "Training.Input[2]"
                local = local_control("bit_lamp")
                seed = expected_archive(local, source, driver=driver)
                args = dict(seed=seed, device=DEVICE, seed_address=source, plc_type="BOOL")
                self.assertTrue(matches_seed_frame("bit_lamp", local, **args))
                rebound = rebind_symbolic_frame("bit_lamp", local, address=dest, **args)
                self.assertEqual(rebound, expected_archive(local, dest, driver=driver))
                wrong = dest.removeprefix("VAR://") if prefix else "VAR://" + dest
                self.assertIsNone(rebind_symbolic_frame("bit_lamp", local, address=wrong, **args))
                for other in (expected_archive(local, source, driver=driver, source_code=0xc4),
                              expected_archive(local, source, driver=b"XYZ"), seed[:112]):
                    self.assertFalse(matches_seed_frame("bit_lamp", local, **(args | {"seed": other})))

    def test_vendor_numeric_int_combination_uses_property_dialog(self):
        frame = local_control("numeric", props={"data_format": "16-bit Signed"})
        for driver, source in ((bytes.fromhex("15 01 00"), SOURCE),
                               (bytes.fromhex("bd 01 00"), "VAR://" + SOURCE)):
            seed = expected_archive(frame, source, source_code=0xc3, driver=driver)
            self.assertFalse(matches_seed_frame("numeric", frame, seed=seed, device=DEVICE,
                                                seed_address=source, plc_type="INT"))

    def test_extended_word_lamp_types_require_the_observed_driver_and_selector(self):
        frame = local_control("word_lamp")
        for plc_type, code in (("WORD", 3), ("DWORD", 4), ("UDINT", 6), ("UINT", 11)):
            for driver, prefix in ((bytes.fromhex("15 01 00"), ""), (bytes.fromhex("bd 01 00"), "VAR://")):
                with self.subTest(driver=driver, plc_type=plc_type):
                    source, target = prefix + SOURCE, prefix + TARGET
                    seed = expected_archive(frame, source, source_code=code, driver=driver)
                    args = dict(seed=seed, device=DEVICE, seed_address=source, plc_type=plc_type)
                    self.assertTrue(matches_seed_frame("word_lamp", frame, **args))
                    self.assertEqual(rebind_symbolic_frame("word_lamp", frame, address=target, **args),
                                     expected_archive(frame, target, source_code=code, driver=driver))
                    for wrong in (expected_archive(frame, source, source_code=code),
                                  expected_archive(frame, source, source_code=0xc1, driver=driver)):
                        self.assertFalse(matches_seed_frame("word_lamp", frame, **(args | {"seed": wrong})))

    def test_seed_matches_full_state_and_observed_geometry(self):
        local = local_control("bit_switch")
        seed = expected_archive(local, SOURCE)
        args = dict(seed=seed, device=DEVICE, seed_address=SOURCE, plc_type="BOOL")
        self.assertTrue(matches_seed_frame("bit_switch", local, **args))
        other_shape = local_control("bit_switch", pos=(104, 88))
        self.assertFalse(matches_seed_frame("bit_switch", other_shape, **args))
        other_label = local_control("bit_switch", label="其他")
        self.assertFalse(matches_seed_frame("bit_switch", other_label, **args))
        changed = seed[:-1] + bytes([seed[-1] ^ 1])
        self.assertFalse(matches_seed_frame("bit_switch", local, **(args | {"seed": changed})))

    def test_lamps_and_word_setting_keep_every_unbound_field(self):
        for kind, plc_type, code in (("bit_lamp", "BOOL", 0xc1), ("word_lamp", "INT", 0xc3),
                                     ("set_word", "INT", 0xc3), ("word_lamp", "DINT", 0xc4),
                                     ("set_word", "DINT", 0xc4), ("word_lamp", "REAL", 0xca),
                                     ("set_word", "REAL", 0xca)):
            with self.subTest(kind=kind):
                source = local_control(kind, pos=(12, 14))
                destination = local_control(kind, pos=(150, 306))
                seed = expected_archive(source, SOURCE, source_code=code)
                actual = rebind_symbolic_frame(kind, destination, seed=seed, device=DEVICE,
                                               seed_address=SOURCE, address=TARGET, plc_type=plc_type)
                self.assertEqual(actual, expected_archive(destination, TARGET, source_code=code))

    def test_different_tag_geometry_and_fresh_copy_identity(self):
        current = local_control("bit_switch", pos=(5, 9))
        dest = bytearray(local_control("bit_switch", label="短测"))
        dest[2:6] = b"\x09\x08\x07\x06"
        seed = expected_archive(current, SOURCE, project=DEVICE.encode("ascii"))
        result = rebind_symbolic_frame("bit_switch", bytes(dest), seed=seed, device=DEVICE,
                                       seed_address=SOURCE, address=TARGET, plc_type="BOOL")
        self.assertEqual(result, expected_archive(dest, TARGET, project=DEVICE.encode("ascii")))

    def test_next_chunk_preserves_the_executor_copy_id_and_rectangle(self):
        executor = EBProExecutor()
        seed = expected_archive(local_control("bit_lamp"), SOURCE)
        copy_ids = set()
        for index in range(41):
            x, y = divmod(index, 8)
            pos = (x * 105, y * 65)
            local = executor._stamp_unique_clipboard_id(local_control("bit_lamp", pos=pos))
            tag = f"Training.Indicators[{index}]"
            got = rebind_symbolic_frame("bit_lamp", local, seed=seed, device=DEVICE,
                                        seed_address=SOURCE, address=tag, plc_type="BOOL")
            self.assertEqual(got, expected_archive(local, tag))
            self.assertEqual(struct.unpack_from("<4i", got, 24), (*pos, pos[0] + 99, pos[1] + 59))
            copy_ids.add(got[2:6])
        self.assertEqual(len(copy_ids), 41)

    def test_enabled_guard_retargeted_separately(self):
        local = local_control("bit_switch", props={"security_address": "LB-0"})
        seed = expected_archive(local, SOURCE, guard="Bench.Guard.X")
        options = dict(seed=seed, device=DEVICE, seed_address=SOURCE, address=TARGET, plc_type="BOOL",
                       security_device=DEVICE, seed_security_address="Bench.Guard.X",
                       security_address="Bench.Guard.Second")
        self.assertEqual(rebind_symbolic_frame("bit_switch", local, **options),
                         expected_archive(local, TARGET, guard="Bench.Guard.Second"))
        disabled = local_control("bit_switch")
        self.assertIsNone(rebind_symbolic_frame("bit_switch", disabled, **options))
        self.assertIsNone(rebind_symbolic_frame("bit_switch", local, **(options | {"seed_security_address": SOURCE})))

    def test_incompatible_source_or_long_address_falls_back(self):
        local = local_control("bit_switch")
        seed = expected_archive(local, SOURCE)
        args = dict(seed=seed, device=DEVICE, seed_address=SOURCE, address=TARGET, plc_type="BOOL")
        for change in ({"device": "Other"}, {"seed_address": "Unknown"}, {"plc_type": "REAL"},
                       {"seed": None}, {"seed": seed[:60]}, {"seed": seed + seed},
                       {"seed": expected_archive(local, SOURCE, source_code=0xc3)},
                       {"seed": expected_archive(local, SOURCE, driver=b"\x3a\x00\x00")},
                       {"seed": expected_archive(local, SOURCE, project=b"Other Device")},
                       {"address": "LN." + "R"*255}):
            with self.subTest(change=next(iter(change))):
                self.assertIsNone(rebind_symbolic_frame("bit_switch", local, **(args | change)))

    def test_numeric_requires_verified_display_format(self):
        local = local_control("numeric", props={"data_format": "32-bit Signed"})
        seed = expected_archive(local, SOURCE, source_code=0xc4)
        args = dict(seed=seed, device=DEVICE, seed_address=SOURCE, address=TARGET, plc_type="DINT")
        self.assertEqual(rebind_symbolic_frame("numeric", local, **args),
                         expected_archive(local, TARGET, source_code=0xc4))
        integer = local_control("numeric", props={"data_format": "16-bit Signed"})
        self.assertIsNone(rebind_symbolic_frame("numeric", integer, **args))
        floating = local_control("numeric", props={"data_format": "32-bit Float"})
        seed = expected_archive(floating, SOURCE, source_code=0xca)
        args.update(seed=seed, plc_type="REAL")
        self.assertEqual(rebind_symbolic_frame("numeric", floating, **args),
                         expected_archive(floating, TARGET, source_code=0xca))
        self.assertIsNone(rebind_symbolic_frame("numeric", local, **args))

    def test_numeric_preserves_full_original_project_record_and_its_length(self):
        stock = bytes.fromhex("ff fe ff 00 ff fe ff 00 0e 00 00 00 00 00 00 00 1d 00 00 00")
        project = bytes.fromhex("ff fe ff 00 ff fe ff 00 0e 00 02 00 01 00 00 00 00 1d 00 00 00")
        local = local_control("numeric", props={"data_format": "16-bit Signed"})
        seed = expected_archive(local, SOURCE, source_code=0xc3)
        self.assertEqual(seed.count(stock), 1)
        seed = seed.replace(stock, project)
        args = dict(seed=seed, device=DEVICE, seed_address=SOURCE, plc_type="INT")
        self.assertTrue(matches_seed_frame("numeric", local, **args))
        moved = local_control("numeric", props={"data_format": "16-bit Signed"}, pos=(176, 202))
        got = rebind_symbolic_frame("numeric", moved, address=TARGET, **args)
        self.assertEqual(got, expected_archive(moved, TARGET, source_code=0xc3).replace(stock, project))
        self.assertIsNone(rebind_symbolic_frame("numeric", moved, address=TARGET,
                                                **(args | {"seed": seed.replace(project, project[:-1])})))


class ExternalRegisterFrameTests(unittest.TestCase):
    def setUp(self):
        self.local = local_control("bit_lamp")
        self.driver = b"\x3a\x00\x00"
        self.seed = expected_archive(self.local, "17", source_code=2, driver=self.driver)
        self.options = dict(seed=self.seed, device=DEVICE, seed_address="0x-17")

    def test_same_driver_and_area_preserve_project_and_other_properties(self):
        self.assertTrue(matches_register_seed("bit_lamp", self.local, **self.options))
        moved = local_control("bit_lamp", pos=(22, 314))
        self.assertFalse(matches_register_seed("bit_lamp", moved, **self.options))
        raw = rebind_register_frame("bit_lamp", moved, **self.options, address="0x-0250")
        self.assertEqual(raw, expected_archive(moved, "250", source_code=2, driver=self.driver))

    def test_register_range_and_same_device_name_on_other_driver(self):
        for addr in ("0x-0", "0x-65536", "0x-1.8", "0x-１２", "4x-1", "Demo.Tag"):
            with self.subTest(addr=addr):
                self.assertIsNone(register_target("bit_lamp", addr))
        self.assertEqual(register_target("bit_switch", "0x-65535"), ("0x", "65535"))
        self.assertIsNone(register_target("numeric", "0x-18"))
        for change in ({"device": "Other Device"}, {"seed_address": "0x-33"},
                       {"seed": expected_archive(self.local, "17", source_code=2, driver=b"\x2a\x02\x00")},
                       {"seed": expected_archive(self.local, "17", source_code=3, driver=self.driver)},
                       {"seed": expected_archive(self.local, "17", source_code=2, driver=self.driver,
                                                 project=b"Other Device")}):
            with self.subTest(key=next(iter(change))):
                self.assertIsNone(rebind_register_frame("bit_lamp", self.local, address="0x-2",
                                                        **(self.options | change)))
        self.assertFalse(matches_register_seed("bit_lamp", self.local, **(self.options | {"seed": self.seed[:-1]})))

    def test_incomplete_or_ambiguous_project_device_list_uses_dialog(self):
        marker = self.seed.index(_PART_CLASS)
        name = DEVICE.encode("ascii")
        record = struct.pack("<H", len(name)) + name + self.driver
        repeated = bytearray(self.seed[:marker - 3] + record + self.seed[marker - 3:])
        struct.pack_into("<I", repeated, 82, 3)
        wrong_count = bytearray(self.seed)
        struct.pack_into("<I", wrong_count, 82, 4)
        for bad in (repeated, wrong_count, self.seed[:marker - 3] + self.seed[marker - 2:]):
            self.assertFalse(matches_register_seed("bit_lamp", self.local, **(self.options | {"seed": bad})))

    def test_holding_register_word_widgets(self):
        for kind in ("word_lamp", "set_word"):
            local = local_control(kind)
            seed = expected_archive(local, "17", source_code=11, driver=self.driver)
            args = dict(seed=seed, device=DEVICE, seed_address="4x-17")
            self.assertTrue(matches_register_seed(kind, local, **args))
            got = rebind_register_frame(kind, local, address="4x-65535", **args)
            self.assertEqual(got, expected_archive(local, "65535", source_code=11, driver=self.driver))

    def test_numeric_word_format_area_and_last_register(self):
        for fmt in ("", 0, {}, []):
            self.assertIsNone(register_target("numeric", "3x-1", data_format=fmt))
        for family, code, fmt in (("3x", 9, "16-bit Unsigned"), ("3x", 9, "16-bit Signed"),
                                  ("3x", 9, "32-bit Signed"), ("3x", 9, "32-bit Float"),
                                  ("4x", 11, "16-bit Unsigned"), ("4x", 11, "16-bit Signed"),
                                  ("4x", 11, "32-bit Signed"), ("4x", 11, "32-bit Float")):
            with self.subTest(area=family, display=fmt):
                local = local_control("numeric", props={"data_format": fmt})
                seed = expected_archive(local, "17", source_code=code, driver=self.driver)
                args = dict(seed=seed, device=DEVICE, seed_address=family+"-17", data_format=fmt)
                self.assertTrue(matches_register_seed("numeric", local, **args))
                target = family + "-65534"
                got = rebind_register_frame("numeric", local, address=target, **args)
                self.assertEqual(got, expected_archive(local, "65534", source_code=code, driver=self.driver))
                last = register_target("numeric", family+"-65535", data_format=fmt)
                self.assertEqual(last is None, fmt.startswith("32-bit"))
                self.assertIsNone(rebind_register_frame("numeric", local, address=target,
                                                        **(args | {"data_format": "64-bit Double"})))

    def test_bit_switch_rejects_stale_guard_even_if_archived_while_disabled(self):
        local = local_control("bit_switch")
        seed = expected_archive(local, "17", source_code=2, driver=self.driver)
        args = dict(seed=seed, device=DEVICE, seed_address="0x-17")
        self.assertTrue(matches_register_seed("bit_switch", local, **args))
        raw = rebind_register_frame("bit_switch", local, address="0x-65535", **args)
        self.assertEqual(raw, expected_archive(local, "65535", source_code=2, driver=self.driver))
        stale = expected_archive(local, "17", guard="31", source_code=2, guard_code=2, driver=self.driver)
        args.update(seed=stale)
        self.assertFalse(matches_register_seed("bit_switch", local, **args))
        self.assertFalse(matches_register_seed("bit_switch", local, security_device=DEVICE,
                                               seed_security_address="0x-31", **args))

    def test_bit_switch_retargets_enabled_guard_and_work_address_independently(self):
        local = local_control("bit_switch", props={"security_address": "LB-0"})
        seed = expected_archive(local, "17", guard="31", source_code=2, guard_code=2, driver=self.driver)
        args = dict(seed=seed, device=DEVICE, seed_address="0x-17", security_device=DEVICE,
                    seed_security_address="0x-31")
        self.assertTrue(matches_register_seed("bit_switch", local, **args))
        got = rebind_register_frame("bit_switch", local, address="0x-121", security_address="0x-201", **args)
        self.assertEqual(got, expected_archive(local, "121", guard="201", source_code=2,
                                               guard_code=2, driver=self.driver))
        for changes in ({"seed_security_address": "0x-32"}, {"security_device": "Other Device"}):
            self.assertFalse(matches_register_seed("bit_switch", local, **(args | changes)))
