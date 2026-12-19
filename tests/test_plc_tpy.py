"""Synthetic TwinCAT project tables; fixtures contain no customer data."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from core.plc_tags import PLCTagStore, bind_plc_tags, parse_plc_tags
from core.plc_workbook import MAX_FILE_BYTES


def project(types, symbols):
    return (f'<PlcProjectInfo xmlns="urn:example:plc"><DataTypes>{types}</DataTypes>'
            f'<Symbols>{symbols}</Symbols></PlcProjectInfo>')


def symbol(name, kind, extra=""):
    return f"<Symbol><Name>{name}</Name><Type>{kind}</Type>{extra}</Symbol>"


class TwinCATTableTests(unittest.TestCase):
    def test_scalars_comments_string_storage_and_native_symbol_spelling(self):
        symbols = [symbol("Rig.t" + typ.split("(")[0], typ, "<Comment>中文描述</Comment>") for typ in
                   ("BOOL", "BYTE", "SINT", "USINT", "INT", "UINT", "WORD", "DINT", "UDINT",
                    "DWORD", "TIME", "REAL", "STRING(7)", "WSTRING(7)")]
        symbols += [symbol("D0", "BOOL"), symbol("Rig.Fixed", "UINT").replace("<Name>", '<Name Constant="0">')]
        data = project("", "".join(symbols)).encode("utf-16")
        tags = {t["address"]: t for t in parse_plc_tags(data)}
        self.assertTrue(all(t["symbolic"] and not t["local"] for t in tags.values()))
        self.assertEqual(tags["Rig.tBYTE"]["comment"], "中文描述")
        self.assertEqual(tags["Rig.tTIME"]["plc_data_type"], "TIME")
        self.assertEqual(tags["Rig.tREAL"]["data_type"], "32-bit Float")
        self.assertEqual(tags["Rig.tDINT"]["width"], 2)
        self.assertEqual(tags["Rig.tSINT"]["data_type"], "16-bit Signed")
        self.assertEqual((tags["Rig.tSTRING"]["width"], tags["Rig.tWSTRING"]["width"]), (4, 8))
        self.assertEqual(tags["Rig.tWSTRING"]["data_type"], "Unicode")
        self.assertEqual(tags["D0"]["kind"], "bit")
        self.assertEqual(tags["Rig.Fixed"]["access"], "read_only")

    def test_structured_array_comments_aliases_and_block_filter(self):
        types = """
        <DataType><Name>DelayStage</Name><FbInfo/><SubItem><Name>Hidden</Name><Type>BOOL</Type></SubItem></DataType>
        <DataType><Name>TriggerStage</Name><Properties><Property><Name>PouType</Name>
            <Value>FunctionBlock</Value></Property></Properties>
            <SubItem><Name>Hidden</Name><Type>BOOL</Type></SubItem></DataType>
        <DataType><Name>AliasWord</Name><Type>UINT</Type></DataType>
        <DataType><Name>SampleStruct</Name>
            <SubItem><Name>Enabled</Name><Type>BOOL</Type><Comment>已启用</Comment></SubItem>
            <SubItem><Name>Level</Name><Type>AliasWord</Type></SubItem>
            <SubItem><Name>Internal</Name><Type>DelayStage</Type></SubItem></DataType>
        <DataType><Name>RowList</Name><Type>SampleStruct</Type>
            <ArrayInfo><LBound>1</LBound><Elements>2</Elements></ArrayInfo></DataType>"""
        symbols = (symbol("Rig.Rows", "RowList", "<Comment>试验点</Comment>") +
                   symbol("Rig.Timer", "DelayStage") + symbol("Rig.Timer.Hidden", "BOOL") +
                   symbol("Rig.Priv", "TriggerStage") + symbol("Rig.Series", "ARRAY [1..16] OF REAL") +
                   symbol("Rig.Opaque", "UNKNOWN") + symbol("Rig.Explicit", "BOOL", "<PouType>FunctionBlock</PouType>"))
        points = parse_plc_tags(project(types, symbols).encode())
        tags = {t["address"]: t for t in points}
        self.assertEqual(len(points), 20)
        self.assertEqual(tags["Rig.Rows[2].Enabled"]["comment"], "已启用")
        self.assertEqual(tags["Rig.Rows[1].Level"]["comment"], "试验点")
        self.assertEqual(tags["Rig.Rows[1].Level"]["plc_data_type"], "UINT")
        self.assertEqual(tags["Rig.Series[16]"]["data_type"], "32-bit Float")
        self.assertFalse(any(n.endswith(".Hidden") or ".Internal" in n for n in tags))

    def test_decorated_types_resolve_with_their_library(self):
        types = """<DataType><Name Decoration="AB">SampleType</Name><Type>INT</Type></DataType>
            <DataType><Name Decoration="CD" Namespace="DemoLib">SampleType</Name>
            <FbInfo/><SubItem><Name>Hidden</Name><Type>BOOL</Type></SubItem></DataType>"""
        symbols = (symbol("Rig.Primary", "SampleType") +
                   symbol("Rig.Decorated", "SampleType").replace("<Type>", '<Type Decoration="CD">') +
                   symbol("Rig.Qualified", "DemoLib.SampleType") +
                   symbol("Rig.Qualified2", "SampleType").replace("<Type>", '<Type Namespace="DemoLib">'))
        self.assertEqual([x["address"] for x in parse_plc_tags(project(types, symbols).encode())], ["Rig.Primary"])

    def test_nested_library_types_and_flattened_fb_alias_members(self):
        types = """<DataType><Name Namespace="A" Decoration="AA">Shared</Name><Type>BOOL</Type></DataType>
            <DataType><Name Namespace="B" Decoration="AA">Shared</Name><FbInfo/></DataType>
            <DataType><Name Namespace="B">Alias</Name><Type Decoration="AA">Shared</Type></DataType>
            <DataType><Name Namespace="B">Pair</Name>
              <SubItem><Name>Private</Name><Type>Alias</Type></SubItem>
              <SubItem><Name>Visible</Name><Type>BOOL</Type></SubItem></DataType>"""
        symbols = (symbol("Rig.Group.Private.Flag", "BOOL") + symbol("Rig.Direct.Flag", "BOOL") +
                   symbol("Rig.Group.Visible", "BOOL", "<Comment>单点注释</Comment>") +
                   symbol("Rig.Group", "B.Pair") + symbol("Rig.Direct", "B.Alias") +
                   symbol("Rig.Ambiguous", "Shared") + symbol("Rig.Public", "A.Shared"))
        tags = {t["address"]: t for t in parse_plc_tags(project(types, symbols).encode())}
        self.assertEqual(set(tags), {"Rig.Group.Visible", "Rig.Public"})
        self.assertEqual(tags["Rig.Group.Visible"]["comment"], "单点注释")

    def test_array_index_uses_signed_lower_bound(self):
        symbols = symbol("Rig.Oscillation", "ARRAY [-2..1] OF INT")
        points = parse_plc_tags(project("", symbols).encode())
        self.assertEqual([p["address"] for p in points], [f"Rig.Oscillation[{i}]" for i in (-2, -1, 0, 1)])
        bound = bind_plc_tags([dict(type="numeric", device="样例设备", tag="Rig.Oscillation[-2]")], table={"tags": points})
        self.assertEqual(bound["widgets"][0]["address"], "Rig.Oscillation[-2]")

    def test_cycles_abnormally_large_and_multidimensional_arrays_do_not_hide_valid_points(self):
        types = """<DataType><Name>Loop</Name><Type>Loop</Type></DataType>
            <DataType><Name>Grid</Name><Type>WORD</Type>
              <ArrayInfo><LBound>0</LBound><Elements>4</Elements></ArrayInfo>
              <ArrayInfo><LBound>0</LBound><Elements>4</Elements></ArrayInfo></DataType>"""
        data = project(types, "".join(symbol("Rig.V"+str(i), t) for i, t in
                                     enumerate(("Loop", "ARRAY [0..99999999] OF WORD", "Grid", "WSTRING"))))
        tags = parse_plc_tags(data.encode())
        self.assertEqual([(t["address"], t["width"]) for t in tags], [("Rig.V3", 81)])

    def test_malformed_dtd_external_entity_and_file_limit(self):
        doc = project("", symbol("Rig.Flag", "BOOL"))
        for declaration in ('<!DOCTYPE PlcProjectInfo>', '<!DOCTYPE PlcProjectInfo SYSTEM "urn:example:external">',
                            '<!DOCTYPE PlcProjectInfo [<!ENTITY test "x">]>'):
            for encoding in ("utf-8", "utf-16"):
                with self.subTest(encoding=encoding, declaration=declaration), self.assertRaisesRegex(ValueError, "DTD"):
                    parse_plc_tags((declaration + doc).encode(encoding), suffix=".tpy")
        for invalid in (b"<PlcProjectInfo>", b"<NotAProject/>"):
            with self.assertRaises(ValueError):
                parse_plc_tags(invalid, suffix=".tpy")
        with self.assertRaisesRegex(ValueError, "8 MB"):
            parse_plc_tags(b" " * (MAX_FILE_BYTES + 1), suffix=".tpy")

    def test_workspace_import_local_picker_and_bind_all_requested_controls(self):
        data = project("", symbol("Rig.Light", "BOOL") + symbol("Rig.Total", "UINT")).encode()
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = PLCTagStore(root / "inbox")
            local = root / "Fixture.TPY"
            local.write_bytes(data)
            summary = store.import_local_file(local)
            self.assertEqual(local.read_bytes(), data)
            source = next((store.inbox / "_plc_tags/sources").glob("*.tpy"))
            self.assertEqual(store.import_file(source.relative_to(store.inbox), local.stem)["table_id"], summary["table_id"])
            table = store.load(summary["table_id"])
        expected = ["Rig.Light", "Rig.Light", "Rig.Total", "Rig.Total", "Rig.Total"]
        widgets = [dict(type=name, tag=tag, device="样例设备") for name,tag in
                   zip(("bit_switch", "bit_lamp", "numeric", "word_lamp", "set_word"), expected)]
        bound = bind_plc_tags(widgets, table=table)
        self.assertEqual([w["address"] for w in bound["widgets"]], expected)
        self.assertTrue(all(w["device"] == "样例设备" and "blob_properties" not in w for w in bound["widgets"]))
