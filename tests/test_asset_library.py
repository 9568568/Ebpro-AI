"""Regression coverage for the shared HMI catalog."""
import asyncio
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock
from contextlib import nullcontext

from fastapi.testclient import TestClient
from mcp.server.fastmcp.exceptions import ToolError
from PySide6.QtGui import QImage

from core.asset_library import AssetLibrary, CATEGORIES, save_canvas_as_template, save_clipboard_to_library
from core.asset_providers import write_json
from core.asset_themes import THEMES
from core.button_art import PRESETS, render_button_pair, white_contrast
from core.canvas_drop import place_library_item
from core import canvas_drop
from core.ebpro_canvas_reader import parse_clipboard_objects
from core.ebpro_executor import EBProExecutor
from core.layout_validator import validate_layout
from server.api_mcp_server import create_app


class AssetLibraryTests(unittest.TestCase):
    def test_pending_placement_preserves_confirmed_count_and_skips_success_side_effects(self):
        pending = dict(ok=False, state="pending", count=0, sent_count=1, confirmed_count=0, message="画布结果待确认。")
        with (patch.object(self.executor, "place_widgets", return_value=pending),
              patch.object(self.executor, "_record_library_addresses") as addresses,
              patch.object(self.library, "record_recent") as recent):
            result = place_library_item(self.executor, self.library, "temperature", 20, 20)
            self.assertEqual({key: result[key] for key in pending}, pending)
            addresses.assert_not_called()
            recent.assert_not_called()
            raw_item = dict(id="saved", name="收藏", clipboard_file="saved.json", envelope={}, object_count=3)
            with (patch.object(self.library, "get", return_value=raw_item),
                  patch.object(self.library, "clipboard_formats", return_value=[]),
                  patch.object(self.executor, "replay_library_clipboard", return_value=pending)):
                result = place_library_item(self.executor, self.library, raw_item["id"], 20, 20)
            self.assertEqual({key: result[key] for key in pending}, pending)
            recent.assert_not_called()

    def test_picture_import_never_modifies_an_unconfirmed_temporary_lamp(self):
        from core.ebpro_picture_import import PictureImport
        importer = Mock(temp_placed=False)
        importer.runner.place_single_widget.return_value = False
        with self.assertRaisesRegex(RuntimeError, "尚未确认放置"):
            PictureImport.run_batch(importer, [(["off.png", "on.png"], (30, 30))])
        self.assertFalse(importer.temp_placed)
        importer.copy_lamp.assert_not_called()
        importer.import_slot.assert_not_called()

    def test_library_address_allocation_preserves_groups_and_isolates_pages(self):
        placed=[]
        with patch.object(self.executor,'place_widgets',side_effect=lambda widgets,**kw: placed.append(widgets) or {'count':len(widgets)}):
            for _ in range(2): place_library_item(self.executor,self.library,'temperature',20,20)
            numeric=[next(w for w in batch if w['type']=='numeric')['address'] for batch in placed]
            self.assertEqual(numeric,['LW-900','LW-901'])
            for _ in range(2): place_library_item(self.executor,self.library,'mode-switch-group',20,20)
            for index,target in ((2,'LW-935'),(3,'LW-936')):
                self.assertEqual({w['address'] for w in placed[index] if w.get('address')},{target})
            with patch('core.canvas_drop.switch_project_window'):
                place_library_item(self.executor,self.library,'temperature',20,20,window_no=11)
            self.assertEqual(next(w for w in placed[-1] if w['type']=='numeric')['address'],'LW-900')
            item=dict(id='double-word',name='双字',width=100,height=40,widgets=[
                dict(type='numeric',x=0,y=0,width=80,height=40,address='RW-30',blob_properties={'data_format':'32-bit Float'}),
                dict(type='set_word',x=80,y=0,width=20,height=40,address='RW-30',blob_properties={'data_format':'32-bit Float'})])
            with patch.object(self.library,'get',return_value=item):
                first=place_library_item(self.executor,self.library,'double-word',20,20)
                second=place_library_item(self.executor,self.library,'double-word',20,20)
            self.assertEqual({w['address'] for w in placed[-1]},{'RW-32'})
            self.assertIn('RW-30 → RW-32',second['warnings'][0])
            self.assertFalse(first['warnings'])
        window=Mock(Name='EasyBuilder Pro V6.10.02.421s : Test.emtp - [10 - Test]',ProcessId=123,NativeWindowHandle=456)
        key=self.executor._address_key(window,10)
        self.executor._register_addresses(placed[0],window,10)
        self.assertTrue(self.executor._address_ledger[key]['LW'])
        self.executor._clear_address_ledger(window,10)
        self.assertNotIn(key,self.executor._address_ledger)

    def test_existing_observed_addresses_and_multiword_reservations_are_merged(self):
        observed=[dict(type='numeric',address='LW-900',blob_properties={'data_format':'32-bit Float'})]
        with patch.object(self.executor,'_library_address_state',return_value=(self.address_scope,observed)), \
             patch.object(self.executor,'place_widgets',return_value={'count':4}) as place:
            result=place_library_item(self.executor,self.library,'temperature',10,10)
        self.assertEqual(next(w for w in place.call_args.args[0] if w['type']=='numeric')['address'],'LW-902')
        self.assertTrue(result['warnings'])

    def test_custom_management_keeps_content_and_removes_only_owned_files(self):
        raw = (Path(__file__).resolve().parents[1]/'templates/bit_switch_50300.bin').read_bytes()
        image = QImage(96,48,QImage.Format.Format_ARGB32)
        image.fill(0xff21445a)
        with patch('core.library_clipboard.snapshot',return_value={'formats':[('EBClipboardObject',raw)]}), \
             patch('core.canvas_drop.capture_clipboard_preview',return_value=image):
            item = save_clipboard_to_library(self.executor,self.library,'原始外观')
        ident = item['id']
        preview, clip = (self.inbox/item[k] for k in ('preview_png','clipboard_file'))
        self.assertEqual(QImage(str(preview)).pixelColor(30,20).name(),'#21445a')
        original = clip.read_bytes()
        self.library.rename_item(ident,'泵站启动')
        self.library.move_item(ident,'按钮')
        reloaded = AssetLibrary(self.inbox).get(ident)
        self.assertEqual((reloaded['name'],reloaded['category']),('泵站启动','按钮'))
        self.assertEqual(clip.read_bytes(),original)
        self.library.record_recent(ident)
        keep = self.library.root/'unrelated.png'
        keep.write_bytes(b'keep')
        self.library.delete_item(ident)
        for path in (preview,clip,self.library.root/(ident+'.json')):
            self.assertFalse(path.exists())
        self.assertTrue(keep.exists())
        self.assertNotIn(ident,self.library.recent_ids())
        for ident in ('start','../saved-x','saved-'+'a'*32):
            with self.assertRaises(ValueError):
                self.library.delete_item(ident)
        with self.assertRaises(ValueError):
            self.library.rename_item(item['id'],'../bad')
        with self.assertRaises(ValueError):
            self.library.move_item(item['id'],'未知分类')

    def test_real_preview_crops_exact_visible_canvas_and_rejects_obstruction(self):
        from contextlib import ExitStack
        view=dict(root=100,hwnd=101,window_no=10,left=20,top=30,right=1144,bottom=730)
        window=Mock(NativeWindowHandle=100)
        def project(auto,main,view,*args):
            view['_projection']=((50,50),1,(1024,600))
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.executor,'check_ebpro_running',return_value=True))
            stack.enter_context(patch.object(canvas_drop,'_editor',return_value=nullcontext((None,window))))
            stack.enter_context(patch.object(canvas_drop,'_active_view',side_effect=lambda _:dict(view)))
            stack.enter_context(patch.object(canvas_drop,'_canvas_coordinates',side_effect=project))
            stack.enter_context(patch('win32gui.GetForegroundWindow',return_value=100))
            stack.enter_context(patch('win32gui.IsWindowEnabled',return_value=True))
            hit=stack.enter_context(patch('win32gui.WindowFromPoint',return_value=101))
            stack.enter_context(patch('win32gui.IsChild',return_value=False))
            stack.enter_context(patch('win32gui.GetDC',return_value=12))
            stack.enter_context(patch('win32gui.ReleaseDC'))
            stack.enter_context(patch('win32gui.DeleteObject'))
            src=stack.enter_context(patch('win32ui.CreateDCFromHandle')).return_value
            bitmap=stack.enter_context(patch('win32ui.CreateBitmap')).return_value
            bitmap.GetBitmapBits.return_value=bytes([40,80,120,0])*80*40
            image=canvas_drop.capture_clipboard_preview(self.executor,dict(x=10,y=20,width=80,height=40))
            self.assertIsNotNone(image)
            self.assertEqual((image.width(),image.height()),(80,40))
            self.assertEqual(image.pixelColor(0,0).name(),'#785028')
            self.assertEqual(src.CreateCompatibleDC.return_value.BitBlt.call_args.args[3],(60,70))
            hit.return_value=999
            self.assertIsNone(canvas_drop.capture_clipboard_preview(self.executor,dict(x=10,y=20,width=80,height=40)))
            hit.return_value=101
            self.assertIsNone(canvas_drop.capture_clipboard_preview(self.executor,dict(x=1000,y=20,width=80,height=40)))

    def test_drop_uses_same_library_and_keeps_session_open_during_write(self):
        from contextlib import contextmanager
        view=dict(root=100,hwnd=101,window_no=10,left=20,top=30,right=1144,bottom=730)
        active=[]
        @contextmanager
        def session(executor):
            active.append(True)
            try:
                yield None,Mock()
            finally:
                active.clear()
        with patch.object(canvas_drop,'_editor',session), \
             patch.object(canvas_drop,'_session_view',return_value=view), \
             patch.object(canvas_drop,'_canvas_coordinates',return_value=(20,30)), \
             patch.object(canvas_drop,'_place',side_effect=lambda *args:dict(active=bool(active))) as place:
            result=canvas_drop._drop(self.executor,self.library,{'width':30,'height':30},100,80,90,None)
        self.assertTrue(result['active'])
        self.assertIs(place.call_args.args[1],self.library)

    def test_warm_snapshot_contains_no_ui_objects_and_expires(self):
        from time import monotonic
        view=dict(root=100,hwnd=101,window_no=10,left=20,top=30,right=1144,bottom=730)
        window=Mock(NativeWindowHandle=100)
        with patch.object(self.executor,'check_ebpro_running',return_value=True), \
             patch.object(canvas_drop,'_editor',return_value=nullcontext((None,window))), \
             patch.object(canvas_drop,'_active_view',return_value=dict(view)), \
             patch.object(canvas_drop,'_canvas_coordinates',return_value=(20,30)):
            canvas_drop.warm_canvas_drop(self.executor)
        self.assertEqual(self.executor._drop_snapshot[1],view)
        with patch('win32gui.IsWindow',return_value=True),patch('win32gui.IsIconic',return_value=False), \
             patch('win32gui.FindWindowEx',return_value=8),patch('win32gui.SendMessageTimeout',return_value=(0,9)), \
             patch('win32gui.IsChild',return_value=True),patch('win32gui.IsWindowVisible',return_value=True), \
             patch('win32gui.GetClientRect',return_value=(0,0,1124,700)), \
             patch('win32gui.ClientToScreen',return_value=(20,30)), \
             patch.object(canvas_drop,'_active_view',return_value=None) as scan:
            self.assertEqual(canvas_drop._session_view(self.executor,window),view)
            scan.assert_not_called()
            self.executor._drop_snapshot=(monotonic()-3,view)
            self.assertIsNone(canvas_drop._session_view(self.executor,window))
            scan.assert_called_once()

    def test_nested_editor_session_initializes_and_locates_only_once(self):
        from core.ebpro_canvas_reader import _editor
        from core.ebpro_executor import serialized
        window=Mock(NativeWindowHandle=100)
        @serialized
        def run(executor):
            with _editor(executor):
                with _editor(executor) as (_, nested):
                    self.assertIs(nested,window)
                    self.assertIs(executor._main_window(None),window)
        with patch('uiautomation.UIAutomationInitializerInThread',return_value=nullcontext()) as init, \
             patch('core.ebpro_executor._visible_ebpro_window',return_value=100) as scan, \
             patch.object(self.executor, '_editor_pid', return_value=50), \
             patch('win32gui.SendMessageTimeout'), \
             patch('uiautomation.ControlFromHandle',return_value=window), \
             patch.object(self.executor,'_require_no_modal'):
            run(self.executor)
        init.assert_called_once()
        scan.assert_called_once()
        self.assertIsNone(self.executor._thread_state.editor_window)

    def test_clipboard_placement_uses_selected_library_workspace(self):
        root = Path(__file__).resolve().parents[1]
        raw = (root / "templates/bit_switch_50300.bin").read_bytes()
        with TemporaryDirectory() as other:
            library = AssetLibrary(Path(other))
            self.assertNotEqual(library.inbox, self.executor.asset_inbox)
            with patch("core.library_clipboard.snapshot", return_value={"formats":[("EBClipboardObject",raw)]}):
                item = save_clipboard_to_library(self.executor, library, "其他工作区")
            with patch.object(library, "clipboard_formats", wraps=library.clipboard_formats) as read, \
                 patch.object(self.executor, "replay_library_clipboard", return_value={"x":10,"y":20}) as replay:
                result = place_library_item(self.executor, library, item["id"], 10, 20)
            read.assert_called()
            self.assertEqual(replay.call_args.args[0], [("EBClipboardObject", raw)])
            self.assertTrue(result["ok"])

    def test_clipboard_native_roundtrip_keeps_every_format_and_custom_byte(self):
        root = Path(__file__).resolve().parents[1]
        for sample in (root/"templates/bit_switch_50300.bin", root/"tests/fixtures/p0_mixed_canvas.bin"):
            with self.subTest(sample=sample):
                raw = sample.read_bytes() + b"CUSTOM_STYLE_PAYLOAD"
                formats = [("EBClipboardObject", raw), ("VendorExtra", b"custom-extra")]
                with patch("core.library_clipboard.snapshot", return_value={"formats": formats}):
                    saved = save_clipboard_to_library(self.executor, self.library, "原样收藏", "按钮")
                reopened = AssetLibrary(self.inbox)
                recovered = reopened.get(saved["id"])
                self.assertEqual(reopened.clipboard_formats(recovered), formats)
                self.assertFalse(QImage(str(self.inbox/recovered["preview_png"])).isNull())
                with patch.object(self.executor, "replay_library_clipboard", return_value={"x":260,"y":310}) as replay:
                    result = place_library_item(self.executor, reopened, saved["id"], 10, 20)
                self.assertEqual(replay.call_args.args[0], formats)
                self.assertEqual(result["count"], saved["object_count"])
                self.assertEqual(recovered["category"], "按钮")
                document = json.loads((self.inbox/recovered["clipboard_file"]).read_text(encoding="utf-8-sig"))
                document["formats"][0]["sha256"] = "wrong"
                from core.asset_providers import write_json
                write_json(self.inbox/recovered["clipboard_file"], document)
                with self.assertRaises(ValueError):
                    reopened.get(saved["id"])

    def test_native_replay_uses_original_archive_and_preserves_auxiliary_formats(self):
        root = Path(__file__).resolve().parents[1]
        raw = (root/"tests/fixtures/p0_mixed_canvas.bin").read_bytes() + b"STYLE_KEEP"
        main = Mock(ProcessId=123)
        bounds = dict(x=32, y=39, width=909, height=90)
        for category, canonical in (("自定义", "我的收藏"), ("组合块", "组合控件")):
            formats = [("EBClipboardObject", raw), ("Extra", b"unchanged")]
            with patch("core.library_clipboard.snapshot", return_value={"formats": formats}):
                saved = save_clipboard_to_library(self.executor, self.library, "原样母版", category)
            self.assertEqual(saved["category"], canonical)
            self.assertEqual(self.library.clipboard_formats(saved), formats)
        with patch.object(self.executor, "_main_window", return_value=main), \
             patch.object(self.executor, "_require_no_modal"), \
             patch("uiautomation.UIAutomationInitializerInThread", return_value=nullcontext()), \
             patch("core.library_selection.place_selection", return_value=dict(ok=True, x=10,y=20)) as place:
            result = self.executor.replay_library_clipboard(formats, x=10,y=20, envelope=bounds)
        self.assertEqual((result["x"], result["y"]), (10,20))
        emitted = place.call_args.args[2]
        self.assertEqual(emitted[0][1][12:], raw[12:])
        self.assertEqual(emitted[1], formats[1])

    def test_translation_matches_a_second_copy_from_the_421s_editor(self):
        from core.clipboard_translation import translate_clipboard_archive
        samples = Path(__file__).with_name("fixtures")
        source = (samples / "421s_two_momentary_buttons.bin").read_bytes()
        # Independently copied in the editor after moving both buttons right
        # and down by one pixel. Only the copy timestamp differs on each copy.
        saved_after_move = (samples / "421s_two_momentary_buttons_moved.bin").read_bytes()
        moved = translate_clipboard_archive(source, 81, 86)
        self.assertIsNotNone(moved)
        self.assertEqual(moved[:2] + moved[6:], saved_after_move[:2] + saved_after_move[6:])

    def test_opaque_beckhoff_master_keeps_operating_and_security_tags_after_reopening(self):
        # Both selections came from 421s. Their two test tag names were
        # anonymized at equal length. The fourteen controls are 20 px apart.
        fixtures = Path(__file__).with_name("fixtures")
        safety = "DemoRig.PermitQA".encode("utf-16-le")
        operating = "DemoRig.BenchOutput".encode("utf-16-le")
        for name, count in (("421s_beckhoff_control.bin", 1), ("421s_beckhoff_group14.bin", 14)):
            with self.subTest(name=name):
                raw = (fixtures / name).read_bytes()
                self.assertEqual(raw.count(operating), 2 * count)
                self.assertEqual(raw.count(safety), count)
                formats = [("EBClipboardObject", raw), ("Extra", b"saved-with-selection")]
                with patch("core.library_clipboard.snapshot", return_value={"formats": formats}):
                    saved = save_clipboard_to_library(self.executor, self.library, "气缸", "组合块")
                reopened = AssetLibrary(self.inbox)
                item = reopened.get(saved["id"])
                self.assertEqual(item["object_count"], count)
                self.assertEqual(reopened.clipboard_formats(item), formats)

    def test_calibrated_single_clipboard_can_be_relocated(self):
        raw = (Path(__file__).resolve().parents[1]/"templates/bit_switch_50300.bin").read_bytes()
        main = Mock(ProcessId=123)
        with patch.object(self.executor, "_main_window", return_value=main), \
             patch.object(self.executor, "_require_no_modal"), \
             patch("uiautomation.UIAutomationInitializerInThread", return_value=nullcontext()), \
             patch("core.ebpro_native_bridge.can_use_native_bridge", return_value=True), \
             patch("core.ebpro_native_bridge.paste_blobs_native", return_value={"pasted":1}) as paste:
            result = self.executor.replay_library_clipboard([("EBClipboardObject",raw)],x=20,y=30,
                             envelope=dict(x=260,y=310,width=210,height=95))
        self.assertTrue(result["translated"])
        observed = parse_clipboard_objects(paste.call_args.args[2][0])["widgets"][0]
        self.assertEqual((observed["x"],observed["y"],observed["width"],observed["height"]),(20,30,210,95))

    def test_clipboard_images_files_and_transparency_persist_and_place(self):
        image = QImage(24, 32, QImage.Format.Format_ARGB32)
        image.fill(0x805599CC)
        source = self.inbox/"source.webp"
        self.assertTrue(image.save(str(source)))
        for snapshot in ({"image":image}, {"files":[str(source),str(source)]}):
            with patch("core.library_clipboard.snapshot", return_value=snapshot):
                saved = save_clipboard_to_library(self.executor, self.library, "图片", "输入")
            for ident in saved["item_ids"]:
                reopened = AssetLibrary(self.inbox).get(ident)
                self.assertEqual(reopened["category"], "输入")
                loaded = QImage(str(self.inbox/reopened["picture_file"]))
                self.assertEqual(loaded.pixelColor(0,0).alpha(), 128)
                with patch.object(self.executor, "import_picture_assets_batch", return_value=[{"asset_id":"image"}]), \
                     patch.object(self.executor, "place_widgets", return_value={"count":1}) as place:
                    place_library_item(self.executor, self.library, ident, 14, 25)
                self.assertEqual(place.call_args.args[0][0]["blob_properties"]["image_asset_id"],"image")

    def test_clipboard_validation_api_mcp_and_cli(self):
        from mcp_cli import TOOL_ROUTES
        self.assertIn("save_clipboard_to_library", TOOL_ROUTES)
        for name, category in (("../oops","我的收藏"),("A","missing"),("x"*65,"按钮")):
            with self.assertRaises(ValueError):
                save_clipboard_to_library(self.executor,self.library,name,category)
        with patch("core.library_clipboard.snapshot", return_value={}):
            with self.assertRaisesRegex(ValueError,"请先复制"):
                save_clipboard_to_library(self.executor,self.library,"")
        app = create_app(self.executor,"clipboard-test")
        headers={"X-API-Key":"clipboard-test"}
        with TestClient(app,base_url="http://127.0.0.1") as client:
            endpoint="/api/library/save-clipboard"
            self.assertEqual(client.post(endpoint,json={"name":"A"}).status_code,401)
            self.assertEqual(client.post(endpoint,headers=headers,json={"name":"A","extra":1}).status_code,422)
            image=QImage(20,20,QImage.Format.Format_ARGB32)
            image.fill(0x885599AA)
            with patch("core.library_clipboard.snapshot",return_value={"image":image}):
                self.assertEqual(client.post(endpoint,headers=headers,json={"name":"A"}).status_code,200)
                reply=asyncio.run(app.state.mcp.call_tool("save_clipboard_to_library",{"name":"B"}))
                self.assertTrue(reply)
            app.state.accepting_requests=False
            self.assertEqual(client.post(endpoint,headers=headers,json={"name":"A"}).status_code,503)

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.inbox = Path(folder.name)
        self.library = AssetLibrary(self.inbox)
        self.executor = EBProExecutor()
        self.executor.asset_inbox = self.inbox
        self.address_scope = ('test-editor','test-project',10)
        context = patch.object(self.executor,'_library_address_state',
                               side_effect=lambda number:(self.address_scope if number is None else
                                                          (*self.address_scope[:-1],number),[]))
        context.start()
        self.addCleanup(context.stop)

    def test_all_button_looks_and_colors_produce_compact_transparent_pairs(self):
        for look in ("machined", "glass", "flat"):
            for preset in PRESETS:
                with self.subTest(look=look, preset=preset):
                    paths = render_button_pair(126, 48, color_preset=preset, look=look, out_dir=self.inbox,
                                               name=f"{look}-{preset}")
                    normal = QImage(str(paths["off_png"]))
                    pressed = QImage(str(paths["on_png"]))
                    self.assertEqual(normal.size(), pressed.size())
                    self.assertEqual(normal.pixelColor(0, 0).alpha(), 0)
                    self.assertEqual(pressed.pixelColor(0, 0).alpha(), 0)
                    self.assertGreaterEqual(white_contrast(normal.pixelColor(63, 24)), 4.6)
                    self.assertLess(paths["off_png"].stat().st_size, 50000)
        flat = render_button_pair(100, 44, color_preset="blue", look="flat", out_dir=self.inbox, name="shade")
        pressed = QImage(str(flat["on_png"]))
        self.assertLess(pressed.pixelColor(50, 2).value(), pressed.pixelColor(50, 5).value())
        self.assertEqual(pressed.pixelColor(50, 7), pressed.pixelColor(50, 21))

    def test_builtin_categories_presets_have_preview_and_valid_native_configuration(self):
        items = self.library.list()
        self.assertEqual(len({item["id"] for item in items}), 30)
        self.assertEqual([sum(i["category"] == c for i in items) for c in CATEGORIES], [3, 6, 5, 7, 9, 0])
        for ident in 'acknowledge table flow_block status'.split():
            self.assertEqual(self.library.get(ident)['id'], ident)
        self.assertEqual(self.library.list("KPI 温度", "复合卡片")[0]["id"], "temperature")
        for item in items:
            self.assertFalse(QImage(str(self.inbox / item["preview_png"])).isNull())
            for widget in item["widgets"]:
                prepared = self.executor._validate_widget({k: v for k, v in widget.items() if k != "skins"})
                self.executor._prepare_payloads(prepared, stamp_clipboard_id=False)
                if item["id"] in {"temperature", "pressure", "white-card"}:
                    self.assertNotIn("skins", widget)
        reopened = AssetLibrary(self.inbox)
        with patch.object(reopened, "_paint_widget", side_effect=AssertionError("preview already exists")):
            self.assertEqual(reopened.list(), items)

    def test_user_png_and_saved_layout_survive_reload(self):
        self.library.root.mkdir()
        art = render_button_pair(64, 28, color_preset="red", out_dir=self.library.root, name="local")
        picture = self.library.list("local_off")[0]
        self.assertEqual(picture["widgets"][0]["type"], "picture")
        self.assertEqual(picture["widgets"][0]["skins"]["off_png"], picture["widgets"][0]["skins"]["on_png"])
        readback = {"widgets": [{
            "type": "numeric", "x": 20, "y": 40, "width": 100, "height": 40, "address": "LW-50",
        }, {"type": "text", "label": "温度", "x": 130, "y": 41, "width": 62, "height": 24}]}
        with patch("core.asset_library.read_active_canvas", return_value=readback):
            saved = save_canvas_as_template(self.executor, "我的温度卡片")
        recovered = AssetLibrary(self.inbox).get(saved["id"])
        self.assertEqual((recovered["widgets"][1]["x"], recovered["widgets"][1]["y"]), (110, 1))
        self.assertEqual(recovered["widgets"][1]["label"], "温度")
        self.assertTrue(art["off_png"].is_file())

    def test_themes_render_distinct_skins_and_verified_widget_colors(self):
        cards, skins = set(), set()
        for theme, palette in THEMES.items():
            for item in self.library.list(theme=theme):
                self.assertIn(f"/{theme}/", item["preview_png"])
                result = validate_layout(item["widgets"], canvas_width=item["width"], canvas_height=item["height"])
                self.assertEqual(result["summary"]["error_count"], 0, (item["id"], result["errors"]))
                self.assertNotIn("unverified_font_family", {w["code"] for w in result["warnings"]})
                stage = QImage(str(self.inbox / item["preview_png"]))
                self.assertEqual(stage.pixelColor(0, 0).alpha(), 0)
                self.assertEqual(stage.pixelColor(10, 4).name(), palette.preview.lower())
                for widget in item["widgets"]:
                    clean = {key: value for key, value in widget.items() if key != "skins"}
                    self.executor._prepare_payloads(self.executor._validate_widget(clean), stamp_clipboard_id=False)
            card = self.library.get("temperature", theme=theme)
            cards.add(card["widgets"][0]["blob_properties"]["fill_color"])
            self.assertEqual(card["widgets"][1]["blob_properties"]["color"], palette.secondary)
            self.assertEqual(card["widgets"][2]["blob_properties"]["font_color"], palette.primary)
            bar = self.library.get("bar_graph", theme=theme)["widgets"][0]
            self.assertEqual(bar["blob_properties"]["foreground_color"], palette.clock)
            meter = self.library.get("meter", theme=theme)["widgets"][0]
            self.assertEqual(meter["blob_properties"]["scale_color"], palette.primary)
            start = self.library.get("start", theme=theme)
            off = self.inbox / start["widgets"][0]["skins"]["off_png"]
            skins.add(hashlib.sha256(off.read_bytes()).hexdigest())
            self.assertGreaterEqual(white_contrast(QImage(str(off)).pixelColor(63, 24)), 4.6)
        self.assertEqual((len(cards), len(skins)), (4, 4))

    def test_local_folder_pack_and_incremental_index_only_read_changed_png(self):
        with TemporaryDirectory() as source:
            folder = Path(source) / "传感器-Sensors"
            render_button_pair(64, 28, color_preset="red", out_dir=folder, name="sample")
            pack = self.library.import_local_folder(source, "车间图标")
        ident = pack["pack_id"]
        self.assertEqual(pack["item_count"], 2)
        with patch("core.asset_providers._png_index", side_effect=AssertionError("imported PNG read")):
            first = self.library.list_page("cgq sensors", pack=ident)
        self.assertEqual(first["total"], 2)
        self.assertTrue((self.library.root / ".index_cache.json").is_file())
        reopened = AssetLibrary(self.inbox)
        with patch("core.asset_providers._png_index", side_effect=AssertionError("unchanged PNG read")):
            self.assertEqual(reopened.list_page("传感器", pack=ident)["items"], first["items"])
        changed = self.inbox / first["items"][0]["preview_png"]
        from core.asset_providers import _png_index

        with changed.open("ab") as stream:
            stream.write(b"changed")
        with patch("core.asset_providers._png_index", wraps=_png_index) as inspect:
            second = reopened.list_page(pack=ident)
            inspect.assert_called_once_with(changed)
        self.assertEqual(first["items"][0]["id"], second["items"][0]["id"])
        self.assertEqual(first["items"][0]["content_sha256"], second["items"][0]["content_sha256"])

    def test_picture_legacy_alias_survives_move_and_pixel_changes(self):
        from core.asset_providers import _legacy_picture_id
        root = self.library.root
        root.mkdir(exist_ok=True, parents=True)
        old = root / "original.png"
        image = QImage(26, 24, QImage.Format.Format_RGBA8888)
        image.fill(0xff123456)
        self.assertTrue(image.save(str(old)))
        rel = old.relative_to(self.inbox).as_posix()
        digest = hashlib.sha256(old.read_bytes()).hexdigest()
        old_id = _legacy_picture_id(rel, digest)
        write_json(root / ".index_cache.json", {rel: {"stamp": [old.stat().st_mtime_ns, old.stat().st_size],
                                                      "value": {"width": 26, "height": 24, "sha256": digest}}})
        write_json(root / ".recent.json", [old_id])
        # First new-version scan happens AFTER the file was renamed.
        new = old.with_name("renamed.png")
        old.rename(new)
        library = AssetLibrary(self.inbox)
        item = library.get(old_id)
        self.assertEqual(library.recent_ids(), [item["id"]])
        with (patch.object(self.executor, "place_widgets", return_value={"count": 1}),
              patch.object(self.executor, "import_picture_assets_batch", return_value=[{"asset_id": "local"}]) as importer):
            self.assertTrue(place_library_item(self.executor, library, old_id, 20, 20)["ok"])
            self.assertEqual(importer.call_args.args[0][0]["off_png"], new.relative_to(self.inbox).as_posix())
        repacked = new.with_name("compressed.png")
        new.rename(repacked)
        image.setText("comment", "same pixels")
        self.assertTrue(image.save(str(repacked)))
        new = repacked
        repacked_item = AssetLibrary(self.inbox).get(old_id)
        self.assertEqual((repacked_item["id"], repacked_item["content_sha256"]),
                         (item["id"], item["content_sha256"]))
        image.fill(0xffeeeeee)
        self.assertTrue(image.save(str(new)))
        changed = AssetLibrary(self.inbox).get(old_id)
        self.assertEqual(item["id"], changed["id"])
        self.assertNotEqual(item["content_sha256"], changed["content_sha256"])

    def test_picture_identity_does_not_guess_for_ambiguous_moves(self):
        root = self.library.root
        root.mkdir(exist_ok=True, parents=True)
        image = QImage(12, 12, QImage.Format.Format_RGBA8888)
        image.fill(0xff123456)
        for name in ("A", "B"):
            image.save(str(root / (name + ".png")))
        original = self.library.list(pack="favorites")
        self.assertEqual(len({i["id"] for i in original}), 2)
        for name in ("A", "B"):
            (root / (name + ".png")).rename(root / (name + "1.png"))
        for item in original:
            with self.assertRaisesRegex(ValueError, "未找到"):
                self.library.get(item["id"])

    def test_shared_picture_survives_deleting_its_first_collection(self):
        from uuid import uuid4
        image = QImage(12, 12, QImage.Format.Format_RGBA8888)
        image.fill(0xff112233)
        with patch("core.library_clipboard.snapshot", return_value={"image": image}):
            first = save_clipboard_to_library(self.executor, self.library, "原图")
        # Two separate saved manifests referencing one owned PNG.
        manifest = self.library.root / (first["id"] + ".json")
        other = json.loads(manifest.read_text(encoding="utf-8"))
        other["id"] = "saved-" + uuid4().hex
        write_json(manifest.with_name(other["id"] + ".json"), other)
        self.library.delete_item(first["id"])
        saved = self.library.get(other["id"])
        self.assertEqual(saved["content_sha256"], first["content_sha256"])
        self.assertTrue((self.inbox / saved["picture_file"]).is_file())

    def test_pair_and_clipboard_content_digests(self):
        from core.ebpro_assets import clipboard_digest, pair_id, read_png
        pairs = render_button_pair(64, 28, color_preset="red", out_dir=self.inbox, name="sample")
        off, on = [read_png(self.inbox, Path(pairs[k]).name) for k in ("off_png", "on_png")]
        self.assertNotEqual(pair_id(off, on), pair_id(on, off))
        formats = [("alpha", b"123"), ("beta", b"456")]
        self.assertEqual(clipboard_digest(formats), clipboard_digest(formats[::-1]))
        self.assertNotEqual(clipboard_digest(formats), clipboard_digest([("alpha", b"124"), formats[1]]))

    def test_recent_most_recent_first_deduplicated_and_persisted(self):
        for ident in ("start", "pressure", "start"):
            self.library.record_recent(ident)
        reopened = AssetLibrary(self.inbox)
        self.assertEqual(reopened.recent_ids(limit=1), ["start"])
        self.assertEqual([item["id"] for item in reopened.list_page(pack="recent")["items"]],
                         ["start", "pressure"])

    def test_readback_supplies_static_text_for_favorites(self):
        root = Path(__file__).resolve().parents[1]
        data = next((root / "templates").glob("text_*.bin")).read_bytes()
        text = parse_clipboard_objects(data)["widgets"][0]
        self.assertEqual(text["label"], "SText01")
        self.assertEqual(text["blob_properties"]["font"], "仿宋")

    def test_place_translates_only_once_and_holds_lock_across_import_and_write(self):
        def importer(pairs, **kwargs):
            self.assertTrue(self.executor._lock.locked())
            self.assertEqual(len(pairs), 1)
            return [{"asset_id": "registered"}]

        def writer(widgets, **kwargs):
            self.assertTrue(self.executor._lock.locked())
            self.assertEqual((widgets[0]["x"], widgets[0]["y"]), (230, 90))
            self.assertEqual(widgets[0]["blob_properties"]["image_asset_id"], "registered")
            self.assertEqual(widgets[0]["label"], "启动")
            self.assertNotIn("skins", widgets[0])
            return {"count": 1}

        with (patch.object(self.executor, "import_picture_assets_batch", side_effect=importer),
              patch.object(self.executor, "place_widgets", side_effect=writer)):
            self.assertTrue(place_library_item(self.executor, self.library, "start", 230, 90)["ok"])
        self.assertFalse(self.executor._lock.locked())
        self.assertNotIn("image_asset_id", self.library.get("start")["widgets"][0]["blob_properties"])
        for bad_id in ("../start", "unknown", "", None):
            with self.assertRaises(ValueError):
                place_library_item(self.executor, self.library, bad_id, 0, 0)

    def test_fast_canvas_projection_centers_and_clips_with_no_extra_probe(self):
        view = dict(root=100, hwnd=101, left=20, top=30, right=1144, bottom=730)
        with (patch("win32gui.WindowFromPoint", return_value=101),
              patch("win32gui.SendMessageTimeout") as probe,
              patch.object(canvas_drop, "_read_status_snapshot", return_value=lambda: ((1000, 580), 1, (1024, 600)))):
            self.assertEqual(canvas_drop._canvas_coordinates(None, None, view, 1070, 660, 48, 36),
                             (976, 564))
        probe.assert_called_once()

    def test_custom_projection_validates_nearby_sample(self):
        view = dict(root=100, hwnd=101, left=20, top=30, right=1144, bottom=730)
        # The 640×420 popup is centered in a 1124×700 view.
        readings = iter([((620, 400), 1, (1024, 600)), ((608, 388), 1, (1024, 600))])
        with (patch("win32gui.WindowFromPoint", return_value=101),
              patch("win32gui.SendMessageTimeout") as probe,
              patch.object(canvas_drop, "_read_status_snapshot", return_value=lambda: next(readings))):
            # For this point the nearby sample uses +12 on both axes.
            self.assertIsNone(canvas_drop._canvas_coordinates(None, None, view, 882, 570, 48, 36))
        self.assertEqual(probe.call_count, 2)

    def test_rest_mcp_and_cli_share_the_catalog(self):
        from mcp_cli import TOOL_ROUTES

        self.assertEqual(TOOL_ROUTES["list_asset_library"], ("GET", "/api/library", True))
        self.assertEqual(TOOL_ROUTES["place_library_item"], ("POST", "/api/library/place", False))
        app = create_app(self.executor, "catalog-key")
        headers = {"X-API-Key": "catalog-key"}
        with TestClient(app, base_url="http://127.0.0.1") as client:
            self.assertEqual(client.get("/api/library").status_code, 401)
            response = client.get("/api/library", params={"query": "压力"}, headers=headers)
            self.assertEqual(response.json()["items"][0]["id"], "pressure")
            params = {"pack": "builtin", "limit": 2, "offset": 1, "theme": "tech_blue"}
            page = client.get("/api/library", params=params, headers=headers).json()
            self.assertEqual((page["total"], len(page["items"]), len(page["themes"])), (30, 2, 4))
            self.assertEqual(page["packs"][0]["pack_id"], "builtin")
            self.assertIn("/tech_blue/", page["items"][0]["preview_png"])
            self.assertEqual(client.get("/api/library", params={"limit": 0}, headers=headers).status_code, 422)
            self.assertEqual(client.get("/api/library", params={"theme": "unknown"}, headers=headers).status_code, 422)
            content = asyncio.run(app.state.mcp.call_tool("list_asset_library", params))
            self.assertEqual(json.loads(content[0].text), page)
            with patch.object(self.executor, "place_widgets", return_value={"count": 4}) as place:
                body = {"item_id": "pressure", "x": 80, "y": 40}
                self.assertEqual(client.post("/api/library/place", json=body, headers=headers).status_code, 200)
                asyncio.run(app.state.mcp.call_tool("place_library_item", {**body, "theme": "tech_blue"}))
                self.assertEqual(place.call_count, 2)
                self.assertEqual(place.call_args.args[0][0]["x"], 80)
                self.assertEqual(place.call_args.args[0][0]["blob_properties"]["fill_color"],
                                 THEMES["tech_blue"].card)
                self.assertEqual(client.post("/api/library/place", json={**body, "x": True},
                                             headers=headers).status_code, 422)
            self.assertEqual(client.post("/api/library/place", json={**body, "item_id": "../x"},
                                         headers=headers).status_code, 422)
            app.state.accepting_requests = False
            self.assertEqual(client.get("/api/library", headers=headers).status_code, 503)
            with self.assertRaises(ToolError):
                asyncio.run(app.state.mcp.call_tool("list_asset_library", {}))
