"""Real 421s records, offline replay. These tests never start an editor."""
from pathlib import Path
import subprocess
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile

from core.ebpro_canvas_reader import _PART_CLASS
from core.ebpro_executor import EBProExecutor
from core.plc_active_batch import page_records
from core.plc_batch import ExternalBatch, verify_fast_bindings
from core.plc_driver_registry import checked_profiles
from core.plc_profile import single, frame, digest, describe, match, encode
from tools.calibrate_plc_profile import _close_owned, control, expected_fields

FIXTURES = Path(__file__).parent / "fixtures"


class ProfileReplay(TestCase):
    def replay(self, family, suffixes):
        ex = EBProExecutor()
        profiles, _ = checked_profiles()
        key = {"Word":"words", "Words":"decimal"}.get(family, family.lower())
        with ZipFile(FIXTURES/f"421s_plc_profile_{key}.zip") as z:
            for suffix in suffixes:
                stem = "Demo"+family+suffix
                before = z.read(stem+".page")
                final = z.read(stem+".reopened.page")
                initial, first, sources = page_records(before, 10)
                end, actual, records = page_records(final, 10)
                self.assertEqual(initial.device_hash, end.device_hash)
                self.assertEqual(sources, records[:len(sources)])
                self.assertEqual(len(records), 2*len(sources)-2)
                for i, item in enumerate(first[2:], 2):
                    j = i+len(sources)-2
                    output = actual[j]
                    raw = sources[i]
                    self.assertEqual(item["device"], output["device"])
                    profile, = [p for p in profiles if any(e["sample"] == digest(raw)
                                                           for e in p["evidence"])]
                    self.assertEqual(profile["evidence"][0]["blind"], digest(records[j]))
                    def requested(r):
                        props = {k: dict(v) for k, v in profile["properties"].items()}
                        return dict({k:r[k] for k in ("device","address","type","x","y","width","height")},
                                    properties=props)
                    a, b = requested(item), requested(output)
                    source = frame(ex, a)
                    seed = (before[:6]+b"\x01\x00"+before[8:24]+source[24:40]
                            +before[40:initial.marker-2]+b"\x01\x00"+_PART_CLASS+raw)
                    batch = ExternalBatch([a, b])
                    batch.begin(a,10)
                    self.assertTrue(batch.needs_sample())
                    batch.remember(ex,a,seed,10)
                    predicted = batch.encode(ex,b,10)
                    self.assertIsNotNone(predicted)
                    self.assertEqual(single(predicted,b["type"],b["device"])[1], records[j])
                    verify_fast_bindings([b],final,batch=batch)
                    self.assertIsNone(batch.encode(ex,b,11))
                    if profile["area"] == "DBn":
                        self.assertIsNotNone(match(dict(b,address="DBn-20124"), (profile,)))
                        self.assertIsNone(match(dict(b,address="DBn-30124"), (profile,)))
                        with self.assertRaises(ValueError):
                            encode(profile,seed,source,frame(ex,b),a["device"],"10020","30124")
                    if profile["kind"].startswith("bit_"):
                        _, _, slots = single(seed,a["type"],a["device"])
                        for pos in profile["shape"]["state_anchors"]:
                            changed = bytearray(seed)
                            changed[len(seed)-len(raw)+slots[4].end+pos] ^= 1
                            with self.assertRaises(ValueError):
                                describe(bytes(changed),source,a["type"],a["device"],a["address"].split("-")[1])

    def test_switches_and_word_displays_and_inputs(self):
        self.replay("Guard","AB")

    def test_missing_symbol_directory_does_not_authorize_a_write(self):
        from core.plc_tags import parse_plc_tags
        from core.tag_project_layout import plan_tag_project
        for driver in ("twincat", "codesys", "omron"):
            with self.subTest(driver=driver):
                tags = parse_plc_tags(b"Name,Address,Type,Access\nFlowRate,MAIN.FlowRate,REAL,RO", driver=driver)
                info = dict(driver=driver, endpoint="DemoA", station="1")
                result = plan_tag_project(dict(tags=tags), devices={"DemoA": info})
                self.assertTrue(any("符号目录" in b for b in result["blockers"]))
                info["symbols"] = {"MAIN.FlowRate": dict(type="REAL", access="RO")}
                result = plan_tag_project(dict(tags=tags), devices={"DemoA": info})
                self.assertFalse(result["blockers"])
                self.assertEqual(result["tag_bindings"][0]["address"], "MAIN.FlowRate")

    def test_bit_drivers(self):
        self.replay("Bits", "AB")

    def test_lamp_rebind_protects_every_other_layer(self):
        from core.canvas_changes import ChangeConflict
        from core.plc_baseline import expected_lamp
        ex = EBProExecutor()
        with ZipFile(FIXTURES / "421s_plc_lamp_rebind.zip") as z:
            for copy, old, new in (("A","20","136"), ("B","84","246")):
                name = "DemoOldLamp" + copy
                raw = z.read(name + ".reopened")
                self.assertEqual(raw, z.read(name + ".after"))
                for i, device, area in ((1,"BenchMB","0x"), (0,"BenchH3U","M")):
                    page = page_records(raw, 10)[0]
                    selected = z.read(name + ".final" + str(i))
                    truth = expected_fields(control(device, area, new, kind="bit_lamp"))
                    proof = expected_lamp(page, i+3, selected, truth, old, ex)
                    with self.assertRaises(ChangeConflict):
                        expected_lamp(page, i+3, selected, dict(truth, safety="unknown"), old, ex)
                    with self.assertRaises(ChangeConflict):
                        expected_lamp(page, i+3, selected, truth, "01", ex)
                    with self.assertRaises(ChangeConflict):
                        expected_lamp(page, i+4, selected, truth, old, ex)
                    drifted = bytearray(proof.expected)
                    drifted[-1] ^= 1
                    with self.assertRaises(ChangeConflict):
                        proof.verify(bytes(drifted))
                    raw = proof.expected
                proof.verify(z.read(name + ".before"))

    def test_external_first_paste_timeout_is_never_retried_or_confirmed(self):
        ex = EBProExecutor()
        w = control("BenchS7", "MW", "20")
        with (patch("core.ebpro_executor.ensure_editor_paste_cache"),
              patch("core.ebpro_executor.write_clipboard_payloads"),
              patch.object(ex, "_paste_snapshot", return_value=dict(window_no=10, widgets=[])),
              patch.object(ex, "_require_no_modal"),
              patch.object(ex, "_checked_editor_hwnd"),
              patch.object(ex, "_uses_selected_dialog", return_value=True),
              patch("core.canvas_drop._active_view", return_value=dict(hwnd=3, window_no=10)),
              patch("win32gui.SendMessageTimeout", side_effect=OSError()) as send,
              patch("win32gui.PostMessage") as post):
            with self.assertRaisesRegex(RuntimeError, "回执不明") as error:
                ex._send_standard_paste(Mock(ProcessId=20), Mock(), [], [w], window_no=10)
            send.assert_called_once()
            post.assert_not_called()
            self.assertEqual(ex.paste_index, 1)
            self.assertFalse(getattr(error.exception, "widget_inserted", False))

    def test_native_decoration_stays_at_design_coordinates_after_sampling(self):
        from core.ebpro_canvas_reader import parse_clipboard_objects
        ex = EBProExecutor(base_x=20, base_y=20)
        obj = dict(type="rectangle", x=345, y=56, width=325, height=28)
        raw = ex._extract_native_clipboard_blob(obj, paste_index=0, absolute=True)
        actual, = parse_clipboard_objects(raw)["widgets"]
        self.assertEqual((actual["x"], actual["y"]), (345,56))
        self.assertEqual((ex.base_x, ex.base_y), (20,20))

    def test_only_exact_nonserializable_system_placeholder(self):
        from core.ebpro_canvas_reader import _system_fast_selection
        page = dict(window_no=3, window_name="Fast Selection")
        box = [(44, 0, 0, 99, 20)]
        self.assertTrue(_system_fast_selection(page, box, b""))
        for changed in (dict(page, window_no=10), dict(page, window_name="DemoA")):
            self.assertFalse(_system_fast_selection(changed, box, b""))
        for data in (b"data", None, object()):
            self.assertFalse(_system_fast_selection(page, box, data))
        for entries in ([], box*2, [(44,0,0,99,21)], [(43,0,0,99,20)]):
            self.assertFalse(_system_fast_selection(page, entries, b""))

    def test_device_tree_accepts_only_the_two_observed_hidden_headers(self):
        from core.plc_devices import _read_tree
        tree = Mock()
        def item(name, header=False, hidden=False):
            return Mock(Name=name, ControlTypeName="HeaderControl" if header else "TreeItemControl",
                        IsOffscreen=hidden)
        headers = [item(k, True) for k in ("", "名称", "位置", "设备类型", "界面")]
        hidden = [item(k, True, True) for k in ("通讯协议", "站号")]
        cells = [item(k) for k in ("", "Local HMI", "本机", "DemoA", "-", "", "BenchS7", "本机",
                                   "Siemens S7-1200/S7-1500 (Absolute Addressing) (Ethernet)", "DemoA")]
        for extra in ([], hidden):
            tree.GetChildren.return_value = headers + extra + cells
            self.assertEqual(_read_tree(tree), {"BenchS7": dict(driver="s7")})
        for extra in (hidden[::-1], hidden[:1], [item("未知", True, True)]):
            tree.GetChildren.return_value = headers + extra + cells
            self.assertIsNone(_read_tree(tree))
        tree.GetChildren.return_value = headers + hidden + cells[:-1]
        self.assertIsNone(_read_tree(tree))

    def test_h5u_native_areas(self):
        from core.plc_tags import parse_plc_tags
        from core.tag_project_layout import plan_tag_project
        self.replay("Inov", "AB")
        tags = parse_plc_tags(b"Name,Address,Type,Access\nDemoA,UB-20,BOOL,RO\nFlowRate,UW-100,INT,RO", driver="h5u")
        info = dict(driver="h5u", endpoint="DemoA", station="1")
        result = plan_tag_project(dict(tags=tags), devices={"BenchH5U": info})
        self.assertFalse(result["blockers"])
        self.assertEqual([w["address"] for w in result["tag_bindings"]], ["UB-20", "UW-100"])

    def test_four_word_drivers(self):
        self.replay("Words","AB")

    def test_h3u_and_modbus_displays(self):
        self.replay("Word","AC")

    def test_calibrator_does_not_conflate_write_and_display(self):
        for writable in (True,False):
            w = control("BenchS7","MW","20",writable=writable)
            fields = expected_fields(w)
            self.assertIs(fields["input_enabled"], writable)
            self.assertEqual(fields.get("primary_write_address"),"MW-20" if writable else None)
        lamp = control("BenchS7","M","20",kind="bit_lamp")
        switch = control("BenchS7","M","20",kind="bit_switch")
        self.assertEqual(expected_fields(lamp)["primary_write"],"absent")
        self.assertEqual(expected_fields(switch)["action"],"复归型")
        self.assertEqual(control("BenchS7","DBn","84")["address"],"DBn-10084")

    def test_only_the_launched_handle_is_stopped_on_timeout(self):
        proc = Mock(pid=20)
        proc.poll.return_value = None
        proc.wait.side_effect = [subprocess.TimeoutExpired("Demo", 6), 0]
        rows = [dict(pid=19, hwnd=2), dict(pid=20, hwnd=3)]
        with (patch("tools.calibrate_plc_profile.editor_instances",return_value=rows),
              patch("win32process.GetWindowThreadProcessId",return_value=(1,20)),
              patch("win32gui.PostMessage") as close):
            _close_owned(proc)
            close.assert_called_once_with(3,16,0,0)
            proc.kill.assert_called_once()

    def test_interrupt_always_closes_the_bench_instance(self):
        from tools import calibrate_plc_profile as bench
        from unittest.mock import mock_open
        from contextlib import ExitStack
        root = Path(bench.__file__).parents[1] / ".local" / "baton3"
        proc = Mock(pid=123)
        proc.poll.return_value = None
        with ExitStack() as ctx:
            def stub(name, **kwargs):
                return ctx.enter_context(patch(name, **kwargs))
            stub("pathlib.Path.resolve", autospec=True, side_effect=lambda path, **kw: path)
            stub("pathlib.Path.open", new_callable=mock_open)
            stub("win32job.CreateJobObject")
            stub("win32job.QueryInformationJobObject", return_value={"BasicLimitInformation":{"LimitFlags":0}})
            stub("win32job.SetInformationJobObject")
            stub("win32job.AssignProcessToJobObject")
            stub("win32gui.IsWindowEnabled", return_value=True)
            stub("tools.calibrate_plc_profile._resume_owned")
            stub("threading.Timer")
            stub("core.ebpro_executor.EBProExecutor")
            stub("tools.calibrate_plc_profile.editor_instances",
                 side_effect=[[], [dict(pid=123, project="DemoTest.emtp", hwnd=1)]])
            launch = stub("subprocess.Popen", return_value=proc)
            close = stub("tools.calibrate_plc_profile._close_owned")
            with self.assertRaises(KeyboardInterrupt):
                with bench.bench_editor(root / "EasyBuilder Pro.exe", root / "DemoTest.emtp"):
                    raise KeyboardInterrupt
            self.assertEqual(launch.call_args.kwargs["stdin"], subprocess.DEVNULL)
            close.assert_called_once_with(proc)
            proc.wait.assert_called_once_with(timeout=10)

    def test_never_close_reused_pid(self):
        proc = Mock(pid=20)
        proc.poll.return_value = 0
        with patch("tools.calibrate_plc_profile.editor_instances") as find:
            _close_owned(proc)
            find.assert_not_called()
            proc.kill.assert_not_called()
