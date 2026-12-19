"""Synthetic Local HMI grids used by the 421s mixed-page benchmark."""
from contextlib import ExitStack, nullcontext
import struct
import unittest
from unittest.mock import Mock, patch

from core import ebpro_native_bridge as bridge, local_part_batch as batch
from core.clipboard_translation import exact_records, translate_clipboard_archive
from core.ebpro_canvas_reader import parse_clipboard_objects
from core.ebpro_executor import EBProExecutor


def points(n):
    columns = 10 if n <= 100 else 25
    dx, dy = 1000 // columns, 56 if n <= 100 else 29
    rows = []
    for i in range(n):
        j = i // 5
        w = dict(x=4+i%columns*dx, y=3+i//columns*dy, width=dx-3, height=dy-3, blob_properties={})
        if n > 100:
            w.update(x=4+(j%5)*200+(0, 30, 72, 130, 160)[i%5],
                     width=(28, 40, 56, 28, 38)[i%5])
        if i % 5 == 0:
            w.update(type="bit_lamp", address=f"LB-{100+j}")
        elif i % 5 == 1:
            w.update(type="bit_switch", address=f"LB-{400+j}", mode="复归型", label="开")
        elif i % 5 == 2:
            w.update(type="numeric", address=f"LW-{100+2*j}",
                     blob_properties=dict(data_format="16-bit Unsigned", input_enabled=True))
        elif i % 5 == 3:
            w.update(type="text", label="温" if n > 100 else f"温度{j}")
        else:
            w.update(type="function_key", mode="切换基本窗口", label="回",
                     blob_properties=dict(window_no=10+j%2))
        rows.append(w)
    return rows


def varied(n):
    ws=points(n)
    for i,w in enumerate(ws):
        j=i//5
        if w['type']=='bit_switch': w['mode']=("复归型","切换开关","设为 ON","设为 OFF")[j%4]
        if w['type']=='numeric':
            w.update(blob_properties=dict(data_format=('16-bit Unsigned','16-bit Signed','32-bit Float','32-bit Unsigned','32-bit Signed')[j%5],input_enabled=j%2==0))
        if w['type']=='text':
            w['label']=f"温度{j}"
            w['blob_properties']=dict(align_in_box=True,font_size=14,color="#996622")
    return ws


def text_page(n=24, *, reverse=False):
    sizes = (25, 17, 15) if reverse else (15, 17, 25)
    return [dict(type="text", x=6+i%4*254, y=6+i//4*55, width=232, height=46,
                 label=f"状态 {i+1:02d}", blob_properties=dict(font_size=sizes[i%3],
                 color="#315975", align_in_box=True)) for i in range(n)]


def entries(blobs):
    return [(b[120], *struct.unpack_from("<4i", b, 24)) for b in blobs]


class MixedPartBatchTests(unittest.TestCase):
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
        self.geometry = stack.enter_context(patch.object(bridge, "enumerate_canvas_native", return_value=[]))
        self.send = stack.enter_context(patch.object(bridge, "paste_blobs_native",
            side_effect=lambda pid, path, blobs, **kw: dict(pasted=len(blobs), active_window=10)))
        self.read = stack.enter_context(patch.object(bridge, "read_canvas_native"))

    def place(self, items):
        return self.ex.place_widgets(items, lambda _: None, window_no=10)

    def test_measured_odd_text_sizes_accept_only_verified_records(self):
        ws = text_page(3)
        blobs = batch.prepare(self.ex, ws)
        self.assertIsNotNone(blobs)
        for w, blob in zip(ws, blobs):
            (model, offsets, _, _), = exact_records(blob)
            offset = offsets[0x1f4-model["record_start"]]
            self.assertEqual(blob[offset], w["blob_properties"]["font_size"])
            for unmeasured in (1, 13, 31):
                bad = bytearray(blob)
                bad[offset] = unmeasured
                self.assertIsNone(exact_records(bytes(bad)))
            bad = bytearray(blob)
            bad[-1] ^= 1
            self.assertIsNone(exact_records(bytes(bad)))
            wrong = dict(w, blob_properties={**w["blob_properties"], "font_size": 16})
            self.assertFalse(batch._confirmed_single(wrong, blob))

    def test_interleaved_types_remain_in_order_and_load_once_per_type(self):
        items = varied(81)
        blobs = batch.prepare(self.ex, items)
        self.geometry.side_effect = [[], entries(blobs[:40]), entries(blobs[:80])]
        self.read.side_effect = [batch._selection(blobs[:end]) for end in (40, 80, 81)]
        with patch.object(self.ex, "_payload_template", wraps=self.ex._payload_template) as load:
            self.assertEqual(self.place(items)["count"], 81)
        self.assertEqual(load.call_count, 5)
        groups = [c.args[2] for c in self.send.call_args_list]
        self.assertEqual([len(g) for g in groups], [1, 1, 1])
        self.assertEqual([len(exact_records(g[0])) for g in groups], [40, 40, 1])
        self.assertEqual([m["kind"] for g in groups for m, *_ in exact_records(g[0])],
                         [w["type"] for w in items])
        self.assertEqual(self.ex.paste_index, 81)

    def test_nonempty_page_keeps_original_numeric_permissions_and_targets(self):
        items = varied(10)
        self.geometry.return_value = [(23, 5, 5, 18, 18)]
        self.place(items)
        blobs = self.send.call_args.args[2]
        self.assertEqual(len(blobs), 10)
        rows = parse_clipboard_objects(batch._selection(blobs), fields=True)["widgets"]
        self.assertFalse(rows[7]["blob_properties"]["input_enabled"])
        self.assertEqual(rows[9]["blob_properties"]["window_no"], 11)
        self.read.assert_not_called()

    def test_display_and_input_have_distinct_record_layouts(self):
        ws = varied(50)
        data = batch._selection(batch.prepare(self.ex, ws))
        moved = translate_clipboard_archive(data, 10, 12)
        self.assertTrue(moved)
        for raw in (data, moved):
            models = [raw[start] for m, _, start, _ in exact_records(raw) if m["kind"] == "numeric"]
            self.assertEqual(models, [0x1D, 0x1E]*5)
            rows = parse_clipboard_objects(raw, fields=True)["widgets"]
            self.assertEqual([r["blob_properties"] for r in rows[2::5]],
                             [dict(w["blob_properties"], font_family="Arial", font_size=16,
                                   font_color="#000000", draw_interior=True, draw_frame=True,
                                   interior_color="#f0f0f0", frame_color="#7cc2ff") for w in ws[2::5]])
        corrupt = bytearray(data)
        corrupt[exact_records(data)[7][2]] = 0x1D
        self.assertIsNone(exact_records(bytes(corrupt)))

    def test_unsupported_fields_and_devices_do_not_enter_selection(self):
        for index, change in ((0, dict(device="PLC")), (1, dict(label_tag="RUN")),
                              (1, dict(mode="当窗口打开时设 ON")), (2, dict(address="RW-5")),
                              (2, dict(blob_properties={"write_address": "LW-9"})),
                              (3, dict(blob_properties={"font": "Arial"})),
                              (4, dict(mode="触发宏指令")), (4, dict(blob_properties={"window_no": 10,
                                                                                 "security_enabled": True}))):
            with self.subTest(change=change):
                items = points(10)
                items[index].update(change)
                self.assertIsNone(batch.prepare(self.ex, items))

    def test_text_can_resize_but_must_match_native_geometry_and_body(self):
        ws = points(5)
        blobs = batch.prepare(self.ex, ws)
        real = entries(blobs)
        real[3] = (21, 304, 3, 360, 25)
        self.geometry.side_effect = [[], real]
        text = bytearray(blobs[3])
        for pos in (32, 419):
            struct.pack_into("<ii", text, pos, 360, 25)
        blobs[3] = bytes(text)
        self.read.return_value = batch._selection(blobs)
        self.assertEqual(self.place(ws)["count"], 5)
        self.geometry.side_effect = [[], real]
        self.read.return_value = self.read.return_value.replace("温度0".encode("utf-16-le"), "温度9".encode("utf-16-le"))
        with self.assertRaisesRegex(RuntimeError, "label.*温度9"):
            self.place(ws)
        self.assertEqual(self.ex.paste_index, 5)

    def test_moved_text_or_unconfirmed_size_stops_before_next_group(self):
        ws = points(41)
        blobs = batch.prepare(self.ex, ws)
        for rect in ((21, 305, 3, 360, 25), (21, 304, 3, 360, 25)):
            real = entries(blobs[:40])
            real[3] = rect
            self.geometry.side_effect = [[], real]
            self.read.return_value = batch._selection(blobs[:40])
            with self.assertRaisesRegex(RuntimeError, "未确认"):
                self.place(ws)
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self.ex.paste_index, 0)

    def test_detect_modified_permission_navigation_and_switch_in_second_group(self):
        ws = points(100)
        blobs = batch.prepare(self.ex, ws)
        for index, key, value in ((42, "input_enabled", False), (44, "window_no", 11),
                                  (41, "mode", "切换开关"), (42, "data_format", "16-bit Signed")):
            with self.subTest(key=key):
                changed = points(80)
                target = changed[index]
                (target if key == "mode" else target["blob_properties"])[key] = value
                self.geometry.side_effect = [[], entries(blobs[:40]), entries(blobs[:80])]
                self.read.side_effect = [batch._selection(blobs[:40]),
                                         batch._selection(batch.prepare(self.ex, changed))]
                self.send.reset_mock()
                with self.assertRaisesRegex(RuntimeError, key):
                    self.ex.place_widgets(ws, lambda _: None, reset_first=True, window_no=10)
                self.assertEqual(self.ex.paste_index, 40)
                self.assertEqual(self.send.call_count, 2)

    def test_invalid_last_widget_stops_before_first_group(self):
        ws = points(100)
        ws[-1]["blob_properties"]["window_no"] = -1
        with self.assertRaises(ValueError):
            self.place(ws)
        self.send.assert_not_called()
