from pathlib import Path
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from core.ebpro_executor import EBProExecutor
from core.template_schema import load_template_schema, patch_schema_format
from core.word_lamp_blob import patch_properties
from server.api_mcp_server import create_app


class WordLampBlobTests(unittest.TestCase):
    raw = (Path(__file__).resolve().parents[1] / "templates" / "word_lamp_50280.bin").read_bytes()

    def encode(self, props, **widget):
        return patch_properties(self.raw, self.raw, {**widget, "blob_properties": props})

    def test_native_geometry_uses_both_inclusive_rectangles(self):
        schema = load_template_schema("word_lamp")["formats"][0]
        geometry = patch_schema_format(self.raw, schema, 25, 30, 148, 88)
        for offset in (0x18, 0x1BF):
            self.assertEqual(struct.unpack_from("<4i", geometry, offset), (25, 30, 172, 117))

    def test_state_slots_support_both_limits(self):
        one = self.encode({"state_count": 1}, description="WLP01")
        self.assertEqual(len(one), len(self.raw) - 36)
        self.assertEqual(struct.unpack_from("<H", one, 0x19D)[0], 1)
        expanded = self.encode({"state_count": 256}, description="WLP01")
        self.assertEqual(len(expanded), len(self.raw) + 254 * 222)
        self.assertEqual(struct.unpack_from("<H", expanded, 0x10E)[0], 256)
        self.assertEqual(struct.unpack_from("<I", expanded, 0x145F + 30 * 254)[0], 256 * 24)

    def test_later_state_can_have_its_own_label(self):
        with patch("core.word_lamp_blob._windows_font_extent", return_value=(40, 20)):
            result = self.encode({"state_count": 7, "label_state_6": "维护", "label_size_6": 24,
                                  "label_color_6": "#235AAA", "label_vertical_6": "下"})
        self.assertIn("维护".encode("utf-16-le"), result)
        self.assertIn(bytes.fromhex("235aaa"), result)

    def test_raster_and_marquee_preserve_other_label_flags(self):
        result = self.encode({"label_raster": True, "label_marquee_0": "向下",
                              "label_italic_0": True, "label_blink_ms_0": 500}, description="WLP01")
        self.assertEqual(result[0x104] & 0x03, 0x03)
        self.assertEqual(result[0x218:0x21A], b"\x22\x04")

    def test_picture_reference_and_safety_condition_are_independent(self):
        result = self.encode({"security_address": "LB-41", "security_condition": "OFF",
                              "vector_preset": "system_frame_3"}, description="WLP01")
        self.assertEqual(result[0xD5:0xE5].hex(), "b3802dbc3dcf59028504e6f4d9c28f21")
        self.assertEqual(result[0xFC:0x100].decode("utf-16-le"), "41")
        self.assertEqual(result[0x164] & 0x09, 0x09)

    def test_bitmap_preset_and_explicit_first_state_color(self):
        result = self.encode({"bitmap_preset": "system_lamp_standard_0", "bitmap_color": "#1F438F"},
                             description="WLP01")
        self.assertEqual(result[0x117:0x11B].hex(), "011f438f")
        self.assertEqual(result[0x238:0x248].hex(), "bec3380bb1d659caa8dd2cd47e9c29c7")

    def test_bit_address_and_period_use_mode_specific_fields(self):
        bit = self.encode({}, description="WLP01", mode="位组合", address="LB-37")
        self.assertEqual(bit[0xEA], 0)
        self.assertEqual(bit[0xF6:0xFA].decode("utf-16-le"), "37")
        period = self.encode({"period_ms": 7300}, description="WLP01", mode="周期转换状态")
        self.assertEqual(period[0x193], 73)

    def test_four_bit_addresses_allow_different_record_lengths(self):
        result = self.encode({"state_count": 16, "bit_address_1": "LB-82",
                              "bit_address_2": "LB-833", "bit_address_3": "LB-84"},
                             description="WLP01", mode="位组合", address="LB-9")
        start = 0x19B + 14 * 6
        for offset, value in ((24, "82"), (63, "833"), (104, "84")):
            encoded = value.encode("utf-16-le")
            self.assertEqual(result[start + offset + 4:start + offset + 4 + len(encoded)], encoded)

    def test_rejects_unverified_properties_and_incompatible_modes(self):
        cases = [({"unknown": True}, {}), ({"state_count": 17}, {"mode": "位组合"}),
                 ({"label_state_2": "超出"}, {}), ({"period_ms": 750}, {"mode": "周期转换状态"}),
                 ({}, {"mode": "数据", "address": "LB-0"}), ({"period_ms": 700}, {})]
        for properties, widget in cases:
            with self.subTest(properties=properties, widget=widget), self.assertRaises(ValueError):
                self.encode(properties, **widget)

    def test_word_lamp_is_advertised_by_template_name_and_uses_blob_by_default(self):
        executor = SimpleNamespace(list_available_templates=lambda: ["word_lamp"],
                                   check_ebpro_running=lambda: False, is_busy=False,
                                   paste_index=0, base_x=20, base_y=20)
        with TestClient(create_app(executor, "word-lamp-test")) as client:
            response = client.get("/api/status", headers={"X-API-Key": "word-lamp-test"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("word_lamp", response.json()["blob_capabilities"])
        widget = EBProExecutor._validate_widget({"type": "word_lamp", "x": 0, "y": 0, "width": 72, "height": 72})
        self.assertEqual(widget["blob_properties"], {})
