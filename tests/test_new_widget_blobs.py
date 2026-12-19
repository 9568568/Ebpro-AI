"""Unit tests for function_key, set_word, and ascii blob encoders."""
from __future__ import annotations

import json
from pathlib import Path
import struct
import unittest

from core import ascii_blob, function_key_blob, set_word_blob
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


class TestFunctionKeyBlob(unittest.TestCase):
    def setUp(self):
        self.raw, self.fmt = _load("function_key")

    def _patch(self, widget):
        geom = patch_schema_format(self.raw, self.fmt, widget["x"], widget["y"], widget["width"], widget["height"])
        return function_key_blob.patch_properties(self.raw, geom, widget)

    def test_modes_and_window_no(self):
        for mode, code in function_key_blob.MODES.items():
            out = self._patch({
                "type": "function_key", "x": 100, "y": 80, "width": 140, "height": 60,
                "mode": mode, "description": "换页", "label": "主页",
                "blob_properties": {
                    "window_no": 12,
                    "sound_enabled": True,
                    "confirm_before_operation": True,
                    "security_address": "LB-12",
                    "security_condition": "OFF",
                    "security_action": "grayscale",
                    "user_restriction": "A",
                    "label_size": 24,
                    "label_font": "黑体",
                    "label_color": "#112233",
                    "label_italic": True,
                    "keep_aspect": True,
                },
            })
            self.assertEqual(struct.unpack_from("<4i", out, 0x18), (100, 80, 239, 139))
            # description ("换页", +4 bytes) and security_address ("12", +2 bytes) shift 0x181 by +6
            self.assertEqual(out[0x181 + 6], code)
            self.assertEqual(struct.unpack_from("<H", out, 0x183 + 6)[0], 12)
            self.assertEqual(out[0x157 + 6], 1)
            self.assertEqual(out[0x158 + 6], 0x01 | 0x08 | 0x04)
            self.assertEqual(out[0x159 + 6], 1)
            self.assertEqual(out[0x15A + 6], 1)
            self.assertIn("主页".encode("utf-16-le"), out)
            self.assertIn("黑体".encode("utf-16-le"), out)

    def test_vector_and_picture_exclusivity(self):
        out = self._patch({
            "type": "function_key", "x": 50, "y": 50, "width": 120, "height": 50,
            "blob_properties": {"use_vector": True},
        })
        self.assertEqual(out[0xCB:0xDB], function_key_blob.DEFAULT_VECTOR)
        self.assertEqual(out[0x223:0x233], bytes(16))

        with self.assertRaises(ValueError):
            self._patch({
                "type": "function_key", "x": 50, "y": 50, "width": 120, "height": 50,
                "blob_properties": {"use_vector": True, "use_picture": True},
            })

    def test_keyboard_and_min_press(self):
        out = self._patch({
            "type": "function_key", "x": 50, "y": 50, "width": 120, "height": 50,
            "mode": "键盘输入",
            "blob_properties": {"key_code": "[Esc]", "min_press_ms": 100},
        })
        self.assertEqual(out[0x181], 8)
        self.assertEqual(out[0xFE], 0x1F)
        self.assertEqual(out[0x14F], 0xF7)
        with self.assertRaises(ValueError):
            self._patch({
                "type": "function_key", "x": 50, "y": 50, "width": 120, "height": 50,
                "mode": "弹出窗口", "blob_properties": {"key_code": "[Esc]"},
            })

    def test_validation_rejects_invalid_inputs(self):
        with self.assertRaises(ValueError):
            self._patch({
                "type": "function_key", "x": 50, "y": 50, "width": 120, "height": 50,
                "address": "LB-0", "blob_properties": {},
            })
        with self.assertRaises(ValueError):
            self._patch({
                "type": "function_key", "x": 50, "y": 50, "width": 120, "height": 50,
                "blob_properties": {"send_on_release": True, "confirm_before_operation": True},
            })
        with self.assertRaises(ValueError):
            self._patch({
                "type": "function_key", "x": 50, "y": 50, "width": 120, "height": 50,
                "blob_properties": {"window_no": -1},
            })


class TestSetWordBlob(unittest.TestCase):
    def setUp(self):
        self.raw, self.fmt = _load("set_word")

    def _patch(self, widget):
        geom = patch_schema_format(self.raw, self.fmt, widget["x"], widget["y"], widget["width"], widget["height"])
        return set_word_blob.patch_properties(self.raw, geom, widget)

    def test_write_constant_and_address(self):
        out = self._patch({
            "type": "set_word", "x": 80, "y": 100, "width": 130, "height": 55,
            "address": "RW-45", "mode": "写入常数", "description": "配方号", "label": "配方1",
            "blob_properties": {
                "value": 345,
                "sound_enabled": True,
                "security_address": "LB-12",
                "security_condition": "ON",
                "user_restriction": "Administrator",
                "keep_aspect": True,
            },
        })
        # description "配方号" (+6B), address "45" (+2B), sec_addr "12" (+2B) => +10B shift after 0xF4
        self.assertEqual(out[0xDF + 6], 0x8D)  # RW area code
        self.assertEqual(out[0x102 + 10], 0)
        self.assertEqual(struct.unpack_from("<d", out, 0x181 + 10)[0], 345.0)
        self.assertEqual(out[0x159 + 10], 15)
        self.assertEqual(out[0x15A + 10], 1)
        self.assertIn("配方1".encode("utf-16-le"), out)

    def test_limits_step_and_min_press(self):
        out = self._patch({
            "type": "set_word", "x": 50, "y": 50, "width": 100, "height": 50,
            "mode": "周期循环 (自定范围)",
            "blob_properties": {"value": 2, "max_value": 50, "step_value": 3, "min_press_ms": 200},
        })
        self.assertEqual(out[0x102], 7)
        self.assertEqual(struct.unpack_from("<3d", out, 0x181), (2.0, 50.0, 3.0))
        self.assertEqual(out[0x14F], 0xF8)

        out2 = self._patch({
            "type": "set_word", "x": 50, "y": 50, "width": 100, "height": 50,
            "mode": "递加 (JOG+)",
            "blob_properties": {"dynamic_limit": True},
        })
        self.assertEqual(out2[0x102], 1)
        self.assertEqual(out2[0x171], 1)

    def test_non_button_mode_clears_bitmap_and_rejects_label(self):
        out = self._patch({
            "type": "set_word", "x": 50, "y": 50, "width": 100, "height": 50,
            "address": "LW-10", "mode": "当窗口打开时设置",
            "blob_properties": {"value": 12},
        })
        # LW-10 adds +2 bytes at 0xE2..0xE8
        self.assertEqual(out[0x102 + 2], 10)
        self.assertEqual(out[0x259 + 2:0x269 + 2], bytes(16))

        with self.assertRaises(ValueError):
            self._patch({
                "type": "set_word", "x": 50, "y": 50, "width": 100, "height": 50,
                "mode": "当窗口打开时设置", "label": "不可用", "blob_properties": {},
            })

    def test_signed_formats_and_native_jog_bounds(self):
        widget = {"type": "set_word", "x": 30, "y": 40, "width": 40, "height": 38}
        for kind, mode, code, props, expected in (
            ("16-bit Signed", "递减 (JOG-)", 3, {"value": 1, "min_value": -1123}, (1, -1123)),
            ("32-bit Signed", "递加 (JOG+)", 5, {"value": 2, "max_value": 40000}, (2, 40000)),
            ("32-bit Signed", "当窗口打开时设置", 5, {"value": -40000}, None),
        ):
            with self.subTest(mode=mode):
                result = self._patch({**widget, "mode": mode, "blob_properties": {"data_format": kind, **props}})
                self.assertEqual((result[0xF4], result[0x1B6]), (code, code))
                if expected:
                    self.assertEqual(struct.unpack_from("<2d", result, 0x181), expected)
                else:
                    self.assertEqual(struct.unpack_from("<d", result, 0x181)[0], -40000)
        for props in ({"min_value": -1}, {"data_format": "16-bit Signed", "min_value": -32769},
                      {"min_value": 1, "max_value": 2}, {"data_format": "16-bit Signed", "value": -1}):
            with self.subTest(props=props), self.assertRaises(ValueError):
                self._patch({**widget, "mode": "递减 (JOG-)", "blob_properties": props})


class TestAsciiBlob(unittest.TestCase):
    def setUp(self):
        self.raw, self.fmt = _load("ascii")

    def _patch(self, widget):
        geom = patch_schema_format(self.raw, self.fmt, widget["x"], widget["y"], widget["width"], widget["height"])
        return ascii_blob.patch_properties(self.raw, geom, widget)

    def test_word_count_resizes_native_preview_and_keeps_following_fields(self):
        widget = {"type": "ascii", "x": 80, "y": 76, "width": 470, "height": 64,
                  "blob_properties": {"font_color": "#112233"}}
        self.assertEqual(self._patch(widget), self._patch({
            **widget, "blob_properties": {"font_color": "#112233", "word_count": 1}}))
        for words, expected_x in ((4, 270), (6, 248), (8, 226), (16, 138), (64, 80)):
            with self.subTest(words=words):
                result = self._patch({**widget, "blob_properties": {"font_color": "#112233", "word_count": words}})
                shift = 4 * (words - 1)
                self.assertEqual(len(result), len(self.raw) + shift)
                self.assertEqual(struct.unpack_from("<H", result, 0xF7)[0], words)
                self.assertEqual(result[0x206:0x20E + shift],
                                 b"\xff\xfe\xff" + bytes([words * 2]) + b"A\0" * (words * 2))
                self.assertEqual(struct.unpack_from("<ii", result, 0x217 + shift), (expected_x, 97))
                self.assertEqual(result[0x21F + shift:0x222 + shift], bytes.fromhex("112233"))
        for invalid in (False, 0, -1, 65, "4", 4.0):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "word_count"):
                self._patch({**widget, "blob_properties": {"word_count": invalid}})

    def test_encoding_and_input_flags(self):
        out = self._patch({
            "type": "ascii", "x": 200, "y": 150, "width": 180, "height": 50,
            "address": "LW-200", "description": "批号",
            "blob_properties": {
                "encoding": "Unicode",
                "password": True,
                "byte_swap": True,
                "use_popup_keypad": False,
                "hide_window_controls": True,
                "input_mode": "bit",
                "sound_enabled": True,
                "draw_interior": False,
                "draw_frame": False,
                "use_vector": False,
                "font_family": "黑体",
                "font_size": 24,
                "text_alignment": "left",
                "horizontal_position": "left",
                "vertical_position": "top",
                "keep_aspect": True,
            },
        })
        # description "批号" (+4B), address "200" (+4B) => +8B shift after 0xE8
        self.assertEqual(out[0xCB + 4:0xDB + 4], bytes(16))
        self.assertEqual(out[0xFB + 8], 0x04 | 0x08 | 0x10)
        self.assertEqual(out[0xFE + 8], 0x64)
        self.assertEqual(out[0x100 + 8], 0x35 | 0x02)
        self.assertEqual(out[0x101 + 8], 0x82)
        self.assertEqual(out[0x152 + 8], 1)
        self.assertEqual(out[0x153 + 8], 0)
        self.assertEqual(out[0x154 + 8], 0)
        self.assertEqual(out[0x1D7 + 8], 0x20)
        self.assertIn("黑体".encode("utf-16-le"), out)

    def test_input_sequence_keypad_and_color(self):
        out = self._patch({
            "type": "ascii", "x": 100, "y": 100, "width": 160, "height": 40,
            "blob_properties": {
                "input_sequence_enabled": True,
                "keypad_window": 61,
                "font_color": "#112233",
            },
        })
        self.assertEqual(out[0xFC], 0x03)
        self.assertEqual(struct.unpack_from("<H", out, 0x102)[0], 61)
        self.assertEqual(out[0x21F:0x222], bytes.fromhex("112233"))

    def test_readonly_mode_and_validation(self):
        out = self._patch({
            "type": "ascii", "x": 100, "y": 100, "width": 160, "height": 40,
            "address": "LW-10",
            "blob_properties": {"input_enabled": False},
        })
        self.assertEqual(out[0x78], 0x20)
        # LW-10 shifts offsets after 0xE8 by +2
        self.assertEqual(out[0x150 + 2], 0x02)
        self.assertEqual(out[0x151 + 2], 0x40)
        self.assertEqual(out[0x1A8 + 2], 0x20)

        with self.assertRaises(ValueError):
            self._patch({
                "type": "ascii", "x": 100, "y": 100, "width": 160, "height": 40,
                "blob_properties": {"input_enabled": False, "use_popup_keypad": False},
            })


class TestNewTemplatesRegistered(unittest.TestCase):
    def test_all_nine_templates_listed(self):
        templates = EBProExecutor.list_available_templates()
        for name in ("function_key", "set_word", "ascii"):
            self.assertIn(name, templates)


if __name__ == "__main__":
    unittest.main()
