"""Synthetic equipment only. No editor, PLC, network, or clipboard is needed."""
import asyncio
from contextlib import nullcontext
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile

from fastapi.testclient import TestClient

from core.ebpro_executor import EBProExecutor
from core.plc_devices import project_devices, _grid_devices
from core.plc_driver_registry import check_resources
from core.plc_inventory import InspectPLC, inventory
from core.plc_tags import parse_plc_tags
from core.static_text_blob import resolve_text_widget
from core.tag_project_builder import ProjectGenerationError, generate_project_from_tags, _check_layout
from core.tag_project_layout import plan_tag_project
from server.api_mcp_server import create_app


ROOT = Path(__file__).parent.parent
S7 = dict(driver="s7", endpoint="DemoA", station="1")
DEVICES = {"BenchS7": S7}


def table(rows, header="Name,Address,Type,Access", **options):
    tags = parse_plc_tags((header + "\n" + "\n".join(rows)).encode(), **options)
    return dict(name="Demo", table_id="demo", tags=tags)


def speed_table(count):
    return table([f"ActualSpeed{i},MW-{i*2},INT,RO" for i in range(count)])


class Evidence(TestCase):
    def test_fx_caller_cannot_promote(self):
        data = json.loads((ROOT/"tests/fixtures/421s_plc_inventory.json").read_text(encoding="utf8"))
        items = dict(widgets=[d["geometry"] for d in data])
        rows = [d["tree"] for d in data]
        panel = data[2]["panel"]
        self.assertEqual(panel["device"], "BenchFX")
        for hint in ("s7", "h3u"):
            for devices in ({}, {"BenchFX": dict(driver="fx")}):
                req = InspectPLC(project="Demo.emtp", window_no=212, driver=hint, canvas_index=3)
                result = inventory(req, dict(items, plc_devices=devices), rows, panel=panel)
                obj = result.objects[2]
                self.assertEqual(obj["level"], "L1")
                self.assertIn("driver_conflict" if devices else "driver_unverified", obj["risks"])
                self.assertNotIn("interpretation", obj)

    def test_archive_identity_and_count(self):
        with ZipFile(ROOT/"tests/fixtures/421s_s7_words.zip") as z:
            raw = z.read("mwf-before.bin")
        self.assertEqual(project_devices(raw, 7)["BenchS7"]["driver"], "s7")
        self.assertIsNone(project_devices(raw, 6))
        self.assertIsNone(project_devices(raw[:81], 7))

    def test_missing_rules_block_even_after_cache_warmup(self):
        check_resources()
        with TemporaryDirectory() as folder, patch("core.plc_driver_registry.ROOT", Path(folder)):
            with self.assertRaisesRegex(ValueError, "驱动规则"):
                EBProExecutor._validate_widget(dict(type="bit_lamp", x=0, y=0, width=40, height=40,
                                                    device="BenchS7", address="M-1"))
            doc = json.loads((ROOT/"knowledge/plc_drivers.json").read_bytes())
            doc["drivers"]["s7"]["profiles"] = [dict(file="absent.json", sha256="0"*64)]
            (Path(folder)/"plc_drivers.json").write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, "标定资源"):
                check_resources()

    def test_settings_use_driver_column_not_name(self):
        headers = ["设备名称", "设备类型", "IP 地址", "站号"]
        row = ["BenchS7", "MODBUS TCP/IP", "DemoA", "1"]
        self.assertEqual(_grid_devices(headers, [row])["BenchS7"]["driver"], "modbus_tcp")
        self.assertIsNone(_grid_devices(headers, [row, row]))
        self.assertIsNone(_grid_devices(["名称"], [["BenchS7"]]))
        self.assertEqual(_grid_devices(headers, [["BenchS7", "Demo", "", ""]])["BenchS7"]["driver"],
                         "unknown")

    def test_bundle_resources(self):
        spec = (ROOT/"packaging/MaiiStudio.spec").read_text(encoding="utf8")
        body = spec[spec.index("rules = ROOT"):spec.index("# 3. Offline")]
        with TemporaryDirectory() as folder:
            base = Path(folder)
            assets = base/"knowledge"
            (assets/"plc_profiles").mkdir(parents=True)
            env = dict(ROOT=base, datas=[])
            with self.assertRaises(SystemExit):
                exec(body, env)
            (assets/"plc_drivers.json").write_bytes((ROOT/"knowledge/plc_drivers.json").read_bytes())
            (assets/"plc_profiles/demo.json").write_text("{}")
            exec(body, env)
            self.assertEqual([(Path(src).name, dest) for src, dest in env["datas"]],
                             [("plc_drivers.json", "knowledge"), ("demo.json", "knowledge/plc_profiles")])


class PlanTests(TestCase):
    def test_native_and_vendor_addresses(self):
        for driver, addr, fmt, editor in [
            ("h3u", "D-100", "INT", "D-100"), ("h3u", "D100", "INT", "D-100"),
            ("h3u", "X10", "BOOL", "X-10"), ("h3u", "Y40", "BOOL", "Y-40"),
            ("h3u", "M100", "BOOL", "M-100"), ("s7", "DB1.DBW2", "INT", "DBn-10002"),
            ("s7", "MW-20", "INT", "MW-20"), ("s7", "MW20", "INT", "MW-20"),
            ("modbus_tcp", "4x-101", "INT", "4x-101"), ("modbus_tcp", "0x-10", "BOOL", "0x-10")]:
            with self.subTest(address=addr):
                plan = plan_tag_project(table([f"Signal,{addr},{fmt},RO"]),
                                        devices={"DemoA": dict(S7, driver=driver)})
                self.assertFalse(plan["blockers"])
                item, = plan["tag_bindings"]
                self.assertEqual((item["address"], item["device"]), (editor, "DemoA"))
                self.assertNotIn("local_mapping", item)

    def test_ranges_station_and_access(self):
        for row, driver in [("Speed,X18,BOOL,RO,1", "h3u"), ("Run,X10,BOOL,RW,1", "h3u"),
                            ("Run,1x-10,BOOL,RW,1", "modbus_tcp"), ("Run,0x-0,BOOL,RW,1", "modbus_tcp"),
                            ("Run,0x-1,BOOL,RW,0", "modbus_tcp"), ("Run,MW20,INT,RO,300", "s7")]:
            with self.assertRaises(ValueError):
                table([row], "Name,Address,Type,Access,Station", driver=driver)
        conflict = table(["Speed,MW20,INT,RO,2"], "Name,Address,Type,Access,Station")
        self.assertIn("站号", str(plan_tag_project(conflict, devices=DEVICES)["blockers"]))

    def test_physical_collision(self):
        for a, b, driver in [("MW20,INT", "MB21,BYTE", "s7"),
                             ("DB1.DBW2,INT", "DB1.DBB3,BYTE", "s7"),
                             ("4x-100,REAL", "4x-101,INT", "modbus_tcp"),
                             ("D100,REAL", "D101,INT", "h3u")]:
            src = table([f"A,{a},RO", f"B,{b},RO"], driver=driver)
            result = plan_tag_project(src, devices={"DemoA": dict(S7, driver=driver)})
            self.assertIn("重叠", str(result["blockers"]))

    def test_multi_device_and_explicit_target(self):
        devices = dict(DEVICES, DemoB=dict(S7, endpoint="DemoB"))
        src = table(["Speed,BenchS7,MW20,INT,RO", "Speed,DemoB,MW20,INT,RO"],
                    "Name,Device,Address,Type,Access")
        plan = plan_tag_project(src, devices=devices)
        self.assertFalse(plan["blockers"])
        self.assertEqual([r["device"] for r in plan["tag_bindings"]], list(devices))
        self.assertEqual(len(plan["pages"]), 2)
        self.assertTrue(plan_tag_project(speed_table(1), devices=devices)["blockers"])
        plan = plan_tag_project(speed_table(1), devices=devices, target_device="DemoB")
        self.assertEqual(plan["tag_bindings"][0]["device"], "DemoB")

    def test_symbol_directory_and_exact_type(self):
        src = table(["Flow,MAIN.FlowRate,REAL,RO"], driver="twincat")
        info = dict(S7, driver="twincat", symbols={"MAIN.FlowRate": dict(type="REAL", access="RO")})
        plan = plan_tag_project(src, devices={"BenchTwin": info})
        self.assertFalse(plan["blockers"])
        self.assertEqual(plan["tag_bindings"][0]["address"], "MAIN.FlowRate")
        info["symbols"]["MAIN.FlowRate"]["type"] = "INT"
        self.assertIn("类型", str(plan_tag_project(src, devices={"BenchTwin": info})["blockers"]))

    def test_explicit_external_target_on_import(self):
        src = table(["Speed,D-100,INT,RO"], driver="h3u", target_device="DemoA")
        self.assertEqual(src["tags"][0]["device"], "DemoA")
        conflict = plan_tag_project(src, devices={"DemoA":dict(S7, driver="h3u")}, target_device="DemoB")
        self.assertIn("指定目标", str(conflict["blockers"]))

    def test_ambiguous_command_and_range(self):
        src = table(["MotorStart,M0.1,BOOL,", "SetSpeed,MW20,INT,RW"])
        plan = plan_tag_project(src, devices=DEVICES)
        self.assertEqual(len(plan["blockers"]), 2)
        self.assertEqual(plan["pages"], [])

    def test_commands_and_parameters(self):
        src = table(["MotorStart,M0.1,BOOL,RW,复归型,,", "SetSpeed,MW20,INT,RW,,0,500",
                     "Alarm,M1.0,BOOL,RO,,,"], "Name,Address,Type,Access,Mode,Min,Max")
        plan = plan_tag_project(src, devices=DEVICES)
        self.assertFalse(plan["blockers"])
        self.assertEqual([d["control"] for d in plan["tag_bindings"]], ["bit_switch","numeric","bit_lamp"])
        for page in plan["pages"]:
            for w in page["widgets"]:
                EBProExecutor._validate_widget(w)

    def test_pagination_and_real_widget_inputs(self):
        for count, width, height in [(50, 480, 272), (50, 800, 480), (500, 1024, 600)]:
            src = speed_table(count)
            plan = plan_tag_project(src, devices=DEVICES, width=width, height=height, reserved={10,12,14})
            _check_layout(plan["pages"])
            self.assertFalse(plan["blockers"])
            pages = {p["window_no"]: p["widgets"] for p in plan["pages"]}
            self.assertFalse({10,12,14} & pages.keys())
            self.assertEqual([b["row"] for b in plan["tag_bindings"]], list(range(1,count+1)))
            for b in plan["tag_bindings"]:
                w = pages[b["window_no"]][b["canvas_index"]-1]
                self.assertEqual(w["address"], b["address"])
                self.assertEqual(w["device"], "BenchS7")
                self.assertIs(w["properties"]["一般属性"]["1206"], False)
            for page in pages.values():
                for w in page:
                    self.assertNotIn(w["type"], {"trend_display", "alarm_table"})
                    if w["type"] == "function_key":
                        self.assertIn(w["blob_properties"]["window_no"], pages)


class Editor:
    def __init__(self):
        self.executor = EBProExecutor()
        self.pages = {10: [dict(type="function_key", blob_properties=dict(window_no=12))],
                      13: [dict(type="text")]}
        self.devices = deepcopy(DEVICES)
        self.current = 10
        self.writes = []

    def list_project_windows(self):
        assert self.executor.is_busy
        return dict(project="Demo.emtp", window_no=self.current,
                    windows=[dict(window_no=n) for n in self.pages])

    def get_window_properties(self, n):
        return dict(width=1024, height=600)

    def switch_project_window(self, n):
        self.current = n
        return dict(ok=True, project="Demo.emtp", window_no=n)

    def read_active_canvas(self, **kwargs):
        widgets = deepcopy(self.pages[self.current])
        return dict(project="Demo.emtp", window_no=self.current, widgets=widgets,
                    count=len(widgets), plc_devices=self.devices)

    def create_project_window(self, n, **kwargs):
        assert n not in self.pages
        self.writes.append(("create", n))
        self.pages[n] = []
        return self.switch_project_window(n)

    def place_widgets(self, widgets, window_no, **kwargs):
        assert self.current == window_no and not self.pages[window_no]
        self.writes.append(("place", window_no))
        items = self.pages[window_no]
        for w in deepcopy(widgets):
            if w["type"] == "numeric":
                tabs = w.pop("properties")
                w["blob_properties"] = dict(input_enabled=tabs["一般属性"]["1206"],
                                            data_format=tabs["格式"]["1952"])
            items.append(resolve_text_widget(w) if w["type"] == "text" else w)
        return dict(ok=True, count=len(items), external_dialog_count=sum("device" in w for w in items))


class BuilderTests(TestCase):
    def setUp(self):
        self.editor = Editor()
        self.store = Mock()
        self.store.load.return_value = speed_table(50)

    def generate(self, **opts):
        with patch("core.tag_project_builder._selected_editor", return_value=nullcontext()):
            return generate_project_from_tags(self.store, weintek=self.editor, **opts)

    def test_desktop_review_cannot_follow_a_changed_plan(self):
        review = self.generate(preview_only=True)
        self.assertEqual(review["state"], "preview")
        self.editor.pages[11] = []
        changed = self.generate(reviewed_plan=review["review_id"])
        self.assertEqual(changed["state"], "blocked")
        self.assertFalse(self.editor.writes)
        self.assertNotEqual(review["review_id"], changed["review_id"])

    def test_append_does_not_touch_old_windows(self):
        old = deepcopy(self.editor.pages)
        result = self.generate()
        self.assertTrue(result["ok"])
        self.assertEqual(result["created_windows"], [11,14,15,16])
        self.assertEqual(result["first_window_no"], 11)
        self.assertEqual(result["external_dialog_count"], 50)
        self.assertEqual(result["subsystems"], {})
        self.assertEqual([x[0] for x in self.editor.writes], ["create"]*4 + ["place"]*4)
        for n in old:
            self.assertEqual(old[n], self.editor.pages[n])
        self.assertFalse(self.editor.executor.is_busy)

    def test_insufficient_space_never_writes(self):
        self.editor.pages[1998] = []
        with self.assertRaisesRegex(ValueError, "容量不足"):
            self.generate(start_window_no=1996)
        self.assertFalse(self.editor.writes)

    def test_all_missing_information_in_one_preview(self):
        self.editor.devices = {"DemoA": dict(driver="twincat")}
        self.store.load.return_value = table(["Sensor,MAIN.Speed,INT,RO", "Cmd,MAIN.Start,BOOL,RW"])
        result = self.generate()
        self.assertEqual(result["state"], "blocked")
        for msg in ("通信参数","符号目录","控制意图"):
            self.assertIn(msg, str(result["blockers"]))
        self.assertFalse(self.editor.writes)

    def test_device_not_in_project_cannot_be_supplied_by_caller(self):
        self.editor.devices = {}
        result = self.generate(target_device="BenchS7", connections=DEVICES)
        self.assertEqual(result["state"], "blocked")
        self.assertFalse(self.editor.writes)

    def test_blank_project_settings_and_communication_gate(self):
        self.store.load.return_value = speed_table(1)
        self.editor.pages = {10: []}
        self.editor.devices = None
        with patch("core.plc_devices.settings_devices", return_value={"BenchS7": {"driver": "s7"}}):
            blocked = self.generate()
            self.assertEqual(blocked["state"], "blocked")
            self.assertTrue(blocked["pages"])
            self.assertFalse(self.editor.writes)
            self.assertEqual(self.generate(connections=DEVICES, preview_only=True)["state"], "preview")
            self.assertFalse(self.editor.writes)
            ready = self.generate(connections=DEVICES)
            self.assertEqual(ready["created_windows"], [11])
            self.assertEqual(self.editor.pages[10], [])

    def test_missing_archive_fields_require_independent_panel_readback(self):
        self.store.load.return_value = speed_table(1)
        place = self.editor.place_widgets

        def partial(widgets, window_no, **kwargs):
            receipt = place(widgets, window_no, **kwargs)
            item = next(w for w in self.editor.pages[window_no] if w["type"] == "numeric")
            item.pop("address")
            item.pop("blob_properties")
            return receipt

        self.editor.place_widgets = partial
        fields = dict(safety="absent", restriction="无", device="BenchS7", primary_read_address="MW-0",
                      input_enabled=False, data_format="16-bit Signed")
        with patch("core.plc_panels.inspect_panel", return_value=fields) as panel:
            self.assertTrue(self.generate()["ok"])
            panel.assert_called_once()

    def test_address_alone_does_not_hide_a_missing_format_or_override_known_settings(self):
        from core.tag_project_builder import BindingError, _complete_external_fields
        item = dict(type="numeric", x=10, y=10, width=165, height=41, device="BenchFX", address="D-8020")
        requested = dict(item, properties={"一般属性": {"1206": False}, "格式": {"1952": "16-bit Unsigned"}})
        actual = dict(widgets=[item])
        fields = dict(safety="absent", restriction="无", device="BenchFX", primary_read_address="D-8020",
                      input_enabled=False, data_format="16-bit Unsigned")
        with patch("core.plc_panels.inspect_panel", return_value=fields) as panel:
            item["blob_properties"] = {"input_enabled": False, "font_size": 18}
            _complete_external_fields(self.editor.executor, dict(widgets=[requested]), actual)
            panel.assert_called_once_with(self.editor.executor, actual, 1)
            self.assertEqual(item["blob_properties"], {"input_enabled": False, "font_size": 18,
                                                       "data_format": "16-bit Unsigned"})
            item["blob_properties"] = {"input_enabled": True}
            with self.assertRaisesRegex(BindingError, "input_enabled"):
                _complete_external_fields(self.editor.executor, dict(widgets=[requested]), actual)

    def test_mixed_devices_500_points_no_missing_bindings(self):
        self.editor.devices["DemoB"] = dict(S7, endpoint="DemoB")
        self.store.load.return_value = table(
            [f"Signal{i},{name},M{i}.0,BOOL,RO" for i in range(250) for name in self.editor.devices],
            "Name,Device,Address,Type,Access")
        result = self.generate()
        self.assertEqual(result["external_dialog_count"], 500)
        pairs = {(item["device"], item["address"]) for item in result["tag_bindings"]}
        self.assertEqual(len(pairs), 500)
        for item in result["tag_bindings"]:
            w = self.editor.pages[item["window_no"]][item["canvas_index"]-1]
            self.assertEqual((w["device"], w["address"]), (item["device"], item["address"]))

    def test_unconfirmed_binding_counts_stop_next_page(self):
        place = self.editor.place_widgets
        def undercount(*args, **kwargs):
            return dict(place(*args, **kwargs), external_dialog_count=0)
        self.editor.place_widgets = undercount
        with self.assertRaisesRegex(ProjectGenerationError, "计数"):
            self.generate()
        self.assertEqual(self.editor.writes[-1], ("place", 11))

    def test_safety_and_unknown_device_do_not_degrade(self):
        self.editor.devices = {}
        result = self.generate()
        self.assertTrue(result["pages"])
        self.assertTrue(all(b["preview_only"] for b in result["tag_bindings"]))
        self.assertFalse(self.editor.writes)

    def test_unresolved_navigation_stops_preflight(self):
        self.editor.pages[10][0].pop("blob_properties")
        self.assertIn("导航", str(self.generate()["blockers"]))
        self.assertFalse(self.editor.writes)

    def test_occupied_during_creation(self):
        create = self.editor.create_project_window
        def race(n, **kwargs):
            receipt = create(n, **kwargs)
            self.editor.pages[14] = [dict(type="text")]
            return receipt
        self.editor.create_project_window = race
        with self.assertRaises(ProjectGenerationError) as failure:
            self.generate()
        self.assertEqual(failure.exception.details["created_windows"], [11])
        self.assertEqual(self.editor.writes, [("create", 11)])

    def test_first_mismatch_stops_all_remaining_writes(self):
        place = self.editor.place_widgets
        def corrupt(widgets, window_no, **kwargs):
            receipt = place(widgets, window_no, **kwargs)
            next(w for w in self.editor.pages[window_no] if w["type"]=="numeric")["address"] = "MW-888"
            return receipt
        self.editor.place_widgets = corrupt
        with self.assertRaises(ProjectGenerationError) as failure:
            self.generate()
        self.assertEqual(failure.exception.details["state"], "needs_review")
        self.assertEqual(self.editor.writes[-1], ("place", 11))
        self.assertTrue(self.editor.pages[11])
        self.assertFalse(self.editor.pages[14])

    def test_rest_and_mcp_defaults(self):
        app = create_app(self.editor.executor, "demo-key")
        with TestClient(app, headers={"X-API-Key":"demo-key"}) as client, patch(
                "server.api_mcp_server.build_tag_project", return_value={"ok":True}) as build:
            args = dict(target_device="BenchS7", preview_only=True, connections=DEVICES)
            self.assertEqual(client.post("/api/tags/generate-project", json=args).status_code, 200)
            asyncio.run(app.state.mcp.call_tool("generate_project_from_tags", args))
            self.assertEqual(build.call_count, 2)
            for call in build.call_args_list:
                self.assertEqual(call.kwargs["binding_mode"], "external_pages_only")
                self.assertEqual(call.kwargs["target_device"], "BenchS7")
                self.assertTrue(call.kwargs["preview_only"])
