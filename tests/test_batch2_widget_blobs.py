from pathlib import Path
import struct
import unittest

from core import event_display_blob, flow_block_blob, history_data_display_blob, polygon_blob
from core.template_profiler import matching_groups
from core.template_schema import load_template_schema, patch_schema_format
from server.api_mcp_server import WidgetItem


GEOMETRY_FIXTURES = Path(__file__).with_name("fixtures") / "template_geometry"
TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
ENCODERS = {"polygon": polygon_blob, "history_data_display": history_data_display_blob,
            "event_display": event_display_blob, "flow_block": flow_block_blob}
BOUNDS = (40, 70, 265, 121)
INCLUSIVE = (40, 70, 304, 190)


class Batch2WidgetBlobTests(unittest.TestCase):
    def sample(self, kind):
        schema = load_template_schema(kind)
        self.assertTrue(schema["ready"])
        entry, = schema["formats"]
        sample = (TEMPLATES / f"{kind}_{entry['id']}.bin").read_bytes()
        return schema, entry, sample

    def encode(self, kind, props, bounds=BOUNDS, **widget):
        _, entry, raw = self.sample(kind)
        geometry = patch_schema_format(raw, entry, *bounds)
        return ENCODERS[kind].patch_properties(raw, geometry, {"blob_properties": props, **widget})

    def test_fingerprints_and_repeated_rectangle_groups(self):
        for kind, encoder in ENCODERS.items():
            with self.subTest(kind=kind):
                schema, entry, raw = self.sample(kind)
                sample_a = (GEOMETRY_FIXTURES / f"{kind}_a_{entry['id']}.bin").read_bytes()
                self.assertEqual(entry["sha256"], encoder.TEMPLATE_HASH)
                rectangles, anchors = matching_groups(sample_a, raw, schema["samples"]["A"], schema["samples"]["B"])
                self.assertEqual((rectangles, anchors), (entry["rect_groups"], entry["anchor_groups"]))
                output = self.encode(kind, {})
                for group in rectangles:
                    self.assertEqual(tuple(struct.unpack_from("<i", output, group[key])[0]
                                           for key in ("left", "top", "right", "bottom")), INCLUSIVE)
                bad = raw[:-1] + bytes((raw[-1] ^ 1,))
                with self.assertRaises(ValueError):
                    encoder.patch_properties(bad, raw, {"blob_properties": {}})

    def test_polygon_geometry_fill_and_border(self):
        data = self.encode("polygon", {"filled": True, "fill_color": "#539D75",
                                       "border_color": "#2C536C", "border_width": 4})
        self.assertEqual([struct.unpack_from("<2i", data, offset) for offset in (0x130, 0x13A, 0x144, 0x14E, 0x158)],
                         [(40, 70), (231, 70), (304, 121), (231, 190), (40, 190)])
        self.assertEqual(data[0xA7:0xAB], bytes.fromhex("01539D75"))
        self.assertEqual(data[0xAC:0xAF], bytes.fromhex("2C536C"))
        self.assertEqual((data[0xD3], data[0x164] & 2), (4, 2))

    def test_history_properties(self):
        data = self.encode("history_data_display", {"sampling_index": 2, "font": "黑体", "font_size": 18,
                           "show_grid": False, "show_header": False, "grid_color": "#274D63",
                           "background_color": "#DFECF8", "date_color": "#215380", "time_color": "#386895"})
        self.assertEqual((data[0xFE], data[0x150], data[0x100] & 1), (1, 0, 0))
        self.assertEqual(data[0xC19:0xC1E], "黑体".encode("utf-16-le") + b"\x12")
        self.assertEqual(data[0x9F6:0x9F9], bytes.fromhex("274D63"))
        self.assertEqual(data[0xA2E:0xA31], bytes.fromhex("DFECF8"))
        self.assertEqual(data[0xA82:0xA85], bytes.fromhex("215380"))
        self.assertEqual(data[0xA66:0xA69], bytes.fromhex("386895"))

    def test_event_properties(self):
        data = self.encode("event_display", {"font_size": 20, "grid_color": "#304F77", "show_trigger_date": True})
        self.assertEqual((data[0x21F], data[0x264]), (20, 3))
        self.assertEqual(data[0x2B4:0x2B8], bytes.fromhex("304F7700"))
        hidden = self.encode("event_display", {"show_grid": False})
        self.assertEqual(hidden[0x2B4:0x2B8], b"\xff" * 4)

    def test_flow_geometry_speed_color_and_address(self):
        request = WidgetItem(type="flow_block", x=40, y=70, width=265, height=121,
                             blob_properties={"reverse": True, "speed": 17,
                                              "foreground_color": "#2DAF86", "background_color": "#EBF2F8"})
        static = self.encode("flow_block", request.blob_properties, address=request.address)
        dynamic = self.encode("flow_block", {}, address="LW-1302")
        self.assertEqual(struct.unpack_from("<4h", static, 0xA2), INCLUSIVE)
        self.assertEqual((static[0x13D] & 12, static[0x14F]), (4, 17))
        self.assertEqual(static[0x14B:0x14E], bytes.fromhex("2DAF86"))
        self.assertEqual(static[0x144:0x147], bytes.fromhex("EBF2F8"))
        self.assertEqual(dynamic[0x13D] & 12, 8)
        self.assertEqual(dynamic[0x15E:0x164], b"\x04\x001302")
        for data, offset in ((static, 0x182), (dynamic, 0x185)):
            self.assertEqual(struct.unpack_from("<6h", data, offset), (0, 16, 247, 16, 247, 119))

    def test_rejects_unverified_or_invalid_values(self):
        for kind, props, widget in (
            ("polygon", {"border_width": 9}, {}), ("polygon", {"filled": 1}, {}),
            ("history_data_display", {"sampling_index": 3}, {}), ("history_data_display", {"font": "Arial"}, {}),
            ("history_data_display", {"font_size": False}, {}),
            ("event_display", {"font_size": 45}, {}),
            ("event_display", {"show_grid": False, "grid_color": "#123456"}, {}),
            ("flow_block", {"speed": 28}, {}), ("flow_block", {}, {"address": "LB-1"}),
            ("flow_block", {"speed": 5}, {"address": "LW-10"}),
        ):
            with self.subTest(kind=kind, props=props, widget=widget), self.assertRaises(ValueError):
                self.encode(kind, props, **widget)
        with self.assertRaises(ValueError):
            self.encode("flow_block", {}, (10, 20, 35, 120))
