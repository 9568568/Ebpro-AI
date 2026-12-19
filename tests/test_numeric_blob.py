from pathlib import Path
import struct
import unittest
from unittest.mock import patch

from core.ebpro_executor import EBProExecutor
from core.numeric_blob import _windows_font_extent, patch_properties
from core.template_schema import load_template_schema, patch_schema_format
from server.api_mcp_server import WidgetItem


class NumericBlobTests(unittest.TestCase):
    raw = (Path(__file__).resolve().parents[1] / "templates" / "numeric_50300.bin").read_bytes()

    def test_defaults_preserve_original_sample(self):
        self.assertEqual(patch_properties(self.raw, self.raw, {"blob_properties": {}}), self.raw)
        widget = EBProExecutor._validate_widget({
            "type": "numeric", "address": "LW-206", "x": 1, "y": 1, "width": 80, "height": 40,
        })
        self.assertEqual(widget["blob_properties"], {})

    def test_ranges_and_position_use_calibrated_layout(self):
        schema = load_template_schema("numeric")["formats"][0]
        geo = patch_schema_format(self.raw, schema, 50, 100, 148, 88)
        result = patch_properties(self.raw, geo, {"blob_properties": {
            "device_min": 25, "device_max": 7000, "data_format": "32-bit Signed", "password": True,
        }})
        for offset in (0x18, 0x25D):
            self.assertEqual(struct.unpack_from("<4i", result, offset), (50, 100, 197, 187))
        self.assertEqual(struct.unpack_from("<2d", result, 0x18F), (25, 7000))
        self.assertEqual((result[0xF7], result[0x18B]), (2, 9))
        self.assertEqual(result[0x2A0:0x2A8].decode("utf-16-le"), "****")

    def test_fixed_point_and_float_limits_with_partial_ranges(self):
        def limits(fmt, digits, places, **bounds):
            props = dict(data_format=fmt, integer_digits=digits, decimal_places=places, **bounds)
            encoded = patch_properties(self.raw, self.raw, {"blob_properties": props})
            return struct.unpack_from("<2d", encoded, 0x18F)

        self.assertEqual(limits("32-bit Unsigned", 2, 2), (0, 99))
        self.assertEqual(limits("32-bit Unsigned", 2, 2, device_max=1234), (0, 1234))
        self.assertEqual(limits("32-bit Unsigned", 2, 2, device_min=1200), (1200, 9999))
        self.assertEqual(limits("32-bit Unsigned", 8, 2, device_min=1), (1, 0xFFFFFFFF))
        self.assertEqual(limits("32-bit Float", 1, 1, device_max=9.5), (0, 9.5))
        self.assertEqual(limits("32-bit Float", 2, 2, device_max=-0.01), (-99.99, -0.01))
        self.assertEqual(limits("16-bit Signed", 6, 0, device_max=-10), (-32768, -10))
        for digits, places, maximum in ((2, 2, 10000), (8, 2, 0x100000000), (2, 2, 1234.5)):
            with self.subTest(maximum=maximum), self.assertRaises(ValueError):
                limits("32-bit Unsigned", digits, places, device_max=maximum)

    def test_rejects_invalid_geometry_dependent_options_and_range(self):
        for props in ({"device_min": 7000, "device_max": 25}, {"digits": 7}):
            with self.subTest(props=props), self.assertRaises(ValueError):
                patch_properties(self.raw, self.raw, {"blob_properties": props})

    def test_distinct_read_write_and_safety_addresses(self):
        result = patch_properties(self.raw, self.raw, {
            "address": "LW-206", "blob_properties": {
                "write_address": "LW-314", "security_address": "LB-41", "security_condition": "OFF",
            },
        })
        self.assertEqual(result[0xE6:0xEC].decode("utf-16-le"), "206")
        self.assertEqual(result[0xF6:0xFA].decode("utf-16-le"), "41")
        self.assertEqual(result[0x304:0x30A].decode("utf-16-le"), "314")
        self.assertEqual(result[0xFB + 6] & 0x20, 0x20)
        self.assertEqual(result[0x150 + 6] & 0x09, 0x09)

    def test_word_comparison_includes_the_native_unsigned_record(self):
        result = patch_properties(self.raw, self.raw, {"blob_properties": {
            "security_address": "LW-64", "security_condition": ">", "security_value": 27,
        }})
        self.assertEqual(result[0xE1], 8)
        self.assertEqual(result[0xF2:0xF6].decode("utf-16-le"), "64")
        self.assertIn(b"Local HMI\x08\x02\x0064", result)
        self.assertIn(struct.pack("<B2d", 1, 27, 0.1), result)

    def test_word_tolerance_only_applies_to_equality_comparisons(self):
        properties = {"security_address": "LW-64", "security_condition": "==",
                      "security_value": 27, "security_tolerance": 0.375}
        result = patch_properties(self.raw, self.raw, {"blob_properties": properties})
        self.assertIn(struct.pack("<B2d", 2, 27, 0.375), result)
        for value in (-1, float("inf"), True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                patch_properties(self.raw, self.raw, {"blob_properties": {**properties, "security_tolerance": value}})
        with self.assertRaises(ValueError):
            patch_properties(self.raw, self.raw, {"blob_properties": {**properties, "security_condition": ">"}})

    def test_word_compare_format_controls_the_native_type_and_threshold_range(self):
        base = {"security_address": "LW-64", "security_condition": "==", "security_tolerance": 0.375}
        for name, code, value in (("16-bit Signed", 3, -17), ("32-bit Float", 6, 27.5), ("64-bit Double", 10, 0.25)):
            with self.subTest(name=name):
                result = patch_properties(self.raw, self.raw, {"blob_properties": {
                    **base, "security_data_format": name, "security_value": value,
                }})
                self.assertIn(struct.pack("<2B2d", code, 2, value, 0.375), result)
        with self.assertRaises(ValueError):
            patch_properties(self.raw, self.raw, {"blob_properties": {
                **base, "security_data_format": "64-bit Unsigned", "security_value": 1 << 53,
            }})

    def test_confirmation_category_and_alignment_with_word_comparison(self):
        result = patch_properties(self.raw, self.raw, {"blob_properties": {
            "confirm_before_operation": True, "user_category": "A", "text_alignment": "right",
            "security_address": "LW-64", "security_condition": ">", "security_value": 27,
        }})
        address_shift = 2
        self.assertEqual(result[0x14F + address_shift] & 1, 1)
        self.assertEqual(result[0x151 + address_shift] & 1, 1)
        self.assertEqual(result[0x238 + address_shift:0x23A + address_shift], b"\x04\x02")
        self.assertIn(struct.pack("<B2dI", 1, 27, 0.1, 10), result)
        self.assertEqual(result[0x2C3 + len(result) - len(self.raw)], 2)
        self.assertIn(b"Local HMI\x08\x02\x0064", result)

    def test_native_preview_matches_verified_display_formats(self):
        for props, preview, position in (
            ({"integer_digits": 5}, "#####", (848, 274)),
            ({"decimal_places": 2}, "####.##", (839, 274)),
            ({"font_size": 24}, "####", (842, 268)),
            ({"font_family": "黑体"}, "####", (856, 276)),
        ):
            with self.subTest(props=props):
                result = patch_properties(self.raw, self.raw, {"blob_properties": props})
                self.assertIn(preview.encode("utf-16-le"), result)
                self.assertIn(struct.pack("<2i", *position), result)
        for props in (
            {"integer_digits": 5, "data_format": "32-bit Hex"},
            {"integer_digits": 9},
            {"decimal_places": 5},
            {"integer_digits": True},
            {"font_size": 37},
            {"password": True, "integer_digits": 5},
        ):
            with self.subTest(props=props), self.assertRaises(ValueError):
                patch_properties(self.raw, self.raw, {"blob_properties": props})

    def test_extended_decimal_displays_use_measured_arial_anchor(self):
        for fmt, code, digits, decimals, preview in (
            ("16-bit Unsigned", 6, 1, 0, "#"),
            ("16-bit Unsigned", 6, 8, 4, "########.####"),
            ("32-bit Unsigned", 8, 6, 0, "######"),
            ("32-bit Signed", 9, 6, 3, "######.###"),
            ("32-bit Float", 10, 1, 2, "#.##"),
        ):
            with self.subTest(format=fmt, digits=digits, decimals=decimals):
                result = patch_properties(self.raw, self.raw, {"blob_properties": {
                    "data_format": fmt, "integer_digits": digits, "decimal_places": decimals,
                }})
                self.assertEqual(result[0x18B:0x18F], bytes((code, 0, digits, decimals)))
                self.assertEqual(result[0x29F], len(preview))
                self.assertEqual(result[0x2A0:0x2A0 + 2 * len(preview)].decode("utf-16-le"), preview)
                width, height = _windows_font_extent("Arial", 16, preview)
                x, y, right, bottom = struct.unpack_from("<4i", self.raw, 0x18)
                expected = x + max(0, right - x + 1 - width) // 2, y + max(0, bottom - y + 1 - height) // 2
                self.assertEqual(struct.unpack_from("<2i", result, 0x2B7 + 2 * (len(preview) - 4)), expected)

    def test_extended_font_uses_one_native_size_byte_and_calculated_anchor(self):
        schema = load_template_schema("numeric")["formats"][0]
        geo = patch_schema_format(self.raw, schema, 30, 30, 1001, 451)
        with patch("core.numeric_blob._windows_font_extent", return_value=(345, 175)) as extent:
            result = patch_properties(self.raw, geo, {"blob_properties": {"font_size": 116}})
        extent.assert_called_once_with("Arial", 116, "####")
        self.assertEqual(result[0x2B6], 116)
        self.assertEqual(struct.unpack_from("<2i", result, 0x2B7), (358, 168))

    def test_extended_font_measures_each_format_using_its_preview_glyphs(self):
        for props, glyphs in (
            ({"data_format": "32-bit Hex"}, "FFFF"),
            ({"password": True}, "****"),
            ({"custom_format": "**** rpm"}, "#### rpm"),
            ({"integer_digits": 5, "decimal_places": 2}, "#####.##"),
        ):
            with self.subTest(props=props), patch("core.numeric_blob._windows_font_extent", return_value=(100, 40)) as extent:
                patch_properties(self.raw, self.raw, {"blob_properties": {**props, "font_size": 32}})
                extent.assert_called_once_with("Arial", 32, glyphs)

    def test_native_hex_and_binary_use_different_preview_strings(self):
        for name, fmt, preview, x in (
            ("32-bit Hex", 3, "FFFF", 852), ("32-bit Binary", 5, "1111", 854),
        ):
            with self.subTest(name=name):
                result = patch_properties(self.raw, self.raw, {"blob_properties": {"data_format": name}})
                self.assertEqual((result[0xF7], result[0x18B]), (2, fmt))
                self.assertEqual(result[0x2A0:0x2A8].decode("utf-16-le"), preview)
                self.assertEqual(struct.unpack_from("<i", result, 0x2B7)[0], x)

    def test_bit_input_uses_a_separate_trigger_address(self):
        result = patch_properties(self.raw, self.raw, {"blob_properties": {
            "input_mode": "bit", "input_trigger_address": "LB-46",
        }})
        self.assertEqual(result[0xFB] & 8, 8)
        self.assertEqual(result[0x1F4:0x1FC], b"\xff\xfe\xff\x024\x006\x00")
        for props in ({"input_mode": "bit"}, {"input_trigger_address": "LB-46"}):
            with self.subTest(props=props), self.assertRaises(ValueError):
                patch_properties(self.raw, self.raw, {"blob_properties": props})

    def test_warning_blinks_are_independent(self):
        for field, expected in (("warning_blink_low", b"\x01\x00"), ("warning_blink_high", b"\x00\x01")):
            with self.subTest(field=field):
                result = patch_properties(self.raw, self.raw, {
                    "blob_properties": {"warning_colors": True, field: True},
                })
                self.assertEqual(result[0x158] & 1, 0)
                self.assertEqual(result[0x1C0:0x1C2], expected)
        with self.assertRaises(ValueError):
            patch_properties(self.raw, self.raw, {"blob_properties": {"warning_blink_low": True}})

    def test_scaling_ranges_do_not_overwrite_device_ranges(self):
        result = patch_properties(self.raw, self.raw, {"blob_properties": {
            "scaling_mode": "interpolation", "scale_min": 10, "scale_max": 900,
            "device_min": 25, "device_max": 7000,
        }})
        self.assertEqual(result[0x18C], 1)
        self.assertEqual(struct.unpack_from("<4d", result, 0x18F), (25, 7000, 10, 900))
        for props in ({"scale_min": 10}, {"scaling_mode": "interpolation", "scale_min": 900, "scale_max": 10}):
            with self.subTest(props=props), self.assertRaises(ValueError):
                patch_properties(self.raw, self.raw, {"blob_properties": props})

    def test_custom_display_format_uses_the_native_counted_pattern(self):
        result = patch_properties(self.raw, self.raw, {"blob_properties": {"custom_format": "**.**"}})
        self.assertEqual(result[0x238:0x245], b"\x01\x00\x00\x02\x00\x00\x05\x00**.**")
        self.assertEqual(struct.unpack_from("<i", result, 0x2B7 + 13)[0], 851)
        for props in ({"custom_format": "***"}, {"custom_format": "****", "confirm_before_operation": True}):
            with self.subTest(props=props), self.assertRaises(ValueError):
                patch_properties(self.raw, self.raw, {"blob_properties": props})
        omitted = patch_properties(self.raw, self.raw, {"blob_properties": {
            "custom_format": "***", "custom_omitted_digits": 1,
        }})
        self.assertEqual(omitted[0x238:0x243], b"\x01\x00\x01\x02\x00\x00\x03\x00***")

    def test_dynamic_limits_keep_the_following_variable_records_intact(self):
        result = patch_properties(self.raw, self.raw, {"blob_properties": {
            "dynamic_limit_address": "LW-300", "input_mode": "bit", "input_trigger_address": "LB-46",
            "custom_format": "**.**",
        }})
        self.assertEqual(result[0xFD] & 1, 0)
        self.assertEqual(result[0x1B0:0x1BA], b"\xff\xfe\xff\x033\x000\x000\x00")
        self.assertEqual(result[0x1F8:0x200], b"\xff\xfe\xff\x024\x006\x00")
        self.assertIn(b"\x05\x00**.**", result)
        for props in (
            {"dynamic_limit_address": "LB-300"},
            {"dynamic_limit_address": "LW-300", "device_min": 0},
        ):
            with self.subTest(props=props), self.assertRaises(ValueError):
                patch_properties(self.raw, self.raw, {"blob_properties": props})

    def test_touch_input_sequence_keeps_each_native_field_separate(self):
        result = patch_properties(self.raw, self.raw, {"blob_properties": {
            "input_sequence_enabled": True, "input_order": 3, "input_group": True, "stop_after_input": True,
        }})
        self.assertEqual(result[0xFC] & 2, 2)
        self.assertEqual(result[0xF9], 3)
        self.assertEqual(result[0xF5] & 1, 1)
        self.assertEqual(result[0x29B] & 0xF0, 0xF0)
        for props in ({"input_order": 3}, {"input_sequence_enabled": True, "input_mode": "bit"}):
            with self.subTest(props=props), self.assertRaises(ValueError):
                patch_properties(self.raw, self.raw, {"blob_properties": props})

    def test_read_only_numeric_uses_the_native_display_body(self):
        result = patch_properties(self.raw, self.raw, {"blob_properties": {"input_enabled": False}})
        self.assertEqual(len(result), 951)
        self.assertEqual((result[0x78], result[0x23E], result[0x243]), (0x1E, 0x1E, 1))
        self.assertEqual(result[0x2C4:], self.raw[0x32C:])
        with self.assertRaises(ValueError):
            patch_properties(self.raw, self.raw, {
                "blob_properties": {"input_enabled": False, "write_address": "LW-314"},
            })

    def test_both_write_actions_use_independent_bit_addresses(self):
        result = patch_properties(self.raw, self.raw, {"blob_properties": {
            "write_bit_address": "LB-53", "write_bit_state": "ON", "write_bit_timing": "after",
            "secondary_bit_address": "LB-57", "secondary_bit_state": "OFF",
            "input_sequence_enabled": True, "write_address": "LW-314",
        }})
        self.assertEqual(result[0xE8:0xF0], b"\xff\xfe\xff\x025\x003\x00")
        self.assertEqual((result[0xFB + 2], result[0xFC + 2]), (0x23, 2))
        self.assertEqual((result[0x16D + 2], result[0x171 + 2]), (1, 0))
        self.assertEqual(result[0x2C6 + 2:0x2CE + 2], b"\xff\xfe\xff\x025\x007\x00")

    def test_dynamic_scaling_has_its_own_address_record(self):
        result = patch_properties(self.raw, self.raw, {"blob_properties": {
            "scaling_mode": "interpolation", "dynamic_scale_address": "LW-321",
            "dynamic_limit_address": "LW-300",
        }})
        self.assertEqual((result[0x18C], result[0x204 + 4]), (1, 1))
        self.assertEqual(result[0x220:0x22A], b"\xff\xfe\xff\x033\x002\x001\x00")
        with self.assertRaises(ValueError):
            patch_properties(self.raw, self.raw, {"blob_properties": {"dynamic_scale_address": "LW-321"}})

    def test_keypad_and_security_action_leave_other_flags_intact(self):
        result = patch_properties(self.raw, self.raw, {"blob_properties": {
            "keypad_window": 57, "security_address": "LB-41",
            "security_condition": "OFF", "security_action": "grayscale",
        }})
        self.assertEqual(result[0x102 + 2], 57)
        self.assertEqual(result[0x150 + 2] & 0x0F, 0x0D)
        for props in ({"security_action": "grayscale"}, {"keypad_window": 57, "use_popup_keypad": False}):
            with self.subTest(props=props), self.assertRaises(ValueError):
                patch_properties(self.raw, self.raw, {"blob_properties": props})

    def test_combined_digits_and_signed_lower_limit(self):
        schema = load_template_schema("numeric")["formats"][0]
        geo = patch_schema_format(self.raw, schema, 170, 165, 148, 88)
        combined = patch_properties(self.raw, geo, {"blob_properties": {"integer_digits": 5, "decimal_places": 2}})
        self.assertEqual(combined[0x18D:0x18F], b"\x05\x02")
        self.assertIn("#####.##".encode("utf-16-le"), combined)
        self.assertEqual(struct.unpack_from("<2i", combined, 0x2B7 + 8), (198, 196))
        signed = patch_properties(self.raw, self.raw, {"blob_properties": {
            "data_format": "32-bit Signed", "device_min": -100,
        }})
        self.assertEqual(struct.unpack_from("<d", signed, 0x18F)[0], -100)

    def test_turning_off_vector_only_clears_its_reference(self):
        result = patch_properties(self.raw, self.raw, {"blob_properties": {"use_vector": False}})
        self.assertEqual(result[:0xCB], self.raw[:0xCB])
        self.assertEqual(result[0xCB:0xDB], bytes(16))
        self.assertEqual(result[0xDB:], self.raw[0xDB:])

    def test_stock_vector_presets_replace_only_the_native_reference(self):
        for preset, reference in (
            ("system_frame_0", "e24f0ea5355f58ebac5eaed0817d45f3"),
            ("system_frame_3", "b3802dbc3dcf59028504e6f4d9c28f21"),
        ):
            with self.subTest(preset=preset):
                result = patch_properties(self.raw, self.raw, {"blob_properties": {"vector_preset": preset}})
                self.assertEqual(result, self.raw[:0xCB] + bytes.fromhex(reference) + self.raw[0xDB:])
        with self.assertRaises(ValueError):
            patch_properties(self.raw, self.raw, {
                "blob_properties": {"vector_preset": "system_frame_3", "use_vector": False},
            })

    def test_warning_color_channels_are_encoded_in_native_rgb_order(self):
        result = patch_properties(self.raw, self.raw, {"blob_properties": {
            "warning_colors": True, "warning_color_low": "#235aaa", "warning_color_high": "#cd2b81",
            "warning_blink_high": True,
        }})
        self.assertEqual(result[0x155:0x159], b"\x23\x5a\xaa\x00")
        self.assertEqual(result[0x1C0:0x1C6], b"\x00\x01\x00\xcd\x2b\x81")
        with self.assertRaises(ValueError):
            patch_properties(self.raw, self.raw, {
                "blob_properties": {"warning_colors": True, "warning_color_high": "red"},
            })

    def test_fractional_limits_pass_the_http_mcp_model_and_encode_as_doubles(self):
        payload = WidgetItem(type="numeric", x=0, y=0, width=148, height=88, blob_properties={
            "data_format": "32-bit Float", "device_min": 0.25, "device_max": 700.5,
            "scaling_mode": "interpolation", "scale_min": 0.5,
        }).model_dump()
        self.assertIs(type(payload["blob_properties"]["device_min"]), float)
        result = patch_properties(self.raw, self.raw, payload)
        self.assertEqual(struct.unpack_from("<4d", result, 0x18F), (0.25, 700.5, 0.5, 9999))
        for value in (0.25, True, float("nan")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                patch_properties(self.raw, self.raw, {"blob_properties": {"device_min": value}})

    def test_verified_local_word_areas_have_separate_area_and_address_fields(self):
        for area, code in (("RW", 0x8D), ("RW_A", 0x8E), ("RWI", 0x79), ("EM2", 0x0B), ("EM15", 0x18)):
            with self.subTest(area=area):
                result = patch_properties(self.raw, self.raw, {"address": f"{area}-120", "blob_properties": {}})
                self.assertEqual(result[0xDF], code)
                self.assertEqual(result[0xE2:0xEC], b"\xff\xfe\xff\x031\x002\x000\x00")
        with self.assertRaises(ValueError):
            patch_properties(self.raw, self.raw, {"address": "EM16-120", "blob_properties": {}})
        separate = patch_properties(self.raw, self.raw, {"address": "EM15-120", "blob_properties": {
            "write_address": "RW_A-21",
        }})
        self.assertEqual(separate[0xDF], 0x18)
        self.assertEqual(separate[0x30D + 6], 0x8E)
