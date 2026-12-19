import asyncio
import json
from pathlib import Path
import struct
import unittest
from unittest.mock import Mock

from fastapi.testclient import TestClient

from core import ascii_blob, bar_graph_blob, meter_blob, numeric_blob, option_list_blob, slider_blob
from core.ebpro_canvas_reader import _PART_CLASS, parse_clipboard_objects
from core.template_schema import load_template_schema, patch_schema_format
from server.api_mcp_server import create_app


TEMPLATES = Path(__file__).resolve().parents[1] / "templates"


def encode(module, props, *, kind=None, **fields):
    kind = kind or module.__name__.rsplit(".", 1)[-1].removesuffix("_blob")
    metadata = json.loads((TEMPLATES / f"{kind}_meta.json").read_text(encoding="utf-8-sig"))
    raw = (TEMPLATES / next(item["file"] for item in metadata["formats"] if item["name"] == "EBClipboardObject")).read_bytes()
    schema = load_template_schema(kind, root=TEMPLATES)
    spec = next(item for item in schema["formats"] if item["name"] == "EBClipboardObject")
    widget = dict(type=kind, x=50, y=60, width=140, height=140, blob_properties=props)
    widget.update(fields)
    geometry = patch_schema_format(raw, spec, widget["x"], widget["y"], widget["width"], widget["height"])
    return module.patch_properties(raw, geometry, widget)


def selection(*parts):
    header = parts[0].index(_PART_CLASS)
    copy = bytearray(parts[0])
    for fragment in parts[1:]:
        copy.extend(b"\x01\x80" + fragment[fragment.index(_PART_CLASS) + len(_PART_CLASS):])
    struct.pack_into("<H", copy, 6, len(parts))
    struct.pack_into("<H", copy, header - 2, len(parts))
    struct.pack_into("<4i", copy, 0x18, 0, 0, 1023, 599)
    return parse_clipboard_objects(bytes(copy))["widgets"]


class PhaseOnePropertiesTests(unittest.TestCase):
    def test_rgb_fields_match_the_sampled_locations(self):
        for module, locations in (
            (numeric_blob, {"font_color": 0x2BF, "interior_color": 0x26E, "frame_color": 0x272}),
            (ascii_blob, {"font_color": 0x21F, "interior_color": 0x1D8, "frame_color": 0x1DC}),
            (option_list_blob, {"font_color": 0x245, "background_color": 0x15D,
                                "selection_color": 0x21A, "interior_color": 0x202, "frame_color": 0x206}),
            (bar_graph_blob, {"frame_color": 0x175, "background_color": 0x179, "foreground_color": 0x17D,
                              "warning_color_low": 0x185, "warning_color_high": 0x189}),
            (meter_blob, {"scale_color": 0x28A, "needle_color": 0x2A6, "needle_frame_color": 0x223}),
            (slider_blob, {"frame_color": 0x198, "fill_color": 0x19C, "track_color": 0x1A0, "knob_color": 0x1A4}),
        ):
            with self.subTest(module=module.__name__):
                self.assertTrue(locations.keys() <= module.capabilities()["blob_properties"].keys())
                for field, offset in locations.items():
                    values = ["#CD327E", "#124879"]
                    for value in values:
                        data = encode(module, {field: value})
                        self.assertEqual(data[offset:offset + 3], bytes.fromhex(value[1:]))
                    with self.assertRaisesRegex(ValueError, "#RRGGBB"):
                        encode(module, {field: "#12GG89"})

    def test_selection_states_include_unicode_labels_and_separate_error_state(self):
        choices = ["Line A", "双语选项", "P003 · 加强筋满焊"]
        out = encode(option_list_blob, {"options": choices, "font_color": "#E9D7F1"})
        self.assertEqual(out[0x104], 4)
        self.assertEqual(out[0x181 + 12], 4)
        self.assertEqual(out[0x1D7 + 26], 4)
        start = 0x230 + 26
        for choice in choices:
            text = choice.encode("utf-16-le")
            self.assertEqual(out[start:start + 4 + len(text)], b"\xff\xfe\xff" + bytes([len(text) // 2]) + text)
            start += 4 + len(text) + 8
            self.assertEqual(out[start + 9:start + 12], bytes.fromhex("E9D7F1"))
            start += 16
        self.assertEqual(out[start:start + 4], b"\xff\xfe\xff\x00")
        for invalid in ([], [""], [" "], ["跨\n行"], ["跨\u2028行"], [["嵌套"]], ["字" * 255], ["x"] * 65):
            with self.subTest(invalid=str(invalid)[:60]), self.assertRaisesRegex(ValueError, "options"):
                encode(option_list_blob, {"options": invalid})

    def test_copy_reader_finds_both_short_rectangles_in_a_mixed_selection(self):
        bar = encode(bar_graph_blob, {}, x=20, y=30, width=140, height=25, description="运行进度")
        slider = encode(slider_blob, {}, x=200, y=60, width=190, height=30)
        self.assertEqual([tuple(item[key] for key in ("type", "x", "y", "width", "height"))
                          for item in selection(bar, slider)],
                         [("bar_graph", 20, 30, 140, 25), ("slider", 200, 60, 190, 30)])

    def test_bar_graph_overrides_the_transparent_frame_and_background_defaults(self):
        data = encode(bar_graph_blob, {"frame_color": "#6087A9", "background_color": "#223A55"})
        self.assertEqual(data[0x175:0x17D], bytes.fromhex("6087A900223A5500"))

    def test_copy_reader_finds_the_rectangles_with_non_default_fill_colors(self):
        colors = {"interior_color": "#123456", "frame_color": "#335577"}
        numeric = encode(numeric_blob, colors)
        ascii = encode(ascii_blob, colors, x=260)
        options = encode(option_list_blob, {**colors, "options": ["配方一", "配方二", "Recipe 3"]}, x=460)
        self.assertEqual([(item["type"], item["x"], item["y"]) for item in selection(numeric, ascii, options)],
                         [("numeric", 50, 60), ("ascii", 260, 60), ("option_list", 460, 60)])

    def test_option_text_arrays_pass_rest_and_mcp_without_allowing_nested_values(self):
        executor = Mock(paste_index=0)
        executor.place_widgets.return_value = {"count": 1, "paste_index": 1}
        app = create_app(executor, "option-test-key")
        client = TestClient(app, base_url="http://127.0.0.1")
        headers = {"X-API-Key": "option-test-key"}
        options = ["P001 · 车架焊接", "P002 · 侧板点焊", "P003 · 加强筋满焊"]
        item = dict(type="option_list", x=50, y=50, width=280, height=40,
                    blob_properties={"options": options, "font_color": "#EEEEEE"})
        request = {"widgets": [item]}
        self.assertEqual(client.post("/api/generate", json=request, headers=headers).status_code, 200)
        reply = asyncio.run(app.state.mcp.call_tool("generate_hmi_widgets", request))
        self.assertTrue(json.loads(reply[0].text)["ok"])
        self.assertEqual(executor.place_widgets.call_args.args[0][0]["blob_properties"]["options"], options)
        for invalid in ([1], [["x"]], [{"value": "x"}], ["x"] * 65, ["x" * 255], []):
            with self.subTest(invalid=str(invalid)[:60]):
                item["blob_properties"]["options"] = invalid
                self.assertEqual(client.post("/api/generate", json=request, headers=headers).status_code, 422)
        self.assertEqual(executor.place_widgets.call_count, 2)
