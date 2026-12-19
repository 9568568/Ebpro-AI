"""Fictional points only. No editor instance or field communication required."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

from core.ebpro_executor import EBProExecutor
from core.plc_tags import PLCTagStore, bind_plc_tags, parse_plc_tags
from core.s7_bindings import S7Preview, preview_s7_bindings
from core.tool_catalog import TOOL_ROUTES
from server.api_mcp_server import create_app


DEMO = """Name,Device,Address,Type,Comment,Access
Running,DemoA,M0.0,BOOL,运行,RO
Start,DemoA,DB1.DBX0.1,BOOL,启动,RW
Feedback,DemoA,IW20,INT,反馈,
Setpoint,DemoA,MW10,INT,设定,RW
Speed,DemoA,DB1.DBD4,REAL,速度,RW
Backup,DemoA,Q0.3,BOOL,运行,RW
Other,DemoB,M0.0,BOOL,备用,RW
"""


class S7BindingTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = PLCTagStore(self.root)
        self.path = self.root / "demo.csv"
        self.path.write_text(DEMO, encoding="utf-8")
        self.source = dict(file_path="demo.csv", address_mode="s7_absolute")
        self.table_id = self.store.import_file(**self.source)["table_id"]

    def preview(self, controls, addressing="absolute", **kwargs):
        return preview_s7_bindings(self.store, S7Preview(
            device="DemoA", addressing=addressing, controls=controls, **kwargs))

    def test_unqualified_external_never_receives_local_demo_address(self):
        for register, kind, dtype in [("M0.0", "bit_lamp", "BOOL"), ("MW10", "numeric", "INT")]:
            for device in ["", "DemoA"]:
                tags = parse_plc_tags(f"name,device,address,type\nTest,{device},{register},{dtype}".encode())
                with self.subTest(register=register, device=device), self.assertRaisesRegex(ValueError, "s7_absolute"):
                    bind_plc_tags([dict(type=kind, device="DemoA", tag="Test")], table={"tags": tags})

    def test_local_file_uses_the_same_absolute_mode_and_device_filter_before_copy(self):
        with TemporaryDirectory() as folder:
            source = Path(folder) / "shared.csv"
            source.write_text("Name,Device,Address,Type,Access\n"
                              "Feedback,DemoA,I3.5,BOOL,RO\nFeedback,DemoB,Q4.2,BOOL,RO\n", encoding="utf8")
            with self.assertRaisesRegex(ValueError, "重复名称"):
                self.store.import_local_file(source, address_mode="s7_absolute")
            self.assertEqual(self.store.load()["table_id"], self.table_id)
            self.assertFalse((self.root / "_plc_tags" / "sources").exists())
            reply = self.store.import_local_file(source, address_mode="s7_absolute", device_filter="demoa")
            self.assertEqual(reply["device_filter"], "DemoA")
            self.assertEqual(reply["total"], 1)
            point, = self.store.load(reply["table_id"])["tags"]
            self.assertEqual(point["register_address"], "I-35")
            self.assertEqual(self.preview([dict(type="bit_lamp", tag="Feedback")])["rows"][0]["address"], "I-35")
            self.assertEqual(self.store.import_local_file(self.path, address_mode="s7_absolute")["table_id"],
                             self.table_id)

    def test_explicit_mode_and_preview_match_binding_receipts(self):
        controls = [dict(type="bit_lamp", tag="Running"), dict(type="numeric", tag="Setpoint"),
                    dict(type="numeric", tag="Speed"), dict(type="bit_switch", tag="Start")]
        report = self.preview(controls)
        bound = bind_plc_tags(controls, table=self.store.load())
        expected = ["M-0", "MW-10", "DBDn-10004", "DBnBit-100001"]
        self.assertEqual([r["address"] for r in report["rows"]], expected)
        self.assertEqual([r["address"] for r in bound["tag_bindings"]], expected)
        self.assertEqual(report["counts"], {"candidate": 4})
        self.assertFalse(report["editor_verified"])
        self.assertTrue(report["preview_only"])

    def test_wrong_format_and_permissions_do_not_replace_active_table(self):
        for text in ["Demo,Motor.Run,BOOL,RW", "Demo,I0.0,BOOL,RW", "Demo,MD2,INT,RW",
                     "Demo,DB1.DBX0.9,BOOL,RO", "Demo,LW-10,INT,RW"]:
            self.path.write_text("Name,Address,Type,Access\n" + text, encoding="utf-8")
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "第 2 行"):
                self.store.import_file(**self.source)
            self.assertEqual(self.store.load()["table_id"], self.table_id)

    def test_word_and_float_conflicts_include_last_byte_and_respect_db_number(self):
        for address, fmt, overlap, adjacent, unrelated in (
            ("MW20", "INT", "MB21", "MB22", "DB1.DBB21"),
            ("DB1.DBW2", "INT", "DB1.DBB3", "DB1.DBB4", "DB2.DBB3"),
            ("MD20", "REAL", "MB23", "MB24", "DB1.DBB23"),
            ("DB1.DBD4", "REAL", "DB1.DBB7", "DB1.DBB8", "DB2.DBB7"),
        ):
            with self.subTest(address=address):
                self.path.write_text(
                    "Name,Device,Address,Type,Access\n"
                    f"SetSpeed,DemoA,{address},{fmt},RW\nLast,DemoA,{overlap},BYTE,RW\n"
                    f"Next,DemoA,{adjacent},BYTE,RW\nOther,DemoA,{unrelated},BYTE,RW\n",
                    encoding="utf8")
                table = self.store.import_file(**self.source)["table_id"]
                controls = [dict(type="numeric", tag=tag, input_enabled=True)
                            for tag in ("SetSpeed", "Last", "Next", "Other")]
                rows = self.preview(controls, tag_table=table)["rows"]
                self.assertEqual([r["status"] for r in rows], ["conflict", "conflict", "candidate", "candidate"])
                self.assertEqual(rows[0]["conflicts_with"], [2])
                self.assertEqual(rows[1]["conflicts_with"], [1])
                self.assertEqual(rows[0]["storage_bits"], 32 if fmt == "REAL" else 16)

    def test_read_only_numeric_and_legacy_permission_override(self):
        table = self.store.load()
        item = dict(type="numeric", tag="Feedback")
        for override in ("read_only", "read_write"):
            table["tags"][2]["access"] = override
            with self.assertRaisesRegex(ValueError, "只读"):
                bind_plc_tags([item], table=table)
        item["blob_properties"] = dict(input_enabled=False)
        self.assertEqual(bind_plc_tags([item], table=table)["widgets"][0]["address"], "IW-20")
        row, = self.preview([dict(type="numeric", tag="Feedback", input_enabled=False)])["rows"]
        self.assertIn("只读", row["generation_limit"])
        # The permission is a dialog setting. It cannot authorize a fast IW paste.
        from core.plc_batch import binding
        from core.plc_profile import validate_resources
        bound, = bind_plc_tags([item], table=table)["widgets"]
        checked = EBProExecutor._validate_widget(dict(bound, x=30, y=20, width=84, height=32))
        self.assertIsNone(checked.get("blob_properties"))
        self.assertIs(checked["properties"]["一般属性"]["1206"], False)
        self.assertIsNone(binding(checked, validate_resources()))

    def test_write_only_cannot_supply_feedback_or_safety_condition(self):
        text = "name,address,type,access\nCommand,M0.1,BOOL,WO\nDemo,M0.2,BOOL,RW\n"
        self.path.write_text(text, encoding="utf-8")
        self.store.import_file(**self.source)
        controls = [dict(type=kind, tag="Command") for kind in ("bit_lamp", "bit_switch")]
        self.assertEqual(self.preview(controls)["counts"], {"blocked": 2})
        controls.append(dict(type="bit_switch", tag="Demo", properties={"安全": {"tag": "Command"}}))
        for control in controls:
            with self.subTest(control=control), self.assertRaisesRegex(ValueError, "只写"):
                bind_plc_tags([dict(control, device="DemoA")], table=self.store.load())

    def test_external_input_rejected_before_pasting(self):
        executor = EBProExecutor()
        executor.asset_inbox = self.root
        app = create_app(executor, "s7-test")
        with patch.object(executor, "place_widgets") as place, TestClient(
                app, base_url="http://127.0.0.1", headers={"X-API-Key": "s7-test"}) as client:
            widget = dict(type="numeric", x=20, y=10, width=96, height=40, device="DemoA", tag="Feedback")
            request = dict(widgets=[widget], tag_table=self.table_id)
            reply = client.post("/api/generate", json=request)
            self.assertEqual(reply.status_code, 422, reply.text)
            self.assertIn("只读", reply.text)
            place.assert_not_called()

    def test_ambiguous_wrong_device_explicit_missing_and_blocked(self):
        controls = [dict(type="bit_lamp", label="运行"), dict(type="bit_switch", tag="Running"),
                    dict(type="bit_switch", tag="missing", label="启动"), dict(type="bit_lamp", tag="Other"),
                    dict(type="numeric", tag="Speed", data_format="32-bit Signed"),
                    dict(type="numeric", label="反馈", input_enabled=False),
                    dict(type="bit_switch", label="启动"), dict(type="numeric", tag="Start")]
        report = self.preview(controls)
        self.assertEqual(report["counts"], dict(candidate=2, ambiguous=1, unmatched=2, blocked=3))
        self.assertEqual(report["rows"][0]["candidates"], ["Running", "Backup"])
        self.assertEqual(report["rows"][5]["address"], "IW-20")
        self.assertNotIn("address", report["rows"][2])

    def test_symbolic_paths_do_not_imply_driver_validation(self):
        self.path.write_text("Name,Address,Type,Comment\nDemo,DB_Demo.Axis[1].Speed,REAL,转速\n"
                             "Local,LW-10,INT,模拟\n", encoding="utf-8")
        self.store.import_file(self.path.name)
        controls = [dict(type="numeric", label="转速"), dict(type="numeric", tag="Local")]
        report = self.preview(controls, "symbolic")
        self.assertEqual(report["rows"][0]["address"], "DB_Demo.Axis[1].Speed")
        self.assertFalse(report["editor_verified"])
        self.assertEqual(report["rows"][1]["status"], "blocked")
        self.assertEqual(self.preview(controls)["counts"], {"blocked": 2})
        self.assertEqual(self.preview(controls, tag_table=self.table_id)["counts"], {"unmatched": 2})

    def test_generic_identifiers_matching_absolute_s7_registers_are_not_symbolic_candidates(self):
        self.path.write_text("Name,Address,Type,Access\n"
                             "Input,IB12,BYTE,RO\nOutput,QD10,DINT,RW\nDouble,ID2,DINT,RO\n"
                             "Member,DB_Demo.IB12,BYTE,RO\n", encoding="utf8")
        self.store.import_file(self.path.name)
        controls = [dict(type="numeric", tag=t, input_enabled=False)
                    for t in ("Input", "Output", "Double", "Member")]
        rows = self.preview(controls, "symbolic")["rows"]
        for row in rows[:3]:
            self.assertEqual(row["status"], "blocked")
            self.assertNotIn("binding_tag", row)
            self.assertNotIn("address", row)
        self.assertEqual(rows[3]["address"], "DB_Demo.IB12")

    def test_preview_input_constraints(self):
        for controls in [[], [dict(type="bit_lamp", tag="")], [dict(type="numeric", input_enabled="false")],
                         [dict(type="bit_lamp", tag="Running", write=True)], [dict(type="bit_lamp")]*501]:
            with self.assertRaises(ValidationError):
                self.preview(controls)

    def test_duplicate_names_scoped_by_device_and_atomic_rejection(self):
        self.path.write_text("name,device,address,type\nSpeed,DemoA,MW2,INT\n"
                             "Speed,DemoB,MD4,REAL\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "device_filter"):
            self.store.import_file(**self.source)
        for alias, expected in [(" demoa ", "MW-2"), ("DemoB", "MD-4")]:
            summary = self.store.import_file(**self.source, device_filter=alias)
            self.assertEqual(summary["total"], 1)
            self.assertEqual(summary["device_filter"].casefold(), alias.strip().casefold())
            table = self.store.load(summary["table_id"])
            self.assertEqual(table["tags"][0]["register_address"], expected)
        for bad in ("", "DemoC", 1):
            with self.assertRaises(ValueError):
                self.store.import_file(**self.source, device_filter=bad)
        self.path.write_text("name,device,address,type\nA,DemoA,M0.0,BOOL\nB,,M0.1,BOOL\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "第 3 行"):
            self.store.import_file(**self.source, device_filter="DemoA")
        self.assertEqual(self.store.load()["table_id"], summary["table_id"])

    def test_compatible_8_16_and_32_bit_storage_only(self):
        for address, declared, bits in (("MB1", "BYTE", 8), ("DB5.DBB4", "SINT", 8), ("IB0", "USINT", 8),
                                        ("DB1.DBW2", "INT", 16), ("DB1.DBD2", "REAL", 32)):
            self.path.write_text(f"name,address,type\nTest,{address},{declared}\n", encoding="utf-8")
            self.store.import_file(**self.source)
            row, = self.preview([dict(type="numeric", tag="Test", input_enabled=False)])["rows"]
            self.assertEqual(row["storage_bits"], bits)
            self.assertEqual(row["device_source"], "request")
        for address, declared in (("MB1", "INT"), ("DB1.DBB4", "WORD"), ("MW2", "USINT"),
                                  ("QW4", "BYTE"), ("DB1.DBW2", "STRING[1]")):
            with self.subTest(address=address), self.assertRaisesRegex(ValueError, "第 2 行"):
                parse_plc_tags(f"name,address,type\nTest,{address},{declared}".encode(),
                               address_mode="s7_absolute")

    def test_conflicts_use_physical_range_not_formatted_register(self):
        text = ("name,address,type\nWide,DB1.DBD0,REAL\nWord,DB1.DBW2,WORD\n"
                "Flag,DB1.DBX3.7,BOOL\nNext,DB1.DBX4.0,BOOL\nOther,DB2.DBX3.7,BOOL\n"
                "Output,%A3.7,BOOL\nOutputByte,QB3,BYTE\nMemory,M3.7,BOOL\n")
        self.path.write_text(text, encoding="utf-8")
        self.store.import_file(**self.source)
        controls = [dict(tag=tag, type="numeric" if tag in {"Wide", "Word", "OutputByte"} else "bit_switch")
                    for tag in ("Wide", "Word", "Flag", "Next", "Other", "Output", "OutputByte", "Memory")]
        controls.append(dict(type="numeric", tag="Wide", input_enabled=False))
        report = self.preview(controls)
        self.assertEqual(report["counts"], {"candidate": 4, "conflict": 5})
        for pos, others in {1: [2, 3], 2: [1, 3], 3: [1, 2], 6: [7], 7: [6]}.items():
            row = report["rows"][pos-1]
            self.assertEqual(row["conflicts_with"], others)
            self.assertNotIn("address", row)
            self.assertNotIn("binding_tag", row)
        self.assertFalse(report["rows"][-1]["writing"])

    def test_symbolic_conflicts_bounded_and_permissions_shared_with_binding(self):
        self.path.write_text("name,address,type,access\nDemo,DB_Train.Axis[1].Start,BOOL,RW\n"
                             "Locked,DB_Train.Axis[2].Start,BOOL,RO\n", encoding="utf-8")
        self.store.import_file(self.path.name)
        repeated = dict(type="bit_switch", tag="Demo")
        locked = dict(type="bit_switch", tag="Locked")
        report = self.preview([repeated] * 499 + [locked], "symbolic")
        self.assertEqual(report["counts"], {"conflict": 499, "blocked": 1})
        self.assertEqual(report["rows"][0]["conflict_count"], 498)
        self.assertEqual(report["rows"][0]["conflicts_with"], list(range(2, 10)))
        with self.assertRaisesRegex(ValueError, "只读"):
            bind_plc_tags([dict(locked, device="DemoA")], table=self.store.load())

    def test_alias_collision_preserves_usable_selector_and_ambiguity(self):
        self.path.write_text("name,device,address,type,comment\nM0.0,DemoA,M0.1,BOOL,反馈\n"
                             "Demo,,M0.0,BOOL,备用\n", encoding="utf-8")
        self.store.import_file(**self.source)
        caption, collision = self.preview([dict(type="bit_lamp", label="反馈"),
                                           dict(type="bit_lamp", tag="M0.0")])["rows"]
        self.assertEqual(collision["status"], "ambiguous")
        self.assertEqual(caption["binding_tag"], "M0.1")
        self.assertEqual(caption["matched_by"], "comment")
        target = dict(type="bit_lamp", tag=caption["binding_tag"], device="DemoA")
        self.assertEqual(bind_plc_tags([target], table=self.store.load())["widgets"][0]["address"],
                         caption["address"])

    def test_cached_byte_and_explicit_format_mismatch_rejected_before_write(self):
        for props in ({"blob_properties": {"data_format": "16-bit Unsigned"}},
                      {"properties": {"格式": {"1952": "32-bit Signed"}}}):
            with self.assertRaisesRegex(ValueError, "格式"):
                bind_plc_tags([dict(type="numeric", tag="Speed", **props)], table=self.store.load())
        table = self.store.load()
        table["tags"][3]["plc_data_type"] = "BYTE"
        with self.assertRaisesRegex(ValueError, "字节"):
            bind_plc_tags([dict(type="numeric", tag="Setpoint")], table=table)

    def test_rest_mcp_cli_and_portable_route_agree_without_writing(self):
        from mcp_cli import invoke_tool
        executor = EBProExecutor()
        executor.asset_inbox = self.root
        app = create_app(executor, "s7-test")
        request = dict(device="DemoA", addressing="absolute", tag_table=self.table_id,
                       controls=[dict(type="bit_switch", label="启动")])
        route = "/api/tags/preview-s7"
        self.assertEqual(TOOL_ROUTES["preview_s7_bindings"], ("POST", route, False))
        catalog = Path(__file__).resolve().parents[1] / "packaging/deepseek-folder/MCP/tool-routes.json"
        self.assertEqual(json.loads(catalog.read_text(encoding="utf-8"))["preview_s7_bindings"],
                         ["POST", route, False])
        with patch.object(executor, "place_widgets") as place, TestClient(
                app, base_url="http://127.0.0.1") as client:
            self.assertEqual(client.post(route, json=request).status_code, 401)
            client.headers["X-API-Key"] = "s7-test"
            imported = client.post("/api/tags/import", json=self.source)
            self.assertEqual(imported.json()["table_id"], self.table_id)
            mcp = app.state.mcp
            self.assertIn(self.table_id, str(asyncio.run(mcp.call_tool("import_plc_tags", self.source))))
            scoped = dict(self.source, device_filter="demoB")
            selected = client.post("/api/tags/import", json=scoped).json()
            self.assertEqual((selected["total"], selected["device_filter"]), (1, "DemoB"))
            self.assertIn(selected["table_id"], str(asyncio.run(mcp.call_tool("import_plc_tags", scoped))))
            result = client.post(route, json=request)
            self.assertEqual(result.status_code, 200, result.text)
            response = asyncio.run(mcp.call_tool("preview_s7_bindings", request))
            self.assertEqual(result.json(), json.loads(response[0].text))
            with (patch("mcp_cli._ensure_service_endpoint"),
                  patch("mcp_cli._resolve_api_key", return_value="s7-test"),
                  patch("mcp_cli._http_json", return_value=result.json()) as send):
                self.assertEqual(invoke_tool("preview_s7_bindings", request), result.json())
                self.assertEqual(send.call_args.args[0], "POST")
                self.assertTrue(send.call_args.args[1].endswith(route))
                self.assertEqual(send.call_args.kwargs["body"], request)
            self.assertEqual(result.json()["rows"][0]["address"], "DBnBit-100001")
            self.assertEqual(client.post(route, json=dict(request, controls=[])).status_code, 422)
            place.assert_not_called()
