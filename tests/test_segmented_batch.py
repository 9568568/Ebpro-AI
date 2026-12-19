"""421s ordered segments and MFC references, using the real calibrated templates."""
from contextlib import ExitStack, nullcontext
import struct
import unittest
from unittest.mock import Mock, patch

from core import ebpro_native_bridge as bridge, local_part_batch as batch
from core.ebpro_assets import PictureAsset
from core.ebpro_executor import EBProExecutor
from core.ebpro_project_assets import _native_picture
from core.local_selection import DRAW, PART, POINT, CHAR, matches_export, selection, verify_prefix


KINDS = ("rectangle", "ellipse", "line", "polygon", "bit_lamp", "word_lamp", "set_word",
         "multi_state_switch", "combo_button", "slider", "option_list", "ascii", "bit_switch",
         "numeric", "text", "function_key")


def grid(n, offset=0):
    ws = []
    for i in range(n):
        k = KINDS[(i+offset) % len(KINDS)]
        w = dict(type=k, x=8+i%8*126, y=8+i//8*58, width=112, height=46, blob_properties={})
        if k in ("word_lamp", "set_word", "multi_state_switch", "slider", "option_list", "ascii", "numeric"):
            w["address"] = f"LW-{100+offset*10+i*10}"
        if k in ("bit_lamp", "bit_switch"):
            w["address"] = f"LB-{100+offset*10+i}"
        if k == "bit_switch":
            w["mode"] = "复归型"
        if k == "function_key":
            w.update(mode="切换基本窗口", blob_properties=dict(window_no=10))
        if k == "text":
            w["label"] = "试验"
        ws.append(w)
    return ws


INSTRUMENTS = ("direct_window", "indirect_window", "bar_graph", "meter", "moving_shape")


def instruments(n=10, *, reverse=False, options=False, first=100):
    items = []
    order = INSTRUMENTS[::-1] if reverse else INSTRUMENTS
    for i in range(n):
        kind = order[i % len(order)]
        bit = kind == "direct_window"
        props = {"window_no": 221 + (i // 5) % 2} if bit else {}
        if options:
            if kind in ("direct_window", "indirect_window"):
                props["show_control_bar"] = True
            if bit:
                props["trigger_state"] = "OFF"
            if kind == "moving_shape":
                props.update(state_count=3, use_vector=True)
        items.append(dict(type=kind, x=8+i%8*126, y=8+i//8*58, width=48 if kind=="meter" else 90,
                          height=48, address=("LB-" if bit else "LW-")+str(first+i*5), blob_properties=props))
    return items


def controls(n=80, *, reverse=False, options=False, first=100):
    ws = [w for w in instruments((n+3)//4*5, reverse=reverse, options=options, first=first)
          if w["type"] != "bar_graph"][:n]
    for i, w in enumerate(ws):
        w.update(x=8+i%8*126, y=8+i//8*58)
    return ws


def charts(n=12, *, reverse=False, styled=False, first=10, kinds=("flow_block", "table", "pie_chart")):
    order = kinds[::-1] if reverse else kinds
    items = []
    for i in range(n):
        kind = order[i % len(order)]
        props = {}
        w = dict(type=kind, x=8+i%8*126, y=8+i//8*58, width=48 if kind=="pie_chart" else 112,
                 height=48, blob_properties=props)
        if kind == "table" and styled:
            props.update(rows=2+i%4, columns=3+i%5, border_width=2, grid_width=2,
                         border_color="#317099", grid_color="#80B2CD", filled=True)
        if kind == "flow_block" and styled:
            props.update(reverse=True, foreground_color="#317099", background_color="#80B2CD")
        if kind == "flow_block" and i % 2 == 0:
            if styled:
                props["speed"] = 15
        elif kind in {"flow_block", "pie_chart"}:
            w["address"] = f"LW-{first+i*5}"
        if kind == "pie_chart" and styled:
            props["label_style"] = "百分比" if i % 2 else "数据"
        items.append(w)
    return items


def flow_page(n=80, *, styled=False, first=10, mixed=False):
    ws = charts(n, kinds=("flow_block",), styled=styled, first=first)
    if mixed:
        for i in range(2, n, 3):
            ws[i].update(type="bit_lamp", address=f"LB-{i+100}", blob_properties={})
    return ws


def dense_flow():
    items = flow_page(260, first=1200)
    for i, w in enumerate(items):
        w.update(x=8+50*(i%20), y=8+44*(i//20), width=42, height=40)
    return items


def displays(n=12, *, kinds=("date_time", "alarm_display", "alarm_table"), styled=False):
    items = []
    for i in range(n):
        kind = kinds[i % len(kinds)]
        props = {}
        if styled:
            if kind == "date_time":
                props.update(font="Tahoma", font_size=18, transparent=True, color="#285F90",
                             date_format="YYYY-MM-DD", time_format="HH:MM", show_weekday=False,
                             show_date=i%4 != 1, show_time=i%4 != 2)
            else:
                props.update(transparent=True, date_format="DD/MM/YY", time_format="HH:MM")
                if kind == "alarm_display":
                    props.update(speed=7, smooth_scroll=True)
                if kind == "alarm_table":
                    props.update(sort_by="发生次数")
        items.append(dict(type=kind, x=4+i%4*254, y=4+i//4*48, width=248, height=42,
                          blob_properties=props))
    return items


def event_page(n=12, *, styled=False, mixed=False):
    items = []
    for i in range(n):
        kind = ("event_display", "alarm_table", "alarm_display")[i % 3] if mixed else "event_display"
        props = {}
        if styled and kind == "event_display":
            props.update(font_size=16 if i%2 else 20, show_trigger_date=True, show_grid=i%2==0)
            if props["show_grid"]:
                props["grid_color"] = "#357AC1"
        items.append(dict(type=kind, x=4+i%4*254, y=4+i//4*48, width=248, height=42,
                          blob_properties=props))
    return items


def constants(n=8, *, labels=False, first=100):
    items = []
    for i in range(n):
        value = (0, 221, 222, 75, 25, 65535, 1234, 99)[i % 8]
        w = dict(type="set_word", x=8+i%6*168, y=6+i//6*72, width=156, height=60,
                 address=f"LW-{first+i}", mode="写入常数",
                 blob_properties={"value": value, "data_format": "16-bit Unsigned"})
        if labels:
            w["label"] = f"写入 {value}"
        items.append(w)
    return items


def splitpage(*, styled=False):
    ws = grid(80)
    for i in (18, 40, 62):
        w = ws[i]
        ws[i] = dict(type="meter", x=w['x'], y=w['y'], width=46, height=46,
                     blob_properties={"needle_width": 5} if styled else {}, address=f'LW-{i+100}')
    return ws


def interleave(token):
    ws = grid(32)
    for j in (2, 12, 16, 26):
        w = ws[j]
        ws[j] = dict(type="picture", x=w['x'], y=w['y'], width=72, height=32,
                     blob_properties=dict(image_asset_id=token, frame=int(j>15)))
    return ws


def pictures(order):
    return [dict(type="picture", x=10+i*100, y=100, width=72, height=32,
                 blob_properties=dict(image_asset_id=token, frame=i % 2))
            for i, token in enumerate(order)]


def screen(token):
    ws = grid(48)
    for i in (17, 38):
        w = ws[i]
        ws[i] = dict(type="picture", x=w['x'], y=w['y'], width=72, height=32,
                     blob_properties=dict(image_asset_id=token, frame=int(i==38)))
    ws[0]['blob_properties'] = dict(filled=True, fill_color="#315477", border_width=2, corner_radius=4)
    ws[1]['blob_properties'] = dict(filled=True, fill_color="#308877")
    ws[2]['blob_properties'] = dict(line_color="#537690", line_width=2)
    ws[3]['blob_properties'] = dict(direction="left", fill_color="#225599", filled=True)
    return ws


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.ex = EBProExecutor()

    def test_realistic_screen_merges_default_meters_and_keeps_styled_gaps(self):
        self.assertEqual(len(batch.prepare_runs(self.ex, splitpage())[0]), 80)
        runs = batch.prepare_runs(self.ex, splitpage(styled=True))
        self.assertEqual({k: len(v) for k, v in runs.items()}, {0:18, 19:21, 41:21, 63:17})

    def test_templates_reused_across_segments_but_not_across_requests(self):
        ws = splitpage(styled=True)
        with patch.object(self.ex, "_payload_template", wraps=self.ex._payload_template) as load:
            for _ in range(2):
                self.assertEqual(len(batch.prepare_runs(self.ex, ws)), 4)
                self.assertCountEqual([call.args[0] for call in load.call_args_list], KINDS)
                load.reset_mock()

    def test_unmodelled_child_counts_disable_only_subsequent_groups(self):
        for kind in ("trend_display", "xy_plot", "option_list"):
            ws = grid(7)
            ws[2] = dict(ws[2], type=kind, blob_properties={"options": ["a", "b", "c"]}
                         if kind == "option_list" else {})
            with self.subTest(kind=kind):
                self.assertEqual(list(batch.prepare_runs(self.ex, ws)), [0])

    def test_unstable_bar_graph_export_never_becomes_a_segment_prefix(self):
        self.assertEqual(list(batch.prepare_runs(self.ex, instruments())), [0])
        self.assertFalse(batch.prepare_runs(self.ex, instruments()[2:]))

    def test_unstable_table_and_pie_prevent_resuming_after_them(self):
        for w in charts(3)[1:]:
            with self.subTest(kind=w["type"]):
                self.assertFalse(batch.prepare_runs(self.ex, [w]+grid(4)))
                self.assertEqual(list(batch.prepare_runs(self.ex, grid(4)+[w]+grid(4))), [0])

    def test_clock_export_is_not_used_as_a_stable_prefix(self):
        self.assertFalse(batch.prepare_runs(self.ex, displays()))
        self.assertEqual(list(batch.prepare_runs(self.ex, grid(4)+displays())), [0])

    def test_alarm_displays_keep_order_and_independent_options(self):
        for styled in (False, True):
            ws = displays(48, kinds=("alarm_table", "alarm_display"), styled=styled)
            runs = batch.prepare_runs(self.ex, ws)
            self.assertEqual(list(runs), [0])
            self.assertEqual(len(selection(runs[0])), 37486)
            for w, blob in zip(ws[:2], runs[0]):
                self.assertTrue(batch._confirmed_single(w, blob))
                for pos in ((251, 252, 253, 575, 603) if w["type"] == "alarm_table"
                            else (252, 253, 395, 576, 604)):
                    changed = bytearray(blob)
                    changed[pos] ^= 1
                    with self.subTest(kind=w["type"], styled=styled, pos=pos):
                        self.assertFalse(batch._confirmed_single(w, bytes(changed)))

    def test_unsigned_constant_and_label_are_verified_before_grouping(self):
        for label, first, size in ((False, 0, 44326), (True, 80, 44434)):
            ws = constants(labels=label, first=first)
            blobs = batch.prepare(self.ex, ws)
            self.assertEqual(len(selection(blobs)), size)
            for w, blob in zip(ws, blobs):
                self.assertTrue(batch._confirmed_single(w, blob))
                shift = (len(w["address"])-4)*2
                for pos in (244, 250, 258, 391, 438, 549 if label else 548):
                    changed = bytearray(blob)
                    changed[pos+shift] ^= 1
                    with self.subTest(pos=pos, label=label, address=w["address"]):
                        self.assertFalse(batch._confirmed_single(w, bytes(changed)))

    def test_constant_eligibility_keeps_modes_formats_and_security_separate(self):
        w = constants(1, labels=True)[0]
        self.assertTrue(batch._eligible(w))
        self.assertTrue(batch._eligible(dict(w, blob_properties={"value": 65535})))
        for value in (True, -1, 65536, 0.5):
            self.assertFalse(batch._eligible(dict(w, blob_properties={"value": value})))
        for field, value in (("device","PLC"), ("label_tag","Tag"), ("mode","递加 (JOG+)"),
                             ("address","RW-1"), ("address","LW-65536")):
            self.assertFalse(batch._eligible({**w, field:value}))
        for props in ({"data_format":"16-bit Signed"}, {"security_enabled":True}, {"label_state_1":"more"}):
            self.assertFalse(batch._eligible(dict(w, blob_properties={"value":10, **props})))

    def test_unmeasured_alarm_combinations_keep_ordinary_path(self):
        for w in displays()[1:3]:
            for key in ("device", "address", "label_tag", "description"):
                self.assertFalse(batch._eligible({**w, key: "demo"}))
            for props in ({"italic": True}, {"date_format": "YY/MM/DD"}, {"use_vector": False}):
                self.assertFalse(batch._eligible(dict(w, blob_properties=props)))

    def test_event_display_and_alarm_records_merge_without_changing_order(self):
        for styled in (False, True):
            for mixed, length in ((False, 36502), (True, 37158)):
                ws = event_page(48, styled=styled, mixed=mixed)
                runs = batch.prepare_runs(self.ex, ws)
                self.assertEqual(list(runs), [0])
                self.assertEqual(len(runs[0]), len(ws))
                self.assertEqual(len(selection(runs[0])), length)
                self.assertTrue(all(batch._confirmed_single(w, b) for w, b in zip(ws, runs[0])))

    def test_event_display_checks_grid_font_trigger_date_and_layout_origin(self):
        ws = event_page(2, styled=True)
        ws[0]["blob_properties"]["grid_color"] = "#357ac1"
        for w, blob in zip(ws, batch.prepare(self.ex, ws)):
            self.assertTrue(batch._confirmed_single(w, blob))
            for pos in (543, 544, 548, 612, 692, 695):
                changed = bytearray(blob)
                changed[pos] ^= 1
                with self.subTest(pos=pos, x=w["x"]):
                    self.assertFalse(batch._confirmed_single(w, bytes(changed)))
            self.assertFalse(batch._confirmed_single(w, blob+b"!"))

    def test_event_display_does_not_promote_unknown_options_or_external_bindings(self):
        w = event_page(1)[0]
        self.assertTrue(batch._eligible(w))
        for field in ("device", "label_tag", "address", "description"):
            self.assertFalse(batch._eligible({**w, field: "sample"}))
        self.assertFalse(batch._eligible(dict(w, blob_properties={"sampling_index": 1})))
        for kind in ("recipe_view", "history_data_display", "operation_log"):
            self.assertFalse(batch._eligible(dict(w, type=kind)))

    def test_flow_ordinals_cross_byte_boundary_without_altering_originals(self):
        ws = dense_flow()
        blobs = batch.prepare(self.ex, ws)
        spans = []
        raw = selection(blobs, actual=b"", spans=spans)
        self.assertEqual(len(raw), 75128)
        for i, (_, start, end) in enumerate(spans):
            self.assertEqual(struct.unpack_from("<H", raw, start+5)[0], i)
            self.assertEqual(raw[start+7:end], blobs[i][127:])
            self.assertEqual(blobs[i][125:127], b"\x01\x00")

    def test_flow_preflight_covers_local_speed_flags_geometry_and_path(self):
        ws = flow_page(2, styled=True, first=1000)
        blobs = batch.prepare(self.ex, ws)
        for w, blob in zip(ws, blobs):
            self.assertTrue(batch._confirmed_single(w, blob))
            for offset in (162, 317, 335, 349, 350, 352, len(blob)-11):
                changed = bytearray(blob)
                changed[offset] ^= 1
                with self.subTest(offset=offset, w=w):
                    self.assertFalse(batch._confirmed_single(w, bytes(changed)))
        for address in ("LW-10000", "LW-0001", "RW-1", "LB-1"):
            self.assertFalse(batch._eligible(dict(ws[1], address=address)))
        self.assertFalse(batch._eligible(dict(ws[1], device="PLC")))
        self.assertFalse(batch._eligible(dict(ws[1], blob_properties={"speed": 3})))
        self.assertFalse(batch._eligible(dict(ws[1], width=35)))

    def test_controls_match_measured_lengths_and_requested_fields(self):
        for reverse, options, size in [(False, False, 98578), (True, True, 99938)]:
            ws = controls(reverse=reverse, options=options, first=4000 if reverse else 100)
            runs = batch.prepare_runs(self.ex, ws)
            self.assertEqual(list(runs), [0])
            self.assertEqual(len(selection(runs[0])), size)
            for w, blob in zip(ws, runs[0]):
                self.assertTrue(batch._confirmed_single(w, blob))
                self.assertFalse(batch._confirmed_single(dict(w, address=w["address"][:3]+"99"), blob))
                self.assertFalse(batch._control_fields(w["type"], blob[120:-1]))
                self.assertFalse(batch._control_fields(w["type"], blob[120:]+b"?"))

    def test_window_and_movement_preflight_rejects_wrong_control_fields(self):
        ws = controls(4, options=True)
        for w, blob, offsets in zip(ws, batch.prepare(self.ex, ws),
                                     [(223, 255, 258, 381, 382), (223, 255), (223,), (203, 264, 1658)]):
            for pos in offsets:
                changed = bytearray(blob)
                changed[pos] ^= 1
                with self.subTest(kind=w["type"], pos=pos):
                    self.assertFalse(batch._confirmed_single(w, bytes(changed)))

    def test_only_measured_local_control_combinations_are_eligible(self):
        direct, indirect, meter, moving = controls(4)
        for w in (direct, indirect, meter, moving):
            self.assertFalse(batch._eligible(dict(w, address="RW-10")))
            self.assertFalse(batch._eligible(dict(w, device="PLC")))
            self.assertFalse(batch._eligible(dict(w, label_tag="Label")))
            self.assertFalse(batch._eligible(dict(w, blob_properties={"security_enabled": True})))
        self.assertFalse(batch._eligible(dict(direct, blob_properties={})))
        self.assertFalse(batch._eligible(dict(meter, address="LW-99999")))
        self.assertFalse(batch._eligible(dict(moving, blob_properties={"state_count": 3})))

    def test_calibrated_nested_class_numbers_follow_actual_object_order(self):
        for offset, marker, number in ((0, PART, 12), (4, DRAW, 17)):
            raw = selection(batch.prepare(self.ex, grid(32, offset)))
            self.assertEqual([raw.count(m) for m in (DRAW, PART, POINT, CHAR)], [1, 1, 1, 1])
            self.assertEqual(struct.unpack_from("<H", raw, 101)[0], 32)
            self.assertEqual(len(raw), 75220)
            self.assertIn(struct.pack("<H", 0x8000 | number), raw[raw.index(marker)+len(marker):])
        raw = selection(batch.prepare(self.ex, grid(16)))
        self.assertEqual(len(raw), 37692)
        self.assertEqual(raw.count(b"\x06\x80"), 4)
        self.assertIn(b"\x14\x80\x01\0\0\0" + b"1", raw)

    def test_bad_nested_reference_never_reaches_a_multi_selection(self):
        blobs = batch.prepare(self.ex, grid(16))
        for index, marker, length in ((3, POINT, 8), (10, CHAR, 5)):
            bad = bytearray(blobs[index])
            bad[bad.index(marker)+len(marker)+length] ^= 1
            with self.assertRaisesRegex(ValueError, "引用"):
                selection([blobs[0], bytes(bad)])

    def test_picture_and_style_boundaries_keep_following_run(self):
        ws = screen("one")
        self.assertEqual(len(set(w["type"] for w in ws)), 17)
        ws[38]["blob_properties"]["image_asset_id"] = "two"
        ws[20]["label_tag"] = "Label"
        ws[25]["blob_properties"] = {"security_enabled": True}
        with patch.object(batch, "prepare", side_effect=lambda ex, items, **kw: list(items)):
            self.assertEqual({k:len(v) for k, v in batch.prepare_runs(self.ex, ws).items()},
                             {0:20, 21:4, 26:22})
            del ws[20]["label_tag"]
            ws[25]["blob_properties"] = {}
            self.assertEqual({k:len(v) for k, v in batch.prepare_runs(self.ex, ws).items()}, {0:48})
            ws[37] = dict(ws[38], blob_properties={"image_asset_id": "three"})
            self.assertEqual({k:len(v) for k, v in batch.prepare_runs(self.ex, ws).items()},
                             {0:38, 38:10})

    def test_resource_table_order_can_change_but_picture_content_cannot(self):
        from core.local_selection import _GROUP_PREFIX
        a, b = bytes([1])*78, bytes([2])*78
        def archive(first, second):
            header = bytearray(353)
            struct.pack_into("<I", header, 46, 2)
            header[128:300] = first + _GROUP_PREFIX + second
            return bytes(header) + PART + b"record"
        expected = archive(a, b)
        self.assertTrue(matches_export(archive(b, a), expected))
        self.assertFalse(matches_export(archive(b, b"X"+a[1:]), expected))
        self.assertFalse(matches_export(archive(b, a)+b"X", expected))
        with self.assertRaisesRegex(ValueError, "重复"):
            matches_export(archive(a, a), expected)

    def test_unverified_lw_or_style_is_not_auto_promoted(self):
        items = grid(16)
        for i in (5, 6, 7, 9, 10, 11):
            self.assertFalse(batch._eligible(dict(items[i], address="RW-1")))
            self.assertFalse(batch._eligible(dict(items[i], device="PLC")))
            self.assertFalse(batch._eligible(dict(items[i], blob_properties={"security_address":"LB-1"})))
        self.assertFalse(batch._eligible(dict(items[2], height=1)))
        self.assertTrue(batch.prepare(self.ex, screen("x")[:16]))

    def test_tampered_earlier_segment_is_not_accepted_as_a_new_baseline(self):
        blobs = batch.prepare(self.ex, grid(16))
        prefix = selection(blobs[:8])
        raw = bytearray(selection(blobs))
        raw[150] ^= 1
        with self.assertRaisesRegex(RuntimeError, "已确认"):
            verify_prefix(bytes(raw), 11, len(blobs), prefix)


class OrderedRunTests(unittest.TestCase):
    def setUp(self):
        self.ex = ex = EBProExecutor()
        stack = ExitStack()
        self.addCleanup(stack.close)
        main = Mock(ProcessId=42, Name="EasyBuilder Pro V6.10.02.421s : Demo.emtp - [10 - Test ]")
        for name, result in {"_main_window": main, "_checked_editor_hwnd": 9,
                             "_ui_context": nullcontext(), "_require_no_modal": None,
                             "_standard_paste_selected": False, "_register_addresses": None,
                             "_external_scope": (42, 9, "Demo", 100)}.items():
            stack.enter_context(patch.object(ex, name, return_value=result))
        stack.enter_context(patch.object(batch, "ensure_editor_paste_cache"))
        stack.enter_context(patch("core.ebpro_executor.ensure_editor_paste_cache"))
        self.geometry = stack.enter_context(patch.object(bridge, "enumerate_canvas_native"))
        self.send = stack.enter_context(patch.object(bridge, "paste_blobs_native",
            side_effect=lambda pid, path, blobs, **kw: dict(pasted=len(blobs), active_window=10)))
        self.read = stack.enter_context(patch.object(bridge, "read_canvas_native"))
        self.items = [dict(type="bit_lamp", x=10+i*50, y=10, width=40, height=40,
                           address=f"LB-{100+i}", blob_properties={}) for i in range(8)]
        for i in (2, 5):
            self.items[i].update(type="meter", address=f"LW-{100+i}", blob_properties={"needle_width": 5})
        self.blobs = [ex._prepare_payloads(w, stamp_clipboard_id=False)[0][1] for w in self.items]
        self.entries = [(b[120], *struct.unpack_from("<4i", b, 24)) for b in self.blobs]
        self.geometry.side_effect = [[], self.entries[:3], self.entries[:6]]
        self.snapshots = [selection(self.blobs[:n]) for n in (2,3,5,6,8)]
        self.read.side_effect = self.snapshots

    def place(self):
        return self.ex.place_widgets(self.items, lambda _:None, window_no=10)

    def picture_batch(self, order):
        self.items = pictures(order)
        scope = self.ex._picture_scope(self.ex._main_window.return_value)
        for i, token in enumerate("abc"):
            native = _native_picture(bytes([1+i])*16, (bytes([4+i])*16, bytes([7+i])*16))
            self.ex._picture_assets[token] = PictureAsset(token, scope, native, 24, 24)

    def test_two_picture_groups_preserve_order_frames_and_references(self):
        self.picture_batch("ababab")
        with patch.object(self.ex, "_native_picture", wraps=self.ex._native_picture) as resolve:
            runs = batch.prepare_runs(self.ex, self.items)
            self.assertEqual(list(runs), [0])
            self.assertEqual(resolve.call_count, 2)
        raw = selection(runs[0])
        self.assertEqual((len(raw), struct.unpack_from("<I", raw, 46)[0]), (4160, 2))
        for i, w in enumerate(self.items):
            block = self.ex._native_picture(w).picture_block
            self.assertIn(block[88:], raw[128:300])
            self.assertEqual(raw[504+i*632], i % 2)
            self.assertEqual(raw[759+i*632:775+i*632], block[-16:])
        reordered = raw[:128] + raw[222:300] + raw[206:222] + raw[128:206] + raw[300:]
        self.read.side_effect = [reordered]
        self.assertEqual(self.place()["count"], 6)
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(self.send.call_args.args[2][0][24:], raw[24:])

    def test_matching_page_in_other_project_cannot_reuse_prepared_picture(self):
        self.picture_batch("aa")
        def change_project(message):
            if "开始生成" in message:
                self.ex._main_window.return_value.Name = "EasyBuilder Pro : Other.emtp - [10 - Test ]"
        with self.assertRaisesRegex((ValueError, RuntimeError), "另一个|素材"):
            self.ex.place_widgets(self.items, change_project, window_no=10)
        self.send.assert_not_called()

    def test_resource_metadata_tamper_blocks_third_asset(self):
        self.picture_batch("aabbcc")
        runs = batch.prepare_runs(self.ex, self.items)
        self.assertEqual(list(runs), [0, 4])
        raw = selection(runs[0])
        entries = [(22, *struct.unpack_from("<4i", blob, 24)) for blob in runs[0]]
        self.geometry.side_effect = [[], entries]
        changed = bytearray(raw)
        changed[120] ^= 1
        self.read.side_effect = [raw, bytes(changed)]
        with self.assertRaisesRegex(RuntimeError, "已确认"):
            self.place()
        self.assertEqual((self.send.call_count, self.ex.paste_index), (1, 4))

    def test_picture_group_rebound_to_different_frames_stops_before_paste(self):
        self.picture_batch("aabb")
        def change_frames(message):
            if "正在写入本机控件" in message:
                old = self.ex._picture_assets["b"]
                changed = _native_picture(old.picture.reference, (b"x"*16, b"y"*16))
                self.ex._picture_assets["b"] = PictureAsset("b", old.scope, changed, 24, 24)
        with self.assertRaisesRegex(RuntimeError, "第 3 件图片"):
            self.ex.place_widgets(self.items, change_frames, window_no=10)
        self.send.assert_not_called()

    def test_frame_error_in_second_group_stops_before_next_selection(self):
        self.picture_batch("aabbcc")
        raw = bytearray(selection(batch.prepare_runs(self.ex, self.items)[0]))
        raw[504+2*632] ^= 1
        self.read.side_effect = [bytes(raw)]
        with self.assertRaisesRegex(RuntimeError, "第 3 件 picture"):
            self.place()
        self.assertEqual((self.send.call_count, self.ex.paste_index), (1, 0))

    def test_combo_requires_a_second_stable_read_before_advancing(self):
        items = grid(16)[8:10]
        raw = selection(batch.prepare(self.ex, items))
        self.items = items
        changed = bytearray(raw)
        changed[120+189] ^= 4
        self.read.side_effect = [raw, bytes(changed)]
        with self.assertRaisesRegex(RuntimeError, "连续两次"):
            self.place()
        self.assertEqual(self.ex.paste_index, 0)
        self.ex._register_addresses.assert_not_called()

    def test_wrong_direct_window_target_stops_the_next_group(self):
        self.items = controls(80)
        raw = bytearray(selection(batch.prepare(self.ex, self.items[:40])))
        struct.pack_into("<H", raw, 381, 222)
        self.read.side_effect = [bytes(raw)]
        with self.assertRaisesRegex(RuntimeError, "第 1 件 direct_window.*window_no.*221.*222"):
            self.place()
        self.assertEqual((self.send.call_count, self.ex.paste_index), (1, 0))

    def test_meter_address_error_reports_absolute_index_after_first_group(self):
        self.items = controls(80)
        blobs = batch.prepare(self.ex, self.items)
        changed = selection(blobs).replace("365".encode("utf-16-le"), "983".encode("utf-16-le"))
        self.read.side_effect = [selection(blobs[:40]), changed]
        with self.assertRaisesRegex(RuntimeError, "第 43 件 meter.*LW-365.*LW-983"):
            self.place()
        self.assertEqual((self.send.call_count, self.ex.paste_index), (2, 40))

    def test_ordinary_records_separate_runs_without_reordering(self):
        result = self.place()
        self.assertEqual(result["paste_index"], 8)
        self.assertEqual((result["local_selection_count"], result["local_selection_batches"]), (6, 3))
        sent = [call.args[2] for call in self.send.call_args_list]
        self.assertEqual([len(block) for block in sent], [1]*5)
        self.assertEqual([struct.unpack_from("<H", b[0], 101)[0] for b in sent], [2,1,2,1,2])
        self.assertEqual(len({block[0][2:6] for block in sent}), 5)

    def test_ordinary_template_reuse_keeps_individual_paste_ids_and_addresses(self):
        self.items = instruments(first=7)[2:]
        with patch.object(self.ex, "_payload_template", wraps=self.ex._payload_template) as load:
            self.place()
            self.assertCountEqual([c.args[0] for c in load.call_args_list], INSTRUMENTS)
        blocks = self.send.call_args.args[2]
        self.assertEqual(len({b[2:6] for b in blocks}), len(self.items))
        for w, b in zip(self.items, blocks):
            expected = self.ex._prepare_payloads(w, stamp_clipboard_id=False)[0][1]
            self.assertEqual(b[24:], expected[24:])

    def test_reusing_ordinary_template_still_validates_every_record_before_writing(self):
        self.items = instruments()[2:]
        self.items[5]["blob_properties"] = {"width_percent": 101}
        with self.assertRaisesRegex(ValueError, r"widgets\[5\]"):
            self.place()
        self.send.assert_not_called()
        self.assertEqual(self.ex.paste_index, 0)

    def test_flow_readback_wrong_path_blocks_followup(self):
        self.items = flow_page()
        blobs = batch.prepare(self.ex, self.items)
        raw = bytearray(selection(blobs[:40], actual=b""))
        struct.pack_into("<H", raw, 14, 10)
        raw[len(blobs[0])-11] ^= 1
        self.read.side_effect = [bytes(raw)]
        with self.assertRaisesRegex(RuntimeError, "第 1 件 flow_block"):
            self.place()
        self.assertEqual((self.send.call_count, self.ex.paste_index), (1, 0))

    def test_alarm_bar_wrong_speed_blocks_followup_and_locates_field(self):
        self.items = displays(48, kinds=("alarm_table", "alarm_display"), styled=True)
        blobs = batch.prepare(self.ex, self.items)
        spans = []
        raw = bytearray(selection(blobs[:40], spans=spans))
        struct.pack_into("<H", raw, 14, 10)
        raw[spans[3][1]+275] = 0x83
        self.read.side_effect = [bytes(raw)]
        with self.assertRaisesRegex(RuntimeError, "第 4 件 alarm_display.*speed.*7.*3"):
            self.place()
        self.assertEqual((self.send.call_count, self.ex.paste_index), (1, 0))

    def test_event_display_trigger_date_mismatch_stops_next_group(self):
        self.items = event_page(48, styled=True, mixed=True)
        blobs = batch.prepare(self.ex, self.items)
        spans = []
        raw = bytearray(selection(blobs[:40], spans=spans))
        struct.pack_into("<H", raw, 14, 10)
        raw[spans[6][1]+492] = 0
        self.read.side_effect = [bytes(raw)]
        with self.assertRaisesRegex(RuntimeError, "第 7 件 event_display.*show_trigger_date.*True.*False"):
            self.place()
        self.assertEqual((self.send.call_count, self.ex.paste_index), (1, 0))

    def test_wrong_word_constant_stops_before_next_group(self):
        self.items = constants(48, labels=True, first=2000)
        spans = []
        raw = bytearray(selection(batch.prepare(self.ex, self.items[:40]), spans=spans))
        struct.pack_into("<H", raw, 14, 10)
        struct.pack_into("<d", raw, spans[1][1]+265+6, 222)
        self.read.side_effect = [bytes(raw)]
        with self.assertRaisesRegex(RuntimeError, "第 2 件 set_word.*value.*221.*222"):
            self.place()
        self.assertEqual((self.send.call_count, self.ex.paste_index), (1, 0))

    def test_changed_prior_record_stops_before_resume(self):
        changed = bytearray(self.snapshots[1])
        changed[len(self.snapshots[0])-1] ^= 1
        self.read.side_effect = [self.snapshots[0], bytes(changed)]
        with self.assertRaises(RuntimeError):
            self.place()
        self.assertEqual((self.send.call_count, self.ex.paste_index), (2, 3))

    def test_switch_during_progress_stops_before_ordinary_write(self):
        def switch(message):
            if "正在批量写入" in message:
                self.ex._external_scope.return_value = (42, 9, "Other", 100)
        with self.assertRaisesRegex(RuntimeError, "工程或活动窗口"):
            self.ex.place_widgets(self.items, switch, window_no=10)
        self.assertEqual((self.send.call_count, self.ex.paste_index), (1, 2))

    def test_page_change_before_dialog_does_not_send_widget(self):
        def switch(message):
            if "[3/8] paste_index" in message:
                self.ex._main_window.return_value.Name = "EasyBuilder Pro : Demo.emtp - [11 - Other ]"
        with patch.object(self.ex, "_extract_native_clipboard_blob", return_value=None), \
                patch.object(self.ex, "_activate"), patch.object(self.ex, "_focus_canvas"), \
                patch.object(self.ex, "place_single_widget") as standard:
            with self.assertRaisesRegex(RuntimeError, "工程或活动窗口"):
                self.ex.place_widgets(self.items, switch, window_no=10)
            standard.assert_not_called()
        self.assertEqual(self.send.call_count, 1)

    def test_pending_dialog_blocks_even_another_ordinary_widget(self):
        self.items[3] = dict(self.items[2], x=160)
        with patch.object(self.ex, "_extract_native_clipboard_blob", return_value=None), \
                patch.object(self.ex, "_activate"), patch.object(self.ex, "_focus_canvas"), \
                patch.object(self.ex, "place_single_widget", return_value=False) as standard:
            with self.assertRaisesRegex(RuntimeError, "未确认"):
                self.place()
            standard.assert_called_once()
        self.assertEqual(self.send.call_count, 1)

    def test_ordinary_receipt_checked_even_for_last_segment(self):
        self.items = self.items[:3]
        self.send.side_effect = [dict(pasted=1, active_window=10), dict(pasted=1, active_window=11)]
        with self.assertRaisesRegex(RuntimeError, "回执"):
            self.place()
        self.assertEqual(self.ex._register_addresses.call_count, 1)

    def test_ordinary_geometry_mismatch_is_not_accepted_as_prefix(self):
        kind, x, y, right, bottom = self.entries[2]
        self.geometry.side_effect = [[], self.entries[:2] + [(kind, x+1, y, right+1, bottom)]]
        with self.assertRaisesRegex(RuntimeError, "第 3 件 meter"):
            self.place()
        self.assertEqual((self.send.call_count, self.ex.paste_index), (2, 3))

    def test_failure_inside_ordinary_run_does_not_resume(self):
        self.send.side_effect = [dict(pasted=1, active_window=10), RuntimeError("failed")]
        with self.assertRaisesRegex(RuntimeError, "failed"):
            self.place()
        self.assertEqual((self.send.call_count, self.ex.paste_index), (2, 2))

    def test_wrong_second_group_stops_later_segments(self):
        changed = bytearray(self.snapshots[2])
        changed[-1] ^= 1
        self.read.side_effect = self.snapshots[:2]+[bytes(changed)]
        with self.assertRaisesRegex(RuntimeError, "第 4–5 件未确认"):
            self.place()
        self.assertEqual((self.send.call_count, self.ex.paste_index), (3, 3))

    def test_mixed_error_reports_global_index_and_confirmed_address(self):
        changed = self.snapshots[2].replace("103".encode("utf-16-le"), "983".encode("utf-16-le"))
        self.read.side_effect = self.snapshots[:2] + [changed]
        with self.assertRaisesRegex(RuntimeError, "第 4 件 bit_lamp.*LB-103.*LB-983"):
            self.place()
        self.assertEqual((self.send.call_count, self.ex.paste_index), (3, 3))

    def test_mixed_error_does_not_infer_an_address_with_ambiguous_boundary(self):
        changed = self.snapshots[2].replace("103".encode("utf-16-le"), "983".encode("utf-16-le"))
        self.read.side_effect = self.snapshots[:2] + [changed[:-1]]
        with self.assertRaisesRegex(RuntimeError, "第 4 件 bit_lamp") as caught:
            self.place()
        self.assertNotIn("LB-983", str(caught.exception))
        self.assertEqual(self.send.call_count, 3)

    def test_nonempty_page_preserves_existing_native_path(self):
        self.geometry.side_effect = [self.entries[:1]]
        self.assertEqual(self.place()["count"], 8)
        self.assertEqual(len(self.send.call_args.args[2]), 8)
        self.read.assert_not_called()

    def test_tail_error_keeps_original_item_number_and_blocks_all_writes(self):
        self.items[-1]["width"] = 0
        with self.assertRaisesRegex(ValueError, r"widgets\[7\]"):
            self.place()
        self.send.assert_not_called()
