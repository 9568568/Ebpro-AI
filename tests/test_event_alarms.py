from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from core.editor_workbook import verify_workbook_append, workbook_rows, write_workbook
from core.event_alarms import build_event_alarms_xlsx


class EventAlarmsTests(unittest.TestCase):
    def test_mt8106il_export_accepts_model_98_with_the_same_170_columns(self):
        from core.ebpro_table_import import _missing_records

        fixture = Path(__file__).with_name("fixtures") / "ebpro_event_alarms_v1.xlsx"
        with TemporaryDirectory() as directory:
            incoming = build_event_alarms_xlsx([dict(address="LB-140", message="演示报警", trigger="ON")],
                                               Path(directory) / "input.xlsx")
            rows = workbook_rows(incoming)
            self.assertEqual(rows[1], workbook_rows(fixture)[1])
            self.assertEqual(len(rows[1]), 170)
            rows[0] = ["VERSION", "3", "HARDWARE_VERSION", "98"]
            actual = write_workbook(rows, Path(directory) / "export.xlsx", sheet_name="Event")
            self.assertEqual(verify_workbook_append("alarms", None, incoming, actual)["indices"], [1])
            self.assertEqual(_missing_records("alarms", workbook_rows(incoming), actual)[:2], ([1], 0))
            rows[1][2] = "changed"
            write_workbook(rows, actual, sheet_name="Event")
            with self.assertRaisesRegex(RuntimeError, "表头"):
                verify_workbook_append("alarms", None, incoming, actual)

    def test_tk_export_accepts_model_stamp_but_keeps_all_other_checks(self):
        from core.ebpro_table_import import _missing_records
        actual = Path(__file__).with_name("fixtures") / "ebpro_event_alarms_tk8071ip.xlsx"
        with TemporaryDirectory() as directory:
            incoming = build_event_alarms_xlsx([dict(address="LB-10", message="测试告警", trigger="ON")],
                                               Path(directory) / "input.xlsx")
            self.assertEqual(verify_workbook_append("alarms", None, incoming, actual)["indices"], [1])
            self.assertEqual(_missing_records("alarms", workbook_rows(incoming), actual)[:2], ([1], 0))
            for row, col in ((0, 1), (0, 3), (1, 5), (2, 20)):
                rows = workbook_rows(actual)
                rows[row][col] = "different"
                changed = write_workbook(rows, Path(directory) / "changed.xlsx", sheet_name="Event")
                with self.subTest(row=row, col=col), self.assertRaises(RuntimeError):
                    verify_workbook_append("alarms", None, incoming, changed)

    def test_append_checks_every_column_of_existing_and_new_records(self):
        first = dict(address="LB-10", message="过热", trigger="ON")
        second = dict(address="LB-11", message="冷却水压低", trigger="OFF", category=3, color="#BC314F")
        with TemporaryDirectory() as directory:
            before, incoming, after = [Path(directory) / f"{n}.xlsx" for n in ("已有", "新增", "回读")]
            build_event_alarms_xlsx([first], before)
            build_event_alarms_xlsx([second], incoming)
            build_event_alarms_xlsx([first, second], after)
            _, header, entry = workbook_rows(incoming)
            self.assertEqual(entry[header.index("触发条件")], "bt: 0")
            self.assertEqual(entry[header.index("颜色")], "188:49:79")
            self.assertEqual(verify_workbook_append("alarms", before, incoming, after)["indices"], [2])
            rows = workbook_rows(after)
            rows[-1][-1] = "changed"
            write_workbook(rows, after, sheet_name="Event")
            with self.assertRaisesRegex(RuntimeError, "新增"):
                verify_workbook_append("alarms", before, incoming, after)
            rows[2][0] = "1: Category 1"
            write_workbook(rows, after, sheet_name="Event")
            with self.assertRaisesRegex(RuntimeError, "原有"):
                verify_workbook_append("alarms", before, incoming, after)

    def test_official_export_has_same_parts_headers_defaults_and_cell_types(self):
        fixture = Path(__file__).with_name("fixtures") / "ebpro_event_alarms_v1.xlsx"
        alarm = {"address": "LB-10", "message": "预热温度超限", "trigger": "ON"}
        entries = [alarm, dict(address="LB-11", message="循环泵未就绪", trigger="ON", category=1),
                   alarm, dict(address="LB-11", message="循环泵停止", trigger="ON", color="#FF0000")]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "事件.xlsx"
            self.assertEqual(build_event_alarms_xlsx(entries, path), path)
            self.assertEqual(workbook_rows(path), workbook_rows(fixture))
            with ZipFile(path) as output, ZipFile(fixture) as official:
                self.assertEqual(set(output.namelist()), set(official.namelist()))
                for part in official.namelist():
                    with self.subTest(part=part):
                        expected = ET.fromstring(official.read(part)).iter()
                        actual = ET.fromstring(output.read(part)).iter()
                        self.assertEqual([(n.tag, n.attrib, n.text) for n in actual],
                                         [(n.tag, n.attrib, n.text) for n in expected])

    def test_batch_keeps_each_address_condition_message_and_color(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "多条.xlsx"
            alarms = [dict(address=f"LB-{i}", message=f"=温度 <{i}> & 液位",
                           trigger="OFF" if i % 2 else "ON",
                           category=i % 256, color="#D15A23") for i in range(300)]
            build_event_alarms_xlsx(alarms, path)
            version, header, *rows = workbook_rows(path)
            self.assertEqual(version, ["VERSION", "3", "HARDWARE_VERSION", "44"])
            self.assertEqual(len(header), 170)
            self.assertEqual(len(rows), len(alarms))
            for i, (alarm, row) in enumerate(zip(alarms, rows)):
                record = dict(zip(header, row))
                self.assertEqual(record["地址 (读取地址)"], str(i))
                self.assertEqual(record["地址 (触发条件)"], str(i))
                self.assertEqual(record["类别"], f"{i % 256}: Category {i % 256}")
                self.assertEqual(record["触发条件"], "bt: 0" if i % 2 else "bt: 1")
                self.assertEqual(record["颜色"], "209:90:35")
                self.assertEqual(record["内容"], alarm["message"])

    def test_rejects_invalid_batch_before_replacing_destination(self):
        valid = dict(address="LB-12895", message="压力不足", trigger="OFF")
        invalid_fields = [
            {"address": "LW-20"}, {"address": "LB-12896"}, {"address": "10"}, {"address": True},
            {"category": -1}, {"category": 256}, {"category": True}, {"color": "123456"},
            {"color": "#1234ff99"}, {"trigger": 0}, {"trigger": "ON/OFF"},
            {"message": ""}, {"message": "异常\n消息"}, {"message": "\x00报警"},
            {"message": "a" * 32768}, {"unexpected": "value"},
        ]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "保留.xlsx"
            build_event_alarms_xlsx([valid], path)
            original = path.read_bytes()
            for batch in ([], [valid] * 10001, [valid, None], {},
                          *([valid, valid | changes] for changes in invalid_fields)):
                with self.assertRaises(ValueError):
                    build_event_alarms_xlsx(batch, path)
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(list(path.parent.iterdir()), [path])
