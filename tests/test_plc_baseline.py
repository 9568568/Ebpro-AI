from pathlib import Path
import unittest
from zipfile import ZipFile

from core.canvas_changes import ChangeConflict
from core.ebpro_canvas_reader import parse_clipboard_objects
from core.plc_baseline import expected_mw, verify_page


def sample(case="mwf", archive="421s_s7_words.zip"):
    with ZipFile(Path(__file__).parent/"fixtures"/archive) as z:
        before, selection, after = (z.read(case+"-"+k+".bin") for k in ("before", "selected", "after"))
    canvas = dict(parse_clipboard_objects(before), project="Demo.emtp", window_no=195, scope="test")
    return canvas, verify_page(before, canvas), selection, after


def flip(data, i):
    return data[:i] + bytes([data[i] ^ 1]) + data[i+1:]


class Baseline(unittest.TestCase):
    def setUp(self):
        self.canvas, self.page, self.selection, self.after = sample()
        self.fields = dict(description="实际速度", device="BenchS7", old="20", new="124")

    def test_both_lengths(self):
        for case in ("mwf", "mwr"):
            _, page, selection, after = sample(case)
            fields = self.fields if case == "mwf" else dict(self.fields, old="124", new="20")
            expected_mw(page, 3, selection, **fields).verify(after)

    def test_every_non_clock_byte(self):
        proof = expected_mw(self.page, 3, self.selection, **self.fields)
        for i in range(len(self.after)):
            changed = flip(self.after, i)
            if 2 <= i < 6:
                proof.verify(changed)
            else:
                with self.assertRaises(ChangeConflict):
                    proof.verify(changed)

    def test_identity(self):
        ref = self.page.ref(self.canvas, 3)
        self.assertEqual(self.page.resolve(self.canvas, object_ref=ref), 3)
        self.assertEqual(self.page.resolve(self.canvas, snapshot=ref["snapshot"], canvas_index=3), 3)
        for kw in (dict(object_ref=dict(ref, layer=1)), dict(object_ref=dict(ref, fingerprint="")),
                   dict(snapshot="old", canvas_index=3), dict(snapshot=ref["snapshot"], canvas_index=True)):
            with self.assertRaises(ChangeConflict):
                self.page.resolve(self.canvas, **kw)

    def test_ambiguous_or_wrong_record(self):
        for selected in (self.selection[:-1], flip(self.selection, 115), flip(self.selection, 195),
                         self.selection + self.selection[132:]):
            with self.assertRaises(ChangeConflict):
                expected_mw(self.page, 3, selected, **self.fields)

    def test_wrong_layer(self):
        with self.assertRaises(ChangeConflict):
            verify_page(self.page.raw, dict(self.canvas, widgets=self.canvas["widgets"][::-1]))

    def test_bad_request(self):
        for key, value in [("new", "21"), ("new", "20"), ("new", "65534"), ("new", "020"),
                           ("device", "DemoA"), ("description", ""), ("old", "0")]:
            with self.assertRaises(ChangeConflict):
                expected_mw(self.page, 3, self.selection, **dict(self.fields, **{key: value}))
