from pathlib import Path
import struct
import unittest
from unittest.mock import Mock,patch
from contextlib import nullcontext

from core.ebpro_executor import EBProExecutor,TEMPLATE_DIR
from core.clipboard_translation import exact_records,translate_clipboard_archive,_CLASSES
from core.ebpro_canvas_reader import parse_clipboard_objects


def combine(blobs):
    header=bytearray(blobs[0][:103])
    rects=[struct.unpack_from('<4i',b,24) for b in blobs]
    envelope=(min(r[0] for r in rects),min(r[1] for r in rects),max(r[2] for r in rects),max(r[3] for r in rects))
    struct.pack_into('<4i',header,24,*envelope)
    struct.pack_into('<H',header,6,len(blobs))
    struct.pack_into('<H',header,101,len(blobs))
    classes={};index=1;result=header
    for blob in blobs:
        name=next(name for name,prefix in _CLASSES.items() if blob.startswith(prefix,103))
        if name in classes: result+=struct.pack('<H',0x8000|classes[name])
        else:
            result+=_CLASSES[name];classes[name]=index;index+=1
        result+=blob[103+len(_CLASSES[name]):]
        index+=1
    return bytes(result)


class ClipboardTranslationTests(unittest.TestCase):
    def test_fourteen_object_master_keeps_all_non_geometry_bytes(self):
        executor = EBProExecutor()
        def group(x, y):
            parts = []
            for i in range(14):
                part = dict(type="bit_switch", x=x + i*16, y=y + i*4, width=12, height=12,
                            label=f"按钮 {i}", description="DemoRig.PermitQA", mode="复归型",
                            blob_properties={})
                parts.append(executor._prepare_payloads(part, stamp_clipboard_id=False)[0][1])
            return combine(parts)
        original, target = group(5, 6), group(34, 46)
        self.assertEqual(len(exact_records(original)), 14)
        self.assertEqual(translate_clipboard_archive(original, 34, 46), target)

    def test_editor_moves_opaque_selection_and_never_reports_a_partial_move_as_success(self):
        from core.library_selection import place_selection
        source = next(TEMPLATE_DIR.glob("bit_switch_*.bin")).read_bytes()
        geometry = struct.unpack_from("<4i", source, 24)
        dx, dy = 31, 27
        token = "DemoRig.PermitQA".encode("utf-16-le")
        original = source + token
        moved = translate_clipboard_archive(source, geometry[0]+dx, geometry[1]+dy) + token
        page = parse_clipboard_objects(source)["source_window"]
        view = dict(window_no=page)
        for final, accepted in ((moved, True), (original, False)):
            executor = Mock(timeout=.2, paste_index=0)
            snapshot = lambda data: dict(scope="test",window_no=page, widgets=(
                parse_clipboard_objects(data)["widgets"] if data else []))
            executor._paste_snapshot.side_effect = [snapshot(None), snapshot(original), snapshot(final)]
            with patch("core.library_selection._active_view", return_value=view), \
                 patch("core.library_selection._canvas_target"), \
                 patch("core.library_selection._copy_selection", side_effect=[original, final]), \
                 patch("core.library_selection._move") as move, \
                 patch("core.library_selection.ensure_editor_paste_cache"), \
                 patch("core.library_selection.windows_clipboard"), \
                 patch("core.library_selection.write_clipboard_payloads") as write:
                formats = [("EBClipboardObject", original), ("Extra", b"auxiliary safety data")]
                if accepted:
                    result = place_selection(executor, Mock(), formats, geometry[0]+dx, geometry[1]+dy, None)
                    self.assertEqual((result["x"], result["y"]), (geometry[0]+dx, geometry[1]+dy))
                else:
                    result = place_selection(executor, Mock(), formats, geometry[0]+dx, geometry[1]+dy, None)
                    self.assertEqual(result["state"], "pasted_pending_position")
                    self.assertEqual(result["actual_bounds"], parse_clipboard_objects(original)["envelope"])
                self.assertEqual([raw for _, raw in write.call_args.args[0]], [f[1] for f in formats])
                self.assertEqual(move.call_args.args[-2:], (dx,dy))

    def test_editor_rebuilds_only_new_selection_on_a_nonempty_page(self):
        from collections import Counter
        from core.library_selection import _selection_gesture
        sentinel = (0, 610, 350, 80, 55)
        background = (0, 0, 0, 800, 480)
        pair = Counter({(12, 80, 85, 72, 38):1, (12, 170, 105, 72, 38):1})
        self.assertEqual(_selection_gesture(Counter([sentinel,background]), pair),
                         ("click", [(116,104), (206,124)]))
        stacked = Counter({(12,80,85,72,38):2})
        self.assertEqual(_selection_gesture(Counter([sentinel]), stacked), ("box", [(77,82),(154,125)]))
        with self.assertRaisesRegex(RuntimeError, "选区"):
            _selection_gesture(Counter([background]), stacked)
        with self.assertRaisesRegex(RuntimeError, "重合"):
            _selection_gesture(Counter([next(iter(pair))]), pair)

    def test_identical_existing_geometry_leaves_page_untouched(self):
        from core.library_selection import place_selection
        data = next(TEMPLATE_DIR.glob("bit_switch_*.bin")).read_bytes()
        source = parse_clipboard_objects(data)
        page = source["source_window"]
        executor = Mock()
        executor._paste_snapshot.return_value = dict(scope="test", window_no=page, widgets=source["widgets"])
        with patch("core.library_selection._active_view", return_value=dict(window_no=page)), \
                patch("core.library_tree_selection.snapshot", side_effect=ValueError("请在空白窗口放置。")), \
                patch("core.library_selection.write_clipboard_payloads") as write:
            with self.assertRaisesRegex(ValueError, "空白窗口"):
                place_selection(executor, Mock(), [("EBClipboardObject",data)], 50,60,None)
        write.assert_not_called()

    def test_same_page_tree_selection_verifies_original_and_new_final_positions(self):
        from core.library_selection import place_selection
        source = next(TEMPLATE_DIR.glob("bit_switch_*.bin")).read_bytes()
        parsed = parse_clipboard_objects(source)
        original = parsed["widgets"][0]
        moved = dict(original, x=original["x"] + 5, y=original["y"] + 6)
        page = parsed["source_window"]
        view = dict(window_no=page)
        snap = lambda *widgets: dict(widgets=widgets,window_no=page,scope="test")
        for final in (moved, original):
            with self.subTest(position=final["x"]):
                executor = Mock(timeout=.1, paste_index=0)
                executor._paste_snapshot.side_effect = [snap(original), snap(original,original), snap(original,final)]
                with patch("core.library_selection._active_view", return_value=view), \
                        patch("core.library_selection._canvas_target"), \
                        patch("core.library_selection.windows_clipboard"), \
                        patch("core.library_selection.ensure_editor_paste_cache"), \
                        patch("core.library_selection.write_clipboard_payloads"), \
                        patch("core.library_tree_selection.snapshot", return_value=frozenset({"SB_1"})), \
                        patch("core.library_tree_selection.move_new") as move:
                    args = (executor, Mock(), [("EBClipboardObject",source)], moved["x"],moved["y"],None)
                    if final == moved:
                        self.assertTrue(place_selection(*args)["ok"])
                    else:
                        executor._paste_snapshot.side_effect = [snap(original), snap(original,original), snap(original,final), snap(original,final)]
                        result = place_selection(*args)
                        self.assertFalse(result["ok"])
                        self.assertEqual((result["state"], result["before_count"], result["after_count"]),
                                         ("pasted_pending_position", 1, 2))
                    self.assertEqual(move.call_args.args[-2:], (5,6))

    def test_object_comparison_starts_after_the_variable_length_device_directory(self):
        from core.library_selection import _archive_parts
        source = next(TEMPLATE_DIR.glob("bit_switch_*.bin")).read_bytes()
        extended = source[:80] + "设备组".encode("utf-16-le") + source[80:]
        self.assertNotEqual(source[103:], extended[103:])
        self.assertEqual(_archive_parts(source, 1), _archive_parts(extended, 1))
        self.assertIsNotNone(_archive_parts(extended, 1))
        self.assertIsNone(_archive_parts(extended, 2))
        self.assertNotEqual(_archive_parts(source, 1), _archive_parts(extended + b'x', 1))

    def test_relocation_preserves_calibrated_function_key_settings_and_custom_labels(self):
        from core.function_key_blob import patch_properties
        from core.template_schema import load_template_schema, patch_schema_format

        entry = load_template_schema('function_key')['formats'][0]
        raw = (TEMPLATE_DIR / f"function_key_{entry['id']}.bin").read_bytes()

        def function_key_at(x, y, settings):
            geometry = bytearray(patch_schema_format(raw, entry, x, y, 170, 60))
            # Reproduce sampled settings on the public template. Keep distinct
            # captions and geometry so the test cannot match a captured file.
            geometry[0xfc] = 1
            geometry[0x189:0x18b] = b'\x01\x00'
            geometry[0x10e:0x110] = settings
            widget = dict(type='function_key', x=x, y=y, width=170, height=60,
                          description='导航键回归', label='返回首页',
                          blob_properties={'window_no': 72, 'label_size': 18,
                                           'label_color': '#177B23', 'label_state_1': '确认'})
            return patch_properties(raw, bytes(geometry), widget)

        for settings in (b'\x01\x00', b'\x04\x01'):
            with self.subTest(settings=settings):
                original = function_key_at(13, 24, settings)
                expected = function_key_at(348, 217, settings)
                self.assertEqual(translate_clipboard_archive(original, 348, 217), expected)
                self.assertIsNone(translate_clipboard_archive(original + b'extra', 348, 217))
        self.assertIsNone(translate_clipboard_archive(function_key_at(13, 24, b'\x04\x02'), 348, 217))

    def test_exact_address_metadata_merges_without_a_second_canvas_read(self):
        from core.ebpro_canvas_reader import _add_archive_fields
        from core.clipboard_translation import archive_address_widgets
        executor=EBProExecutor()
        for fmt in ('16-bit Unsigned','32-bit Float'):
            payload=executor._prepare_payloads(dict(type='numeric',x=20,y=30,width=100,height=40,address='RW-900',
                                      blob_properties={'data_format':fmt}),stamp_clipboard_id=False)[0][1]
            metadata=archive_address_widgets(payload)
            self.assertEqual(metadata[0]['address'],'RW-900')
            self.assertEqual(metadata[0]['blob_properties']['data_format'],fmt)
            target={k:v for k,v in metadata[0].items() if k not in ('address','blob_properties')}
            _add_archive_fields([target],payload)
            self.assertEqual(target['address'],'RW-900')
            self.assertEqual(target['blob_properties']['data_format'],fmt)

    def test_replay_modified_control_and_unknown_extra_format_are_lossless(self):
        executor=EBProExecutor()
        raw=executor._prepare_payloads(dict(type='bit_switch',x=30,y=40,width=120,height=60,
                    label='更改后的启动',blob_properties={'label_color':'#23AB67'}),stamp_clipboard_id=False)[0][1]
        main=Mock(ProcessId=123)
        with patch.object(executor,'_main_window',return_value=main),patch.object(executor,'_require_no_modal'), \
             patch('uiautomation.UIAutomationInitializerInThread',return_value=nullcontext()), \
             patch('core.ebpro_native_bridge.can_use_native_bridge',return_value=True), \
             patch('core.ebpro_native_bridge.paste_blobs_native',return_value={'pasted':1}) as paste:
            result=executor.replay_library_clipboard([('EBClipboardObject',raw)],x=200,y=120,
                                                   envelope=dict(x=30,y=40,width=120,height=60))
        self.assertTrue(result['translated'])
        changed=paste.call_args.args[2][0]
        self.assertEqual(struct.unpack_from('<2i',changed,24),(200,120))
        self.assertIn('更改后的启动'.encode('utf-16-le'),changed)
        with patch.object(executor,'_main_window',return_value=main),patch.object(executor,'_require_no_modal'), \
             patch('uiautomation.UIAutomationInitializerInThread',return_value=nullcontext()), \
             patch('core.library_selection.place_selection', return_value=dict(translated=True)) as place:
            result=executor.replay_library_clipboard([('EBClipboardObject',raw),('Extra',b'keep')],x=200,y=120,
                                                    envelope=dict(x=30,y=40,width=120,height=60))
        self.assertTrue(result['translated'])
        records = place.call_args.args[2]
        self.assertEqual(records[0][1][12:], raw[12:])
        self.assertEqual(records[1], ('Extra', b'keep'))

    def test_custom_captions_colors_and_mixed_groups_translate_all_coordinates(self):
        executor=EBProExecutor()
        blobs=[]
        for index,kind in enumerate(('rectangle','line','ellipse','bit_switch','function_key','bit_lamp','numeric','text')):
            props=({'fill_color':'#123456','filled':True} if kind in ('rectangle','ellipse') else
                   {'line_color':'#123456'} if kind=='line' else
                   {'font_color':'#ABCDEF','data_format':'32-bit Float'} if kind=='numeric' else
                   {'color':'#ABCDEF'} if kind=='text' else {'label_color':'#123456','label_size':16 if kind=='bit_lamp' else 14})
            widget=dict(type=kind,x=20+index*120,y=100,width=100,height=60,blob_properties=props)
            if kind in ('text','bit_switch','function_key','bit_lamp'): widget['label']='自定义标签'
            payload=executor._prepare_payloads(widget,stamp_clipboard_id=False)[0][1]
            self.assertIsNotNone(exact_records(payload),kind)
            moved=translate_clipboard_archive(payload,30,40)
            self.assertIsNotNone(moved,kind)
            self.assertEqual(struct.unpack_from('<2i',moved,24),(30,40))
            blobs.append(payload)
        group=combine(blobs)
        records=exact_records(group)
        self.assertEqual(len(records),8)
        moved=translate_clipboard_archive(group,50,150)
        self.assertIsNotNone(moved)
        again=exact_records(moved)
        self.assertEqual(len(again),8)
        for (model,offsets,_,_),(_,new_offsets,_,_) in zip(records,again):
            for fields in [*model['rectangles'],*model['anchors']]:
                for index,offset in enumerate(fields):
                    old=struct.unpack_from('<i',group,offsets[offset])[0]
                    new=struct.unpack_from('<i',moved,new_offsets[offset])[0]
                    self.assertEqual(new-old,30 if index%2==0 else 50)
        self.assertEqual(len(group),len(moved))

    def test_unknown_extensions_bad_counts_and_unverified_coordinates_refuse_translation(self):
        raw=next(TEMPLATE_DIR.glob('bit_switch_*.bin')).read_bytes()
        for data in (raw+b'UNKNOWN',raw[:-3],raw[:120]+b'\x7f'+raw[121:]):
            self.assertIsNone(translate_clipboard_archive(data,20,30))
        invalid=bytearray(raw);struct.pack_into('<H',invalid,101,2)
        self.assertIsNone(translate_clipboard_archive(bytes(invalid),20,30))
        model,offsets,_,_=exact_records(raw)[0]
        invalid=bytearray(raw);struct.pack_into('<i',invalid,offsets[model['anchors'][0][0]],65535)
        self.assertIsNone(translate_clipboard_archive(bytes(invalid),20,30))
        self.assertIsNone(translate_clipboard_archive(raw,65535,65535))
