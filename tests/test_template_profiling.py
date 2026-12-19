"""Two-sample profiling, generic schema injection, and tab scanning without EBPro."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core import ebpro_executor as executor
from core import inspect_all_tabs as scanner
from core import template_profiler as profiler
from core.template_schema import load_template_schema, patch_schema_format, validate_schema


def pair(length=1800):
    a, b = bytearray(b"\xaa" * length), bytearray(b"\xaa" * length)
    for offset in (11, 1101):
        struct.pack_into("<4i", a, offset, 100, 120, 239, 179)
        struct.pack_into("<4i", b, offset, 260, 310, 469, 404)
    for offset in (75, 1503):
        struct.pack_into("<2i", a, offset, 100, 120)
        struct.pack_into("<2i", b, offset, 260, 310)
    return bytes(a), bytes(b)


class ProfilerTests(unittest.TestCase):
    def test_unaligned_repeated_rectangles_and_nonduplicated_anchors(self):
        a, b = pair()
        rects, anchors = profiler.matching_groups(a, b)
        self.assertEqual([group["left"] for group in rects], [11, 1101])
        self.assertEqual([group["x"] for group in anchors], [75, 1503])
        self.assertEqual(profiler.matching_groups(a, b + b"!"), ([], []))

    def test_profiler_publishes_sample_b_and_schema_with_changing_format_ids(self):
        a, b = pair()
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            root = Path(directory)
            with patch.object(profiler, "TEMPLATE_DIR", root):
                schema = profiler.save_profile("numeric", "数值显示", [(50000, "EBClipboardObject", a)], [(60000, "EBClipboardObject", b)])
            self.assertTrue(schema["ready"])
            self.assertEqual((root / "numeric_60000.bin").read_bytes(), b)
            self.assertEqual((root / ".profiling/numeric_a_50000.bin").read_bytes(), a)
            loaded = load_template_schema("numeric", root)
            self.assertEqual(loaded["formats"][0]["sha256"], hashlib.sha256(b).hexdigest())
            self.assertEqual(json.loads((root / "numeric_meta.json").read_text(encoding="utf-8"))["display_name"], "数值显示")

    def test_different_length_and_anchor_only_are_not_ready(self):
        for a, b in ((b"a", b"bb"), (struct.pack("<2i", 100, 120), struct.pack("<2i", 260, 310))):
            schema = profiler.build_schema("test", "测试", [(50000, "Object", a)], [(50000, "Object", b)])
            self.assertFalse(schema["ready"])
            with self.assertRaises(ValueError):
                validate_schema(schema, "test")

    def test_executor_uses_all_formats_and_non974_length_schema(self):
        a, b = pair()
        aux_a = b"123" + struct.pack("<4i", 100, 120, 239, 179)
        aux_b = b"123" + struct.pack("<4i", 260, 310, 469, 404)
        schema = profiler.build_schema("numeric", "数值显示", [(50000, "Object", a), (50001, "Aux", aux_a)],
                                       [(50000, "Object", b), (50001, "Aux", aux_b)])
        registry = SimpleNamespace(RegisterClipboardFormat=lambda name: {"Object": 62000, "Aux": 62001}[name])
        widget = {"type": "numeric", "x": 5, "y": 6, "width": 100, "height": 50}
        runner = executor.EBProExecutor(base_x=20, base_y=20)
        with (patch.object(executor, "load_template_schema", return_value=schema),
              patch.object(executor, "load_template_payloads", return_value=[(62000, b), (62001, aux_b)]),
              patch.object(executor, "windows_clipboard", return_value=registry)):
            payloads = dict(runner._prepare_payloads(widget))
        self.assertEqual(struct.unpack_from("<4i", payloads[62000], 11), (-15, -14, 84, 35))
        self.assertEqual(struct.unpack_from("<4i", payloads[62001], 3), (-15, -14, 84, 35))
        self.assertEqual(struct.unpack_from("<2i", payloads[62000], 1503), (-15, -14))
        touched = set()
        entry = schema["formats"][0]
        for group in entry["rect_groups"] + entry["anchor_groups"]:
            for offset in group.values():
                touched.update(range(offset, offset + 4))
        self.assertTrue(all(payloads[62000][index] == b[index] for index in range(len(b)) if index not in touched))

    def test_schema_rejects_overlap_bounds_and_stale_binary(self):
        a, b = pair()
        schema = profiler.build_schema("test", "测试", [(50000, "Object", a)], [(50000, "Object", b)])
        entry = schema["formats"][0]
        with self.assertRaisesRegex(ValueError, "指纹"):
            patch_schema_format(a, entry, 0, 0, 1, 1)
        with self.assertRaisesRegex(ValueError, "长度"):
            patch_schema_format(b + b"x", entry, 0, 0, 1, 1)
        entry["anchor_groups"][0]["x"] = entry["rect_groups"][0]["left"]
        with self.assertRaisesRegex(ValueError, "重叠"):
            validate_schema(schema)
        entry["anchor_groups"][0]["x"] = len(b)
        with self.assertRaisesRegex(ValueError, "越界"):
            validate_schema(schema)

    def test_cli_prompts_twice_without_reading_before_enter(self):
        a, b = pair()
        captures = [[(50000, "Object", a)], [(50000, "Object", b)]]
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            with (patch.object(profiler, "TEMPLATE_DIR", Path(directory)),
                  patch("builtins.input", return_value="") as prompt,
                  patch.object(profiler, "capture_custom_formats", side_effect=captures) as capture,
                  redirect_stdout(io.StringIO())):
                self.assertEqual(profiler.main(["numeric", "数值显示"]), 0)
            self.assertEqual(prompt.call_count, 2)
            self.assertEqual(capture.call_count, 2)


class TabScannerTests(unittest.TestCase):
    def test_scans_each_tab_reads_all_four_kinds_and_restores_selection(self):
        state = {"tab": 0}
        kinds = SimpleNamespace(TabItemControl=10, EditControl=1, ComboBoxControl=2, CheckBoxControl=3, RadioButtonControl=4)
        names = ["一般属性", "轮廓"]
        tabs = []
        for index, name in enumerate(names):
            tabs.append(SimpleNamespace(Name=name, AutomationId="",
                ControlType=10, Exists=lambda timeout: True,
                Select=lambda index=index: state.update(tab=index),
                Click=lambda index=index: state.update(tab=index),
                GetSelectionItemPattern=lambda index=index: SimpleNamespace(IsSelected=state["tab"] == index)))
        def field(kind, name, aid, **extra):
            return SimpleNamespace(ControlType=kind, IsOffscreen=False, Name=name, AutomationId=aid, **extra)
        edit = field(1, "设备地址", "100", GetValuePattern=lambda: SimpleNamespace(Value="LB0"))
        combo = field(2, "设备", "101", GetSelectionPattern=lambda: SimpleNamespace(GetSelection=lambda: [SimpleNamespace(Name="Local HMI")]))
        check = field(3, "启用", "102", GetTogglePattern=lambda: SimpleNamespace(ToggleState=1))
        radio = field(4, "模式", "103", GetSelectionItemPattern=lambda: SimpleNamespace(IsSelected=False))
        x = field(1, "X", "1050", GetValuePattern=lambda: SimpleNamespace(Value="260"))
        hidden = field(1, "隐藏", "999")
        hidden.IsOffscreen = True
        controls = [[edit, combo, check, radio, hidden], [x]]
        dialog = SimpleNamespace(Name="控件属性", SetActive=lambda: None, TabItemControl=lambda Name, foundIndex: tabs[names.index(Name)])
        auto = SimpleNamespace(ControlType=kinds, WalkControl=lambda *args, **kwargs:
                               [(tab, 1) for tab in tabs] + [(control, 2) for control in controls[state["tab"]]])
        with patch.object(scanner.time, "sleep"), redirect_stdout(io.StringIO()):
            report = scanner.scan_dialog(auto, dialog)
        self.assertTrue(report["complete"])
        self.assertEqual(state["tab"], 0)
        self.assertEqual([tab["ControlCount"] for tab in report["tabs"]], [4, 1])
        self.assertEqual([item["Value"] for item in report["controls"]], ["LB0", "Local HMI", True, False, "260"])
        self.assertEqual(report["controls"][-1]["TabName"], "轮廓")

    def test_unavailable_value_is_recorded_instead_of_aborting(self):
        value, source, errors = scanner.read_value(SimpleNamespace(), "EditControl")
        self.assertIsNone(value)
        self.assertEqual(source, "unavailable")
        self.assertTrue(errors)


if __name__ == "__main__":
    unittest.main()
