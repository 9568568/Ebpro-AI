"""Synthetic point tables and replay of isolated 421s controls."""
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from core import canvas_changes
from core.ebpro_executor import EBProExecutor
from core.plc_address import decode, editor_spelling
from core.plc_devices import _grid_devices
from core.plc_driver_registry import checked_profiles
from core.plc_profile import match
from core.plc_tags import PLCTagStore, bind_plc_tags, parse_plc_tags
from core.tag_project_layout import plan_tag_project


FIXTURES = Path(__file__).parent / "fixtures"
GX = (FIXTURES / "gxworks2_comments.csv").read_text(encoding="utf-8-sig")


class GXComments(TestCase):
    def test_encodings_header_and_readonly_defaults(self):
        for encoding in ("utf-8", "utf-8-sig", "gb18030"):
            with self.subTest(encoding=encoding):
                skipped = []
                points = parse_plc_tags(GX.encode(encoding), skipped=skipped)
                self.assertEqual(skipped, ["P0", "P1"])
                self.assertEqual(len(points), 18)
                self.assertTrue(all(p["driver"] == "fx3u" and p["access"] == "read_only" for p in points))
                table = {p["name"]: p for p in points}
                for address in ("X0", "X17", "Y0", "Y17", "M0", "M12", "M124", "M1000",
                                "M8000", "M8002", "M8011", "M8012"):
                    self.assertEqual(table[address]["kind"], "bit")
                for address in ("D0", "D20", "D124", "D1000", "D8020", "T0"):
                    self.assertEqual(table[address]["data_type"], "16-bit Signed")
                self.assertEqual(table["X17"]["register_address"], "X-17")
                self.assertEqual(table["X17"]["comment"], "AlarmBit")

    def test_store_reports_pointers_and_preserves_overrides(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "demo.csv"
            path.write_text(GX, encoding="gb18030")
            store = PLCTagStore(folder)
            options = {"D0": {"data_type": "REAL"}, "D20": {"data_type": "DINT", "access": "RW",
                                                             "min": 0, "max": 9999},
                       "Y000": {"access": "RW", "mode": "切换开关"}}
            summary = store.import_file(path.name, gx_overrides=options, target_device="BenchFX")
            self.assertEqual(summary["skipped_count"], 2)
            self.assertEqual(summary["skipped_pointers"], ["P0", "P1"])
            data = store.load()
            items = {p["name"]: p for p in data["tags"]}
            self.assertEqual(items["Y0"]["access"], "read_write")
            self.assertEqual(items["D0"]["data_type"], "32-bit Float")
            self.assertEqual(items["D20"]["data_type"], "32-bit Signed")
            self.assertEqual(items["D20"]["width"], 2)
            self.assertEqual(items["D20"]["device"], "BenchFX")
            self.assertEqual(items["D20"]["access"], "read_write")
            for addr in ("P1", "X000", "M8002", "D99"):
                with self.assertRaises(ValueError):
                    store.import_file(path.name, gx_overrides={addr: {"access": "RW"}})
                self.assertEqual(store.load()["table_id"], summary["table_id"])

    def test_reject_invalid_io_and_unused_overrides(self):
        for text in (GX.replace("X017", "X018"), GX.replace("X017", "X0"), GX.replace('"P1"', '"P1"\t"Demo"')):
            with self.assertRaises(ValueError):
                parse_plc_tags(text.encode())
        with self.assertRaises(ValueError):
            parse_plc_tags(b"Name,Address\nRunFlag,M0", gx_overrides={"M0": {"access": "RW"}})

    def test_repeated_comments_and_no_title(self):
        text = GX.split("\n", 1)[1].replace("AlarmBit", "RunFlag")
        self.assertEqual(len(parse_plc_tags(text.encode())), 18)


class DriverRegisters(TestCase):
    def test_distinct_device_names(self):
        rows = [["BenchXD", "XINJE MTX XD/XL Series"], ["BenchXC", "XINJE XC Series"],
                ["BenchOther", "XINJE XD Series (Ethernet)"]]
        result = _grid_devices(["名称", "设备类型"], rows)
        self.assertEqual([r["driver"] for r in result.values()], ["xd", "xc", "unknown"])

    def test_native_radices(self):
        for driver in ("fx3u", "dvp", "xc", "xd"):
            self.assertEqual(decode(driver, "X017").start, 15)
            self.assertTrue(decode(driver, "X017").read_only)
            with self.assertRaisesRegex(ValueError, "八进制"):
                decode(driver, "Y18")
        self.assertEqual(editor_spelling("q", "X00af"), "X-AF")
        self.assertEqual(decode("q", "X-10").start, 16)
        self.assertEqual(decode("xd", "X10000").start, 4096)
        with self.assertRaisesRegex(ValueError, "H3U"):
            decode("h3u", "X10000")
        for raw in ("HM0", "HD0"):
            with self.assertRaises(ValueError):
                decode("xc", raw)

    def test_width_and_overlap(self):
        for driver, first, second in (("xd", "HD0", "HD1"), ("s7", "MW20", "MW22"),
                                      ("s7", "DB2.DBW4", "DB2.DBW6"), ("fx3u", "D1", "D2")):
            opts = dict(endpoint="Demo", station="1")
            span = decode(driver, first, words=2, **opts)
            self.assertEqual(span.bits, 32)
            self.assertTrue(span.overlaps(decode(driver, second, **opts)))
        self.assertEqual(decode("xd", "HD10000", words=2).bits, 32)
        for driver, raw in (("s7", "DB1.DBW9998"), ("s7", "MW65533"),
                            ("xd", "HM1"), ("modbus_tcp", "4x-65535")):
            with self.assertRaises(ValueError):
                decode(driver, raw, words=2)

    def test_siemens_word_input_uses_double_word_selectors_for_32_bits(self):
        csv = b"Name,Address,Type,Access\nTempPV,MW20,REAL,RO\nSpeedSP,DB100.DBW4,DINT,RO"
        points = parse_plc_tags(csv, driver="s7", target_device="BenchS7")
        self.assertEqual([p["register_address"] for p in points], ["MD-20", "DBDn-1000004"])
        widgets = [dict(type="numeric", tag=p["name"], properties={"一般属性": {"1206": False}})
                   for p in points]
        bound = bind_plc_tags(widgets, table=dict(tags=points))
        self.assertEqual([w["address"] for w in bound["widgets"]], ["MD-20", "DBDn-1000004"])
        self.assertEqual(editor_spelling("s7", "DB2.DBW4", words=2), "DBDn-20004")
        self.assertEqual(editor_spelling("s7", "DB2.DBW4"), "DBn-20004")
        self.assertEqual(editor_spelling("s7", "MW-20", words=2), "MD-20")

    def test_import_and_bind(self):
        data = b"Name,Address,Type,Access\nRunFlag,X10000,BOOL,RO\nAlarmBit,HM0,BOOL,RO\nTempPV,HD0,REAL,RW"
        points = parse_plc_tags(data, driver="xd", target_device="BenchXD")
        self.assertEqual([p["register_address"] for p in points], ["X-10000", "HM-0", "HD-0"])
        widgets = [dict(type=t, tag=p["name"]) for p, t in zip(points, ("bit_lamp", "bit_lamp", "numeric"))]
        bound = bind_plc_tags(widgets, table=dict(tags=points))
        self.assertEqual([w["address"] for w in bound["widgets"]], ["X-10000", "HM-0", "HD-0"])
        self.assertFalse(any(p.get("symbolic") for p in parse_plc_tags(data)))

    def test_external_plan_switch_and_numeric(self):
        data = b"Name,Address,Type,Access,Mode\nMotorCmd,HM0,BOOL,RW," + "切换开关".encode()
        points = parse_plc_tags(data + b"\nTempPV,HD4,REAL,RO,\nRunFlag,X10000,BOOL,RO,", driver="xd")
        devices = {"BenchXD": dict(driver="xd", endpoint="Demo", station="1")}
        result = plan_tag_project(dict(tags=points), devices=devices)
        self.assertFalse(result["blockers"])
        self.assertEqual([w["control"] for w in result["tag_bindings"]], ["bit_switch", "numeric", "bit_lamp"])

    def test_undeclared_large_registers_wait_for_the_project_driver(self):
        for driver, raw, dtype in (
            ("xd", "HD100001", "INT"), ("xd", "HM-100001", "BOOL"), ("xd", "Y-104000", "BOOL"),
            ("q", "D-20123", "INT"), ("xd", "D-10001", "INT"), ("h5u", "UW-120041", "INT"),
        ):
            with self.subTest(driver=driver, address=raw):
                data = f"Name,Address,Type,Access\nRunFlag,{raw},{dtype},RO\n".encode()
                point, = parse_plc_tags(data, target_device="BenchA")
                self.assertNotIn("symbolic", point)
                self.assertNotIn("register_address", point)
                table = {"tags": [point]}

                def blockers(key):
                    devices = {"BenchA": dict(driver=key, endpoint="Bench", station="1")}
                    return plan_tag_project(table, devices=devices)["blockers"]

                self.assertFalse(blockers(driver))
                self.assertTrue(blockers("unknown"))
                self.assertTrue(blockers("h3u"))
                with self.assertRaises(ValueError):
                    parse_plc_tags(data, driver="h3u", target_device="BenchA")


class ChangePlan(TestCase):
    def setUp(self):
        self.ex = EBProExecutor()
        self.port = Mock()
        self.port.session.return_value = nullcontext()
        self.devices = {"BenchA": dict(driver="xd", signature="500200")}

    def plan(self, address, kind="bit_lamp", **fields):
        target = dict(type=kind, width=144, height=39, x=4, y=4)
        canvas = canvas_changes.identify(dict(widgets=[target], count=1, project="Demo", window_no=10,
                                               plc_devices=self.devices), "Demo")
        self.port.canvas.return_value = canvas
        with patch("core.ebpro_change_editor.ChangeEditor", return_value=self.port):
            return self.ex.plan_hmi_change("update_object", object_ref=target["object_ref"],
                                           changes=dict(device="BenchA", address=address, **fields))

    def test_fail_before_selection(self):
        for raw, kind in (("X10008", "bit_lamp"), ("Y10409", "bit_lamp"), ("X10000", "bit_switch"),
                          ("HM0", "numeric"), ("HD0", "bit_lamp"), ("Invalid", "bit_lamp"),
                          ("D1F", "numeric"), ("HD-1000.1", "numeric")):
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "信捷 XD/XL"):
                self.plan(raw, kind)
        self.port.select.assert_not_called()
        self.port.edit_selected.assert_not_called()

    def test_double_word_plan_preserves_db_and_offset(self):
        self.devices["BenchA"] = dict(driver="s7", signature="dd0100")
        props = {"格式": {"1952": "32-bit Float"}}
        for raw, address in (("MW-4", "MD-4"), ("DBn-1008000", "DBDn-1008000"),
                             ("DB2.DBW124", "DBDn-20124")):
            entry = self.plan(raw, "numeric", properties=props)
            self.assertEqual(entry["changes"]["address"], address)

    def test_dialog_offsets_and_unsigned_format_are_independently_read_back(self):
        def edit(action, changes, target):
            row = dict(target, device="BenchA", address=expected, blob_properties={
                "input_enabled": False, "data_format": "16-bit Unsigned"})
            self.port.canvas.return_value = dict(self.port.canvas.return_value, widgets=[row])
        self.port.edit_selected.side_effect = edit
        for driver, raw, expected in (
            ("xd", "HD10001", "HD-10001"), ("xd", "D120004", "D-120004"),
            ("fx3u", "D8020", "D-8020"), ("s7", "DB3.DBW2", "DBn-30002"),
            ("s7", "DB50.DBW20", "DBn-500020"), ("s7", "DB65535.DBW2", "DBn-655350002"),
            ("h3u", "R32767", "R-32767"), ("h5u", "UW20000", "UW-20000"),
        ):
            with self.subTest(driver=driver, address=raw):
                self.devices["BenchA"] = dict(driver=driver)
                entry = self.plan(raw, "numeric", properties={"一般属性": {"1206": False},
                                                               "格式": {"1952": "16-bit Unsigned"}})
                self.assertEqual(entry["changes"]["address"], expected)
                receipt = self.apply(entry)
                self.assertEqual(receipt["readback"], dict(source="canvas", device="BenchA", address=expected,
                                                           input_enabled=False, data_format="16-bit Unsigned"))
        self.port.read_binding.assert_not_called()

    def test_known_register_drivers_still_check_radix_access_type_and_span(self):
        from core.plc_address import resolve_widget
        for driver, raw, kind in (
            ("fx3u", "X-8", "bit_lamp"), ("q", "X-1F", "bit_switch"), ("xd", "X7777777", "bit_switch"),
            ("s7", "I-1", "bit_switch"), ("s7", "DBnBit-5000008", "bit_lamp"),
            ("s7", "DBn-500020", "bit_lamp"), ("s7", "DBn-0", "numeric"),
            ("h3u", "X-18", "bit_lamp"), ("h3u", "D-15", "bit_switch"),
            ("modbus_tcp", "1x-8", "bit_switch"), ("modbus_tcp", "4x-5", "bit_lamp"),
        ):
            self.devices["BenchA"] = dict(driver=driver)
            with self.subTest(driver=driver, address=raw), self.assertRaises(ValueError):
                self.plan(raw, kind)
        for driver, raw in (("modbus_tcp", "3x-2"), ("s7", "IW-20")):
            self.devices["BenchA"] = dict(driver=driver)
            fields = dict(device="BenchA", address=raw)
            target = dict(type="numeric", blob_properties={"input_enabled": True})
            with self.assertRaisesRegex(ValueError, "只读"):
                resolve_widget(fields, self.devices, target)
            target["blob_properties"]["input_enabled"] = False
            self.assertEqual(resolve_widget(fields, self.devices, target), fields)
        self.port.select.assert_not_called()
        self.port.edit_selected.assert_not_called()

    def test_changed_device_stops_apply(self):
        entry = self.plan("HM0")
        self.assertEqual(entry["changes"]["address"], "HM-0")
        self.devices["BenchA"] = dict(driver="xc", signature="420000")
        with patch("core.ebpro_change_editor.ChangeEditor", return_value=self.port), self.assertRaises(ValueError):
            self.ex.apply_hmi_change(entry["plan_id"])
        self.port.select.assert_not_called()

    def test_normalize_using_actual_driver(self):
        for raw, kind, addr in (("HD0", "numeric", "HD-0"), ("X10000", "bit_lamp", "X-10000"),
                                ("Y00017", "bit_switch", "Y-17")):
            self.assertEqual(self.plan(raw, kind)["changes"]["address"], addr)
        self.devices["BenchA"] = dict(driver="twincat")
        self.assertEqual(self.plan("HM0")["changes"]["address"], "HM0")

    def apply(self, entry):
        with patch("core.ebpro_change_editor.ChangeEditor", return_value=self.port):
            return self.ex.apply_hmi_change(entry["plan_id"])

    def test_settings_fallback_rechecked_for_both_missing_and_unknown_headers(self):
        settings = _grid_devices(["名称", "设备类型"], [["BenchA", "XINJE MTX XD/XL Series"]])
        def edit(action, changes, target):
            self.port.canvas.return_value = dict(self.port.canvas.return_value, widgets=[dict(target, **changes)])
        self.port.edit_selected.side_effect = edit
        for header in (None, {"BenchA": dict(driver="unknown", signature="abcdef")}):
            self.devices = header
            for raw, kind, expected in (("X10000", "bit_lamp", "X-10000"),
                                        ("Y10000", "bit_lamp", "Y-10000"),
                                        ("BenchA:HM0", "bit_switch", "HM-0"),
                                        ("HD0", "numeric", "HD-0"),
                                        ("Y00017", "bit_switch", "Y-17")):
                with self.subTest(raw=raw, header=header), patch(
                        "core.plc_devices.settings_devices", return_value=settings) as read:
                    entry = self.plan(raw, kind)
                    self.assertEqual(entry["changes"], dict(device="BenchA", address=expected))
                    self.assertEqual(self.apply(entry)["state"], "applied")
                    self.assertEqual(read.call_count, 2)
                    self.assertEqual(self.port.edit_selected.call_args.args[1], entry["changes"])

    def test_no_settings_for_known_driver_ordinary_addresses_or_bad_alias(self):
        with patch("core.plc_devices.settings_devices") as read:
            self.plan("X10000")
            self.devices = None
            self.plan("X0")
            self.devices = {"bencha": dict(driver="xd")}
            with self.assertRaisesRegex(ValueError, "设备名称"):
                self.plan("HM0")
            self.devices = {"BenchA": dict(driver="xc")}
            with self.assertRaisesRegex(ValueError, "XC"):
                self.plan("HD0", "numeric")
            read.assert_not_called()

    def test_settings_identity_and_register_syntax_are_mandatory(self):
        self.devices = None
        for settings in (None, {}, {"bencha": dict(driver="xd")}, {"BenchA": dict(driver="unknown")},
                         {"BenchA": dict(driver="xc")}, {"BenchA": dict(driver="h3u")}):
            with self.subTest(settings=settings), patch("core.plc_devices.settings_devices", return_value=settings):
                with self.assertRaisesRegex(ValueError, "系统参数"):
                    self.plan("X10000")
        with patch("core.plc_devices.settings_devices", return_value={"BenchA": dict(driver="xd")}):
            for raw, kind in (("X10008", "bit_lamp"), ("X10000", "bit_switch"), ("HD0", "bit_lamp"),
                              ("Y10408", "bit_lamp"), ("HM10", "numeric")):
                with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "信捷 XD/XL"):
                    self.plan(raw, kind)
            for raw, expected in (("Y10400", "Y-10400"), ("HM10001", "HM-10001")):
                self.assertEqual(self.plan(raw)["changes"]["address"], expected)
        self.port.select.assert_not_called()

    def test_safety_only_lookup_and_settings_drift_stop_before_selection(self):
        self.devices = None
        initial = {"BenchA": dict(driver="xd")}
        for changed in (None, {"BenchA": dict(driver="xc")}, {**initial, "BenchB": dict(driver="xc")}):
            with patch("core.plc_devices.settings_devices", side_effect=[initial, changed]):
                entry = self.plan("M0", properties={"安全": {"address": "BenchA:HM0"}})
                self.assertEqual(entry["changes"]["properties"]["安全"]["address"], "HM-0")
                with self.assertRaises(canvas_changes.ChangeConflict):
                    self.apply(entry)
                self.assertEqual(self.ex._change_plans[entry["plan_id"]]["state"], "stopped")
        self.port.select.assert_not_called()

    def test_settings_read_must_preserve_page_and_target(self):
        self.devices = None
        def switch_page(_):
            page = self.port.canvas.return_value
            self.port.canvas.return_value = dict(page, window_no=11)
            return {"BenchA": dict(driver="xd")}
        with patch("core.plc_devices.settings_devices", side_effect=switch_page):
            with self.assertRaises(canvas_changes.ChangeConflict):
                self.plan("HM0")
        with patch("core.plc_devices.settings_devices", side_effect=RuntimeError("请关闭工程设置并人工复核。")):
            with self.assertRaisesRegex(RuntimeError, "请关闭工程设置"):
                self.plan("HM0")
        self.port.select.assert_not_called()

    def test_selected_driver_conflict_stops_before_property_edit(self):
        self.devices = None
        with patch("core.plc_devices.settings_devices", return_value={"BenchA": dict(driver="xd")}):
            entry = self.plan("HM0")
            with patch("core.plc_devices.project_devices", return_value={"BenchA": dict(driver="xc")}):
                with self.assertRaises(canvas_changes.ChangeConflict):
                    self.apply(entry)
        self.port.edit_selected.assert_not_called()

    def test_batch_resolves_unknown_driver_once_for_both_bindings(self):
        page = dict(plc_devices={"BenchA": dict(driver="unknown", signature="abcdef")})
        widgets = [dict(device="BenchA", type="bit_lamp", address="X10000"),
                   dict(device="BenchA", type="numeric", address="HD0",
                        properties={"安全": {"address": "BenchA:HM0"}})]
        with (patch("core.ebpro_native_bridge.is_native_bridge_available", return_value=True),
              patch("core.ebpro_canvas_reader.read_active_canvas", return_value=page),
              patch("core.plc_devices.settings_devices", return_value={"BenchA": dict(driver="xd")}) as read):
            result = self.ex._resolve_register_widgets(widgets)
        read.assert_called_once_with(self.ex)
        self.assertEqual([w["address"] for w in result], ["X-10000", "HD-0"])
        self.assertEqual(result[1]["properties"]["安全"]["address"], "HM-0")



class ProfileMatrix(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profiles, _ = checked_profiles()

    def test_independent_421s_replays(self):
        import json
        from zipfile import ZipFile
        from core.ebpro_canvas_reader import _PART_CLASS
        from core.plc_active_batch import page_records
        from core.plc_batch import ExternalBatch, verify_fast_bindings
        from core.plc_driver_registry import registry
        from core.plc_profile import batch_resources, digest, encode, frame, single

        by_name = {item["file"]: p for item, p in zip(
            (ref for rule in registry()[0].values() for ref in rule.get("profiles", ())),
            self.profiles, strict=True)}
        ex = EBProExecutor()
        seen = {}
        with ZipFile(FIXTURES / "421s_plc_baton4.zip") as z, batch_resources():
            info = json.loads(z.read("controls.json"))
            self.assertEqual(len(info), 18)
            for name, proof in info.items():
                self.assertEqual(proof["errors"], 0)
                self.assertGreater(proof["compiled_bytes"], 0)
                raw = z.read(name + ".page")
                page, widgets, records = page_records(raw, 10)
                for row in proof["controls"]:
                    file = row["profile"]
                    p = by_name[file]
                    i, j = row["seed"], row["index"]
                    a, b = widgets[i], widgets[j]
                    self.assertTrue(i < j)
                    self.assertEqual(a["device"], b["device"])
                    self.assertEqual(row["address"], b["address"])
                    # Both Word projects already contained the same MW-20 seed.
                    sample = 0 if file == "s7_mw_display.json" else int(name[-1])
                    self.assertEqual(digest(records[i]), p["evidence"][sample]["sample"])
                    fields = {tab: dict(values) for tab, values in p["properties"].items()}
                    target = {k: b[k] for k in ("x", "y", "width", "height", "device", "address", "type")}
                    target["properties"] = fields
                    self.assertIs(match(target, self.profiles, signature=p["shape"]["signature"]), p)
                    # Readback includes style evidence unavailable as input
                    # to the template writer. Replay the signed request fields.
                    first = dict(target, **{key: a[key] for key in ("x", "y", "width", "height", "address")})
                    source = frame(ex, first)
                    seed = (raw[:6] + b"\x01\x00" + raw[8:24] + source[24:40] + raw[40:page.marker-2]
                            + b"\x01\x00" + _PART_CLASS + records[i])
                    old, new = (w["address"].split("-")[1] for w in (a, b))
                    predicted = encode(p, seed, source, frame(ex, target), a["device"], old, new)
                    self.assertEqual(single(predicted, b["type"], b["device"])[1], records[j])
                    if p["kind"] == "numeric":
                        self.assertEqual(b["blob_properties"]["data_format"], fields["格式"]["1952"])
                        self.assertIs(b["blob_properties"]["input_enabled"], fields["一般属性"]["1206"])
                    if p["kind"] == "bit_switch":
                        self.assertEqual(b["mode"], fields["一般属性"]["1151"])
                    if file not in seen:
                        batch = ExternalBatch([first, target])
                        batch.begin(first, 10)
                        self.assertTrue(batch.needs_sample())
                        batch.remember(ex, first, seed, 10)
                        stamped = batch.encode(ex, target, 10)
                        # The executor replaces the zeroed copy ID on every paste.
                        self.assertNotEqual(stamped[2:6], bytes(4))
                        self.assertEqual(stamped[:2] + bytes(4) + stamped[6:], predicted)
                        verify_fast_bindings([target], raw, batch=batch)
                        self.assertIsNone(batch.encode(ex, target, 11))
                    seen.setdefault(file, set()).add(new)
        self.assertEqual(len(by_name), 106)
        self.assertEqual(seen, {file: set(p["verified_offsets"]) for file, p in by_name.items()})

    def test_no_unsupported_double_word_selectors(self):
        names = {p["area"] for p in self.profiles if p["bits"] == 32 and p["driver"] == "s7"}
        self.assertEqual(names, {"MD", "DBDn"})

    def test_legal_unprofiled_requests_are_dialog_only_even_in_repeated_groups(self):
        from core.plc_batch import ExternalBatch
        from core.plc_preflight import performance_plan
        from core.plc_address import resolve_widget
        for driver, kind, raw, fmt in (
            ("xd", "bit_lamp", "X7777777", None), ("xd", "bit_lamp", "Y10400", None),
            ("xd", "bit_lamp", "HM10001", None), ("xd", "numeric", "HD10000", "32-bit Float"),
            ("fx3u", "numeric", "D20", "16-bit Unsigned"), ("s7", "numeric", "DB3.DBW2", "16-bit Signed"),
            ("s7", "numeric", "DB50.DBW20", "32-bit Float"), ("s7", "bit_lamp", "DB50.DBX0.7", None),
            ("s7", "bit_lamp", "DB3.DBX0.7", None), ("s7", "bit_lamp", "DB65535.DBX9999.7", None),
        ):
            with self.subTest(driver=driver, address=raw):
                w = dict(type=kind, device="BenchA", x=0, y=0, width=144, height=39, address=raw)
                if fmt:
                    w["properties"] = {"一般属性": {"1206": False}, "格式": {"1952": fmt}}
                w = resolve_widget(EBProExecutor._validate_widget(w), {"BenchA": {"driver": driver}})
                rows = [w, dict(w, y=50)]
                self.assertIsNone(match(w, self.profiles))
                self.assertFalse(ExternalBatch(rows).groups)
                self.assertEqual(performance_plan(rows)["dialog_count"], 2)

    def test_db_digits_do_not_authorize_arbitrary_blocks(self):
        from core.plc_profile import checked_offset
        for p in self.profiles:
            if p["area"] not in ("DBn", "DBDn", "DBnBit"):
                continue
            scale = 100000 if p["area"] == "DBnBit" else 10000
            for n in (1, 2, 10, 100):
                self.assertEqual(checked_offset(p, str(n*scale+4)).space, f"DB{n}")
            for n in (0, 3, 11, 101):
                with self.assertRaises(ValueError):
                    checked_offset(p, str(n*scale+4))
            with self.assertRaises(ValueError):
                checked_offset(p, str(scale + (8 if scale == 100000 else 3)))

    def test_unverified_profiles_do_not_match(self):
        from core.plc_profile import checked_offset
        for p in self.profiles:
            with self.subTest(driver=p["driver"], area=p["area"]):
                for raw in ("00", "012", "1.0", "１２", "-4", "10000000000"):
                    with self.assertRaises(ValueError):
                        checked_offset(p, raw)
                if p["area"] in ("DBn", "DBDn", "DBnBit"):
                    continue
                radix = ("X" if p["driver"] == "q" else "o") if p["area"] in ("X", "Y") else "d"
                with self.assertRaises(ValueError):
                    checked_offset(p, format(p["ranges"][-1][1] + 1, radix))

    def test_profile_groups_never_share_actions_or_formats(self):
        from core.plc_batch import ExternalBatch
        def request(kind, props):
            return dict(type=kind, device="BenchA", x=4, y=4, width=144, height=39,
                        address="HM-0" if kind == "bit_switch" else "HD-0", properties=props)
        switches = [request("bit_switch", {"一般属性": {"1151": value}}) for value in ("复归型", "切换开关")]
        numbers = [request("numeric", {"一般属性": {"1206": False}, "格式": {"1952": fmt}})
                   for fmt in ("16-bit Signed", "32-bit Signed", "32-bit Float")]
        self.assertFalse(ExternalBatch(switches + numbers).groups)
        self.assertEqual(len(ExternalBatch((switches + numbers) * 2).groups), 5)
