from contextlib import ExitStack, nullcontext
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile

from core.canvas_changes import ChangeConflict, apply
from core.plc_baseline import expected_mw, verify_page
from core.plc_rebind import check_fields, plan
from tests.test_plc_baseline import sample, flip


ARCHIVE = "421s_plc_mw_skin.zip"


class CustomMW(TestCase):
    def fields(self, case="forward"):
        with ZipFile(Path(__file__).parent/"fixtures"/ARCHIVE) as z:
            return json.loads(z.read(case+".json"))

    def test_no_default_template(self):
        with (patch("core.s7_archive._models", side_effect=AssertionError),
              ZipFile(Path(__file__).parent/"fixtures"/ARCHIVE) as z):
            for case in ("forward", "reverse"):
                canvas, page, selection, after = sample(case, ARCHIVE)
                props = self.fields(case)
                f, v = props["before"], props["verified"]
                check_fields(f)
                check_fields(v)
                self.assertEqual(v, dict(f, offset=v["offset"], primary_read_address="MW-"+v["offset"]))
                self.assertEqual(f["decimals"], "1")
                proof = expected_mw(page, 3, selection, device=f["device"], description=f["description"],
                                    old=f["offset"], new=v["offset"])
                proof.verify(after)
                post = verify_page(after, canvas)
                self.assertEqual(page.device_hash, post.device_hash)
                expected_mw(post, 3, z.read(case+"-final.bin"), device=v["device"], description=v["description"],
                            old=v["offset"], new=f["offset"]).verify(page.raw)
                reopened = z.read(case+"-reopen.bin")
                self.assertEqual(after[:2]+after[6:10]+after[14:], reopened[:2]+reopened[6:10]+reopened[14:])
                for i in (1, 2, 4, 5, 6, 7):
                    self.assertEqual(page.ref(canvas, i)["fingerprint"], post.ref(canvas, i)["fingerprint"])

    def test_reject_variants_and_missing_evidence(self):
        f = self.fields()["before"]
        for k, v in dict(input_enabled=True, dynamic=True, constant=False, conversion="内插法",
                         safety="present", restriction="A", alarm=True, password=True,
                         data_format="16-bit Unsigned", area="IW", description="", offset="3").items():
            with self.subTest(k=k), self.assertRaises(ChangeConflict):
                check_fields(dict(f, **{k: v}))
        for k in f:
            with self.subTest(missing=k), self.assertRaises(ChangeConflict):
                check_fields({key: val for key, val in f.items() if key != k})

    def test_changed_descriptor(self):
        canvas, page, selection, _ = sample("forward", ARCHIVE)
        raw = flip(page.raw, page.spans[2][0]+90)
        selected = flip(selection, len(selection)-(page.spans[2][1]-page.spans[2][0])+90)
        with self.assertRaises(ChangeConflict):
            expected_mw(verify_page(raw, canvas), 3, selected, device="BenchS7", description="实际速度",
                        old="20", new="124")

    def test_live_plan_flow_replayed_with_one_byte_fault(self):
        canvas, page, selection, after = sample("forward", ARCHIVE)
        props = self.fields()
        for drift in (False, True):
            with self.subTest(drift=drift), ExitStack() as stack:
                current = verify_page(flip(after, len(after)-1) if drift else after, canvas)
                with ZipFile(Path(__file__).parent/"fixtures"/ARCHIVE) as z:
                    single = z.read("forward-final.bin")
                ex, main, port, dlg = Mock(), Mock(), Mock(), Mock()
                ex._change_plans = {}
                port.session.return_value = nullcontext()
                button = Mock(Name="确定", IsEnabled=True)
                ex._require_control.side_effect = [Mock(), button]
                dlg.Disappears.return_value = True

                def fake(name, **kwargs):
                    return stack.enter_context(patch("core.plc_rebind."+name, **kwargs))

                fake("reader._editor", side_effect=lambda _: nullcontext((Mock(), main)))
                fake("reader._object_scope", return_value=canvas["scope"])
                fake("_capture", side_effect=[(canvas, page), (canvas, page), (canvas, current)])
                opened = fake("_open", side_effect=[(selection, dlg), (selection, dlg), (single, dlg)])
                fake("read_numeric", side_effect=[props["before"]]*2 + [props["verified"]]*2)
                cancelled = fake("cancel")
                fake("guard")
                fake("_verify_property_point")
                fake("_verify_property_visibility")
                ref = (dict(object_ref=page.ref(canvas, 3)) if drift else
                       dict(snapshot=page.snapshot, canvas_index=3))
                pending = plan(ex, project="Demo.emtp", window_no=195, device="BenchS7",
                               old_offset="20", new_offset="124", **ref)
                ex._write_dialog_control.assert_not_called()
                if drift:
                    with self.assertRaises(ChangeConflict) as error:
                        apply(ex, port, pending["plan_id"], confirm=True)
                    self.assertEqual(error.exception.details["state"], "needs_review")
                    self.assertEqual(opened.call_count, 2)
                    self.assertEqual(cancelled.call_count, 1)
                else:
                    result = apply(ex, port, pending["plan_id"], confirm=True)
                    self.assertEqual(result["verified"], props["verified"])
                    self.assertEqual(result["confirmed"], 1)
                    self.assertEqual(opened.call_count, 3)
                    self.assertEqual(cancelled.call_count, 2)
                ex._write_dialog_control.assert_called_once()
                button.Click.assert_called_once()
                ex.save_project.assert_not_called()

    def test_one_byte_stops_and_invalidates_pending_plans(self):
        canvas, page, selection, after = sample("forward", ARCHIVE)
        executor, port = Mock(), Mock()
        port.session.return_value = nullcontext()
        entry = dict(action="rebind_plc_mw", state="planned", confirmed=0, project="Demo.emtp")
        executor._change_plans = {"plan": entry, "next": entry.copy()}
        with self.assertRaises(ValueError):
            apply(executor, port, "plan")

        def fail(_, current):
            proof = expected_mw(page, 3, selection, device="BenchS7", description="实际速度", old="20", new="124")
            current["attempted"] = True
            proof.verify(flip(after, len(after)-1))

        with patch("core.plc_rebind.execute", side_effect=fail), self.assertRaises(ChangeConflict):
            apply(executor, port, "plan", confirm=True)
        self.assertEqual(entry["state"], "needs_review")
        self.assertEqual(executor._change_plans["next"]["state"], "stopped")
        executor.save_project.assert_not_called()
        with self.assertRaises(ChangeConflict):
            apply(executor, port, "plan", confirm=True)
