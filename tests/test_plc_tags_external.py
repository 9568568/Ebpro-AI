"""External register resolution must stay distinct from Local HMI demo CSVs."""
import csv
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from core.plc_tags import PLCTagStore, bind_plc_tags, parse_plc_tags


POINTS = """Name,Device,Address,Type,Access
RunFlag,PLC,X10000,BOOL,RO
AlarmBit,PLC,Y10000,BOOL,RO
MotorCmd,PLC,HM0,BOOL,RO
TempPV,PLC,HD0,INT,RO
"""
CONTROLS = [dict(type="bit_lamp", tag=tag) for tag in ("RunFlag", "AlarmBit", "MotorCmd")] + [
    dict(type="numeric", tag="TempPV", properties={"一般属性": {"1206": False}})]


class ExternalTagImportTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = PLCTagStore(self.root)
        self.source = self.root / "Demo.csv"
        self.source.write_text(POINTS, encoding="utf-8")

    def test_untyped_table_keeps_raw_addresses_and_warns_before_binding(self):
        summary = self.store.import_file(self.source.name)
        self.assertEqual(summary, self.store.list()["tables"][0])
        self.assertEqual(summary["weintek_csv_purpose"], "local_demo")
        self.assertIn("本机演示", summary["weintek_csv_note"])
        self.assertEqual(summary["unresolved_external_count"], 4)
        self.assertIn("driver='xd'", summary["warnings"][0])
        self.assertNotIn("西门子", summary["warnings"][0])
        table = self.store.load()
        self.assertEqual([p["address"] for p in table["tags"]], ["X10000", "Y10000", "HM0", "HD0"])
        self.assertTrue(all("register_address" not in p and p["device"] == "PLC" for p in table["tags"]))
        for control in CONTROLS:
            with self.subTest(tag=control["tag"]), self.assertRaisesRegex(ValueError, "driver='xd'") as failure:
                bind_plc_tags([control], table=table)
            self.assertNotIn("西门子", str(failure.exception))

    def test_typed_table_binds_all_four_addresses_despite_local_csv(self):
        for driver in ("xd", "XINJE MTX XD/XL Series"):
            with self.subTest(driver=driver):
                summary = self.store.import_file(self.source.name, driver=driver)
                self.assertEqual(summary["unresolved_external_count"], 0)
                self.assertEqual(summary["warnings"], [])
                with (self.root / summary["weintek_csv"]).open(encoding="utf-8-sig", newline="") as stream:
                    self.assertEqual(next(csv.reader(stream)), ["RunFlag", "Local HMI", "LB", "0", "", "Bit"])
                result = bind_plc_tags(CONTROLS, table=self.store.load())
                self.assertEqual([(w["device"], w["address"]) for w in result["widgets"]],
                                 [("PLC", a) for a in ("X-10000", "Y-10000", "HM-0", "HD-0")])
                self.assertFalse(any("local_mapping" in b for b in result["tag_bindings"]))

    def test_device_alias_does_not_choose_a_driver_or_enable_demo_mapping(self):
        for device in ("", "XINJE MTX XD/XL Series"):
            with self.subTest(device=device):
                table = dict(tags=parse_plc_tags(POINTS.replace(",PLC,", f",{device},").encode()))
                with self.assertRaisesRegex(ValueError, "driver='xd'"):
                    bind_plc_tags(CONTROLS, table=table)
                demo = bind_plc_tags(CONTROLS, table=table, local_demo=True)
                self.assertTrue(all(b["local_mapping"] for b in demo["tag_bindings"]))
        block = dict(type="header_bar", tag="RunFlag")
        for driver in (None, "xd"):
            table = dict(tags=parse_plc_tags(POINTS.encode(), driver=driver))
            with self.assertRaisesRegex(ValueError, "独立控件"):
                bind_plc_tags(blocks=[block], table=table)
            demo = bind_plc_tags(blocks=[block], table=table, local_demo=True)
            self.assertEqual(demo["blocks"][0]["status_address"], "LB-0")

    def test_unresolved_count_covers_rows_after_preview_and_excludes_known_addresses(self):
        local = "".join(f"RunFlag{i},,LB-{i},BOOL\n" for i in range(8))
        self.source.write_text("Name,Device,Address,Type\n" + local
                               + "AlarmBit,DemoA,0x1,BOOL\nMotorCmd,DemoB,MAIN.MotorCmd,BOOL\n"
                                 "TempPV,DemoC,MW10,INT\nSpeedSP,DemoD,HD0,INT\n", encoding="utf-8")
        summary = self.store.import_local_file(self.source)
        self.assertEqual(len(summary["preview"]), 8)
        self.assertEqual(summary["unresolved_external_count"], 2)
        self.assertIn("s7_absolute", summary["warnings"][0])
        self.assertIn("driver='xd'", summary["warnings"][0])
