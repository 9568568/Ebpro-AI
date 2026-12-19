"""Opt-in compact S7 requests should expand exactly like the calibrated full requests."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from core.plc_preflight import performance_plan
from core.plc_profile import validate_resources
from core.plc_styled import available_styles
from core.plc_tags import bind_plc_tags
from tests.test_plc_preflight import _table


def control(tag, width=121, height=40, kind="numeric", **fields):
    return dict(type=kind, x=2, y=3, width=width, height=height, tag=tag, **fields)


class S7AutoStyleTests(unittest.TestCase):
    def setUp(self):
        self.table = _table()

    def bind(self, *widgets):
        return bind_plc_tags(list(widgets), table=self.table, auto_style=True)

    def test_nine_compact_requests_reproduce_full_requests_without_mutating_input(self):
        compact = [
            control("SpeedPV0", 213, 60), control("LevelPV0"), control("TempPV0"), control("CountPV0"),
            control("SpeedSP0", 216, 57), control("TempSP0", 216, 57), control("CountSP0", 216, 57),
            control("MotorCmd0", 192, 58, "bit_switch"), control("EnableCmd0", 192, 58, "bit_switch"),
        ]
        original = deepcopy(compact)
        points = {p["name"]: p for p in self.table["tags"]}
        styles = available_styles(["numeric", "bit_switch"])
        full = []
        for w in compact:
            point = points[w["tag"]]
            choices = [v["widget"] for v in styles if v["widget"]["width"] == w["width"]
                       and v["widget"].get("mode") == point.get("mode")
                       and v["widget"]["blob_properties"].get("data_format", "bit") == point["data_type"]]
            selected, = choices
            full.append(dict(w, **selected))
        with patch("core.plc_profile.validate_resources", wraps=validate_resources) as checked:
            result = self.bind(*compact)
            checked.assert_called_once()
        self.assertEqual(result["widgets"], bind_plc_tags(full, table=self.table)["widgets"])
        self.assertTrue(all(b["auto_style"] for b in result["tag_bindings"]))
        self.assertTrue(all("auto_style" not in b for b in self.bind(*full)["tag_bindings"]))
        self.assertEqual(compact, original)
        self.assertNotIn("blob_properties", bind_plc_tags(compact, table=self.table)["widgets"][0])
        with self.assertRaises(ValueError):
            bind_plc_tags(compact, table=self.table, auto_style=1)

    def test_partial_fields_must_match_and_explicit_properties_are_preserved(self):
        controls = (
            control("TempSP0", blob_properties={"input_enabled": False, "font_size": 18}),
            control("TempPV0", properties={"一般属性": {"1206": False}}),
            control("TempPV1", description="TempPV"),
            control("TempPV2", width=122),
            control("MotorCmd1", 192, 58, "bit_switch", label="MotorCmd"),
            control("EnableCmd1", 192, 58, "bit_switch", label=""),
        )
        result = self.bind(*controls)
        self.assertEqual([b.get("auto_style", False) for b in result["tag_bindings"]], [True] + [False] * 5)
        props = result["widgets"][0]["blob_properties"]
        self.assertIs(props["input_enabled"], False)
        self.assertEqual(props["data_format"], "32-bit Float")
        self.assertEqual(result["widgets"][1:], bind_plc_tags(list(controls[1:]), table=self.table)["widgets"])
        for custom in (dict(font_size=12), dict(use_vector=0), dict(label_tag="RunFlag")):
            custom_item = self.bind(control("TempPV0", blob_properties=custom))["widgets"][0]
            self.assertNotIn("font_color", custom_item["blob_properties"])
            with self.assertRaises(ValueError):
                performance_plan([custom_item])

    def test_no_permission_format_action_or_address_override(self):
        for w in (
            control("TempPV0", 216, 57, blob_properties={"input_enabled": True}),
            control("TempPV0", address="DBDn-20008"),
            control("TempPV0", blob_properties={"data_format": "32-bit Signed"}),
            control("TempSP0", 216, 57, blob_properties={"device_max": 10000}),
            control("EnableCmd0", 192, 58, "bit_switch", mode="复归型"),
            control("RunFlag0_0", 192, 58, "bit_switch"),
        ):
            with self.subTest(w=w), self.assertRaises(ValueError):
                self.bind(w)

    def test_unknown_limits_modes_and_unmeasured_offsets_do_not_select_templates(self):
        points = {p["name"]: p for p in self.table["tags"]}
        del points["TempSP0"]["max"], points["TempSP0"]["min"], points["EnableCmd1"]["mode"]
        points["TempSP1"]["max"] = 125
        points["LevelPV0"]["decimals"] = 1
        points["TempPV0"].update(address="DB3.DBD8", register_address="DBDn-30008")
        result = self.bind(control("TempSP0", 216, 57), control("TempSP1", 216, 57), control("LevelPV0"),
                           control("TempPV0"), control("EnableCmd1", 192, 58, "bit_switch"))
        self.assertTrue(all("blob_properties" not in w for w in result["widgets"]))
        self.assertEqual(result["widgets"][1]["properties"]["格式"]["1203"], "125")

    def test_repeated_style_groups_include_per_page_rate_and_generation_range(self):
        inputs = [control(f"TempPV{i}") for i in range(4)]
        inputs.extend(control(f"MotorCmd{i}", 192, 58, "bit_switch") for i in range(4))
        widgets = self.bind(*inputs)["widgets"]
        widgets.append(dict(type="rectangle", x=0, y=0, width=80, height=40))
        for i, w in enumerate(widgets):
            w["y"] = i * 60
        plan = performance_plan(widgets)
        self.assertEqual((plan["fast_candidate_count"], plan["first_piece_count"]), (6, 2))
        self.assertEqual(plan["fast_rate_percent"], 75.0)
        estimate = plan["estimated_seconds"]
        self.assertLess(0, estimate["min"])
        self.assertLess(estimate["min"], estimate["max"])
        self.assertIn("421s", estimate["basis"])
        self.assertIn("首件", plan["suggestions"][0])

    def test_unmeasured_paths_have_diagnostics_without_misleading_times(self):
        plan = performance_plan(self.bind(control("TempPV0"), control("LevelPV0", 99, 40))["widgets"])
        self.assertIsNone(plan["estimated_seconds"])
        self.assertEqual(plan["fast_rate_percent"], 0)
        self.assertEqual({r["reason"] for r in plan["fallback_reasons"]}, {"unsupported_size", "single_item_group"})
        self.assertTrue(any("external_styles" in s for s in plan["suggestions"]))
        self.assertIsNone(performance_plan([])["fast_rate_percent"])
        self.assertIsNone(performance_plan([])["estimated_seconds"])
