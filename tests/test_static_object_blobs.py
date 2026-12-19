"""Test native text and picture encoding without an editor or clipboard."""
from pathlib import Path
import struct
import unittest

from core.ebpro_project_assets import _native_picture
from core.static_picture_blob import patch_properties as patch_picture
from core.static_text_blob import patch_properties as patch_text
from core.template_schema import load_template_schema, patch_schema_format


ROOT = Path(__file__).resolve().parents[1] / "templates"


class StaticObjectBlobsTests(unittest.TestCase):
    def geometry(self, kind):
        schema = load_template_schema(kind, root=ROOT)["formats"][0]
        raw = (ROOT / f"{kind}_{schema['id']}.bin").read_bytes()
        return raw, patch_schema_format(raw, schema, 25, 37, 148, 88)

    def test_multiline_text_style_and_annotation_preserve_geometry(self):
        raw, geometry = self.geometry("text")
        data = patch_text(raw, geometry, {"label": "运行总览\n冲压单元", "blob_properties": {
            "italic": True, "underline": True, "blink_ms": 500, "marquee": "向右",
            "color": "#235AAA", "rasterize": True, "annotation": True,
        }})
        self.assertEqual(struct.unpack_from("<4i", data, 0x19B), (25, 37, 172, 124))
        self.assertEqual(data[0xFA] & 3, 3)
        self.assertEqual(data[0x1D8], 0xFF)
        size = data[0x1DD] * 2
        self.assertEqual(data[0x1DE:0x1DE + size].decode("utf-16-le"), "运行总览\r\n冲压单元")
        end = 0x1F4 + size - 14
        self.assertEqual(data[end + 9:end + 12], bytes([35, 90, 170]))
        self.assertEqual(data[end + 14:end + 16], bytes([0x26, 2]))

    def test_text_safety_writes_both_address_records(self):
        raw, geometry = self.geometry("text")
        data = patch_text(raw, geometry, {"label": "测试", "blob_properties": {
            "security_address": "LB-41", "security_condition": "OFF", "user_category": "L",
        }})
        self.assertEqual(data[0xF2:0xF6].decode("utf-16-le"), "41")
        self.assertEqual(data[0x150:0x152], bytes([0x0B, 0x4C]))
        self.assertEqual(data[0x17D], 0x0B)
        self.assertIn(b"\x09\x00Local HMI\x00\x02\x0041\x00\x00", data)

    def test_picture_preserves_both_rectangles_and_replaces_the_asset(self):
        raw, geometry = self.geometry("picture")
        group = b"G" * 16
        asset = _native_picture(group, (b"A" * 16, b"B" * 16))
        data = patch_picture(raw, geometry, {"blob_properties": {
            "image_asset_id": "registered", "frame": 1, "user_category": "A",
        }}, native_picture=asset)
        self.assertEqual(len(data), len(raw) + 34)
        self.assertEqual(data[0x80:0x90], b"A" * 16)
        self.assertEqual(data[0xA2:0xB2], b"B" * 16)
        self.assertEqual(data[0x19A], 1)
        self.assertEqual(data[0x1ED], 0x41)
        self.assertEqual(data[0x299:0x2A9], group)
        self.assertEqual(struct.unpack_from("<4i", data, 0x23E), (25, 37, 172, 124))

    def test_rejects_missing_picture_and_unsupported_fields(self):
        raw, geometry = self.geometry("picture")
        with self.assertRaisesRegex(ValueError, "image_asset_id"):
            patch_picture(raw, geometry, {"blob_properties": {}})
        raw, geometry = self.geometry("text")
        with self.assertRaisesRegex(ValueError, "unknown"):
            patch_text(raw, geometry, {"label": "测试", "blob_properties": {"unknown": True}})
