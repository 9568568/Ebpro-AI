"""Unit tests for combo_button, alarm_table, and pie_chart blob encoders."""
from __future__ import annotations

import json
from pathlib import Path
import struct
import unittest

from core import alarm_table_blob, combo_button_blob, pie_chart_blob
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


class TestComboButtonBlob(unittest.TestCase):
    def setUp(self):
        self.raw, self.fmt = _load("combo_button")

    def _patch(self, widget):
        geom = patch_schema_format(self.raw, self.fmt, widget["x"], widget["y"], widget["width"], widget["height"])
        return combo_button_blob.patch_properties(self.raw, geom, widget)

    def test_properties(self):
        out = self._patch({
            "type": "combo_button", "x": 80, "y": 80, "width": 140, "height": 60,
            "description": "一键启动",
            "blob_properties": {
                "confirm_before_operation": True,
                "min_press_ms": 100,
                "sound_enabled": True,
                "security_address": "LB-8",
                "use_vector": True,
                "keep_aspect": True,
            },
        })
        self.assertEqual(struct.unpack_from("<4i", out, 0x18), (80, 80, 219, 139))
        # description "一键启动" (+12B UTF-8) before 0xA4
        self.assertEqual(struct.unpack_from("<4h", out, 0xA4 + 12), (80, 80, 219, 139))
        self.assertEqual(out[0xB8 + 12], 1)
        self.assertEqual(out[0xB9 + 12], 0xF7)
        self.assertEqual(out[0xBD + 12], 1)
        self.assertEqual(out[0x10B + 12:0x11B + 12], bytes(16))


class TestAlarmTableBlob(unittest.TestCase):
    def setUp(self):
        self.raw, self.fmt = _load("alarm_table")

    def _patch(self, widget):
        geom = patch_schema_format(self.raw, self.fmt, widget["x"], widget["y"], widget["width"], widget["height"])
        return alarm_table_blob.patch_properties(self.raw, geom, widget)

    def test_properties(self):
        out = self._patch({
            "type": "alarm_table", "x": 50, "y": 50, "width": 400, "height": 220,
            "description": "报警总表",
            "blob_properties": {
                "transparent": True,
                "date_format": "YY/MM/DD",
                "time_format": "HH:MM",
                "sort_order": "逆序",
                "sort_by": "发生次数",
                "use_vector": False,
                "draw_interior": True,
                "font_size": 24,
                "italic": True,
                "keep_aspect": True,
            },
        })
        # description "报警总表" (+8B)
        self.assertEqual(out[0xFB + 8], 0x60)
        self.assertEqual(out[0xFC + 8], 1)
        self.assertEqual(out[0xFD + 8], 3)
        self.assertEqual(out[0x153 + 8], 1)
        self.assertEqual(out[0x1F8 + 8], 0x20)
        self.assertEqual(out[0x233 + 8], 24)
        self.assertEqual(out[0x23F + 8], 0xFF)
        self.assertEqual(out[0x241 + 8], 0x02)
        self.assertEqual(out[0x25B + 8], 0xFF)


class TestPieChartBlob(unittest.TestCase):
    def setUp(self):
        self.raw, self.fmt = _load("pie_chart")

    def _patch(self, widget):
        geom = patch_schema_format(self.raw, self.fmt, widget["x"], widget["y"], widget["width"], widget["height"])
        return pie_chart_blob.patch_properties(self.raw, geom, widget)

    def test_square_and_properties(self):
        out = self._patch({
            "type": "pie_chart", "x": 100, "y": 100, "width": 200, "height": 200,
            "address": "LW-66", "description": "产能占比",
            "blob_properties": {
                "label_style": "数据",
                "font_family": "黑体",
                "font_size": 16,
                "security_address": "LB-4",
                "keep_aspect": True,
            },
        })
        self.assertEqual(struct.unpack_from("<4i", out, 0x18), (100, 100, 299, 299))
        # description "产能占比" (+12B) before 0xA4
        self.assertEqual(struct.unpack_from("<4h", out, 0xA4 + 12), (100, 100, 299, 299))
        self.assertIn("黑体".encode("utf-8"), out)
        self.assertIn(b"66", out)

    def test_rejects_non_square(self):
        with self.assertRaises(ValueError):
            self._patch({
                "type": "pie_chart", "x": 100, "y": 100, "width": 200, "height": 150,
                "blob_properties": {},
            })


class TestEighteenTemplatesRegistered(unittest.TestCase):
    def test_all_eighteen_templates_listed(self):
        templates = EBProExecutor.list_available_templates()
        for name in ("combo_button", "alarm_table", "pie_chart"):
            self.assertIn(name, templates)
        self.assertGreaterEqual(len(templates), 18)


if __name__ == "__main__":
    unittest.main()
