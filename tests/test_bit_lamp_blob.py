"""Exercise the production blob writer against the recorded template."""
from pathlib import Path
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core.bit_lamp_blob import IMAGES, patch_properties
from core.ebpro_executor import EBProExecutor
from core.template_schema import load_template_schema, patch_schema_format
from server.api_mcp_server import WidgetItem


ROOT = Path(__file__).resolve().parents[1] / "templates"


def record(value):
    data = value.encode("utf-16-le")
    return b"\xff\xfe\xff" + bytes([len(data) // 2]) + data


class BitLampBlobTests(unittest.TestCase):
    def setUp(self):
        self.base = (ROOT / "bit_lamp_50300.bin").read_bytes()
        self.widget = dict(type="bit_lamp", x=100, y=80, width=120, height=60)

    def test_mcp_fields_pass_to_production_writer_and_move_later_fields(self):
        item = WidgetItem(**self.widget, address="LB-123", description="电机",
                          label="灯C", mode="状态为 1 时闪烁",
                          blob_properties={"security_address": "LB-7", "security_condition": "OFF",
                                           "label_font": "黑体", "label_italic": True,
                                           "label_underline": True, "label_blink": "0.5s",
                                           "image": "background_crystal"}).model_dump()
        runner = EBProExecutor(base_x=0, base_y=0)
        checked = runner._validate_widget(item)
        with (patch("core.ebpro_executor.load_template_payloads", return_value=[(50280, self.base)]),
              patch("core.ebpro_executor.windows_clipboard",
                    return_value=SimpleNamespace(RegisterClipboardFormat=lambda name: 50280))):
            [(format_id, data)] = runner._prepare_payloads(checked)
        self.assertFalse(runner._has_business_properties(checked))
        self.assertEqual(format_id, 50280)
        self.assertEqual(struct.unpack_from("<4i", data, 0x18), (100, 80, 219, 139))
        self.assertEqual(struct.unpack_from("<4i", data, 0x1AD + 8), (100, 80, 219, 139))
        self.assertEqual(data[0x102 + 8], 4)
        self.assertEqual(data[0x158 + 8], 0x0B)
        self.assertEqual(data[0x206 + 12] & 0x36, 0x26)
        self.assertEqual(data[0x224 + 12:0x234 + 12], IMAGES["background_crystal"][0])
        self.assertEqual(data[0x79:0x81], record("电机"))
        self.assertEqual(data[0xE2 + 4:0xE2 + 14], record("123"))
        self.assertEqual(data[0xEE + 8:0xEE + 14], record("7"))
        self.assertEqual(data[0x1EC + 8:0x1EC + 24], record("灯C") + record("黑体"))

    def test_unknown_and_incompatible_properties_stop_before_clipboard_write(self):
        runner = EBProExecutor()
        with (patch("core.ebpro_executor.load_template_payloads", return_value=[(50280, self.base)]),
              patch("core.ebpro_executor.windows_clipboard",
                    return_value=SimpleNamespace(RegisterClipboardFormat=lambda name: 50280)),
              patch("core.ebpro_executor.write_clipboard_payloads") as write):
            for extra in ({"blob_properties": {"pin": True}},
                          {"blob_properties": {}, "address": "LW-0"},
                          {"blob_properties": {"security_enabled": False, "security_condition": "OFF"}},
                          {"blob_properties": {}, "properties": {"一般属性": {"1856": True}}}):
                with self.subTest(extra=extra), self.assertRaises(ValueError):
                    runner.place_widgets([self.widget, {**self.widget, **extra}])
            write.assert_not_called()
            self.assertEqual(runner.paste_index, 0)

    def test_template_fingerprint_is_independent_of_geometry_schema(self):
        schema = load_template_schema("bit_lamp", ROOT)["formats"][0]
        modified = bytes([self.base[0] ^ 1]) + self.base[1:]
        geom = patch_schema_format(self.base, schema, 100, 80, 120, 60)
        with self.assertRaisesRegex(ValueError, "指纹"):
            patch_properties(modified, geom, {**self.widget, "blob_properties": {}})

    def test_state_labels_and_colors_are_independent(self):
        data = patch_properties(self.base, self.base, {**self.widget, "label": "就绪",
            "blob_properties": {"label_color": "#FFFFFF", "label_color_state_1": "#C0504D",
                                "label_state_1": "状态一实测", "image": "none"}})
        self.assertEqual(data[0x201 + 4:0x204 + 4], bytes.fromhex("ffffff"))
        self.assertEqual(data[0x208 + 4:0x208 + 4 + 14], record("状态一实测"))
        self.assertEqual(data[0x21D + 14:0x220 + 14], bytes.fromhex("c0504d"))
        self.assertEqual(data[0x224 + 14:0x234 + 14], bytes(16))
        for bad in ({"label_color": "white"}, {"label_state_1": 1},
                    {"label_state_1": "断\n行"}, {"label_color_state_1": "#000000", "label_enabled": False}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                patch_properties(self.base, self.base, {**self.widget, "blob_properties": bad})

    def test_modal_window_blocks_blob_paste(self):
        runner = EBProExecutor()
        window = SimpleNamespace(NativeWindowHandle=100)
        with (patch("core.editor_windows.get_related_window", return_value=200),
              patch("win32gui.IsWindowEnabled", return_value=True),
              patch("win32gui.IsWindowVisible", return_value=True),
              patch("win32gui.GetWindowText", return_value=""),
              patch("win32gui.GetClassName", return_value="#32770"),
              patch("win32process.GetWindowThreadProcessId", return_value=(1, 10)),
              patch.object(runner, "_checked_editor_hwnd", return_value=100),
              patch.object(runner, "_focus_canvas") as focus):
            with self.assertRaisesRegex(RuntimeError, "有待处理的对话框"):
                runner._blob_paste_target(window)
        focus.assert_not_called()


if __name__ == "__main__":
    unittest.main()
