"""Unit tests for slider, trend_display, and alarm_display blob encoders."""
from __future__ import annotations

import json
from pathlib import Path
import struct
import unittest

from core import alarm_display_blob, slider_blob, trend_display_blob
from core.ebpro_executor import EBProExecutor
from core.template_schema import load_template_schema, patch_schema_format

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "templates"


def _load(name: str):
    meta = json.loads((TEMPLATES / f"{name}_meta.json").read_text(encoding="utf-8-sig"))
    entry = next(f for f in meta["formats"] if f["name"] == "EBClipboardObject")
    raw = (TEMPLATES / entry["file"]).read_bytes()
    schema = load_template_schema(name, root=TEMPLATES)
    fmt = next(f for f in schema["formats"] if f["name"] == "EBClipboardObject")
    return raw, fmt


class TestSliderBlob(unittest.TestCase):
    def setUp(self):
        self.raw, self.fmt = _load("slider")

    def _patch(self, widget):
        geom = patch_schema_format(self.raw, self.fmt, widget["x"], widget["y"], widget["width"], widget["height"])
        return slider_blob.patch_properties(self.raw, geom, widget)

    def test_rect_sync_and_properties(self):
        out = self._patch({
            "type": "slider", "x": 60, "y": 100, "width": 240, "height": 36,
            "address": "LW-33", "description": "速度滑动",
            "blob_properties": {
                "direction": "往下",
                "min_value": 10,
                "max_value": 250,
                "step_value": 5,
                "scroll_mode": True,
                "knob_width": 30,
                "track_transparent": True,
                "knob_transparent": True,
                "fill_transparent": True,
                "security_address": "LB-6",
                "use_vector": False,
                "draw_interior": True,
                "keep_aspect": True,
            },
        })
        self.assertEqual(struct.unpack_from("<4i", out, 0x18), (60, 100, 299, 135))
        # description "速度滑动" (+12B UTF-8) before 0xA4
        self.assertEqual(struct.unpack_from("<4h", out, 0xA4 + 12), (60, 100, 299, 135))
        # address "33" (+1B) after 0x153 => +13 total shift
        self.assertEqual(out[0x173 + 13], 3)
        self.assertEqual(out[0x174 + 13], 1)
        self.assertEqual(out[0x176 + 13], 30)
        self.assertEqual(struct.unpack_from("<3d", out, 0x177 + 13), (10.0, 250.0, 5.0))
        self.assertEqual((out[0x19B + 13], out[0x19F + 13], out[0x1A3 + 13]), (0xFF, 0xFF, 0xFF))


class TestTrendDisplayBlob(unittest.TestCase):
    def setUp(self):
        self.raw, self.fmt = _load("trend_display")

    def _patch(self, widget):
        geom = patch_schema_format(self.raw, self.fmt, widget["x"], widget["y"], widget["width"], widget["height"])
        return trend_display_blob.patch_properties(self.raw, geom, widget)

    def test_properties(self):
        out = self._patch({
            "type": "trend_display", "x": 100, "y": 100, "width": 360, "height": 220,
            "description": "温度曲线",
            "blob_properties": {
                "x_axis_mode": "time",
                "distance": 200,
                "transparent": True,
                "show_scroll_buttons": False,
                "show_grid": True,
                "relative_time": True,
                "show_time": True,
                "show_date": True,
                "date_format": "YY/MM/DD",
                "channel_1_width": 4,
                "channel_1_min": 10,
                "channel_1_max": 500,
                "channel_1_dynamic_range": True,
                "use_vector": False,
                "draw_interior": True,
                "keep_aspect": True,
            },
        })
        # description "温度曲线" (+8B)
        self.assertEqual(out[0xF3 + 8], 0x80)
        self.assertEqual(out[0xF5 + 8], 0xFE)
        self.assertEqual(struct.unpack_from("<H", out, 0xFA + 8)[0], 200)
        self.assertEqual(out[0x195 + 8:0x197 + 8], b"\x11\x01")
        self.assertEqual(out[0x19C + 8], 4)
        self.assertEqual(struct.unpack_from("<2d", out, 0x1AF + 8), (10.0, 500.0))
        self.assertEqual(out[0xA5D + 8], 1)
        self.assertEqual(out[0xA5E + 8], 0x10 | 0x01 | 0x06)
        self.assertEqual(out[0x1271 + 8], 1)


class TestAlarmDisplayBlob(unittest.TestCase):
    def setUp(self):
        self.raw, self.fmt = _load("alarm_display")

    def _patch(self, widget):
        geom = patch_schema_format(self.raw, self.fmt, widget["x"], widget["y"], widget["width"], widget["height"])
        return alarm_display_blob.patch_properties(self.raw, geom, widget)

    def test_properties(self):
        out = self._patch({
            "type": "alarm_display", "x": 40, "y": 20, "width": 400, "height": 44,
            "blob_properties": {
                "speed": 7,
                "smooth_scroll": True,
                "transparent": True,
                "date_format": "YY/MM/DD",
                "time_format": "HH:MM",
                "sort_order": "时间逆序",
                "use_vector": False,
                "draw_interior": True,
                "font_size": 24,
                "italic": True,
                "keep_aspect": True,
            },
        })
        self.assertEqual(out[0xFB], 0x20)
        self.assertEqual(out[0xFC], 1)
        self.assertEqual(out[0xFD], 3)
        self.assertEqual(out[0x153], 1)
        self.assertEqual(out[0x18B], 0x87)
        self.assertEqual(out[0x1F9], 0x20)
        self.assertEqual(out[0x234], 24)
        self.assertEqual(out[0x240], 0xFF)
        self.assertEqual(out[0x242], 0x02)
        self.assertEqual(out[0x25C], 0xFF)


class TestFifteenTemplatesRegistered(unittest.TestCase):
    def test_all_fifteen_templates_listed(self):
        templates = EBProExecutor.list_available_templates()
        for name in ("slider", "trend_display", "alarm_display"):
            self.assertIn(name, templates)
        self.assertGreaterEqual(len(templates), 15)


if __name__ == "__main__":
    unittest.main()
