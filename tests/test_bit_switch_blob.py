from pathlib import Path
import unittest

from core.bit_switch_blob import capabilities, patch_properties
from core.numeric_blob import FONT_SIZES


class SetBitBlobTests(unittest.TestCase):
    raw = (Path(__file__).resolve().parents[1] / "templates" / "bit_switch_50300.bin").read_bytes()

    def test_label_size_matches_native_size_list(self):
        self.assertEqual(capabilities()["blob_properties"]["label_size"], list(FONT_SIZES))
        for size in FONT_SIZES:
            with self.subTest(size=size):
                result = patch_properties(self.raw, self.raw, {"blob_properties": {"label_size": size}})
                self.assertEqual(result[0x1F1], size)
        for invalid in (True, 4, 37, 256, "20"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "label_size"):
                patch_properties(self.raw, self.raw, {"blob_properties": {"label_size": invalid}})

    def test_sampled_mode_flags_and_variable_length_text(self):
        result = patch_properties(self.raw, self.raw, {
            "address": "LB-137", "description": "样本", "mode": "切换开关",
            "blob_properties": {"send_on_release": True, "keep_aspect": True},
        })
        self.assertEqual(result[0x79:0x81], b"\xff\xfe\xff\x02" + "样本".encode("utf-16le"))
        self.assertEqual(result[0xE6:0xF0], b"\xff\xfe\xff\x03" + "137".encode("utf-16le"))
        self.assertEqual(result[0x102 + 8], 2)
        self.assertEqual(result[0x14E + 8], 1)
        self.assertEqual(result[0x1B6 + 8] & 0x20, 0x20)

    def test_image_reference_and_unsupported_properties(self):
        ref = bytes(range(16))
        result = patch_properties(self.raw, self.raw, {"blob_properties": {"image_asset_id": "registered"}},
                                  bitmap_reference=ref)
        self.assertEqual(result[0x21D:0x22D], ref)
        self.assertEqual(result[0xCB:0xDB], bytes(16))
        with self.assertRaisesRegex(ValueError, "尚无 Blob"):
            patch_properties(self.raw, self.raw, {"blob_properties": {"unknown": True}})

    def test_combines_label_and_two_variable_length_addresses(self):
        result = patch_properties(self.raw, self.raw, {
            "address": "LB-11", "width": 148, "height": 88, "label": "启动",
            "blob_properties": {
                "security_address": "LB-137", "label_size": 24, "confirm_before_operation": True,
                "sound_enabled": True, "security_condition": "OFF", "min_press_ms": 200,
                "label_state_1": "运行",
            },
        })
        self.assertEqual(result[0xE2:0xEE + 12], bytes.fromhex(
            "ff fe ff 02 31 00 31 00 ff fe ff 01 30 00 ff fe ff 03 31 00 33 00 37 00"))
        self.assertEqual(result[0x157 + 6:0x15B + 6], b"\x01\x09\x00\x01")
        self.assertEqual(result[0x14F + 6], 0xF8)
        self.assertEqual(result[0x1E5 + 6:0x1ED + 6],
                         b"\xff\xfe\xff\x02" + "启动".encode("utf-16le"))
        self.assertEqual(result[0x1F1 + 10], 24)
        self.assertEqual(result[0x201 + 10:0x209 + 10],
                         b"\xff\xfe\xff\x02" + "运行".encode("utf-16le"))

    def test_rejects_conflicting_choices(self):
        cases = [
            ({"security_address": "LB-10", "security_enabled": False}, "不能关闭安全"),
            ({"use_vector": True, "image_asset_id": "registered"}, "只能选一项"),
            ({"security_address": "LW-10"}, "仅支持 Local HMI"),
            ({"send_on_release": True, "confirm_before_operation": True}, "互斥"),
        ]
        for values, message in cases:
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, message):
                patch_properties(self.raw, self.raw, {"blob_properties": values})

    def test_advanced_mode_makes_a_non_graphical_action(self):
        widget = {"mode": "当背光灯关闭时设 OFF", "blob_properties": {}}
        result = patch_properties(self.raw, self.raw, widget)
        self.assertEqual(result[0x102], 12)
        self.assertEqual(result[0x21D:0x22D], bytes(16))
        with self.assertRaisesRegex(ValueError, "高级开关类型"):
            patch_properties(self.raw, self.raw, {**widget, "blob_properties": {"use_picture": True}})

    def test_sampled_security_and_label_styles(self):
        result = patch_properties(self.raw, self.raw, {"blob_properties": {
            "security_action": "grayscale", "security_condition": "OFF",
            "user_restriction": "Administrator", "label_color": "#1152b5",
            "label_color_state_1": "#C7396F", "label_text_align": "right",
            "label_text_align_state_1": "left",
            "label_horizontal_position": "left", "label_vertical_position": "bottom",
        }})
        self.assertEqual(result[0x158:0x15A], b"\x0d\x0f")
        self.assertEqual(result[0x1FA:0x1FD], bytes((17, 82, 181)))
        self.assertEqual(result[0x216:0x219], bytes((199, 57, 111)))
        self.assertEqual((result[0x1FE], result[0x24B], result[0x311]), (2, 0, 8))
        self.assertEqual(result[0x21A], 0)
        self.assertEqual(result[0xFA] & 1, 1)

    def test_rejects_invalid_security_and_label_styles(self):
        for name, value in (("label_color", "red"), ("label_text_align", "top"),
                            ("security_action", "disable"), ("user_restriction", 12)):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                patch_properties(self.raw, self.raw, {"blob_properties": {name: value}})

    def test_sampled_macro_binding_and_trigger(self):
        result = patch_properties(self.raw, self.raw, {"blob_properties": {
            "macro_id": 2, "macro_trigger": "both",
        }})
        self.assertEqual(result[0xFC], 2)
        self.assertEqual(result[0x183] & 1, 1)
        self.assertEqual(result[0x185:0x187], b"\x02\x00")
        for properties in ({"macro_id": True}, {"macro_id": 65535}, {"macro_trigger": "on_to_off"}):
            with self.subTest(properties=properties), self.assertRaisesRegex(ValueError, "macro_id"):
                patch_properties(self.raw, self.raw, {"blob_properties": properties})

    def test_local_bit_areas_and_cycle_interval_can_be_combined(self):
        result = patch_properties(self.raw, self.raw, {
            "address": "LW_Bit-1203",
            "mode": "周期切换开关",
            "blob_properties": {
                "cycle_interval_ms": 12300,
                "security_address": "RW_A_Bit-4207",
                "security_condition": "OFF",
            },
        })
        self.assertEqual((result[0xDF], result[0xE1]), (0x8F, 0x90))
        self.assertEqual(result[0xE2:0xEE], b"\xff\xfe\xff\x04" + "1203".encode("utf-16-le"))
        self.assertEqual(result[0xF4:0x100], b"\xff\xfe\xff\x04" + "4207".encode("utf-16-le"))
        self.assertEqual(result[0xFE + 12], 123)
        self.assertEqual(result[0x158 + 12] & 0x09, 0x09)

    def test_cycle_interval_requires_periodic_mode_and_native_step(self):
        cases = [("切换开关", 100), ("周期切换开关", 155),
                 ("周期切换开关", 25600), ("周期切换开关", True)]
        for mode, duration in cases:
            with self.subTest(mode=mode, duration=duration), self.assertRaisesRegex(ValueError, "cycle_interval_ms"):
                patch_properties(self.raw, self.raw, {
                    "mode": mode, "blob_properties": {"cycle_interval_ms": duration},
                })


if __name__ == "__main__":
    unittest.main()
