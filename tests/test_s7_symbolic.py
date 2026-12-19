"""Fictional exported S7 paths, no controller or editor required."""
import asyncio
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from core.ebpro_executor import EBProExecutor
from core.plc_tags import PLCTagStore
from core.s7_bindings import S7Preview, preview_s7_bindings
from core.s7_symbolic import parse_symbol_path
from server.api_mcp_server import create_app


class S7SymbolTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = PLCTagStore(self.root)

    def table(self, *points):
        path = self.root / "symbols.csv"
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["Name", "Address", "Device", "Type", "Access"])
            for row in points:
                name, address, *fields = row
                writer.writerow([name, address, *fields, *("DemoA", "BOOL", "RO")[len(fields):]])
        return self.store.import_file(path.name)["table_id"]

    def preview(self, *tags, controls=None):
        query = S7Preview(device="DemoA", addressing="symbolic",
                          controls=controls or [dict(type="bit_lamp", tag=t) for t in tags])
        return preview_s7_bindings(self.store, query)["rows"]

    def test_segments_preserve_quotes_unicode_signed_multidimensional_and_nested_indices(self):
        name = '"Cell.1"."轴[组]"[-2,3][0].Active'
        self.table(("Demo", name))
        row, = self.preview("Demo")
        self.assertEqual(row["address"], name)
        self.assertEqual(row["symbol_path"], [
            dict(name="Cell.1", quoted=True, indices=[]),
            dict(name="轴[组]", quoted=True, indices=[["-2", "3"], ["0"]]),
            dict(name="Active", quoted=False, indices=[]),
        ])
        for k in ("storage_bits", "register_address", "byte_offset", "can_plan_rebind"):
            self.assertNotIn(k, row)

    def test_incomplete_or_non_siemens_paths_have_no_parse_result(self):
        for value in ("", "Axis.", ".Axis", "Axis..Run", '" ".Run', '"Broken.Run', "Axis[1..3]",
                      "Axis[*]", "Axis[1,]", "Axis[1.2]", "Axis[３]", "DB1.DBX1.2", "ID2",
                      "VAR://Axis.Run", "Axis\n.Run", "A"*513, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_symbol_path(value)

    def test_quotes_and_index_spelling_can_never_resolve_an_ambiguous_table(self):
        self.table(("A", "Motor[1].Busy"), ("B", '"Motor"[01]."Busy"'),
                   ("C", "Motor[-0].Busy"), ("D", "Motor[0].Busy"),
                   ("E", "Motor[2].Busy"), ("F", 'Motor[2]."Busy"', "DemoB"))
        *conflicts, single = self.preview("A", "B", "C", "D", "E")
        self.assertEqual(single["address"], "Motor[2].Busy")
        for i, row in enumerate(conflicts):
            self.assertEqual(row["status"], "ambiguous")
            self.assertEqual(row["candidates"], ["A", "B"] if i < 2 else ["C", "D"])
            self.assertNotIn("binding_tag", row)
            self.assertNotIn("address", row)

    def test_quoted_dot_and_index_characters_are_not_structural(self):
        self.table(("Name", '"Line.A".Ready'), ("Nested", "Line.A.Ready"),
                   ("Literal", '"Axis[1]".Ready'), ("Array", "Axis[1].Ready"))
        rows = self.preview("Name", "Nested", "Literal", "Array")
        self.assertTrue(all(r["status"] == "candidate" for r in rows))
        self.assertEqual([len(r["symbol_path"]) for r in rows], [2, 3, 2, 2])
        self.assertFalse(rows[2]["symbol_path"][0]["indices"])
        self.assertEqual(rows[3]["symbol_path"][0]["indices"], [["1"]])

    def test_member_hints_never_bind_or_override_bad_explicit_references(self):
        self.table(*[(f"Axis{i}", f"DB_Rig.Axis[{i}].Run") for i in range(12)],
                   ("Unrelated", "DB_Outside.Run", "DemoB"), ("Only", "DB_Rig.Axis[1].Alarm"))
        many, explicit, one = self.preview(controls=[
            dict(type="bit_lamp", label="Run"), dict(type="bit_lamp", label="Run", tag="Unknown"),
            dict(type="bit_lamp", label="Alarm")])
        self.assertEqual(many["review_count"], 12)
        self.assertEqual(len(many["review_names"]), 8)
        self.assertEqual(many["review_paths"], [f"DB_Rig.Axis[{i}].Run" for i in range(8)])
        self.assertNotIn("review_names", explicit)
        self.assertEqual(one["review_names"], ["Only"])
        self.assertEqual(one["review_paths"], ["DB_Rig.Axis[1].Alarm"])
        for row in (many, explicit, one):
            self.assertEqual(row["status"], "unmatched")
            self.assertNotIn("binding_tag", row)
            self.assertNotIn("address", row)

    def test_leaf_hints_on_existing_page_combine_label_and_description_without_double_counting(self):
        self.table(("Drive", "DB_1.Run"), ("Fan", "DB_2.Run"), ("Jam", "DB_2.Fault"))
        target = dict(project="Demo.emtp", window_no=34)
        identity = dict(**target, scope="DemoSession", snapshot="DemoSnapshot")
        widgets = [dict(type="bit_lamp", description="Run", label=label, x=20+40*i, y=10,
                        width=30, height=20, device="Local HMI", address=f"LB-{i}",
                        object_ref=dict(**identity, layer=i, fingerprint=f"Demo{i}"))
                   for i, label in enumerate(("Fault", "RUN", "Drive"))]
        canvas = dict(**identity, verified_objects=True, widgets=widgets, count=len(widgets))
        result = preview_s7_bindings(self.store, S7Preview(device="DemoA", addressing="symbolic", canvas=target),
                                     read_canvas=lambda **kw: canvas)
        combined, repeated, exact = result["rows"]
        self.assertEqual(combined["review_paths"], ["DB_1.Run", "DB_2.Run", "DB_2.Fault"])
        self.assertEqual(repeated["review_count"], 2)
        self.assertEqual(exact["address"], "DB_1.Run")
        self.assertFalse(exact["can_plan_rebind"])
        self.assertIn("符号", exact["rebind_limit"])
        self.assertEqual(result["counts"], {"candidate": 1, "unmatched": 2})

    def test_vendor_symbol_tables_and_mixed_cached_fields_fail_closed(self):
        (self.root/"other.tpy").write_text(
            '<PlcProjectInfo><DataTypes/><Symbols><Symbol><Name>Demo.Run</Name>'
            '<Type>BOOL</Type></Symbol></Symbols></PlcProjectInfo>', encoding="utf-8")
        self.store.import_file("other.tpy")
        row, = self.preview("Demo.Run")
        self.assertEqual(row["status"], "blocked")
        self.assertIn("其他厂商", row["reason"])
        self.table(("Name", "Demo.Run"))
        for changes in (dict(host="Other"), dict(type_class="Bool"), dict(register_address="M-1"),
                        dict(original_address="Other.Run"), dict(plc_data_type="BOOL")):
            table = self.store.load()
            table["tags"][0].update(changes)
            with patch.object(self.store, "load", return_value=table):
                row, = self.preview("Name")
                self.assertEqual(row["status"], "blocked")
                self.assertNotIn("binding_tag", row)

    def test_service_returns_same_read_only_evidence_without_touching_editor(self):
        from mcp_cli import invoke_tool
        table_id = self.table(("Pressure", 'DB_Line."Loop.2"[-1,3].PV', "DemoA", "REAL", "RO"))
        executor = EBProExecutor()
        executor.asset_inbox = self.root
        app = create_app(executor, "demo-key")
        request = dict(device="DemoA", addressing="symbolic", tag_table=table_id,
                       controls=[dict(type="numeric", tag="Pressure", input_enabled=False),
                                 dict(type="numeric", tag="Pressure", input_enabled=True)])
        with (TestClient(app, base_url="http://127.0.0.1", headers={"X-API-Key": "demo-key"}) as client,
              patch.object(executor, "_main_window") as main,
              patch.object(executor, "place_widgets") as place,
              patch("mcp_cli._ensure_service_endpoint"),
              patch("mcp_cli._resolve_api_key", return_value="demo-key"),
              patch("mcp_cli._http_json", side_effect=lambda method, url, key, body, **kw:
                    client.request(method, url, json=body).json())):
            report = client.post("/api/tags/preview-s7", json=request).json()
            self.assertEqual(report["counts"], {"candidate": 1, "blocked": 1})
            self.assertEqual(report["rows"][0]["symbol_path"][1]["indices"], [["-1", "3"]])
            self.assertTrue(report["preview_only"])
            self.assertFalse(report["editor_verified"])
            reply = asyncio.run(app.state.mcp.call_tool("preview_s7_bindings", request))
            self.assertEqual(report, json.loads(reply[0].text))
            self.assertEqual(report, invoke_tool("preview_s7_bindings", request))
            main.assert_not_called()
            place.assert_not_called()

    def test_guide_fixture_returns_only_explicit_leaf_or_full_name_selections(self):
        fixture = Path(__file__).parent / "fixtures" / "s7_symbol_paths.csv"
        (self.root / fixture.name).write_bytes(fixture.read_bytes())
        self.store.import_file(fixture.name)
        items = [dict(type="bit_lamp", label="Running"), dict(type="bit_lamp", tag="Line1Running"),
                 dict(type="numeric", tag="ProcessValue", input_enabled=False),
                 dict(type="numeric", tag="AxisSpeed", input_enabled=True),
                 dict(type="bit_lamp", tag="Spare")]
        hint, lamp, number, denied, other = self.preview(controls=items)
        self.assertEqual(hint["review_names"], ["Line1Running", "Line2Running"])
        self.assertEqual(hint["status"], "unmatched")
        self.assertEqual(lamp["address"], '"Line.1".Axis[-1,2].Running')
        self.assertEqual(number["symbol_path"][1], dict(name="Loop.2", quoted=True, indices=[["0"], ["1"]]))
        self.assertEqual(denied["status"], "blocked")
        self.assertEqual(other["status"], "unmatched")
