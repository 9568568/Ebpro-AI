"""421s single-object recordings, synthetic bench names only."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from core import ebpro_native_bridge as bridge
from core.ebpro_executor import EBProExecutor
from core.plc_active_batch import prepare, page_records, merged_numeric
from core.plc_batch import ExternalBatch, verify_fast_bindings
from core.plc_calibration import Sample, candidate, certify
from core.plc_driver_registry import ROOT, checked_profiles, check_resources
from core.plc_estimate import estimate
from core.plc_profile import frame, match, single
from core.plc_tags import parse_plc_tags
from core.tag_project_layout import plan_tag_project


class Profiles(TestCase):
    def setUp(self):
        self.ex = EBProExecutor()
        self.a = dict(type="numeric", device="BenchS7", address="MW-20", x=100, y=120,
                      width=140, height=44, properties={"格式":{"1952":"16-bit Signed"},
                                                       "一般属性":{"1206":False}})
        self.b = dict(self.a, x=320, width=144, height=39, address="MW-124")
        with ZipFile(Path(__file__).parent/"fixtures"/"421s_plc_profile_mw.zip") as z:
            self.raw = [z.read(n+".bin") for n in ("DemoA", "DemoB")]
            self.pages = [z.read(n+".verify.page") for n in ("DemoA", "DemoB")]
        self.profiles, _ = checked_profiles()

    def sample(self):
        return [Sample(n, address, data, frame(self.ex, self.a))
                for n, address, data in zip(("DemoA", "DemoB"), ("20", "84"), self.raw)]

    def build(self, samples, blind="124"):
        return candidate(samples, driver="s7", area="MW", kind="numeric", device="BenchS7", bits=16,
                         alignment=16, blind=blind, target_frame=frame(self.ex, self.b))

    def test_blind_carry_both_reopened_copies(self):
        p, expected = self.build(self.sample())
        self.assertEqual(p["shape"], match(self.b, self.profiles)["shape"])
        for raw, actual in zip(expected, self.pages):
            _, observed, bodies = page_records(actual, 10)
            self.assertEqual(single(raw, "numeric", "BenchS7")[1], bodies[1])
            self.assertEqual(observed[1]["address"], "MW-124")
            self.assertIs(observed[1]["blob_properties"]["input_enabled"], False)

    def test_local_device_tree_rejects_partial_rows_and_ambiguous_drivers(self):
        from core.plc_devices import _tree_devices
        heads = ["", "名称", "位置", "设备类型", "界面"]
        rows = ["本机 触摸屏", "Local HMI", "本机", "Demo", "-"]
        for label, driver in [("Inovance H5U Series (Ethernet)", "h5u"), ("DELTA DVP", "dvp"),
                              ("Mitsubishi FX3U (Ethernet)", "fx3u"), ("XINJE XC Series", "xc"),
                              ("Mitsubishi QJ71E71 (Ethernet)", "q"), ("MODBUS TCP/IP", "modbus_tcp"),
                              ("MODBUS TCP/IP (Zero-based Addressing)", "unknown"),
                              ("Inovance H5U MODBUS TCP/IP", "unknown")]:
            data = rows + ["本机 设备", "BenchA", "本机", label, "-"]
            self.assertEqual(_tree_devices(heads, data), {"BenchA":dict(driver=driver)})
            self.assertIsNone(_tree_devices(heads, data[:-1]))
            self.assertIsNone(_tree_devices(heads, data + data[5:]))
            self.assertIsNone(_tree_devices(heads, data[5:]))
            self.assertIsNone(_tree_devices(heads, data[:7]+["远程"]+data[8:]))

    def test_signature_must_belong_to_the_declared_driver(self):
        import json
        from hashlib import sha256
        from shutil import copytree
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root/"plc_profiles"
            copytree(ROOT/"plc_profiles",folder)
            doc = json.loads((ROOT/"plc_drivers.json").read_bytes())
            ref = doc["drivers"]["s7"]["profiles"][0]
            path = folder/ref["file"]
            profile = json.loads(path.read_bytes())
            profile["shape"]["signature"] = "2b0100"
            altered = json.dumps(profile).encode()
            path.write_bytes(altered)
            ref["sha256"] = sha256(altered).hexdigest()
            (root/"plc_drivers.json").write_bytes(json.dumps(doc).encode())
            with patch("core.plc_driver_registry.ROOT", root), self.assertRaises(ValueError):
                check_resources()

    def test_candidate_records_are_not_production_grants(self):
        import struct
        from core.ebpro_canvas_reader import _PART_CLASS
        from core.plc_devices import project_devices
        with ZipFile(Path(__file__).parent/"fixtures"/"421s_plc_word_candidates.zip") as z:
            raws = [z.read(name+".page") for name in ("DemoWordA", "DemoWordC")]
            observed = z.read("DemoWordC.after.page")
            reopened = z.read("DemoWordC.reopened.page")
        devices = project_devices(observed, 6)
        self.assertEqual([d["driver"] for d in devices.values()],
                         ["s7","h3u","modbus_tcp","h5u","fx3u","q","dvp","xc"])
        page, _, actual = page_records(observed, 10)
        self.assertEqual(actual, page_records(reopened, 10)[2])
        for i, (device, area) in enumerate([("BenchH3U","D"), ("BenchMB","4x")]):
            samples = []
            x = 4+i*156
            for raw, old in zip(raws, ("20","84")):
                initial, _, records = page_records(raw, 10)
                self.assertEqual(page.device_hash, initial.device_hash)
                if old == "84":
                    self.assertEqual(records, actual[:4])
                seed = (raw[:6]+b"\1\0"+raw[8:24]+struct.pack("<4i",x,210,x+143,248)
                        +raw[40:initial.marker-2]+b"\1\0"+_PART_CLASS+records[2+i])
                a = dict(self.b, device=device, address=area+"-"+old, x=x, y=210)
                samples.append(Sample("Demo"+old,old,seed,frame(self.ex,a)))
            b = dict(a, address=area+"-124", y=320)
            profile, predictions = candidate(samples,driver=devices[device]["driver"],area=area,
                kind="numeric",device=device,bits=16,alignment=16,blind="124",target_frame=frame(self.ex,b))
            self.assertEqual(single(predictions[1],"numeric",device)[1],actual[4+i])
            # Candidate evidence alone was never sufficient. Only the later
            # independently compiled profiles can authorize a matching seed.
            self.assertIsNone(match(b,[p for p in self.profiles if p["driver"]=="s7"]))
            self.assertEqual(match(b,self.profiles,signature=devices[device]["signature"])["shape"],profile["shape"])
            with self.assertRaises(ValueError):
                certify(samples,profile,predictions,device,{},[])

    def test_needs_independent_samples_and_carry(self):
        a, b = self.sample()
        with self.assertRaises(ValueError):
            self.build([a, a])
        with self.assertRaises(ValueError):
            self.build([a, b], "22")

    def test_unknown_byte_in_second_copy(self):
        self.raw[1] = self.raw[1][:-1] + bytes([self.raw[1][-1]^1])
        with self.assertRaises(ValueError):
            self.build(self.sample())

    def test_certification_rejects_failed_compile_and_reopen(self):
        samples = self.sample()
        p, expected = self.build(samples)
        truth = dict(address="MW-124", input_enabled=False)
        rows = []
        for s, raw in zip(samples, self.pages):
            bodies = page_records(raw, 10)[2]
            rows.append(dict(copy_id=s.copy_id, after=bodies, reopened=bodies, panel=truth,
                             reopened_panel=truth, compiled_bytes=1000, errors=0))
        self.assertEqual(len(certify(samples, p, expected, "BenchS7", truth, rows)["evidence"]), 2)
        for change in (dict(errors=False), dict(errors=1), dict(reopened=[]), dict(panel={}),
                       dict(compiled_bytes=0), dict(copy_id="DemoA")):
            with self.assertRaises(ValueError):
                certify(samples, p, expected, "BenchS7", truth, [rows[0], dict(rows[1], **change)])

    def test_declared_resources_are_mandatory_and_orphans_block(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"plc_drivers.json").write_bytes((ROOT/"plc_drivers.json").read_bytes())
            folder = root/"plc_profiles"
            folder.mkdir()
            profile = folder/"s7_mw_display.json"
            for other in (ROOT/"plc_profiles").glob("*.json"):
                if other.name != profile.name:
                    (folder/other.name).write_bytes(other.read_bytes())
            data = (ROOT/"plc_profiles"/profile.name).read_bytes()
            with patch("core.plc_driver_registry.ROOT", root):
                with self.assertRaises(ValueError):
                    check_resources()
                profile.write_bytes(data)
                check_resources()
                profile.write_bytes(data.replace(b"421s", b"420s"))
                with self.assertRaises(ValueError):
                    check_resources()
                profile.write_bytes(data+b" ")
                with self.assertRaises(ValueError):
                    check_resources()
                profile.write_bytes(data)
                (folder/"extra.json").write_bytes(data)
                with self.assertRaises(ValueError):
                    check_resources()

    def test_never_grant_writes_or_custom_format(self):
        for key, value in (("一般属性", {"1206":True}), ("格式", {"1952":"16-bit Unsigned"}),
                           ("安全", {"address":"M-20"}), ("格式", {"1952":"16-bit Signed","1197":"2"})):
            widget = deepcopy(self.a)
            widget["properties"][key] = value
            self.assertIsNone(match(widget, self.profiles))
        for changes in (dict(address="MW-21"), dict(address="DBn-10002"), dict(width=148),
                        dict(description="Demo"), dict(address="MW-000"), dict(address="MW-10002")):
            self.assertIsNone(match(dict(self.a, **changes), self.profiles))

    def test_batch_first_piece_must_be_from_same_window(self):
        batch = ExternalBatch([self.a, self.b])
        batch.begin(self.a, 10)
        self.assertTrue(batch.needs_sample())
        self.assertIsNone(batch.encode(self.ex, self.b, 10))
        batch.remember(self.ex, self.a, self.raw[0], 10)
        self.assertIsNone(batch.encode(self.ex, self.b, 11))
        self.assertIsNotNone(batch.encode(self.ex, self.b, 10))
        verify_fast_bindings([self.b], self.pages[0], batch=batch)
        with self.assertRaises(RuntimeError):
            verify_fast_bindings([self.b], self.pages[0][:-1], batch=batch)
        batch.begin(self.a, 11)
        self.assertIsNone(batch.encode(self.ex, self.b, 10))

    def test_50_verified_records_before_dispatch(self):
        items = [dict(self.b, x=4+i%7*145, y=200+i//7*46, address=f"MW-{200+i*2}") for i in range(50)]
        props = dict(width=1024, height=600, underlay_windows=[])
        _, _, blobs, bodies = prepare(self.ex, self.pages[0], 10, items, props)
        self.assertEqual((len(blobs), len(bodies)), (50, 52))
        for invalid in ([self.a], items+items, [items[0], items[0]], [dict(items[0], y=590)]):
            with self.assertRaises(ValueError):
                prepare(self.ex, self.pages[0], 10, invalid, props)

    def test_merge_50_preserves_every_record_and_rejects_device_table_drift(self):
        items = [dict(self.b, x=4+i%7*145, y=200+i//7*46, address=f"MW-{200+i*2}") for i in range(50)]
        for page in self.pages:
            _, _, blobs, expected = prepare(self.ex, page, 10, items, dict(width=1024,height=600,underlay_windows=[]))
            archive = merged_numeric(self.ex, blobs, 10)
            self.assertEqual(page_records(archive,10)[2], expected[2:])
            blobs[-1] = blobs[-1].replace(b"BenchS7", b"BenchFX")
            with self.assertRaises(ValueError):
                merged_numeric(self.ex, blobs, 10)

    def test_underlay_index_requires_complete_unique_window_set(self):
        import struct
        for n, target, valid in [(50,12,True), (10,12,False), (51,12,False), (50,2000,False)]:
            data = struct.pack("<8H", 10,0,0,0, n,target,0,0)
            with patch.object(bridge, "_native_operation", return_value=(0,10,2,data)):
                if valid:
                    self.assertEqual(bridge.underlays_native(1,None,{10,50}), {10:(),50:(12,)})
                else:
                    with self.assertRaises(RuntimeError):
                        bridge.underlays_native(1,None,{10,50})

    def test_strict_write_stops_on_one_changed_byte_without_second_paste(self):
        from core.plc_active_batch import append_verified, digest, stable
        before = self.raw[0]
        after = self.pages[0]
        self.ex._selected_instance = dict(hwnd=123, pid=456, project="Demo.emtp")
        props = dict(width=1024, height=600, underlay_windows=[])
        with (patch("win32gui.GetWindowText",return_value="Demo"),
              patch.object(self.ex,"_verify_editor_target"),
              patch.object(bridge,"get_window_properties_native",return_value=props),
              patch.object(bridge,"active_archive_native",side_effect=[
                  before, before, after[:-1]+bytes([after[-1]^1])]),
              patch.object(bridge,"paste_blobs_native",return_value=dict(active_window=10,pasted=1)) as send):
            with self.assertRaisesRegex(ValueError,"快照过期"):
                append_verified(self.ex,[self.b],window_no=10,snapshot="expired")
            send.assert_not_called()
            with self.assertRaisesRegex(RuntimeError,"needs_review"):
                append_verified(self.ex,[self.b],window_no=10,snapshot=digest(stable(before)))
            send.assert_called_once()
            self.assertEqual(send.call_args.kwargs["active_guard"],("Demo",before))

    def test_strict_requires_capability_and_selection_clear(self):
        for status, page, protocol in ((98,10,0),(0,11,bridge._ACTIVE_PROTOCOL),(42,10,0),(0,10,0)):
            with patch.object(bridge, "_native_operation", return_value=(status,page,protocol,b"")), \
                    patch.object(bridge,"_pipe_call") as send, patch.object(bridge,"ensure_attached"):
                with self.assertRaises(RuntimeError):
                    bridge.paste_blobs_native(1, None, self.raw, window_no=10, active_guard=("Demo",self.pages[0]))
                send.assert_not_called()

    def test_strict_never_uses_legacy_command(self):
        with patch.object(bridge, "_native_operation", return_value=(0,10,bridge._ACTIVE_PROTOCOL,self.pages[0])), \
                patch.object(bridge,"_pipe_call",return_value=(0,2,10,b"",0,0,0,0)) as send, \
                patch.object(bridge,"ensure_attached"):
            bridge.paste_blobs_native(1, None, self.raw, window_no=10, active_guard=("Demo",self.pages[0]))
            self.assertEqual(send.call_args.args[1], bridge.CMD_PASTE_ACTIVE)
            with self.assertRaises(RuntimeError):
                bridge.paste_blobs_native(1, None, self.raw, window_no=10, active_guard=("Demo",self.pages[1]))
            self.assertEqual(send.call_count, 1)

    def test_preview_budget_per_page_and_group(self):
        pages = [dict(widgets=[self.a,self.b]),dict(widgets=[self.b])]
        result = estimate(pages, {"BenchS7":dict(driver="s7")})
        self.assertEqual((result["fast_candidates"],result["dialog_minimum"]), (1,2))
        self.assertEqual(estimate(pages, {"BenchS7":dict(driver="h3u")})["fast_candidates"], 0)

    def test_md_project_can_use_unprofiled_format_on_a_native_area(self):
        for driver in ("h5u","fx3u","q","dvp","xc"):
            points = parse_plc_tags(b"Name,Address,Type,Access\nDemoA,M-20,BOOL,RO\nFlowRate,D100,INT,RO", driver=driver)
            plan = plan_tag_project(dict(tags=points), devices={"DemoA":dict(driver=driver,endpoint="DemoA",station="1")})
            self.assertEqual(bool(plan["blockers"]), driver == "h5u")
            self.assertEqual([w["address"] for w in plan["tag_bindings"]], ["M-20","D-100"])
            area = "UW" if driver == "h5u" else "D"
            unsigned = parse_plc_tags(f"Name,Address,Type,Access\nTempPV,{area}100,UINT,RO".encode(), driver=driver)
            plan = plan_tag_project(dict(tags=unsigned), devices={"DemoA":dict(driver=driver,endpoint="DemoA",station="1")})
            self.assertFalse(plan["blockers"])
            item = plan["pages"][0]["widgets"][-1]
            self.assertEqual(item["properties"]["格式"]["1952"], "16-bit Unsigned")
            self.assertEqual(estimate(plan["pages"], {"DemoA": dict(driver=driver)})["dialog_minimum"], 1)
