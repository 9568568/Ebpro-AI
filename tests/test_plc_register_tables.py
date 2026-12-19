"""Tests for vendor register tables. All devices and tag names are fictional."""
from contextlib import ExitStack, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, Mock, patch

from core.ebpro_executor import EBProExecutor
from core.plc_batch import ExternalBatch
from core.plc_registers import h3u_register, s7_register
from core.plc_tags import PLCTagStore, bind_plc_tags, parse_plc_tags
from tests.test_plc_tags import point_workbook


H3U_CSV = (
    "设备,名称,地址,类型,注释,来源\n"
    "练习设备,模拟输入,X7,BOOL,示例,离线\n"
    "练习设备,模拟输出,Y40,BOOL,示例,离线\n"
    "练习设备,联锁允许,T12,BOOL,示例,离线\n"
    "练习设备,设定示例,D2000,INT,示例,离线\n"
)


class RegisterTablesTests(unittest.TestCase):
    def test_six_columns_and_encodings(self):
        for encoding in ("utf-8", "utf-8-sig", "gb18030"):
            with self.subTest(encoding=encoding):
                table = {"tags": parse_plc_tags(H3U_CSV.encode(encoding), suffix=".csv")}
                self.assertEqual([(p["register_address"], p["kind"]) for p in table["tags"]],
                                 [("X-7", "bit"), ("Y-40", "bit"), ("T_Bit-12", "bit"), ("D-2000", "word")])
                self.assertEqual(table["tags"][0]["source"], "离线")
                widgets = [
                    dict(type="bit_switch", device="练习设备", tag="模拟输出", properties={"安全": {"tag": "联锁允许"}}),
                    dict(type="numeric", device="练习设备", tag="设定示例"),
                ]
                switch, numeric = bind_plc_tags(widgets, table=table)["widgets"]
                self.assertEqual(switch["address"], "Y-40")
                self.assertEqual(switch["properties"]["安全"], {"device": "练习设备", "address": "T_Bit-12"})
                self.assertEqual(numeric["address"], "D-2000")
                self.assertEqual(numeric["properties"]["格式"]["1952"], "16-bit Signed")

    def test_aliases_and_invalid_octal_import_is_atomic(self):
        with TemporaryDirectory() as folder:
            source = Path(folder, "training.csv")
            header = "PLC Device,Variable Name,Register Address,Data Type,Remarks,Origin\n"
            source.write_text(header + "PracticeH3U,DemoOn,Y377,BOOL,,Archive\n", encoding="utf-8")
            store = PLCTagStore(folder)
            summary = store.import_file(source.name)
            source.write_text(header + "PracticeH3U,DemoOn,Y378,BOOL,,Archive\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "第 2 行.*八进制"):
                store.import_file(source.name)
            self.assertEqual(store.load()["table_id"], summary["table_id"])

    def test_h3u_limits_use_octal_indices_and_decimal_word_span(self):
        self.assertEqual(h3u_register("X0377").editor, "X-377")
        self.assertEqual(h3u_register("M7679").editor, "M-7679")
        self.assertEqual(h3u_register("M8000").editor, "M8000-8000")
        self.assertEqual(h3u_register("T511", kind="bit").editor, "T_Bit-511")
        self.assertEqual(h3u_register("D8510", words=2).editor, "D-8510")
        for address, kind, words in [
            ("X400", None, 1), ("Y9", None, 1), ("M7680", None, 1), ("M8512", None, 1),
            ("T512", "bit", 1), ("D8511", "word", 2), ("D8512", "word", 1), ("D2", "bit", 1),
        ]:
            with self.subTest(address=address), self.assertRaises(ValueError):
                h3u_register(address, kind=kind, words=words)

    def test_tia_csv_and_sdf_resolve_absolute_addresses(self):
        examples = [
            (".csv", "Name,Path,Data Type,Logical Address,Comment\nDemoFloat,Test,Real,%DB1.DBD2,Sample\n"),
            (".sdf", '"DemoFloat","DB1.DBD2","REAL","Sample"\n'),
            (".sdf", '"DemoFloat","Test","Real","%DB1.DBD2","Sample","true","true","true","",""\n'),
        ]
        for suffix, data in examples:
            with self.subTest(suffix=suffix, data=data):
                table = {"tags": parse_plc_tags(data.encode("utf-8-sig"), suffix=suffix)}
                controls = bind_plc_tags([dict(type="numeric", device="PracticeS7", tag="DemoFloat")], table=table)
                item, = controls["widgets"]
                self.assertEqual((item["device"], item["address"]), ("PracticeS7", "DBDn-10002"))
                self.assertEqual(item["properties"]["格式"]["1952"], "32-bit Float")
                with self.assertRaisesRegex(ValueError, "指定工程中的设备"):
                    bind_plc_tags([dict(type="numeric", tag="DemoFloat")], table=table)

    def test_tia_xlsx_logical_address_and_german_mnemonic(self):
        ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        rows = ('<row r="1"><c r="A1" t="inlineStr"><is><t>Name</t></is></c>'
                '<c r="B1" t="inlineStr"><is><t>Logical Address</t></is></c>'
                '<c r="C1" t="inlineStr"><is><t>Data Type</t></is></c></row>'
                '<row r="2"><c r="A2" t="inlineStr"><is><t>DemoContact</t></is></c>'
                '<c r="B2" t="inlineStr"><is><t>%E0.3</t></is></c>'
                '<c r="C2" t="inlineStr"><is><t>Bool</t></is></c></row>')
        sheet = f'<worksheet xmlns="{ns}"><sheetData>{rows}</sheetData></worksheet>'
        tags = parse_plc_tags(point_workbook(extra={"xl/worksheets/sheet9.xml": sheet}), suffix=".xlsx")
        self.assertEqual((tags[0]["register_address"], tags[0]["access"]), ("I-3", "read_only"))

    def test_s7_display_address_and_bounds(self):
        for text, editor, words in [
            ("M0.0", "M-0", 1), ("%IX7.3", "I-73", 1), ("Q12.7", "Q-127", 1),
            ("MW10", "MW-10", 1), ("MD20", "MD-20", 2),
            ("DB1.DBX21.3", "DBnBit-100213", 1), ("DB1.DBW2", "DBn-10002", 1),
            ("DB80.DBD9996", "DBDn-809996", 2),
        ]:
            with self.subTest(address=text):
                res = s7_register(text)
                self.assertEqual((res.editor, res.words), (editor, words))
        for text in ("Q0.8", "M65536.1", "MW65535", "DB65536.DBW0", "DB1.DBX10000.0",
                     "DB1.DBX0", "DB1.DBD9997", "DB1.DBW0.1"):
            with self.subTest(address=text), self.assertRaises(ValueError):
                s7_register(text)
        with self.assertRaisesRegex(ValueError, "寄存器宽度"):
            parse_plc_tags(b"Name,Logical Address,Data Type\nExample,%MW20,REAL\n", suffix=".csv")

    def test_direct_shorthand_resolves_in_register_panel_and_preserves_symbolic_names(self):
        executor = EBProExecutor()
        dialog = Mock()
        cases = [("X0", "X", "0"), ("Y40", "Y", "40"), ("M2000", "M", "2000"),
                 ("D2000", "D", "2000"), ("M0.0", "M", "0"), ("MW10", "MW", "10"),
                 ("DB1.DBW2", "DBn", "10002")]
        with patch.object(executor, "_change_dialog_address"), \
                patch.object(executor, "_verify_dialog_address"), \
                patch.object(executor, "_symbolic_combo", return_value=None):
            for address, area, value in cases:
                with self.subTest(address=address):
                    chosen = executor._bind_dialog_address(dialog, {"device": "PracticePLC", "address": address})
                    self.assertEqual([field[3] for field in chosen], ["PracticePLC", area, value])
            with self.assertRaisesRegex(ValueError, "八进制"):
                executor._bind_dialog_address(dialog, {"device": "PracticePLC", "address": "X8"})
        with patch.object(executor, "_change_dialog_address"), \
                patch.object(executor, "_verify_dialog_address"), \
                patch.object(executor, "_symbolic_combo", return_value=Mock()):
            fields = executor._bind_dialog_address(dialog, {"device": "PracticeSymbols", "address": "D2000"})
            self.assertEqual((fields[-1][0], fields[-1][3]), (None, "D2000"))

    def test_uncalibrated_registers_do_not_enter_native_seed_groups(self):
        controls = [dict(type="bit_lamp", device="PracticeH3U", address=f"T_Bit-{n}") for n in range(2)]
        controls += [dict(type="bit_switch", device="PracticeS7", address=f"DBnBit-{100000+n}") for n in range(2)]
        batch = ExternalBatch(controls)
        self.assertFalse(batch.groups)
        for widget in controls:
            batch.begin(widget, ("demo", 10))
            self.assertFalse(batch.needs_sample())
            self.assertIsNone(batch.encode(Mock(), widget, ("demo", 10)))

    def test_readonly_registers_allow_lamps_and_safety_but_reject_switch_writes(self):
        tags = parse_plc_tags(H3U_CSV.encode(), suffix=".csv")
        tags += parse_plc_tags(b"Name,Logical Address,Data Type\nDemoInput,%I1.2,BOOL\n", suffix=".csv")
        for device, name in (("练习设备", "模拟输入"), ("PracticeS7", "DemoInput")):
            with self.subTest(device=device):
                widget = dict(type="bit_lamp", device=device, tag=name)
                self.assertEqual(len(bind_plc_tags([widget], table={"tags": tags})["widgets"]), 1)
                with self.assertRaisesRegex(ValueError, "只读"):
                    bind_plc_tags([{**widget, "type": "bit_switch"}], table={"tags": tags})
        lamp = dict(device="PracticeS7", address="%I1.2")
        self.assertEqual(EBProExecutor.dialog_address(lamp)[1:], ("I", "12"))
        with self.assertRaisesRegex(ValueError, "只读"):
            EBProExecutor.dialog_address(lamp, writing=True)
        with self.assertRaisesRegex(ValueError, "只读"):
            EBProExecutor.dialog_address(dict(device="PracticeH3U", address="X7"), register_panel=True, writing=True)


    def test_uncalibrated_batch_counts_confirmed_dialogs_without_native_group(self):
        executor = EBProExecutor()
        widgets = [
            dict(type="bit_lamp", x=10 + n * 50, y=10, width=40, height=40,
                 device="PracticeH3U", address=f"T_Bit-{n}")
            for n in range(2)
        ]
        for standard_paste in (True, False):
            with self.subTest(standard_paste=standard_paste), ExitStack() as stack:
                methods = {"_ui_context": nullcontext(), "_main_window": MagicMock(), "_checked_editor_hwnd": 4,
                           "_require_no_modal": None, "_activate": None, "_focus_canvas": None,
                           "_register_addresses": None, "_standard_paste_selected": standard_paste,
                           "place_single_widget": True}
                for method, value in methods.items():
                    stack.enter_context(patch.object(executor, method, return_value=value))
                stack.enter_context(patch("core.ebpro_canvas_reader.read_active_canvas", return_value={
                    "plc_devices": {"PracticeH3U": {"driver": "h3u"}}}))
                native = stack.enter_context(patch("core.ebpro_native_bridge.paste_blobs_native"))
                result = executor.place_widgets(widgets, lambda _: None)
                native.assert_not_called()
                self.assertEqual((result["external_fast_count"], result["external_dialog_count"]), (0, 2))


if __name__ == "__main__":
    unittest.main()

