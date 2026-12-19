"""Round trips against copies of synthetic controls from the 421s editor."""
import struct
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from core import label_tag_blob as codec


SAMPLES = Path(__file__).parent / "fixtures" / "421s_label_tag_controls.zip"
FONTS = ("仿宋", "仿宋") + ("Arial",) * 6


def state(*captions):
    return list(captions) + [""] * (8 - len(captions))


ENTRIES = [
    {"name": "A15", "states": [state("ON", "Ready")]},
    {"name": "标签一五号", "states": [state("ON", "Ready"), state("Off", "Stop")]},
    {"name": "Middle_Caption_15", "states": [state("ON", "Ready")]},
    {"name": "OnlyFirst15", "states": [state("ON")]},
    {"name": "ThirdLang15", "states": [state("ON", "", "Enabled longer")]},
]


def widget(raw, kind, tag="A15", **extra):
    x, y, right, bottom = struct.unpack_from("<4i", raw, 24)
    return {"type": kind, "x": x, "y": y, "width": right - x + 1, "height": bottom - y + 1,
            "label_tag": tag, **extra}


class LabelTagArchiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.samples = ZipFile(SAMPLES)
        cls.addClassCleanup(cls.samples.close)

    def file(self, name):
        return self.samples.read(name + ".bin")

    def seed(self, kind="bit_switch", **overrides):
        plain = self.file(kind + "-0")
        bound = self.file(kind + "-1")
        args = dict(plain=plain, bound=bound, seed_widget=widget(plain, kind),
                    bound_widget=widget(bound, kind), entries=ENTRIES, language_fonts=FONTS)
        return codec.calibrate(kind, **{**args, **overrides})

    def test_six_controls_match_independently_reopened_editor_copies(self):
        for kind in codec.QUALIFIED_TYPES:
            with self.subTest(kind=kind):
                seed = self.seed(kind, entries=ENTRIES[::-1])
                self.assertIsNotNone(seed)
                template = self.file(kind + "-0")
                for number, entry in enumerate(ENTRIES[:3], 1):
                    expected = self.file(f"{kind}-{number}")
                    target = widget(template, kind, entry["name"])
                    actual = codec.encode(seed, frame=template, widget=target, entry=entry)
                    self.assertIsNotNone(actual)
                    # Each independent Ctrl+C gives the same object a fresh copy ID.
                    self.assertEqual(actual[:2] + actual[6:], expected[:2] + expected[6:])

    def test_fresh_first_item_with_address_does_not_set_next_items_default(self):
        for kind, address in (("bit_switch", "LB-100"), ("bit_lamp", "LB-101"),
                              ("word_lamp", "LW-102"), ("set_word", "LW-103")):
            with self.subTest(kind=kind):
                plain = self.file(f"fresh-{kind}-plain")
                bound = self.file(f"fresh-{kind}-bound")
                seed = self.seed(kind, plain=plain, bound=bound, seed_widget=widget(plain, kind, address=address),
                                 bound_widget=widget(bound, kind))
                self.assertIsNotNone(seed)
                template = self.file(kind + "-0")
                for requested in (None, address, None):
                    target = widget(template, kind, address=requested)
                    frame = self._stock_frame(target)
                    encoded = codec.encode(seed, frame=frame, widget=target, entry=ENTRIES[0])
                    self.assertEqual(codec._unpack(kind, encoded, bound=True).number,
                                     address.split("-")[1] if requested
                                     else codec._unpack(kind, frame, bound=False).number)

    def test_reordered_library_function_key_matches_second_attested_archive(self):
        kind = "function_key"
        template = self.file("fresh-function_key-plain")
        first = self.file("function-test-0")
        target = widget(template, kind)
        seed = self.seed(kind, plain=template, bound=first, seed_widget=target,
                         bound_widget=widget(first, kind))
        self.assertIsNotNone(seed)
        entry = {"name": "Bench_Pump", "states": [state("Pump running", "Pump")]}
        output = codec.encode(seed, frame=template, widget={**target, "label_tag": entry["name"]},
                              entry=entry)
        expected = self.file("function-test-1")
        self.assertEqual(output[6:], expected[6:])

    def test_address_and_default_description_follow_the_new_template(self):
        from core.ebpro_executor import EBProExecutor
        executor = EBProExecutor()
        kind = "word_lamp"
        plain = self.file("fresh-word_lamp-plain")
        bound = self.file("fresh-word_lamp-bound")
        seed = self.seed(kind, plain=plain, bound=bound, seed_widget=widget(plain, kind, address="LW-102"),
                         bound_widget=widget(bound, kind))
        for address in (None, "LW-227", None):
            target = executor._validate_widget(widget(plain, kind, address=address))
            frame = executor._prepare_payloads(target, absolute=True, stamp_clipboard_id=False)[0][1]
            expected = codec._unpack(kind, frame, bound=False)
            built = codec.encode(seed, frame=frame, widget=target, entry=ENTRIES[0])
            actual = codec._unpack(kind, built, bound=True)
            self.assertEqual((actual.description, actual.number), (expected.description, expected.number))

    def test_first_and_third_language_use_their_own_fonts_and_last_nonempty_anchor(self):
        seed = self.seed()
        for suffix, entry in ((0, ENTRIES[3]), (1, ENTRIES[4])):
            expected = self.file(f"bit_switch-language{suffix}")
            target = widget(expected, "bit_switch", entry["name"])
            executor_frame = self._stock_frame(target)
            built = codec.encode(seed, frame=executor_frame, widget=target, entry=entry)
            self.assertIsNotNone(built)
            self.assertEqual(built[24:], expected[24:])

    def test_external_register_and_tag_round_trip_requires_same_project_driver(self):
        plain = self.file("modbus-bit_lamp-plain")
        bound = self.file("modbus-bit_lamp-bound")
        device = "SpareFixture"
        first = widget(plain, "bit_lamp", device=device, address="0x-12")
        options = dict(plain=plain, bound=bound, seed_widget=first, bound_widget=first,
                       language_fonts=("仿宋 [Heiti SC] [Droid Sans]",)
                       + ("Arial [Arial] [Droid Sans]",) * 7)
        seed = self.seed("bit_lamp", **options)
        self.assertIsNotNone(seed)
        target = {**first, "address": "0x-15", "label_tag": ENTRIES[1]["name"]}
        frame = self._stock_frame(target)
        built = codec.encode(seed, frame=frame, widget=target, entry=ENTRIES[1])
        self.assertEqual(built[6:], self.file("modbus-bit_lamp-next")[6:])
        for changes in ({"device": "Other"}, {"address": "4x-15"}, {"address": "PLC.A"},
                        {"address": "0x-0"}, {"device": None, "address": "LB-15"}):
            self.assertIsNone(codec.encode(seed, frame=frame, widget={**target, **changes}, entry=ENTRIES[1]))
        # Change the project table in both copies, keeping the rest of the object untouched.
        driver = device.encode() + b"\x3a\x00\x00"
        other = device.encode() + b"\xe2\x01\x00"
        self.assertIn(driver, plain)
        self.assertIsNone(self.seed("bit_lamp", **{**options, "plain": plain.replace(driver, other),
                                                  "bound": bound.replace(driver, other)}))
        self.assertIsNone(self.seed("bit_lamp", **{**options, "language_fonts": FONTS}))

    def _stock_frame(self, target):
        from core.ebpro_executor import EBProExecutor
        executor = EBProExecutor()
        return executor._prepare_payloads(executor._validate_widget(target), absolute=True,
                                          stamp_clipboard_id=False)[0][1]

    def test_changed_hash_bad_lengths_or_multiple_objects_decline(self):
        plain = self.file("bit_switch-0")
        bound = self.file("bit_switch-1")
        for blob in (b"", bound[:-1], bound + b"\0", bound + codec._PART_CLASS,
                     bound[:-20] + bytes([bound[-20] ^ 1]) + bound[-19:]):
            self.assertIsNone(self.seed(bound=blob))
        self.assertIsNone(self.seed(plain=plain[:-1]))
        bad_name = bound.replace(b"\xff\xfe\xff\x03A\0", b"\xff\xfe\xff\xffA\0", 1)
        self.assertNotEqual(bad_name, bound)
        self.assertIsNone(self.seed(bound=bad_name))
        changed_window = bound[:14] + bytes([bound[14] ^ 1]) + bound[15:]
        self.assertIsNone(self.seed(bound=changed_window))
        changed_envelope = plain[:44] + bytes([plain[44] ^ 1]) + plain[45:]
        self.assertIsNone(codec.encode(self.seed(), frame=changed_envelope,
                                       widget=widget(plain, "bit_switch"), entry=ENTRIES[0]))

    def test_changed_first_item_anchor_or_selection_declines(self):
        raw = self.file("bit_switch-1")
        decoded = codec._unpack("bit_switch", raw, bound=True)
        p = codec._PROFILES["bit_switch"]
        pos = raw.index(decoded.body[p.captions:p.captions + 16], len(decoded.header))
        bad = raw[:pos] + bytes([raw[pos] ^ 1]) + raw[pos+1:]
        self.assertIsNone(self.seed(bound=bad))
        self.assertIsNone(self.seed(bound_widget=widget(raw, "bit_lamp")))
        self.assertIsNone(self.seed(bound_widget=widget(raw, "bit_switch", x=1000)))

    def test_unqualified_fields_entries_and_fonts_remain_on_property_path(self):
        raw = self.file("bit_switch-0")
        target = widget(raw, "bit_switch")
        seed = self.seed()
        for args in ({"address": "LW-1"}, {"device": "Remote", "address": "0x-1"},
                     {"address": "LB-65536"}, {"label": "Else"}, {"mode": "toggle"},
                     {"description": "Else"}, {"properties": {"page": {}}}, {"blob_properties": {"fill": 1}}):
            self.assertIsNone(codec.encode(seed, frame=raw, widget={**target, **args}, entry=ENTRIES[0]))
        for entries in ([], ENTRIES + [dict(ENTRIES[0], name="a15")]):
            self.assertIsNone(self.seed(entries=entries))
        for fonts in (None, FONTS[:-1], (None,) * 8, ("No such face 421s",) * 8):
            self.assertIsNone(self.seed(language_fonts=fonts))
        self.assertIsNone(self.seed(language_fonts=("Arial",) * 8))
        for entry in ({"name": "A15", "states": []}, {"name": "A15", "states": [state("")]},
                      {"name": "A15", "states": [state("a\nb")]}, {"name": "A15", "states": [["a"]]},
                      {"name": "A15", "states": [state("a")] * 3}):
            self.assertIsNone(codec.encode(seed, frame=raw, widget=target, entry=entry))
        with patch.object(codec, "_missing_font_glyphs", return_value=("x",)):
            entry = {"name": "A15", "states": [state("Absent character test")]}
            self.assertIsNone(codec.encode(seed, frame=raw, widget=target, entry=entry))

    def test_length_and_offset_checks_precede_writing(self):
        seed = self.seed()
        raw = self.file("bit_switch-0")
        target = widget(raw, "bit_switch")
        for tag in ("A" * 255, "😀" * 128):
            entry = {**ENTRIES[0], "name": tag}
            self.assertIsNone(codec.encode(seed, frame=raw, widget={**target, "label_tag": tag}, entry=entry))
        self.assertIsNone(codec.encode(seed, frame=raw, widget={**target, "x": 2**31}, entry=ENTRIES[0]))
        profile = codec._PROFILES["bit_switch"]
        from dataclasses import replace
        for invalid in (replace(profile, captions=profile.rectangle + 2),
                        replace(profile, rectangle=10**5)):
            with patch.dict(codec._PROFILES, bit_switch=invalid):
                self.assertIsNone(self.seed())
