"""PLC tables, deterministic bindings, and both project generation routes."""
import asyncio
import csv
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi.testclient import TestClient

from core.plc_tags import PLCTagStore, parse_plc_tags, bind_plc_tags, tag_access
from core.ebpro_executor import EBProExecutor
from server.api_mcp_server import create_app, MCP_INSTRUCTIONS
from core.public_messages import public_text


CSV = ("名称,PLC地址,数据类型,注释,unit,decimals,min,max\n"
       "启动,I0.0,BOOL,启动设备,,,,\n"
       "运行,Q0.1,BOOL,设备运行,,,,\n"
       "温度,VD200,REAL,实时温度,℃,1,-20,150\n"
       "设定,VW100,INT,目标设定,kPa,0,-100,200\n"
       "计数,LW-1,WORD,本机计数,,,,\n"
       "批次,VW300,ASCII,产品批次,,,,\n")


def numeric(**extra):
    return dict(type="numeric",x=10,y=80,width=140,height=48,label="温度",**extra)


def point_workbook(*, extra=None, target="/xl/worksheets/sheet9.xml", data_rows=None):
    ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    rel = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    book = (f'<workbook xmlns="{ns}" xmlns:r="{rel}"><sheets>'
            '<sheet name="说明" sheetId="1" r:id="a"/><sheet name="温区" sheetId="2" r:id="b"/>'
            '<sheet name="旧版" sheetId="3" r:id="c"/></sheets></workbook>')
    links = (f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
             f'<Relationship Id="a" Type="{rel}/worksheet" Target="worksheets/sheet7.xml"/>'
             f'<Relationship Id="b" Type="{rel}/worksheet" Target="{target}"/>'
             f'<Relationship Id="c" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/>'
             f'<Relationship Id="t" Type="{rel}/sharedStrings" Target="sharedStrings.xml"/></Relationships>')
    shared = (f'<sst xmlns="{ns}"><si><r><t>名</t></r><r><t>称</t></r><rPh sb="0" eb="2"><t>M</t></rPh></si>'
              '<si><t>地址</t></si><si><t>REAL</t></si></sst>')
    cover = '<row r="1"><c r="A1" t="inlineStr"><is><t>使用说明</t></is></c></row>'
    heading = ('<row r="3"><c r="A3" t="s"><v>0</v></c><c r="C3" t="s"><v>1</v></c>'
               '<c r="D3" t="inlineStr"><is><t>TYPE</t></is></c>'
               '<c r="F3" t="inlineStr"><is><t>小数位</t></is></c>'
               '<c r="G3" t="inlineStr"><is><t>读写属性</t></is></c>'
               '<c r="H3" t="inlineStr"><is><t>最大值</t></is></c></row>')
    if data_rows is None:
        data_rows = ('<row r="6"><c r="A6" t="inlineStr"><is><r><t>温度</t></r><r><t>实际值</t></r></is></c>'
                     '<c r="C6" t="str"><f>"VD"&amp;200</f><v>VD200</v></c><c r="D6" t="s"><v>2</v></c>'
                     '<c r="F6"><v>1</v></c><c r="G6" t="inlineStr"><is><t>R/O</t></is></c>'
                     '<c r="H6"><f>100+50</f><v>150</v></c></row>')
    def sheet(rows):
        return f'<worksheet xmlns="{ns}"><sheetData>{rows}</sheetData></worksheet>'
    mime = 'application/vnd.openxmlformats-officedocument.spreadsheetml'
    content_types = ('<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                     '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                     f'<Override PartName="/xl/workbook.xml" ContentType="{mime}.sheet.main+xml"/>'
                     f'<Override PartName="/xl/sharedStrings.xml" ContentType="{mime}.sharedStrings+xml"/>'
                     + ''.join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="{mime}.worksheet+xml"/>'
                               for i in (7, 9, 1)) + '</Types>')
    parts = {
        '[Content_Types].xml': content_types,
        '_rels/.rels': ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                        f'<Relationship Id="r1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>'),
        'xl/workbook.xml': book, 'xl/_rels/workbook.xml.rels': links, 'xl/sharedStrings.xml': shared,
        'xl/worksheets/sheet7.xml': sheet(cover), 'xl/worksheets/sheet9.xml': sheet(cover + heading + data_rows),
        'xl/worksheets/sheet1.xml': sheet(heading + data_rows),
    }
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name, value in (parts | (extra or {})).items():
            archive.writestr(name, value)
    return output.getvalue()


class PLCTagsTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root/"points.csv"
        self.source.write_text(CSV,encoding="utf-8-sig")
        self.store = PLCTagStore(self.root)
        self.imported = self.store.import_file("points.csv")
        self.table = self.store.load()

    def test_xlsx_first_point_sheet_sparse_cached_values_and_permissions(self):
        file = self.root / "温控点表.xlsx"
        file.write_bytes(point_workbook())
        result = self.store.import_file(file.name)
        self.assertEqual(result["total"], 1)
        tag, = self.store.load(result["table_id"])["tags"]
        self.assertEqual((tag["name"], tag["original_address"], tag["data_type"], tag["access"]),
                         ("温度实际值", "VD200", "32-bit Float", "read_only"))
        self.assertEqual((tag["decimals"], tag["max"]), (1, 150))
        self.assertEqual(parse_plc_tags(file.read_bytes()), [tag])
        self.assertEqual(self.store.import_local_file(file)["table_id"], result["table_id"])
        self.assertEqual(len(list((self.root/"_plc_tags"/"sources").glob("*.xlsx"))), 1)

    def test_access_metadata_and_inference_for_older_tables(self):
        data = ("名称,地址,访问权限\n启动,M1,write_only\n设定,VW10,读写\n运行,M2,只读\n"
                "限位,I0.1,\n输入字,IW5,\n输入,AIW12,\n输入寄存器,3x2,\n开关量,1x44,\n三菱输入,X01,")
        tags = parse_plc_tags(data.encode())
        self.assertEqual([tag_access(p) for p in tags], ["write_only", "read_write"] + ["read_only"]*7)
        self.assertEqual(tag_access({"address": "VW10"}), "read_write")
        with self.assertRaisesRegex(ValueError, "读写属性"):
            parse_plc_tags(data.replace("只读", "unknown").encode())

    def test_xlsx_rejects_invalid_structure_bounds_and_paths(self):
        no_cached_address = '<row r="4"><c r="A4" t="str"><v>温度</v></c><c r="C4"><f>someFunction()</f></c></row>'
        bad = [
            (point_workbook(data_rows=no_cached_address), "温区.*第 4 行"),
            (point_workbook(data_rows='<row r="4"><c r="A4" t="s"><v>99</v></c></row>'), "文字编号"),
            (point_workbook(extra={"../tag.csv": "a"}), "路径"),
            (point_workbook(target="../invalid.xml"), "路径"),
            (point_workbook(target="file:///tmp/table.xml"), "路径"),
            (point_workbook(extra={"xl/workbook.xml": "<!DOCTYPE workbook><workbook/>"}), "声明"),
            (point_workbook(extra={"unused.bin": b"Z" * (32 * 1024 * 1024)}), "32 MB"),
            (b"X" * (8 * 1024 * 1024 + 1), "8 MB"),
            (b"not a workbook", "XLSX"),
        ]
        for data, error in bad:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                parse_plc_tags(data, suffix=".xlsx")
        with self.assertRaisesRegex(ValueError, "工作区"):
            self.store.import_file("../outside.xlsx")
        self.assertEqual(self.store.list()["active_table"], self.imported["table_id"])

    def test_encodings_addresses_inference_and_vendor_export(self):
        for encoding in ("utf-8-sig","utf-8","gb18030"):
            self.assertEqual(parse_plc_tags(CSV.encode(encoding)),self.table["tags"])
        addresses = ["M10.2","V20.7","SM0.0","X0","Y10","M100","S1","0x1","1x2",
                     "D100","W10","3x1","4x2","MW0","IW2","QW4","AIW6","AQW8","MD10"]
        points = parse_plc_tags(("symbol\taddress\n"+"\n".join(f"Tag{i}\t{addr}" for i,addr in enumerate(addresses))).encode())
        self.assertEqual([p["kind"] for p in points[:9]],["bit"]*9)
        self.assertEqual(points[-1]["width"],2)
        self.assertEqual(points[-2]["data_type"],"16-bit Signed")
        smart=parse_plc_tags("启动\tI0.0\tBOOL\t启动\n温度\tVD100\tREAL\t温度".encode("gb18030"))
        self.assertEqual([p["kind"] for p in smart],["bit","word"])
        exported=list(csv.reader(StringIO((self.root/self.imported["weintek_csv"]).read_text(encoding="utf-8-sig"))))
        self.assertEqual(exported[0],["启动","Local HMI","LB","0","启动设备","Bit"])
        self.assertEqual((self.imported["total"],self.imported["bit_count"],self.imported["word_count"],self.imported["string_count"]),(6,2,3,1))
        self.assertEqual(self.store.list()["active_table"],self.imported["table_id"])

    def test_allocation_is_stable_and_double_words_never_overlap(self):
        tags=self.table["tags"]
        words={}
        for point in tags:
            if point["weintek_address"].startswith("LW-"):
                start=int(point["weintek_address"].split("-")[1])
                for address in range(start,start+point["width"]):
                    self.assertNotIn(address,words)
                    words[address]=point["name"]
        temperature=next(p for p in tags if p["name"]=="温度")
        self.assertEqual((temperature["weintek_address"],temperature["width"]),("LW-2",2))
        self.assertEqual(self.store.import_file("points.csv")["table_id"],self.imported["table_id"])
        for kind in ("DINT","DWORD","UDINT","REAL"):
            sample=parse_plc_tags(f"name,address,type\nWide,VD0,{kind}\nNext,VW4,INT".encode())
            self.assertEqual((sample[0]["weintek_address"],sample[1]["weintek_address"]),("LW-0","LW-2"))

    def test_validation_and_workspace_boundaries(self):
        for text in ("name,address\nA,I0.8","name,address,type\nA,I0.0,INT",
                     "name,address\nA,D0\nA,D2","name,address\nA,D0\nB,D0",
                     "name,address,type\nA,VD0,INT","name,address,type\nA,D0,UNKNOWN",
                     "name,address,type,min,max\nA,D0,UINT,-1,1",
                     "name,address,type\nA,LW-0,DINT\nB,LW-1,INT",
                     "name,address,type,min,max\nA,D0,INT,20,10"):
            with self.subTest(text=text),self.assertRaises(ValueError):
                parse_plc_tags(text.encode())
        for path in ("../outside.csv","_plc_tags/../../outside.csv","points.csv:stream","missing.csv"):
            with self.subTest(path=path),self.assertRaises(ValueError):
                self.store.import_file(path)
        with self.assertRaises(ValueError):
            self.store.load("../wrong")
        with self.assertRaises(ValueError):
            self.store.import_file("points.csv"," ")
        table_path=self.root/"_plc_tags"/(self.imported["table_id"]+".json")
        table_path.write_text(table_path.read_text(encoding="utf-8").replace("实时温度","改动温度"),encoding="utf-8")
        with self.assertRaisesRegex(ValueError,"已变化"):
            self.store.load()

    def test_symbolic_table_keeps_original_case_devices_types_and_direct_bindings(self):
        from core.plc_tags import apply_tag_properties
        csv = ("名称,设备,地址,数据类型\n"
               "提升,Beckhoff ADS,DemoRig.BenchOutput,BOOL\n"
               "气缸,Beckhoff ADS,MAIN.stCyl[0].bOut,BOOL\n"
               "备用,备用 ADS,MAIN.stCyl[0].bOut,BOOL\n"
               "电机,Siemens,DB10.Motor.Run,BOOL\n"
               "速度,Siemens,DB10.Motor.Speed,REAL\n")
        (self.root/"symbols.csv").write_text(csv, encoding="utf-8-sig")
        summary = self.store.import_file("symbols.csv")
        self.assertEqual((summary["bit_count"], summary["word_count"]), (4, 1))
        table = self.store.load(summary["table_id"])
        self.assertTrue(all(p["symbolic"] for p in table["tags"]))
        result = bind_plc_tags([dict(type="bit_lamp", tag="MAIN.stCyl[0].bOut", device="备用 ADS"),
                                dict(type="numeric", tag="速度")], table=table)
        widgets = apply_tag_properties(result["widgets"], table, result["tag_bindings"])
        self.assertEqual([(w["device"], w["address"]) for w in widgets],
                         [("备用 ADS", "MAIN.stCyl[0].bOut"), ("Siemens", "DB10.Motor.Speed")])
        self.assertTrue(all("blob_properties" not in w for w in widgets))
        with self.assertRaisesRegex(ValueError, "唯一"):
            bind_plc_tags([dict(type="bit_lamp", tag="MAIN.stCyl[0].bOut")], table=table)
        no_device = parse_plc_tags(b"name,address,type\nTag,DB10.Motor.Run,BOOL")
        with self.assertRaisesRegex(ValueError, "device"):
            bind_plc_tags([dict(type="bit_lamp", tag="Tag")], table={"tags": no_device})
        for invalid in ("MAIN.arr[--1]", "MAIN..flag", "A[0", "A();", "a b"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_plc_tags(f"name,address,type\nTag,{invalid},BOOL".encode())

    def test_explicit_and_semantic_bindings_keep_source_untouched(self):
        source=[numeric(tag="温度"),dict(type="bit_switch",label="启动",tag="I0.0")]
        result=bind_plc_tags(source,table=self.table)
        self.assertEqual(result["widgets"][0]["blob_properties"]["data_format"],"32-bit Float")
        self.assertEqual(result["widgets"][0]["blob_properties"]["device_min"],-20)
        self.assertNotIn("tag",result["widgets"][0])
        self.assertEqual(source[0]["tag"],"温度")
        automatic=bind_plc_tags([numeric(),dict(type="bit_switch",label="启动"),dict(type="bit_switch",label="启动")],
                                table=self.table,auto_bind=True)
        self.assertEqual(len(automatic["tag_bindings"]),2)
        self.assertNotIn("address",automatic["widgets"][-1])
        for widget in (numeric(tag="启动"),numeric(tag="missing"),dict(type="bit_switch",tag="温度")):
            with self.assertRaises(ValueError):
                bind_plc_tags([widget],table=self.table)
        duplicate=parse_plc_tags("name,address,comment\nA,I0.0,启动\nB,I0.1,启动".encode())
        with self.assertRaisesRegex(ValueError,"多个点位"):
            bind_plc_tags([dict(type="bit_switch",label="启动")],table={"tags":duplicate},auto_bind=True)

    def test_component_rows_headers_and_modes_consume_tags(self):
        blocks=[dict(type="header_bar",title="总览",tag="运行"),
                dict(type="metric_card",label="温度",tag="温度"),
                dict(type="form_card",rows=[dict(label="目标设定",tag="设定")]),
                dict(type="button_bar",items=[dict(label="启动",tag="启动")]),
                dict(type="button_bar",tag="计数",items=[dict(label="自动",value=0),dict(label="手动",value=1)])]
        result=bind_plc_tags(blocks=blocks,table=self.table)
        self.assertEqual(result["blocks"][0]["status_address"],"LB-1")
        self.assertEqual(result["blocks"][2]["rows"][0]["address"],"LW-4")
        self.assertEqual(result["blocks"][-1]["mode_address"],"LW-1")
        self.assertEqual(len(result["tag_bindings"]),5)
        plain=bind_plc_tags(blocks=[dict(type="form_card",tag=None,rows=[dict(label="设定",tag=None)])],
                            table=self.table)
        self.assertNotIn("tag",plain["blocks"][0])
        self.assertNotIn("tag",plain["blocks"][0]["rows"][0])

    def test_decimal_limits_bind_to_exact_register_values(self):
        tags = parse_plc_tags("name,address,type,decimals,min,max\n压力,VW0,INT,2,-0.57,1.14".encode())
        widgets = [numeric(tag="压力"), dict(type="set_word", mode="递减 (JOG-)", tag="压力")]
        bound = bind_plc_tags(widgets, table={"tags": tags})["widgets"]
        low, high = (bound[0]["blob_properties"][key] for key in ("device_min", "device_max"))
        self.assertEqual((low, high, bound[1]["blob_properties"]["min_value"]), (-57, 114, -57))
        self.assertIs(type(high), int)
        for valid_max in ("0.29", "2.9e-1"):
            with self.subTest(maximum=valid_max):
                points = parse_plc_tags(f"name,address,type,decimals,max\nP,VW0,INT,2,{valid_max}".encode())
                props = bind_plc_tags([numeric(tag="P")], table={"tags": points})["widgets"][0]["blob_properties"]
                self.assertEqual(props["device_max"], 29)
        for bad in ("1.001", "0.290000000000000000000000000001", "327.68"):
            with self.subTest(maximum=bad), self.assertRaises(ValueError):
                parse_plc_tags(f"name,address,type,decimals,max\nP,VW0,INT,2,{bad}".encode())

    def test_names_local_families_and_explicit_formats(self):
        text="name,address,type\nA-B,LB-20,BOOL\nA_B,LW_Bit-30,BOOL\n1温度,RW-10,INT\n扩展,EM15-0,DINT"
        points=parse_plc_tags(text.encode())
        self.assertEqual([p["weintek_address"] for p in points],["LB-20","LW_Bit-30","RW-10","EM15-0"])
        with self.assertRaisesRegex(ValueError,"一个字"):
            bind_plc_tags([numeric(tag="设定",blob_properties={"data_format":"32-bit Signed"})],table=self.table)
        scaled=parse_plc_tags("name,address,type,decimals,min,max\n压力,VW0,INT,1,-100,200".encode())
        result=bind_plc_tags([numeric(tag="压力"),dict(type="set_word",mode="递减 (JOG-)",tag="压力")],
                             table={"tags":scaled})
        self.assertEqual(result["widgets"][0]["blob_properties"]["device_min"],-1000)
        self.assertEqual(result["widgets"][1]["blob_properties"]["min_value"],-1000)

    def test_rest_mcp_cli_and_native_payload_generation(self):
        from mcp_cli import TOOL_ROUTES
        self.assertEqual(TOOL_ROUTES["import_plc_tags"],("POST","/api/tags/import",False))
        executor=EBProExecutor()
        executor.asset_inbox=self.root
        app=create_app(executor,"tags-test")
        headers={"X-API-Key":"tags-test"}
        with TestClient(app,base_url="http://127.0.0.1") as client:
            unbound=dict(blocks=[dict(type="metric_card",x=0,y=0,width=240,height=120,label="温度",address="LW-10",tag=None)])
            self.assertEqual(client.post("/api/layout/validate",headers=headers,json=unbound).status_code,200)
            self.assertEqual(client.get("/api/tags").status_code,401)
            self.assertEqual(client.get("/api/tags",headers=headers).status_code,200)
            self.assertEqual(client.post("/api/tags/import",headers=headers,json={"file_path":"../bad.csv"}).status_code,422)
            self.assertEqual(client.post("/api/tags/import",headers=headers,json={"file_path":"points.csv","unknown":1}).status_code,422)
            self.assertEqual(client.post("/api/tags/import",headers=headers,json={"file_path":"points.csv"}).status_code,200)
            reply=asyncio.run(app.state.mcp.call_tool("import_plc_tags",{"file_path":"points.csv"}))
            self.assertTrue(reply)
            request={"widgets":[numeric(tag="温度")],"tag_table":self.imported["table_id"]}
            validation=client.post("/api/layout/validate",headers=headers,json=request)
            self.assertEqual(validation.status_code,200,validation.text)
            self.assertEqual(validation.json()["tag_bindings"][0]["address"],"LW-2")
            def place(widgets,**kwargs):
                self.assertNotIn("tag",widgets[0])
                for widget in widgets:
                    executor._prepare_payloads(executor._validate_widget(widget),stamp_clipboard_id=False)
                return {"count": len(widgets), "paste_index": len(widgets)}
            with patch.object(executor,"place_widgets",side_effect=place):
                generated=client.post("/api/generate",headers=headers,json=request)
            self.assertEqual(generated.status_code,200,generated.text)
            self.assertEqual(len(generated.json()["tag_bindings"]),1)
            blocks=[dict(type="metric_card",x=0,y=0,width=230,height=120,label="温度",tag="温度")]
            with patch.object(executor,"place_widgets",side_effect=place):
                response=client.post("/api/generate",headers=headers,json={"blocks":blocks,"auto_bind_tags":True})
            self.assertEqual(response.status_code,200,response.text)
            for tool in ("validate_hmi_layout","generate_hmi_widgets","generate_hmi_layout"):
                with patch.object(executor,"place_widgets",side_effect=place):
                    self.assertTrue(asyncio.run(app.state.mcp.call_tool(tool,request)))
            app.state.accepting_requests=False
            self.assertEqual(client.get("/api/tags",headers=headers).status_code,503)
            self.assertEqual(client.post("/api/tags/import",headers=headers,json={"file_path":"points.csv"}).status_code,503)
            from mcp.server.fastmcp.exceptions import ToolError
            with self.assertRaises(ToolError):
                asyncio.run(app.state.mcp.call_tool("import_plc_tags",{"file_path":"points.csv"}))
        self.assertTrue(350 <= len(MCP_INSTRUCTIONS) <= 500)
        self.assertEqual(public_text(MCP_INSTRUCTIONS),MCP_INSTRUCTIONS)

    def test_ui_import_uses_background_action_and_logs_summary(self):
        from PySide6.QtWidgets import QApplication
        from ui.main_window import MainWindow
        from tests.test_floating_ui import _FakeExecutor
        from server.api_mcp_server import ServerThread
        app=QApplication.instance() or QApplication([])
        fake=_FakeExecutor()
        fake.asset_inbox=self.root
        window=MainWindow(fake,ServerThread(fake,"tags-ui"),"tags-ui")
        self.addCleanup(window.close)
        with patch.object(window,"_run_library_action") as run, patch.object(window,"append_log") as log:
            window._import_tags(str(self.source))
            action,complete=run.call_args.args
            complete(action())
            self.assertIn("共 6 点（位 2 / 字 3）",log.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
