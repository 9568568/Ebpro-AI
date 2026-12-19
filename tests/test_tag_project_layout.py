from unittest import TestCase

from core.ebpro_executor import EBProExecutor
from core.layout_validator import validate_layout
from core.plc_tags import parse_plc_tags
from core.tag_project_layout import plan_tag_project


def table(rows):
    header = "name,address,data_type,comment,access,unit,decimals,min,max\n"
    return dict(name="恒温设备", tags=parse_plc_tags((header + "\n".join(rows)).encode()))


class TagProjectLayoutTests(TestCase):
    def test_native_layout_and_binding(self):
        src = table(["TempPV,VD100,REAL,炉温,RO,℃,1,-20,140",
                     "TempSP,VD104,REAL,目标温度,RW,℃,1,-10,110",
                     "PumpStart,Q0.0,BOOL,供水泵启动,WO,,,,",
                     "CoolingValve,Q0.3,BOOL,冷却阀开关,RW,,,,",
                     "PumpRunning,I0.0,BOOL,泵运行反馈,RO,,,,",
                     "OverheatFault,I0.1,BOOL,超温报警,RO,,,,"])
        result = plan_tag_project(src, 21, binding_mode="local_demo")
        pages = result["pages"]
        self.assertEqual([page["window_no"] for page in pages], [21, 22, 23, 24])
        self.assertEqual([p["name"] for p in result["roles"]["commands"]], ["PumpStart", "CoolingValve"])
        self.assertEqual([w["mode"] for w in pages[1]["widgets"] if w["type"] == "bit_switch"],
                         ["复归型", "切换开关"])
        prepared = EBProExecutor()
        for page in pages:
            checked = validate_layout(page["widgets"])
            self.assertEqual(checked["errors"], [])
            self.assertFalse(checked["warnings"], checked["warnings"])
            for w in page["widgets"]:
                with self.subTest(page=page["name"], widget=w):
                    prepared._prepare_payloads(prepared._validate_widget(w), paste_index=0)
            keys = [w["blob_properties"]["window_no"] for w in page["widgets"] if w["type"] == "function_key"]
            self.assertEqual(keys, [21, 22, 23, 24])
        metric, = [w for w in pages[0]["widgets"] if w["type"] == "numeric"]
        self.assertFalse(metric["blob_properties"]["input_enabled"])
        self.assertEqual(metric["description"], "TempPV")
        setting, = [w for w in pages[2]["widgets"] if w["type"] == "numeric"]
        props = setting["blob_properties"]
        self.assertTrue(props["input_enabled"])
        self.assertEqual((props["device_min"], props["device_max"], props["decimal_places"]), (-10, 110, 1))
        self.assertEqual({p["type"] for p in pages[3]["widgets"]} & {"alarm_table", "trend_display"},
                         {"alarm_table", "trend_display"})
        alarm, = [w for w in pages[3]["widgets"] if w["type"] == "alarm_table"]
        self.assertFalse(alarm["blob_properties"]["transparent"])
        self.assertTrue(alarm["blob_properties"]["draw_interior"])

    def test_no_commands_for_read_only_signals_or_fabricated_addresses(self):
        src = table(["MotorStart,I0.1,BOOL,启动反馈,RO,,,,", "TimerSP,IW10,INT,只读延时,RO,s,1,0,60"])
        result = plan_tag_project(src, binding_mode="local_demo")
        self.assertFalse(result["roles"]["commands"])
        self.assertFalse(result["roles"]["parameters"])
        history = result["pages"][3]["widgets"]
        self.assertFalse(any(w["type"] == "alarm_table" for w in history))
        self.assertTrue(any(w.get("label") == "点表未配置报警位" for w in history))
        self.assertFalse([w for p in result["pages"] for w in p["widgets"] if w["type"] == "bit_switch"])
        allowed = {t["weintek_address"] for t in src["tags"]}
        self.assertTrue(all(w["address"] in allowed for p in result["pages"] for w in p["widgets"] if "address" in w))

    def test_capacity_names_and_deterministic_order(self):
        src = table([f"Speed{i},VW{2*i},INT,转速{i},RO,rpm,0,0,32000" for i in range(8)])
        result = plan_tag_project(src, binding_mode="local_demo")
        self.assertEqual([w["description"] for w in result["pages"][0]["widgets"] if w["type"] == "numeric"],
                         [f"Speed{i}" for i in range(6)])
        self.assertTrue(any("Speed6" in w and "Speed7" in w for w in result["warnings"]))
        self.assertEqual(result, plan_tag_project(src, binding_mode="local_demo"))

    def test_brand_lamp_address_limit_and_unplaced_points_are_reported(self):
        src = table(["StationReady,LW_Bit-1001,BOOL,工位就绪,RO,,,,",
                     "IgnoreAlarm,Q0.0,BOOL,只写报警,WO,,,,",
                     "PartCode,LW-100,STRING[8],零件编码,RW,,,,"])
        weintek = plan_tag_project(src, binding_mode="local_demo")
        self.assertEqual(len(weintek["warnings"]), 3)
        self.assertTrue(all(any(name in warning for warning in weintek["warnings"])
                            for name in ["StationReady", "IgnoreAlarm", "PartCode"]))
        self.assertFalse(any(w["type"] == "bit_lamp" for w in weintek["pages"][0]["widgets"]))
