import json
from pathlib import Path
import struct
import unittest

from fastapi.testclient import TestClient

from core import date_time_blob, ellipse_blob, line_blob, rectangle_blob
from core.ebpro_executor import EBProExecutor
from core.template_schema import load_template_schema, patch_schema_format
from server.api_mcp_server import create_app
from tests.test_batch2_widget_blobs import ENCODERS as BATCH2_ENCODERS
from tests.test_batch3_final_widget_blobs import BATCH3_ENCODERS


ROOT = Path(__file__).resolve().parents[1] / "templates"
ENCODERS = {"rectangle": rectangle_blob, "ellipse": ellipse_blob,
            "line": line_blob, "date_time": date_time_blob}


class P0WidgetBlobTests(unittest.TestCase):
    def sample(self, kind):
        schema = load_template_schema(kind)
        self.assertTrue(schema["ready"])
        entry, = schema["formats"]
        meta = json.loads((ROOT / f"{kind}_meta.json").read_text(encoding="utf-8-sig"))
        raw = (ROOT / meta["formats"][0]["file"]).read_bytes()
        return raw, entry

    def patch(self, kind, props, geometry=(21, 32, 275, 74)):
        raw, entry = self.sample(kind)
        patched = patch_schema_format(raw, entry, *geometry)
        return ENCODERS[kind].patch_properties(raw, patched, {"blob_properties": props})

    def test_all_sample_fingerprints_and_geometry(self):
        for kind, module in ENCODERS.items():
            with self.subTest(kind=kind):
                raw, entry = self.sample(kind)
                self.assertEqual(entry["sha256"], module.TEMPLATE_HASH)
                coords = (21, 32, 275, 74)
                out = self.patch(kind, {}, coords)
                self.assertEqual(struct.unpack_from("<4i", out, 0x18), (21, 32, 295, 105))
                if kind == "date_time":
                    self.assertEqual(struct.unpack_from("<4h", out, 0xA4), (21, 32, 295, 105))
                else:
                    self.assertEqual(struct.unpack_from("<4i", out, 0x97), (21, 32, 295, 105))
                other = raw[:-1] + bytes([raw[-1] ^ 1])
                with self.assertRaises(ValueError):
                    module.patch_properties(other, raw, {"blob_properties": {}})

    def test_rectangle_and_ellipse_colors_fill_and_width(self):
        for kind in ("rectangle", "ellipse"):
            with self.subTest(kind=kind):
                props = {"fill_color": "#367FB2", "border_color": "#1D345C", "border_width": 3}
                if kind == "rectangle":
                    props["corner_radius"] = 8
                out = self.patch(kind, props)
                self.assertEqual(out[0xA7:0xAB], b"\x01\x36\x7f\xb2")
                self.assertEqual(out[0xAC:0xAF], b"\x1d\x34\x5c")
                self.assertEqual(out[0xD3], 3)
                if kind == "rectangle":
                    self.assertEqual((struct.unpack_from("<I", out, 0x10C)[0], out[0x110]), (1234, 8))
                self.assertEqual(self.patch(kind, {"filled": False})[0xA7], 0)

    def test_line_endpoints_and_style(self):
        for w, h, direction, code in ((200, 1, "falling", 0), (1, 120, "falling", 0),
                                       (200, 120, "falling", 0), (200, 120, "rising", 3)):
            with self.subTest(width=w, height=h, direction=direction):
                data = self.patch("line", {"line_color": "#174E89", "line_width": 2,
                                           "line_style": "dash", "direction": direction}, (15, 20, w, h))
                self.assertEqual(struct.unpack_from("<4i", data, 0x97), (15, 20, 15 + w - 1, 20 + h - 1))
                self.assertEqual(data[0xAC:0xAF], b"\x17\x4e\x89")
                self.assertEqual(data[0xD3:0xD6], bytes((2, 1, code)))

    def test_clock_uses_configured_text_records_format_font_and_color(self):
        out = self.patch("date_time", {"date_format": "YYYY-MM-DD", "time_format": "HH:MM",
                                       "font": "Tahoma", "font_size": 18, "show_weekday": False,
                                       "color": "#36619E"})
        self.assertEqual(out[0x147:0x14A], b"\x05\x00\x0b")
        self.assertEqual(out[0x14E], 1)
        self.assertTrue(out.endswith(b"\x01\x00\x06\x00Tahoma\x12\x36\x61\x9e\x00\x01"))
        self.assertEqual(len(out), 355)
        time_only = self.patch("date_time", {"show_weekday": False, "show_date": False, "time_format": "HH:MM"})
        self.assertEqual(time_only[0x147:0x14A], b"\x04\x00\x01")
        self.assertEqual(len(time_only), 349)

    def test_date_time_transparency_removes_decoration_only(self):
        base = self.patch("date_time", {})
        clear = self.patch("date_time", {"transparent": True})
        self.assertNotEqual(base[0x10B:0x11B], bytes(16))
        self.assertEqual(clear, base[:0x10B] + bytes(16) + base[0x11B:])
        self.assertEqual(self.patch("date_time", {"transparent": False}), base)
        with self.assertRaisesRegex(ValueError, "transparent"):
            self.patch("date_time", {"transparent": 1})

    def test_rejects_unverified_fields_and_invalid_values(self):
        for kind, props in (
            ("rectangle", {"filled": 1}), ("rectangle", {"corner_radius": 19}),
            ("ellipse", {"fill_color": "white"}), ("ellipse", {"border_width": True}),
            ("ellipse", {"corner_radius": 4}), ("line", {"line_style": "inset"}),
            ("line", {"direction": "zigzag"}), ("line", {"line_width": 9}),
            ("date_time", {"font": "Unknown"}), ("date_time", {"font_size": 25}),
            ("date_time", {"show_date": False, "show_time": False, "show_weekday": False}),
        ):
            with self.subTest(kind=kind, props=props), self.assertRaises(ValueError):
                self.patch(kind, props)
        with self.assertRaises(ValueError):
            self.patch("date_time", {}, (32767, 0, 2, 80))

    def test_environment_exposes_34_verified_templates(self):
        executor = EBProExecutor()
        executor.check_ebpro_running = lambda: False
        client = TestClient(create_app(executor, "p0-key"), base_url="http://127.0.0.1")
        result = client.get("/api/status", headers={"X-API-Key": "p0-key"}).json()
        self.assertEqual(len(result["blob_capabilities"]), 34)
        self.assertEqual(len(result["templates"]), 34)
        for kind in ("direct_window", "indirect_window", "moving_shape", "multi_state_switch"):
            self.assertIn(kind, result["templates"])
            self.assertIn("address", result["blob_capabilities"][kind]["widget_fields"])
        for kind, module in {**ENCODERS, **BATCH2_ENCODERS, **BATCH3_ENCODERS}.items():
            self.assertIn(kind, result["templates"])
            self.assertEqual(result["blob_capabilities"][kind], module.capabilities())


if __name__ == "__main__":
    unittest.main()
