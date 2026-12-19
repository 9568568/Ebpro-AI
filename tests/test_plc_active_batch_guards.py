"""A partial canvas observation must not authorize a strict active-page append."""
from pathlib import Path
import struct
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from core import plc_active_batch as active
from core.ebpro_executor import EBProExecutor
from core.external_plc_blob import _read_slots


class ActivePageGuards(TestCase):
    def setUp(self):
        with ZipFile(Path(__file__).parent / "fixtures" / "421s_plc_profile_mw.zip") as archive:
            self.raw = archive.read("DemoA.verify.page")
        self.ex = EBProExecutor()
        self.props = dict(width=1024, height=600, underlay_windows=[])
        self.target = dict(type="numeric", x=4, y=210, width=144, height=39,
                           device="BenchS7", address="MW-200",
                           properties={"一般属性": {"1206": False}, "格式": {"1952": "16-bit Signed"}})
        self.page, self.rows, self.records = active.page_records(self.raw, 10)
        start, end = self.page.spans[1]
        self.slots = _read_slots(self.raw, "numeric", start, end)

    def reject_before_encoding(self, raw):
        with patch.object(active, "encode") as encode:
            with self.assertRaises(ValueError):
                active.prepare(self.ex, raw, 10, [self.target], self.props)
            encode.assert_not_called()

    def test_qualified_displays_with_distinct_calibrated_sizes_are_accepted(self):
        self.assertEqual([w["width"] for w in self.rows], [140, 144])
        _, _, blobs, records = active.prepare(self.ex, self.raw, 10, [self.target], self.props)
        self.assertEqual(len(blobs), 1)
        self.assertEqual(records[:-1], self.records)

    def test_readable_sibling_with_unknown_format_or_changed_protected_byte_is_rejected(self):
        for offset in (self.slots[11].end, len(self.raw) - 1):
            with self.subTest(offset=offset):
                raw = bytearray(self.raw)
                raw[offset] ^= 0xff
                raw = bytes(raw)
                _, rows, _ = active.page_records(raw, 10)
                self.assertEqual(rows[1]["address"], "MW-124")
                if offset == self.slots[11].end:
                    self.assertNotIn("data_format", rows[1]["blob_properties"])
                self.reject_before_encoding(raw)

    def test_sibling_must_match_approved_size_and_offset_even_when_their_bytes_are_masked(self):
        raw = bytearray(self.raw)
        x, y, right, bottom = active.rectangle(self.rows[1])
        rect = struct.pack("<4i", x, y, right - 1, bottom - 1)
        struct.pack_into("<i", raw, raw.index(rect, self.page.spans[1][0]) + 8, right + 3)
        struct.pack_into("<i", raw, 32, right + 3)
        self.assertEqual(active.page_records(bytes(raw), 10)[1][1]["width"], 148)
        self.reject_before_encoding(bytes(raw))
        raw = bytearray(self.raw)
        raw[self.slots[4].end - 2] = ord("5")
        self.assertEqual(active.page_records(bytes(raw), 10)[1][1]["address"], "MW-125")
        self.reject_before_encoding(bytes(raw))

    def test_missing_input_evidence_cannot_be_inferred_from_part_number(self):
        self.rows[1]["blob_properties"].pop("input_enabled")
        with patch.object(active, "page_records", return_value=(self.page, self.rows, self.records)):
            self.reject_before_encoding(self.raw)
