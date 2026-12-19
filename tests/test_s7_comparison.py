"""Two fictional exports compared against original 421s canvas samples."""
import asyncio
from contextlib import nullcontext
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile

from fastapi.testclient import TestClient
from pydantic import ValidationError

from core import ebpro_canvas_reader as reader
from core.ebpro_executor import EBProExecutor
from core.hmi_backend import WeintekBackend
from core.plc_tags import PLCTagStore
from core.s7_bindings import S7Preview, preview_s7_bindings
from server.api_mcp_server import create_app
from tests.test_s7_canvas import page, TARGET


FIXTURES = Path(__file__).parent / "fixtures"


class TableChangeTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = PLCTagStore(tmp.name)
        self.executor = EBProExecutor()
        self.executor.asset_inbox = self.store.inbox
        self.params = dict(device="BenchS7", addressing="absolute", canvas=TARGET,
                           baseline_tag_table=self.load("v1.csv", "Ready,BenchS7,M0.7,BOOL,RO"),
                           tag_table=self.load("v2.csv", "Ready,BenchS7,M1.0,BOOL,RO"))
        self.canvas = page(dict(device="BenchS7", address="M-7"))
        self.canvas.update(s7_absolute_devices=["BenchS7"])
        self.canvas["widgets"][0]["object_ref"]["s7_other_fields"] = "fixture"
        self.read = Mock(return_value=self.canvas)

    def load(self, filename, data):
        source = self.store.inbox / filename
        source.write_text("Name,Device,Address,Type,Access\n" + data + "\n", encoding="utf8")
        return self.store.import_file(filename, address_mode="s7_absolute")["table_id"]

    def compare(self, **extra):
        return preview_s7_bindings(self.store, S7Preview(**(self.params | extra)), read_canvas=self.read)

    def test_real_421s_addresses_and_reordered_table_names_match_after_reopen(self):
        main = SimpleNamespace(Name="EasyBuilder Pro : Practice.emtp - [198 - Bench 198]",
                               NativeWindowHandle=0, ProcessId=42)
        boxes = [(23, x, y, x+59, y+43) for y in (38, 136) for x in (570, 648, 726, 804)]
        old, new = [self.store.import_local_file(FIXTURES / f"s7_{name}.csv",
                                                address_mode="s7_absolute")["table_id"]
                    for name in ("before", "after")]
        with (ZipFile(FIXTURES / "421s_s7_audit.zip") as archive,
              patch.object(reader, "_editor", return_value=nullcontext((None, main))),
              patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "enumerate_canvas_native", return_value=boxes),
              patch.object(reader, "read_canvas_native") as raw):
            raw.return_value = archive.read("before.bin")
            self.read.return_value = reader.read_active_canvas(self.executor, s7_evidence=True)
            report = self.compare(canvas=dict(project="Practice.emtp", window_no=198),
                                  baseline_tag_table=old, tag_table=new)
            raw.return_value = archive.read("reopened.bin")
            reopened = reader.read_active_canvas(self.executor, s7_evidence=True)
        self.assertEqual(report["canvas"]["table_change_counts"], {"moved": 4, "unchanged": 4})
        self.assertTrue(report["rows"][1]["table_change"]["comment_changed"])
        self.assertTrue(report["rows"][3]["table_change"]["access_changed"])
        self.assertEqual(report["baseline_tag_table"], old)
        for row, actual in zip(report["rows"], reopened["widgets"], strict=True):
            self.assertEqual(row["table_change"]["target_register"], actual["address"])
            self.assertNotIn("binding_tag", row)
            self.assertNotIn("address", row)
            self.assertNotIn("can_plan_rebind", row)

    def test_no_guess_from_reused_address_case_collisions_or_unsafe_target(self):
        for data, expected in [
                ("NewName,BenchS7,M0.7,BOOL,RO", "missing"),
                ("READY,BenchS7,M1.2,BOOL,RO", "ambiguous"),
                ("Ready,BenchS7,M1.2,BOOL,RO\nAlias,,M1.2,BOOL,RO", "ambiguous"),
                ("Ready,BenchS7,M1.2,BOOL,WO", "blocked"),
                ("Ready,BenchS7,MW12,INT,RO", "blocked"),
                ("Ready,DemoB,M1.2,BOOL,RO\nOther,BenchS7,M1.3,BOOL,RO", "missing")]:
            with self.subTest(data=data):
                result = self.compare(tag_table=self.load("test.csv", data))
                row = result["rows"][0]
                self.assertEqual(row["table_change"]["status"], expected)
                self.assertNotIn("target_register", row["table_change"])
                self.assertNotIn("binding_tag", row)
        old = self.load("swap.csv", "Ready,BenchS7,M0.7,BOOL,RO\nOther,BenchS7,M1.0,BOOL,RO")
        new = self.load("new.csv", "Ready,,M1.0,BOOL,RO\nOther,BenchS7,M0.7,BOOL,RO")
        row = self.compare(baseline_tag_table=old, tag_table=new)["rows"][0]
        change = row["table_change"]
        self.assertEqual(change["status"], "moved")
        self.assertEqual(change["reused_by"], "Other")
        self.assertEqual(change["formerly_used_by"], ["Other"])
        self.assertTrue(change["verify_device"])
        self.assertEqual(row["current_point"]["tag"], "Other")
        self.assertEqual(change["baseline_point"]["tag"], "Ready")

    def test_covering_words_are_reported_by_version_and_byte_in_the_right_db(self):
        old = self.load("old.csv", "Ready,BenchS7,M0.7,BOOL,RO\n"
                        "Original,BenchS7,MW0,INT,RO\nOther,BenchS7,DB2.DBW0,INT,RW")
        new = self.load("new.csv", "Ready,BenchS7,DB1.DBX1.3,BOOL,RO\n"
                        "Output,BenchS7,DB1.DBD0,DINT,RW\nSource,BenchS7,MB0,BYTE,RO")
        row = self.compare(baseline_tag_table=old, tag_table=new)["rows"][0]
        change = row["table_change"]
        self.assertEqual(change["status"], "moved")
        self.assertEqual(change["shared_words"], [
            dict(side="source", version="baseline", tags=["Original"]),
            dict(side="source", version="current", tags=["Source"]),
            dict(side="target", version="current", tags=["Output"]),
        ])
        self.assertNotIn("binding_tag", row)

    def test_name_that_is_another_address_cannot_supply_a_selector(self):
        old = self.load("old.csv", "Q3.4,BenchS7,M0.7,BOOL,RO")
        new = self.load("new.csv", "Q3.4,BenchS7,M1.0,BOOL,RO\nOther,BenchS7,Q3.4,BOOL,RO")
        change = self.compare(baseline_tag_table=old, tag_table=new)["rows"][0]["table_change"]
        self.assertEqual(change["status"], "ambiguous")
        self.assertNotIn("target_register", change)

    def test_old_address_must_be_unique_and_verified(self):
        for data, status in [("Other,BenchS7,I0.7,BOOL,RO", "not_listed"),
                             ("Ready,BenchS7,M0.7,BOOL,WO", "blocked"),
                             ("Ready,BenchS7,M0.7,BOOL,RO\nOther,,M0.7,BOOL,RO", "ambiguous")]:
            row = self.compare(baseline_tag_table=self.load("old.csv", data))["rows"][0]
            self.assertEqual(row["table_change"]["status"], status)
        self.read.return_value = dict(self.canvas, verified_objects=False)
        self.assertEqual(self.compare()["canvas"]["table_change_counts"], {})
        self.assertNotIn("table_change", self.compare()["rows"][0])
        self.read.return_value = page(dict(device="Local HMI", address="LB-0"))
        self.assertNotIn("table_change", self.compare()["rows"][0])

    def test_bad_request_or_incompatible_table_stops_before_editor_read(self):
        for invalid in (dict(addressing="symbolic"), dict(tag_table=None),
                        dict(baseline_tag_table=self.params["tag_table"]),
                        dict(canvas=None, controls=[{"type": "bit_lamp", "tag": "Ready"}])):
            with self.assertRaises(ValidationError):
                self.compare(**invalid)
        with self.assertRaisesRegex(ValueError, "设备"):
            self.compare(device="Other")
        wrong = self.store.import_file("v1.csv")["table_id"]
        with self.assertRaisesRegex(ValueError, "绝对地址"):
            self.compare(baseline_tag_table=wrong)
        self.read.assert_not_called()

    def test_cli_mcp_rest_use_identical_comparison_and_never_apply(self):
        from mcp_cli import invoke_tool
        app = create_app(self.executor, "demo-key")
        with (patch.object(WeintekBackend, "read_active_canvas", return_value=self.canvas),
              patch.object(self.executor, "apply_hmi_change") as write,
              TestClient(app, base_url="http://127.0.0.1", headers={"X-API-Key": "demo-key"}) as client):
            rest = client.post("/api/tags/preview-s7", json=self.params)
            self.assertEqual(rest.status_code, 200, rest.text)
            mcp = asyncio.run(app.state.mcp.call_tool("preview_s7_bindings", self.params))
            self.assertEqual(json.loads(mcp[0].text), rest.json())
            with (patch("mcp_cli._ensure_service_endpoint"),
                  patch("mcp_cli._resolve_api_key", return_value="demo-key"),
                  patch("mcp_cli._http_json", side_effect=lambda method, url, key, body, **kw:
                        client.request(method, url, json=body).json())):
                self.assertEqual(invoke_tool("preview_s7_bindings", self.params), rest.json())
            write.assert_not_called()
