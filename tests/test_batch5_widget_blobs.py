"""Regression checks against independently captured EasyBuilder Pro objects."""
import hashlib
from pathlib import Path
import struct
import unittest

from core.clipboard_translation import translate_clipboard_archive
from core.ebpro_canvas_reader import parse_clipboard_objects
from core.ebpro_executor import BLOB_ENCODERS
from core.plc_tags import bind_plc_tags, parse_plc_tags
from core.template_schema import load_template_schema, patch_schema_format


GEOMETRY_FIXTURES = Path(__file__).with_name("fixtures") / "template_geometry"
ROOT = Path(__file__).resolve().parents[1] / "templates"
TYPES = {"multi_state_switch": 0x1C, "direct_window": 0x2B, "indirect_window": 0x24, "moving_shape": 0x22}
RECT = (37, 54, 190, 80)


def sample(kind, root=ROOT):
    schema = load_template_schema(kind, root)
    entry, = schema["formats"]
    raw = (root / f"{kind}_{entry['id']}.bin").read_bytes()
    return schema, entry, raw


def encode(kind, props=None, **fields):
    _, entry, raw = sample(kind)
    return BLOB_ENCODERS[kind](raw, patch_schema_format(raw, entry, *RECT),
                               dict(type=kind, blob_properties=props or {}, **fields))


class FunctionalControlTests(unittest.TestCase):
    def test_both_captures_match_including_all_anchors(self):
        profiles = [(kind, ROOT) for kind in TYPES]
        profiles.extend((kind+"_three", ROOT/"variants") for kind in ("multi_state_switch", "moving_shape"))
        for name, root in profiles:
            with self.subTest(name=name):
                schema, entry, b = sample(name, root)
                a = (GEOMETRY_FIXTURES / f"{name}_a_{entry['id']}.bin").read_bytes()
                self.assertEqual(hashlib.sha256(a).hexdigest(),entry["sample_a_sha256"])
                self.assertEqual(len(entry["rect_groups"]), 2)
                self.assertTrue(entry["anchor_groups"])
                # The copy session header is independent of object content.
                self.assertEqual(patch_schema_format(b, entry, *schema["samples"]["A"])[24:], a[24:])
        self.assertTrue(TYPES.keys() <= BLOB_ENCODERS.keys())
        for kind in TYPES:
            _, _, raw = sample(kind)
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                BLOB_ENCODERS[kind](raw[:-1]+bytes([raw[-1]^1]),raw,{"blob_properties":{}})

    def test_windows_control_bar_and_trigger(self):
        direct = encode("direct_window", {"window_no":513,"trigger_state":"OFF","show_control_bar":True})
        self.assertEqual((direct[251],direct[254],struct.unpack_from("<H",direct,377)[0]), (1,1,0x8201))
        self.assertEqual(encode("indirect_window",{"show_control_bar":True})[251], 1)
        for n in (3, 1999):
            self.assertEqual(struct.unpack_from("<H",encode("direct_window",{"window_no":n}),377)[0], n)

    def test_states_and_operating_properties(self):
        for count, shift in ((2,0),(3,6)):
            with self.subTest(count=count):
                data = encode("multi_state_switch", {"state_count":count,"cycle":True,"sound_enabled":True,
                              "min_press_ms":100,"label_state_1":"速度","label_size_1":20,
                              "label_color_1":"#123456","use_vector":True}, mode="加")
                self.assertEqual((data[258],data[251],data[260],data[335+shift],data[346+shift]),(0,1,count,247,1))
                self.assertIn("速度".encode("utf-16-le"),data)
                self.assertIn(bytes.fromhex("12345600"),data)
                self.assertEqual(data[203:219].hex(), "e24f0ea5355f58ebac5eaed0817d45f3")
        for count, offset in ((1,1594),(3,1654)):
            data = encode("moving_shape",{"state_count":count,"use_vector":True})
            self.assertEqual(data[260],count)
            self.assertEqual(data[offset:offset+16],bytes(16))

    def test_copy_move_and_readback(self):
        for kind, native_type in TYPES.items():
            for props in ([{},{"state_count":3}] if kind in ("multi_state_switch","moving_shape") else [{}]):
                with self.subTest(kind=kind, props=props):
                    raw = encode(kind,props,description="样本",address="LB-321" if kind=="direct_window" else "RW-321")
                    moved = translate_clipboard_archive(raw,96,121)
                    self.assertIsNotNone(moved)
                    widget, = parse_clipboard_objects(moved)["widgets"]
                    self.assertEqual([widget[k] for k in ("type","type_id","x","y","width","height")],
                                     [kind,native_type,96,121,190,80])
                    self.assertEqual(translate_clipboard_archive(moved,37,54),raw)
                    self.assertIsNone(translate_clipboard_archive(raw+b'?',96,121))

    def test_plc_tag_type_and_addresses(self):
        table = {"tags":parse_plc_tags(b"name,address,type\nEnable,LB-21,BOOL\nMode,LW-37,WORD\n")}
        for kind in TYPES:
            bit = kind=="direct_window"
            good,bad = ("Enable","Mode") if bit else ("Mode","Enable")
            bound, = bind_plc_tags([{"type":kind,"tag":good}],table=table)["widgets"]
            self.assertEqual(bound["address"],"LB-21" if bit else "LW-37")
            with self.assertRaises(ValueError):
                bind_plc_tags([{"type":kind,"tag":bad}],table=table)

    def test_invalid_attributes_stop_before_generation(self):
        for kind in TYPES:
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                encode(kind,{"unsupported":True})
            with self.assertRaises(ValueError):
                encode(kind,address="LW-3" if kind=="direct_window" else "LB-3")
        for kind,props in (("direct_window",{"window_no":2}),("direct_window",{"window_no":2000}),
                           ("direct_window",{"window_no":True}),("direct_window",{"trigger_state":"toggle"}),
                           ("indirect_window",{"show_control_bar":1}),("moving_shape",{"state_count":True}),
                           ("multi_state_switch",{"label_state_2":"不可用"}),("multi_state_switch",{"label_size_1":3}),
                           ("multi_state_switch",{"min_press_ms":100,"confirm_before_operation":True})):
            with self.subTest(kind=kind,props=props), self.assertRaises(ValueError):
                encode(kind,props)
