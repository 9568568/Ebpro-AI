"""Offline performance estimates and S7 table bindings for fictional controls."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from core.ebpro_executor import EBProExecutor
from core.plc_driver_registry import checked_profiles
from core.plc_preflight import performance_plan
from core.plc_tags import PLCTagStore, bind_plc_tags, parse_plc_tags
from server.api_mcp_server import create_app


def _table():
    rows = ["Name,Address,Type,Access,Min,Max,Mode"]
    for i, block in enumerate((1, 2, 10, 100)):
        for bit in range(6):
            rows.append(f"RunFlag{i}_{bit},DB{block}.DBX0.{bit},BOOL,RO,,,")
        for tag, area, dtype, access in (
            ("SpeedPV", "DBW2", "INT", "RO"), ("LevelPV", "DBW4", "INT", "RO"),
            ("TempPV", "DBD8", "REAL", "RO"), ("FlowPV", "DBD12", "REAL", "RO"),
            ("CountPV", "DBD16", "DINT", "RO"), ("SpeedSP", "DBW20", "INT", "RW"),
            ("TempSP", "DBD24", "REAL", "RW"), ("CountSP", "DBD28", "DINT", "RW"),
        ):
            rows.append(f"{tag}{i},DB{block}.{area},{dtype},{access},0,9999,")
        rows.append(f"MotorCmd{i},M10.{i},BOOL,RW,,,复归型")
        rows.append(f"EnableCmd{i},M11.{i},BOOL,RW,,,切换开关")
    return dict(tags=parse_plc_tags("\n".join(rows).encode(), address_mode="s7_absolute", target_device="BenchS7"))


def _widget(tag, kind="numeric", **kwargs):
    return dict(type=kind, tag=tag, x=4, y=16, width=144, height=39, **kwargs)


class S7TagDefaults(unittest.TestCase):
    def setUp(self):
        self.table = _table()

    def bind(self, *widgets):
        return bind_plc_tags(list(widgets), table=self.table)["widgets"]

    def test_standard_batch_uses_one_first_piece_per_matching_group(self):
        requests = []
        for i, point in enumerate(self.table["tags"]):
            kind = "numeric" if point["kind"] == "word" else "bit_switch" if point.get("mode") else "bit_lamp"
            requests.append(dict(_widget(point["name"], kind), x=(i % 6)*151, y=(i // 6)*45))
        original = deepcopy(requests)
        bound = self.bind(*requests)
        self.assertEqual(requests, original)
        for w, p in zip(bound, self.table["tags"], strict=True):
            self.assertEqual(w["address"], p["register_address"])
            if w["type"] == "numeric":
                tabs = w["properties"]
                self.assertEqual(tabs["格式"]["1952"], p["data_type"])
                self.assertIs(tabs["一般属性"]["1206"], p["access"] == "read_write")
                if p["access"] == "read_write":
                    self.assertEqual((tabs["格式"]["1200"], tabs["格式"]["1203"]), ("0", "9999"))
                else:
                    self.assertNotIn("1200", tabs["格式"])
            if w["type"] == "bit_switch":
                self.assertEqual(w["properties"]["一般属性"]["1151"], p["mode"])
        result = performance_plan(bound)
        self.assertTrue(result["estimate_only"])
        self.assertEqual(result["external_count"], 64)
        self.assertEqual(result["first_piece_count"], 9)
        self.assertEqual(result["fast_candidate_count"], 55)
        self.assertEqual(result["dialog_count"], 9)
        self.assertEqual(result["fallback_reasons"], [])

    def test_display_only_request_stays_read_only_and_action_uses_correct_selector(self):
        numeric, switch = self.bind(_widget("TempSP0", properties={"一般属性": {"1206": False}}),
                                    _widget("EnableCmd0", "bit_switch", mode="切换开关"))
        self.assertEqual(numeric["properties"], {"格式": {"1952": "32-bit Float"}, "一般属性": {"1206": False}})
        self.assertEqual(switch["properties"], {"一般属性": {"1151": "切换开关"}})
        self.assertNotIn("mode", switch)

    def test_custom_fields_and_behavior_stay_together(self):
        numeric, switch = self.bind(
            _widget("TempSP1", blob_properties={"font_size": 24, "decimal_places": 1}),
            _widget("MotorCmd1", "bit_switch", label="MotorCmd", blob_properties={"label_size": 20}))
        self.assertEqual(numeric["blob_properties"], dict(font_size=24, decimal_places=1, input_enabled=True,
                                                          device_min=0, device_max=9999, data_format="32-bit Float"))
        self.assertEqual((switch["mode"], switch["label"]), ("复归型", "MotorCmd"))
        self.assertEqual(switch["blob_properties"], {"label_size": 20})
        self.assertNotIn("properties", numeric)
        self.assertNotIn("properties", switch)

    def test_measured_styles_keep_separate_seed_groups(self):
        variants = {}
        for profile in checked_profiles()[0]:
            if profile["driver"] != "s7":
                continue
            for style in profile.get("styles", ()):
                fields = style["fields"]
                blob = fields["blob_properties"]
                key = (style["size"][0], blob.get("data_format"), blob.get("input_enabled"), fields.get("mode"))
                variants[key] = style
        requests = []
        for point in self.table["tags"]:
            if point["kind"] == "word":
                editable = point["access"] == "read_write"
                width = 216 if editable else 213 if point["name"].startswith("SpeedPV") else 121
                key = width, point["data_type"], editable, None
                kind = "numeric"
            elif point.get("mode"):
                key = 192, None, None, point["mode"]
                kind = "bit_switch"
            else:
                continue
            style = variants[key]
            fields = dict(style["fields"], blob_properties=dict(style["fields"]["blob_properties"]))
            i = len(requests)
            requests.append(dict(type=kind, tag=point["name"], x=(i % 4)*232, y=(i // 4)*60,
                                 width=style["size"][0], height=style["size"][1], **fields))
        result = performance_plan(self.bind(*requests))
        self.assertEqual((result["external_count"], result["first_piece_count"], result["fast_candidate_count"]),
                         (40, 9, 31))

    def test_conflicts_do_not_reach_the_editor(self):
        for w in (
            _widget("TempPV0", blob_properties={"input_enabled": True}),
            _widget("TempPV0", properties={"一般属性": {"1206": True}}),
            _widget("TempPV0", properties={"一般属性": {"1206": False, "启用输入功能": True}}),
            _widget("TempPV0", properties={"一般属性": {"1206": 0}}),
            _widget("TempPV0", properties={"一般属性": {"2510": "0"}}),
            _widget("TempPV0", properties={"格式": {"1952": "32-bit Signed"}}),
            _widget("TempSP0", properties={"格式": {"1203": "10000"}}),
            _widget("TempSP0", blob_properties={"device_min": -1}),
            _widget("TempSP0", blob_properties={"data_format": "16-bit Signed"}),
            _widget("EnableCmd0", "bit_switch", properties={"一般属性": {"1151": "复归型"}}),
            _widget("MotorCmd0", "bit_switch", mode="切换开关", blob_properties={"label_size": 20}),
        ):
            with self.subTest(widget=w), self.assertRaises(ValueError):
                self.bind(w)

    def test_estimate_reports_fallbacks_without_counting_background_objects(self):
        first, second, single, resized, other = self.bind(
            _widget("TempPV0"), _widget("TempPV1"), _widget("SpeedSP1"), _widget("TempPV2"), _widget("TempPV3"))
        resized["width"] = 99
        other["device"] = "BenchOther"
        local = dict(type="rectangle", x=0, y=0, width=300, height=100)
        result = performance_plan([local, first, second, single, resized, other])
        self.assertEqual(result["external_count"], 5)
        self.assertEqual(result["fast_candidate_count"], 1)
        self.assertEqual(result["first_piece_count"], 1)
        self.assertEqual(result["dialog_count"], 4)
        self.assertEqual({r["reason"]: r["widget_indices"] for r in result["fallback_reasons"]},
                         {"single_item_group": [4, 6], "unsupported_size": [5]})

    def test_inline_external_device_and_legacy_lamp_path(self):
        lamps = [dict(type="bit_lamp", address=f"BenchS7:DBnBit-10000{i}",
                      x=i*30, y=18, width=24, height=24) for i in range(4)]
        result = performance_plan(lamps)
        self.assertEqual((result["external_count"], result["dialog_count"], result["fast_candidate_count"]),
                         (4, 1, 3))

    def test_unresolved_extended_registers_are_not_counted_as_symbolic_seeds(self):
        for address in ("DB50.DBW20", "HD100001", "D10001"):
            with self.subTest(address=address):
                raw = dict(type="numeric", device="BenchA", address=address, x=0, y=0, width=144, height=39)
                plan = performance_plan([raw, dict(raw, y=48)])
                self.assertEqual((plan["first_piece_count"], plan["fast_candidate_count"], plan["dialog_count"]),
                                 (0, 0, 2))

    def test_rest_preflight_uses_bound_tags_and_never_writes(self):
        with TemporaryDirectory() as folder:
            executor = EBProExecutor()
            executor.asset_inbox = root = Path(folder)
            (root / "Demo.csv").write_text("Name,Address,Type,Access\nTempPV,DB1.DBD8,REAL,RO\n"
                                           "TempPV2,DB2.DBD8,REAL,RO\n", encoding="utf-8")
            table = PLCTagStore(root).import_file("Demo.csv", address_mode="s7_absolute", target_device="BenchS7")
            controls = [_widget("TempPV"), dict(_widget("TempPV2"), x=165)]
            with patch.object(executor, "place_widgets") as place, TestClient(
                    create_app(executor, "test-preflight"), base_url="http://127.0.0.1",
                    headers={"X-API-Key": "test-preflight"}) as client:
                reply = client.post("/api/layout/validate", json=dict(widgets=controls, tag_table=table["table_id"]))
                self.assertEqual(reply.status_code, 200, reply.text)
                report = reply.json()
                self.assertEqual(report["performance"]["fast_candidate_count"], 1)
                self.assertEqual([w["address"] for w in report["bound_widgets"]], ["DBDn-10008", "DBDn-20008"])
                controls[0]["properties"] = {"一般属性": {"1206": True}}
                reply = client.post("/api/generate", json=dict(widgets=controls, tag_table=table["table_id"]))
                self.assertEqual(reply.status_code, 422, reply.text)
                self.assertIn("只读", reply.text)
                place.assert_not_called()
