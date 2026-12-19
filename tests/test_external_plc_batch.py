import struct
import unittest
from contextlib import ExitStack, nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from core.ebpro_executor import EBProExecutor
from core.plc_batch import ExternalBatch, binding, enter_root_row, pick_filtered_tag, scan_direct_tags, scope_branches, verify_fast_bindings, witness_picker
from tests.test_external_plc_blob import DEVICE, expected_archive, h3u_lamp_pairs, local_control, s7_lamp_pairs


def lamp(name, x=32):
    return dict(type="bit_lamp", x=x, y=52, width=100, height=60, device=DEVICE, address=name)


class ExternalBatchTests(unittest.TestCase):
    def test_verify_original_register_samples_and_reject_other_device_or_address(self):
        for pair in (*h3u_lamp_pairs(), *s7_lamp_pairs(), *s7_lamp_pairs(english=True)):
            (first, raw), (second, _) = pair
            verify_fast_bindings([first], raw)
            for field, value in (("device", "Other"), ("address", second["address"])):
                with self.assertRaisesRegex(RuntimeError, field):
                    verify_fast_bindings([{**first, field: value}], raw)

    def test_verify_exact_symbol_and_label_register(self):
        raw = expected_archive(local_control("bit_lamp"), "Station.Signal")
        verify_fast_bindings([lamp("Station.Signal")], raw)
        with self.assertRaisesRegex(RuntimeError, "address"):
            verify_fast_bindings([lamp("Station.signal")], raw)
        modbus = expected_archive(local_control("bit_lamp"), "30", source_code=2, driver=b"\x3a\x00\x00")
        verify_fast_bindings([dict(lamp("0x-30"), label_tag="Caption")], modbus)

    def test_unknown_driver_or_missing_security_binding_stops(self):
        unknown = expected_archive(local_control("bit_lamp"), "Station.Signal", driver=b"\x00\x00\x00")
        with self.assertRaisesRegex(RuntimeError, "未验证"):
            verify_fast_bindings([lamp("Station.Signal")], unknown)
        guard = dict(lamp("Station.Signal"), type="bit_switch",
                     properties={"安全": {"device": DEVICE, "address": "Station.Ready"}})
        unguarded = expected_archive(local_control("bit_switch"), "Station.Signal")
        with self.assertRaisesRegex(RuntimeError, "security_device"):
            verify_fast_bindings([guard], unguarded)

    def test_absolute_lamp_requires_seed_for_its_project_page_device_and_area(self):
        ex = EBProExecutor()
        pairs = [*h3u_lamp_pairs(), *s7_lamp_pairs()]
        widgets = [widget for pair in pairs for widget, _ in pair]
        batch = ExternalBatch(widgets)
        scope = (1, 2, "Bench.emtp", 10)
        for (first, seed), (second, expected) in pairs:
            with self.subTest(area=first["address"]):
                batch.begin(first, scope)
                self.assertIsNone(batch.encode(ex, second, scope))
                batch.remember(ex, first, seed, scope)
                self.assertEqual(batch.encode(ex, second, scope)[24:], expected[24:])
                self.assertIsNone(batch.encode(ex, second, (1, 2, "Bench.emtp", 11)))
                for fields in ({"label_tag": "Demo"}, {"device": "练习设备"},
                               {"properties": {"安全": {"device": "OtherBench", "address": "M-20"}}}):
                    self.assertIsNone(binding({**second, **fields}))

    def test_s7_seeds_do_not_travel_between_chinese_and_english_projects(self):
        ex = EBProExecutor()
        pairs = list(s7_lamp_pairs(english=True))
        batch = ExternalBatch([w for pair in pairs for w, _ in pair])
        original, current = (1, 2, "Original.emtp", 10), (1, 2, "New.emtp", 10)
        for (first, seed), _ in s7_lamp_pairs():
            batch.begin(first, original)
            batch.remember(ex, first, seed, original)
        self.assertEqual(len(batch.seeds), 4)
        for (first, seed), (second, expected) in pairs:
            with self.subTest(area=first["address"]):
                batch.begin(first, current)
                self.assertIsNone(batch.encode(ex, second, current))
                batch.remember(ex, first, seed, original)
                self.assertIsNone(batch.encode(ex, second, current))
                batch.remember(ex, first, seed, current)
                self.assertEqual(batch.encode(ex, second, current)[24:], expected[24:])
                self.assertIsNone(batch.encode(ex, second, original))

    def test_vendor_batches_use_current_device_sample_and_observed_target_type(self):
        for driver, prefix in ((bytes.fromhex("15 01 00"), ""), (bytes.fromhex("bd 01 00"), "VAR://")):
            with self.subTest(driver=driver):
                a, b = lamp(prefix + "Training.First"), lamp(prefix + "Training.Second", 160)
                scope = (1, 2, "Training", 3)
                ex = EBProExecutor()
                batch = ExternalBatch([a, b])
                batch.begin(a, scope)
                batch.types[(DEVICE, a["address"])] = "BOOL"
                seed = expected_archive(local_control("bit_lamp"), a["address"], driver=driver)
                batch.remember(ex, a, seed, scope)
                self.assertIsNone(batch.encode(ex, b, scope))
                batch.types[(DEVICE, b["address"])] = "BOOL"
                batch.remember(ex, a, seed, scope)
                result = batch.encode(ex, b, scope)
                self.assertEqual(result[24:], expected_archive(local_control("bit_lamp", pos=(160, 52)),
                                                              b["address"], driver=driver)[24:])
                self.assertIsNone(batch.encode(ex, b, (1, 2, "Training", 4)))

    def test_legacy_template_without_fingerprint_keeps_ordinary_dialog_path(self):
        first, second = lamp("Bench.First"), lamp("Bench.Second")
        batch = ExternalBatch([first, second])
        batch.begin(first, "scope")
        batch.types.update({(DEVICE, first["address"]): "BOOL", (DEVICE, second["address"]): "BOOL"})
        ex = MagicMock()
        with patch("core.plc_batch.load_template_schema", return_value={"formats": [{"name": "EBClipboardObject"}]}):
            batch.remember(ex, first, b"sample", "scope")
        self.assertIsNone(batch.encode(ex, second, "scope"))
        ex._prepare_payloads.assert_not_called()

    def test_partially_visible_tag_row_is_looked_up_again_after_scrolling(self):
        def rect(left, top, right, bottom):
            return SimpleNamespace(left=left, top=top, right=right, bottom=bottom)
        table = MagicMock()
        table.BoundingRectangle = rect(0, 450, 320, 996)
        heading = MagicMock(ControlTypeName="HeaderControl", Name="名称", BoundingRectangle=rect(0, 450, 140, 465))
        item = MagicMock(ControlTypeName="DataItemControl", Name="Start", IsOffscreen=False,
                         BoundingRectangle=rect(0, 962, 140, 1007))
        table.GetChildren.return_value = [heading, item]
        self.assertIsNone(EBProExecutor._visible_tag_cell(table, "Start"))
        item.BoundingRectangle = rect(0, 692, 140, 737)
        self.assertIs(EBProExecutor._visible_tag_cell(table, "Start"), item)

    def test_global_filter_requires_matching_name_and_parent_path(self):
        ex = MagicMock(timeout=1)
        other, right = MagicMock(), MagicMock()
        rows = [(other, "Signal", "BOOL", "Other"), (right, "Signal", "BOOL", "Training")]
        with patch("core.plc_batch._visible_typed_rows", return_value=rows):
            result = pick_filtered_tag(ex, MagicMock(), MagicMock(), MagicMock(IsEnabled=True), "Training.Signal", "Signal")
        self.assertIs(result, right)
        other.Click.assert_not_called()
        right.Click.assert_called_once()
        self.assertEqual(ex._wait_value.call_args.args[-1], "Training.Signal")

    def test_optional_filtered_witness_declines_duplicates_and_incomplete_pages(self):
        ex, picker = MagicMock(timeout=1), MagicMock()
        row = (MagicMock(), "Signal", "BOOL", "Training")
        for pages in ([[row, row]], [[row], [row], [row, (MagicMock(), "Signal", "BOOL", "Other")]]):
            with self.subTest(count=len(pages)), patch("core.plc_batch._visible_typed_rows", side_effect=pages):
                self.assertIsNone(pick_filtered_tag(ex, picker, MagicMock(), MagicMock(),
                                                    "Training.Signal", "Signal", one_page=True))
        row[0].Click.assert_not_called()

    def test_property_window_requeries_transient_tree_without_a_second_open(self):
        from comtypes import COMError
        ex = EBProExecutor()
        main, stale, ready, view = [MagicMock() for _ in range(4)]
        error = COMError(-2146233083, None, (None, None, None, 0, None))
        with (patch.object(ex, "_blob_paste_target", return_value=view),
              patch.object(ex, "_property_candidates", side_effect=[{}, {7: "控件属性"}, {7: "控件属性"}]),
              patch("uiautomation.ControlFromHandle", side_effect=[error, ready]),
              patch("core.ebpro_executor.time.sleep")):
            self.assertIs(ex._open_widget_dialog(main), ready)
        view.SendKeys.assert_called_once_with("{Enter}", waitTime=.15)

    def test_standard_external_placement_keeps_coordinates_after_copy_and_high_speed_batch(self):
        ex = EBProExecutor(base_x=20, base_y=20)
        ex.paste_index = 9
        main = MagicMock()
        main.WindowControl.return_value.Exists.return_value = False
        placed = lamp("Station.Pilot", x=258) | {"y": 8}
        with (patch.object(ex, "_ui_context", return_value=nullcontext()),
              patch.object(ex, "_main_window", return_value=main), patch.object(ex, "_checked_editor_hwnd"),
              patch.object(ex, "_activate"), patch.object(ex, "_focus_canvas"), patch.object(ex, "_blob_paste_target"),
              patch.object(ex, "_send_standard_paste", return_value=False) as paste):
            self.assertFalse(ex.place_single_widget(placed))
        blob = paste.call_args.args[2][0][1]
        self.assertEqual(struct.unpack_from("<4i", blob, 24), (258, 8, 357, 67))

    def test_normal_generation_captures_one_dialog_then_batches_and_releases_evidence(self):
        ex = EBProExecutor()
        words = [lamp("Station.Indicator" + str(n), 32 + n % 8 * 115) | {"y": 52 + n // 8 * 65}
                 for n in range(82)]
        sentinel = dict(object_ref="ref", **words[0])
        seed = expected_archive(local_control("bit_lamp"), words[0]["address"])
        editor = MagicMock()
        observed = []

        def edit(_action, _changes, _target):
            batch = ex._external_batch
            observed.append(batch.current.address)
            for w in words:
                batch.types[(DEVICE, w["address"])] = "BOOL"

        def select(_port, _widget, _window_no):
            ex.base_x = ex.base_y = 20
            ex.paste_index = 0
            return sentinel, seed

        editor.edit_selected.side_effect = edit
        main = MagicMock(ProcessId=20)
        main.WindowControl.return_value.Exists.return_value = False
        send = MagicMock(side_effect=lambda _pid, _path, blobs, **_: {"pasted": len(blobs), "active_window": 11})
        with ExitStack() as stack:
            for name, result in {"_ui_context": nullcontext(), "_main_window": main, "_checked_editor_hwnd": 10,
                                 "_require_no_modal": None, "_activate": None, "_focus_canvas": None,
                                 "_register_addresses": None, "_external_scope": (20, 10, "Training", 4),
                                 "_standard_paste_selected": False, "_send_standard_paste": True,
                                 "_blob_paste_target": main}.items():
                stack.enter_context(patch.object(ex, name, return_value=result))
            stack.enter_context(patch.object(ex, "_select_new_device_widget", side_effect=select))
            stack.enter_context(patch("core.ebpro_change_editor.ChangeEditor", return_value=editor))
            stack.enter_context(patch("core.ebpro_native_bridge.paste_blobs_native", send))
            def read_batch(pid, path, number):
                blobs = send.call_args.args[2]
                if len(blobs) == 1:
                    return blobs[0]
                marker = blobs[0].index(b"\xff\xff\x01\x00\x0b\x00CPartObject")
                header = bytearray(blobs[0][:marker-2] + struct.pack("<H", len(blobs)))
                struct.pack_into("<4i", header, 24, 0, 0, 1023, 767)
                return header + blobs[0][marker:] + b"".join(b"\x01\x80" + b[marker+17:] for b in blobs[1:])

            read = stack.enter_context(patch("core.ebpro_native_bridge.read_canvas_native", side_effect=read_batch))
            stack.enter_context(patch("core.ebpro_native_bridge.switch_window_native"))
            stack.enter_context(patch("core.ebpro_executor.ensure_editor_paste_cache"))
            result = ex.place_widgets(words, lambda _: None, window_no=11)
            self.assertEqual((result["external_fast_count"], result["external_dialog_count"]), (81, 1))
            self.assertEqual(observed, [words[0]["address"]])
            self.assertIsNone(ex._external_batch)
            self.assertEqual(read.call_count, 3)
        chunks = [call.args[2] for call in send.call_args_list]
        self.assertEqual(list(map(len, chunks)), [40, 40, 1])
        blobs = [blob for chunk in chunks for blob in chunk]
        self.assertEqual([struct.unpack_from("<ii", blob, 24) for blob in blobs], [(w["x"], w["y"]) for w in words[1:]])
        self.assertEqual(len({blob[2:6] for blob in blobs}), len(blobs))

    def test_scoped_witness_and_fresh_seed_required(self):
        first, second = lamp("Station.Pilot"), lamp("Station.Feed", 180)
        scope = (1, 2, "Training", 3)
        batch = ExternalBatch([first, second])
        ex = EBProExecutor(base_x=20, base_y=20)
        ex.paste_index = 37
        batch.begin(first, scope)
        batch.types[DEVICE, first["address"]] = "BOOL"
        self.assertEqual(batch.pending_tags(DEVICE, first["address"]), (second["address"],))
        self.assertFalse(batch.needs_sample())
        self.assertIsNone(batch.encode(ex, second, scope))
        batch.types[DEVICE, second["address"]] = "BOOL"
        self.assertTrue(batch.needs_sample())
        seed = expected_archive(local_control("bit_lamp"), first["address"])
        batch.remember(ex, first, seed, scope)
        actual = batch.encode(ex, second, scope)
        self.assertIsNotNone(actual)
        self.assertEqual(struct.unpack_from("<4i", actual, 24), (180, 52, 279, 111))
        self.assertIn(second["address"].encode("utf-16-le"), actual)
        self.assertIsNone(batch.encode(ex, second, (1, 2, "Training", 4)))
        batch.begin(second, (1, 2, "Training", 4))
        self.assertFalse(batch.seeds)
        self.assertFalse(batch.types)
        self.assertIsNone(ExternalBatch([first, second]).encode(ex, second, scope))

    def test_mismatched_seed_geometry_or_type_uses_dialog(self):
        a, b = lamp("Station.First"), lamp("Station.Second")
        ex = EBProExecutor()
        scope = (1, 2, "Bench", 3)
        batch = ExternalBatch([a, b])
        batch.begin(a, scope)
        batch.types.update({(DEVICE, a["address"]): "BOOL", (DEVICE, b["address"]): "DINT"})
        self.assertFalse(batch.needs_sample())
        batch.types[DEVICE, b["address"]] = "BOOL"
        seed = expected_archive(local_control("bit_lamp", pos=(33, 52)), a["address"])
        batch.remember(ex, a, seed, scope)
        self.assertFalse(batch.seeds)
        self.assertIsNone(batch.encode(ex, b, scope))
        batch.begin(a, None)
        self.assertIsNone(batch.current)

    def test_register_area_uses_current_driver_sample_without_symbol_picker(self):
        a, b = lamp("0x-1"), lamp("0x-18", 188)
        ex = EBProExecutor()
        scope = (1, 2, "Bench", 3)
        batch = ExternalBatch([a, b])
        batch.begin(a, scope)
        self.assertTrue(batch.needs_sample())
        seed = expected_archive(local_control("bit_lamp"), "1", source_code=2, driver=bytes.fromhex("3a 00 00"))
        batch.remember(ex, a, seed, scope)
        target = batch.encode(ex, b, scope)
        self.assertIsNotNone(target)
        self.assertEqual(target[24:], expected_archive(local_control("bit_lamp", pos=(188, 52)), "18",
                                                        source_code=2, driver=bytes.fromhex("3a 00 00"))[24:])
        self.assertIsNone(batch.encode(ex, lamp("0x-65536"), scope))
        self.assertIsNone(batch.encode(ex, lamp("4x-18"), scope))
        self.assertIsNone(batch.encode(ex, lamp("0x-18") | {"device": "Other"}, scope))

    def test_register_guard_checks_both_ranges_and_driver(self):
        a = lamp("0x-1") | {"type": "bit_switch", "properties": {"安全": {"device": DEVICE, "address": "0x-18"}}}
        b = a | {"address": "0x-37", "properties": {"安全": {"device": DEVICE, "address": "0x-65535"}}}
        batch = ExternalBatch([a, b])
        batch.begin(a, "scope")
        self.assertTrue(batch.needs_sample())
        local = local_control("bit_switch", props={"security_address": "LB-0"})
        seed = expected_archive(local, "1", source_code=2, guard="18", guard_code=2, driver=bytes.fromhex("3a 00 00"))
        ex = EBProExecutor()
        batch.remember(ex, a, seed, "scope")
        self.assertIsNotNone(batch.encode(ex, b, "scope"))
        self.assertIsNone(binding(b | {"properties": {"安全": {"device": DEVICE, "address": "1x-10"}}}))

    def test_numeric_explicit_format_cannot_override_observed_type(self):
        a = lamp("Bench.N") | dict(type="numeric", properties={"格式": {"1952": "32-bit Signed"}})
        b = a | dict(address="Bench.M")
        batch = ExternalBatch([a, b])
        batch.begin(a, "current")
        batch.types[DEVICE, "Bench.N"] = "DINT"
        batch.types[DEVICE, "Bench.M"] = "INT"
        self.assertFalse(batch.needs_sample())
        batch.types[DEVICE, "Bench.M"] = "DINT"
        self.assertTrue(batch.needs_sample())

    def test_readonly_control_picker_is_not_evidence_for_writable_control(self):
        a = lamp("Station.Const") | {"type": "word_lamp"}
        b = a | {"address": "Station.Second"}
        switch = a | {"type": "set_word"}
        batch = ExternalBatch([a, b, switch, switch | {"address": b["address"]}])
        batch.begin(a, "scope")
        batch.types[DEVICE, a["address"]] = "INT"
        batch.types[DEVICE, b["address"]] = "INT"
        self.assertTrue(batch.needs_sample())
        batch.begin(switch, "scope")
        self.assertFalse(batch.needs_sample())
        self.assertEqual(batch.types, {})

    def test_remembered_default_tag_is_witnessed_only_once(self):
        ex = EBProExecutor()
        a = lamp("Bench.Default")
        batch = ExternalBatch([a, a])
        batch.begin(a, "scope")
        ex._external_batch = batch
        device, tag = MagicMock(), MagicMock()
        fields = [("1646", "ComboBoxControl", "设备", DEVICE), (None, "ComboBoxControl", "PLC 标签", a["address"])]
        with (patch.object(ex, "_dialog_field", return_value=device), patch.object(ex, "_symbolic_combo", return_value=tag),
              patch.object(ex, "_select_symbolic_tag") as pick,
              patch("core.ebpro_executor.read_value", side_effect=lambda c, _: (DEVICE if c is device else a["address"], "", []))):
            ex._change_dialog_address(None, fields)
            batch.types[DEVICE, a["address"]] = "BOOL"
            ex._change_dialog_address(None, fields)
        pick.assert_called_once_with(None, tag, a["address"])

    def test_default_word_indicator_preserves_ordinary_template_description(self):
        ex = EBProExecutor(base_x=20, base_y=20)
        a = lamp("Station.Word") | {"type": "word_lamp"}
        b = lamp("Station.Next", 200) | {"type": "word_lamp"}
        batch = ExternalBatch([a, b])
        batch.begin(a, "scope")
        batch.types.update({(DEVICE, a["address"]): "INT", (DEVICE, b["address"]): "INT"})
        plain = ex._prepare_payloads(a, stamp_clipboard_id=False, absolute=True)[0][1]
        self.assertNotEqual(plain, local_control("word_lamp"))
        seed = expected_archive(plain, a["address"], source_code=0xc3)
        batch.remember(ex, a, seed, "scope")
        self.assertIsNotNone(batch.encode(ex, b, "scope"))

    def test_register_word_controls_render_same_initial_state_as_dialog(self):
        ex = EBProExecutor()
        for kind in ("word_lamp", "set_word"):
            with self.subTest(kind=kind):
                a = lamp("4x-1") | {"type": kind}
                b = lamp("4x-65535", 160) | {"type": kind}
                batch = ExternalBatch([a, b])
                batch.begin(a, "scope")
                first = batch.local_frame(ex, a, batch.current, None)
                data = expected_archive(first, "1", source_code=11, driver=bytes.fromhex("3a 00 00"))
                batch.remember(ex, a, data, "scope")
                self.assertIsNotNone(batch.encode(ex, b, "scope"))

    def test_register_numeric_requires_qualified_format_and_word_span(self):
        from core import external_plc_blob
        public = lamp("4x-65534") | {"type": "numeric", "properties": {"格式": {"1952": "32-bit Float"}}}
        with (patch.dict(external_plc_blob.QUALIFIED_REGISTERS, numeric={"4x"}),
              patch.dict(external_plc_blob.QUALIFIED_REGISTER_FORMATS, {"4x": {"16-bit Unsigned", "32-bit Float"}})):
            self.assertEqual(binding(public).display, "32-bit Float")
            self.assertIsNone(binding(public | {"address": "4x-65535"}))
            self.assertEqual(binding(public | {"properties": {}}).display, "16-bit Unsigned")
            self.assertIsNone(binding(public | {"properties": {"格式": {"1952": "32-bit Signed"}}}))

    def test_complex_fields_registers_and_guard_require_qualified_path(self):
        a = lamp("Station.Pilot")
        for change in ({"mode": "点动"}, {"address": "4x-12"}, {"description": "示例"},
                       {"properties": {"显示": {"颜色": 2}}}, {"blob_properties": {"font": "示例"}}):
            with self.subTest(change=change):
                self.assertIsNone(binding(a | change))
        guarded = a | dict(type="bit_switch", properties={"安全": {"device": DEVICE, "address": "Bench.Guard"}})
        b = guarded | {"address": "Bench.B"}
        batch = ExternalBatch([guarded, b])
        batch.begin(guarded, "current")
        batch.types.update({(DEVICE, guarded["address"]): "BOOL", (DEVICE, "Bench.B"): "BOOL"})
        self.assertFalse(batch.needs_sample())
        batch.types[DEVICE, "Bench.Guard"] = "BOOL"
        self.assertFalse(batch.needs_sample())
        batch.security_page = True
        batch.types[DEVICE, "Bench.Guard"] = "BOOL"
        batch.security_page = False
        self.assertTrue(batch.needs_sample())
        guarded["properties"]["安全"]["device"] = "Other PLC"
        self.assertIsNone(binding(guarded))

    def test_picker_restores_primary_on_missing_second_and_keeps_only_verified_types(self):
        a, b, c = lamp("Station.A"), lamp("Station.B"), lamp("Station.C")
        batch = ExternalBatch([a, b, c])
        batch.begin(a, (1, 2, "Training", 3))
        selected = MagicMock()
        selected.value = a["address"]
        visited = []

        def pick(picker, field, name):
            visited.append(name)
            if name == c["address"]:
                raise ValueError("没有该标签")
            selected.value = name
            return object()

        ex = MagicMock()
        ex._pick_tag_path.side_effect = pick
        with patch("core.plc_batch.read_value", side_effect=lambda c, _: (c.value, "", [])), \
             patch("core.plc_batch._selected_type", return_value="BOOL"):
            witness_picker(ex, batch, DEVICE, MagicMock(), selected, MagicMock(IsEnabled=True), a["address"], object())
        self.assertEqual(visited, [b["address"], c["address"], a["address"]])
        self.assertEqual(selected.value, a["address"])
        self.assertEqual(batch.types, {(DEVICE, a["address"]): "BOOL", (DEVICE, b["address"]): "BOOL"})

    def test_directory_scan_checks_selected_path_across_pages(self):
        ex, picker, selected = MagicMock(), MagicMock(), MagicMock()
        ok = MagicMock(IsEnabled=True)
        root = MagicMock(ControlTypeName="TreeItemControl", Name="Station (测试)")
        picker.TreeControl.return_value.GetChildren.return_value = [root]
        page = 0

        def next_page(**_):
            nonlocal page
            page = 1

        def cell(label, path):
            c = MagicMock(Name=label)
            c.Click.side_effect = lambda **_: setattr(selected, "value", path)
            return c, label, "BOOL"

        pages = [[cell("One", "Station.One"), cell("Two", "Other.Two")], [cell("Two", "Station.Two")]]
        picker.TableControl.return_value.WheelDown.side_effect = next_page
        with patch("core.plc_batch._visible_typed_rows", side_effect=lambda _: pages[page]), \
             patch("core.plc_batch.read_value", side_effect=lambda c, _: (c.value, "", [])):
            result = scan_direct_tags(ex, picker, selected, ok, "Station", {"One": "Station.One", "Two": "Station.Two"})
        self.assertEqual(result["Station.Two"], (pages[1][0][0], "BOOL"))
        self.assertEqual(result["Station.One"], (pages[0][0][0], "BOOL"))

    def test_missing_scope_does_not_discard_following_witnesses(self):
        names = ["First.Pilot", "Missing.Red", "Missing.Blue", "Next.Running", "Next.Green"]
        widgets = list(map(lamp, names))
        batch = ExternalBatch(widgets)
        batch.begin(widgets[0], "scope")
        ex = MagicMock()
        selected = MagicMock()
        selected.value = names[0]
        known = {"Next.Running": (None, "BOOL"), "Next.Green": (None, "BOOL")}
        def filtered(executor, picker, field, confirm, tag, leaf, *, one_page):
            self.assertTrue(one_page)
            field.value = tag
            return None if tag == "Missing.Red" else MagicMock()
        with patch("core.plc_batch._selected_type", return_value="BOOL"), \
             patch("core.plc_batch.read_value", side_effect=lambda field, _: (field.value, "", [])), \
             patch("core.plc_batch.pick_filtered_tag", side_effect=filtered) as queried, \
             patch("core.plc_batch.scan_direct_tags", side_effect=[ValueError("未找到目录"), known]):
            witness_picker(ex, batch, DEVICE, MagicMock(), selected, MagicMock(IsEnabled=True), names[0], MagicMock())
        self.assertEqual([c.args[4] for c in queried.call_args_list], ["Missing.Red", "Missing.Blue"])
        self.assertEqual(set(batch.types), {(DEVICE, name) for name in (names[0], "Missing.Blue", *known)})
        self.assertEqual(ex._pick_tag_path.call_args.args[2], names[0])

    def test_virtualized_root_and_same_named_scalar(self):
        tree = MagicMock()
        page = 1
        roots = [[MagicMock(ControlTypeName="TreeItemControl", Name=name)] for name in ("First", "Second", "Training")]
        tree.GetChildren.side_effect = lambda: roots[page]

        def move(delta):
            nonlocal page
            page = max(0, min(page + delta, 2))
        tree.WheelUp.side_effect = lambda **_: move(-1)
        tree.WheelDown.side_effect = lambda **_: move(1)
        self.assertEqual(scope_branches(tree, "Training"), roots[2])
        leaf, folder = MagicMock(), MagicMock()
        with patch("core.plc_batch._visible_typed_rows", return_value=[(leaf, "Station", "BOOL"),
                                                                      (folder, "Station", "STATION")]):
            enter_root_row(MagicMock(), "Station")
        folder.DoubleClick.assert_called_once()
        leaf.DoubleClick.assert_not_called()

    def test_failed_restore_reopens_and_commits_only_original_tag(self):
        ex = EBProExecutor(timeout=.2)
        first, second, selection1, selection2, btn1, btn2 = [MagicMock() for _ in range(6)]
        ex._external_batch = MagicMock()
        tag = "Training.Pilot"
        device, combo = MagicMock(), MagicMock()
        def read(control, kind):
            values = {device: DEVICE, selection2: tag}
            return values.get(control), "", []
        with (patch.object(ex, "_open_symbol_picker", side_effect=[(first, selection1, btn1), (second, selection2, btn2)]),
              patch.object(ex, "_pick_tag_path") as pick, patch.object(ex, "_dialog_field", return_value=device),
              patch("core.ebpro_executor.read_value", side_effect=read), patch.object(ex, "_wait_value"),
              patch("core.plc_batch.witness_picker", side_effect=ValueError("恢复失败"))):
            ex._select_symbolic_tag(MagicMock(), combo, tag)
        self.assertEqual([c.args[2] for c in pick.call_args_list], [tag, tag])
        first.SendKeys.assert_called_once()
        btn1.Click.assert_not_called()
        btn2.Click.assert_called_once()


if __name__ == "__main__":
    unittest.main()
