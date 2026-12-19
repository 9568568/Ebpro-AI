from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from core import bin_diff_probe as probe


class BinaryProbeTests(unittest.TestCase):
    def test_search_requires_same_offset_and_supports_unaligned_matches(self):
        a = b"!" + struct.pack("<i", 101) + b"!" + struct.pack("<i", 101)
        b = b"!" + struct.pack("<i", 251) + b"!" + struct.pack("<i", 252)
        self.assertEqual(probe.same_offset_matches(a, b, 101, 251, "<i"), [1])
        self.assertEqual(probe.same_offset_matches(a, b"!" + b, 101, 251, "<i"), [])
        self.assertEqual(probe.same_offset_matches(a, b, 40000, 50000, "<h"), [])

    def test_full_xywh_candidates_and_integer_width_ambiguity(self):
        a = b"!" + struct.pack("<4i", 101, 203, 127, 53)
        b = b"!" + struct.pack("<4i", 251, 307, 181, 97)
        with redirect_stdout(io.StringIO()):
            layouts, complete = probe.scan_values(a, b, (101, 203, 127, 53), (251, 307, 181, 97), 50300)
        self.assertTrue(complete)
        self.assertEqual({layout["data_type"] for layout in layouts}, {"int32", "int16"})
        self.assertTrue(all(layout["fields"] == {"X": 1, "Y": 5, "W": 9, "H": 13} for layout in layouts))

    def test_rect_boundaries_with_negative_int16_coordinates(self):
        a = struct.pack("<4h", -101, 203, -101 + 127, 203 + 53)
        b = struct.pack("<4h", -251, 307, -251 + 181, 307 + 97)
        with redirect_stdout(io.StringIO()):
            layouts, complete = probe.scan_values(a, b, (-101, 203, 127, 53), (-251, 307, 181, 97), 50300)
        self.assertTrue(complete)
        self.assertEqual(len(layouts), 1)
        self.assertEqual(layouts[0]["mode"], "RECT")
        self.assertEqual(layouts[0]["fields"], {"X": 0, "Y": 2, "Right": 4, "Bottom": 6})

    def test_unchanged_values_do_not_lock_layout(self):
        a = struct.pack("<4i", 101, 203, 127, 53)
        with redirect_stdout(io.StringIO()):
            layouts, complete = probe.scan_values(a, a, (101, 203, 127, 53), (101, 203, 127, 53), 50300)
        self.assertEqual(layouts, [])
        self.assertFalse(complete)

    def test_changed_blocks_include_tails_and_all_hex(self):
        self.assertEqual(list(probe.changed_blocks(b"abcde", b"aXYdZ!")), [(1, 3), (4, 6)])
        self.assertEqual(list(probe.changed_blocks(b"abc", b"a")), [(1, 3)])
        output = io.StringIO()
        with redirect_stdout(output):
            probe.print_diff(b"\x00\x00", b"\xff\xff\x01")
        self.assertIn("[0x0000, 0x0003)", output.getvalue())
        self.assertIn("ff ff 01", output.getvalue())
        self.assertIn("-1/65535", output.getvalue())

    def test_cli_loads_shared_formats_and_reports_scaled_fallback(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            root = Path(directory)
            for prefix, rect in (("a", (101, 203, 127, 53)), ("b", (251, 307, 181, 97))):
                (root / f"{prefix}_meta.json").write_text(json.dumps({
                    "version": 1, "formats": [{"id": 50300, "name": "EBClipboardObject", "file": f"{prefix}.bin"}],
                }), encoding="utf-8")
                (root / f"{prefix}.bin").write_bytes(struct.pack("<4i", *(value * 10 for value in rect)))
            output = io.StringIO()
            with patch.object(probe, "TEMPLATE_DIR", root), redirect_stdout(output):
                result = probe.main(["a", "b", "--rectA", "101,203,127,53", "--rectB", "251,307,181,97"])
            self.assertEqual(result, 0)
            self.assertIn("总字节长度=16", output.getvalue())
            self.assertIn("全量字节差异", output.getvalue())
            self.assertFalse((root / "bit_switch_layout_offsets.json").exists())

    def test_different_lengths_suppress_layout_recommendations(self):
        a = struct.pack("<4i", 101, 203, 127, 53)
        b = struct.pack("<4i", 251, 307, 181, 97) + b"!"
        with redirect_stdout(io.StringIO()):
            layouts, _ = probe.scan_values(a, b, (101, 203, 127, 53), (251, 307, 181, 97), 50300)
        self.assertEqual(layouts, [])


if __name__ == "__main__":
    unittest.main()
