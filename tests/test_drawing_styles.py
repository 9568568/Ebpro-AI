"""Read calibrated drawing records in single selections and mixed archives."""
from hashlib import sha256
from pathlib import Path
import struct
import unittest

from core import drawing_blob, ebpro_canvas_reader as reader, line_blob, rectangle_blob
from core.template_schema import load_template_schema, patch_schema_format


TEMPLATES = Path(__file__).resolve().parents[1] / "templates"


def sample(kind, *, geometry=(80, 75, 192, 43), **style):
    raw = next(TEMPLATES.glob(kind + "_*.bin")).read_bytes()
    if not style:
        return raw
    entry, = load_template_schema(kind)["formats"]
    geometry = patch_schema_format(raw, entry, *geometry)
    encoder = line_blob if kind == "line" else rectangle_blob
    return encoder.patch_properties(raw, geometry, {"blob_properties": style})


def single(raw):
    row, = reader.parse_clipboard_objects(raw)["widgets"]
    return row


def dialog_record(raw):
    start = raw.index(reader._DRAW_CLASS) + len(reader._DRAW_CLASS)
    body = bytearray(raw[start:])
    body[168] = 0x12
    if body[0] == 0x02:
        body[166] = 1
        body.extend(b"\x00\x01\x00\x01")
    return bytes(body)


class DrawingStylesTests(unittest.TestCase):
    def test_dialog_saved_records_match_captures_and_require_exact_trailers(self):
        # Reproduce the isolated 421s samples from our stock templates. Each
        # digest is over the complete record as copied after dialog acceptance.
        filled = sample("rectangle", geometry=(51, 73, 181, 105), filled=True,
                        fill_color="#124567", border_color="#789ABC", border_width=3)
        taller = sample("rectangle", geometry=(51, 73, 181, 111), filled=True,
                        fill_color="#358041", border_color="#F7A659", border_width=3)
        outline = sample("rectangle", geometry=(290, 73, 181, 105), filled=False,
                         border_color="#115599", border_width=4)
        slope = sample("line", geometry=(530, 73, 187, 105), line_color="#B04739",
                       line_width=3, direction="rising")
        falling = sample("line", geometry=(530, 73, 173, 105), line_color="#2F8751",
                         line_width=2, direction="falling")
        for raw, fingerprint in (
            (filled, "8030b729c65fefe2f40584ac05b19e4564bb83dd57035bf4b7ff27b4e16b85ef"),
            (taller, "7edf857315049cec76cd74c8f53d677f6b9af381070cccd22b8a8dd6a1aa9f75"),
            (outline, "1c615a427712646edd317ef67e4e566531b46b20a30252a0fd80030df096a27d"),
            (slope, "19308e32bb529a1c2981644b07ac645640a813c8165a789e8cc649796286aacd"),
            (falling, "3c5bdb8e3b343d6704664a592f50d289d293e3e465db7a9f5509ad46126b837e"),
        ):
            start = raw.index(reader._DRAW_CLASS) + len(reader._DRAW_CLASS)
            body = dialog_record(raw)
            self.assertEqual(sha256(body).hexdigest(), fingerprint)
            self.assertEqual(single(raw[:start] + body), single(raw))
            for offset in (166, 168, len(body) - 1):
                wrong = bytearray(body)
                wrong[offset] ^= 1
                self.assertEqual(drawing_blob.read_properties(wrong), {})
            self.assertEqual(drawing_blob.read_properties(body[:-4]), {})
            self.assertEqual(drawing_blob.read_properties(body + b"\x00\x01\x00\x01"), {})

    def test_fill_and_stroke_are_separate_even_when_fill_is_disabled(self):
        for filled, color, radius in ((False, "#1205CB", 0), (True, "#84CC90", 8)):
            with self.subTest(filled=filled):
                raw = sample("rectangle", filled=filled, fill_color=color, border_color="#316B8A",
                             border_width=4, corner_radius=radius)
                row = single(raw)
                self.assertEqual(row["blob_properties"], dict(filled=filled, fill_color=color.lower(),
                                                             border_color="#316b8a", border_width=4))
                self.assertEqual([row[k] for k in ("x", "y", "width", "height")], [80, 75, 192, 43])

    def test_slope_and_stroke_variants_keep_the_original_geometry(self):
        for direction, style, color in (("rising", "dot", "#C19273"), ("falling", "solid", "#239CD2")):
            with self.subTest(direction=direction):
                raw = sample("line", direction=direction, line_style=style, line_width=8, line_color=color)
                row = single(raw)
                self.assertEqual(row["blob_properties"], dict(line_color=color.lower(), line_width=8))
                self.assertEqual([row[k] for k in ("x", "y", "width", "height")], [80, 75, 192, 43])

    def test_mixed_class_declarations_and_references_match_single_objects(self):
        box = sample("rectangle", fill_color="#0C478B", border_color="#9BA842", border_width=3)
        line = sample("line", line_color="#654321", line_width=5)
        text = sample("text")
        ellipse = sample("ellipse")
        draw_start = box.index(reader._DRAW_CLASS)
        header = bytearray(box[:draw_start])
        struct.pack_into("<H", header, 6, 4)
        struct.pack_into("<H", header, draw_start - 2, 4)
        struct.pack_into("<4i", header, 24, 0, 0, 799, 479)
        raw = bytes(header) + box[draw_start:] + text[text.index(reader._PART_CLASS):]
        raw += b"\x01\x80" + dialog_record(line)
        raw += b"\x01\x80" + ellipse[ellipse.index(reader._DRAW_CLASS) + len(reader._DRAW_CLASS):]
        quick = reader.parse_clipboard_objects(raw)["widgets"]
        for i in (0, 2):
            self.assertNotIn("blob_properties", quick[i])
        rows = reader.parse_clipboard_objects(raw, fields=True)["widgets"]
        self.assertEqual(rows, [single(w) for w in (box, text, line, ellipse)])
        self.assertNotIn("blob_properties", rows[-1])
        entries = [(w["type_id"], w["x"], w["y"], w["x"] + w["width"] - 1,
                    w["y"] + w["height"] - 1) for w in rows]
        widgets = reader._canvas_from_entries({"window_no": 10}, entries)["widgets"]
        reader._add_archive_fields(widgets, raw)
        for i in (0, 2):
            self.assertEqual(widgets[i]["blob_properties"], rows[i]["blob_properties"])

    def test_unsupported_layout_or_invalid_fields_keep_geometry_only(self):
        for kind, changes in (("rectangle", [(47, 2), (51, 1), (91, 0), (113, 2), (152, 8)]),
                              ("line", [(91, 9), (92, 6), (93, 2), (121, 0)])):
            raw = sample(kind)
            start = raw.index(reader._DRAW_CLASS) + len(reader._DRAW_CLASS)
            body = raw[start:]
            expected = single(raw)
            del expected["blob_properties"]
            self.assertEqual(drawing_blob.read_properties(body[:-1]), {})
            self.assertEqual(drawing_blob.read_properties(body + b"\0"), {})
            for offset, value in changes:
                with self.subTest(kind=kind, offset=offset):
                    modified = bytearray(body)
                    modified[offset] = value
                    self.assertNotEqual(modified, body)
                    self.assertEqual(single(raw[:start] + modified), expected)
