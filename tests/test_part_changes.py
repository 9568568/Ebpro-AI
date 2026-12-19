"""Reversible appearance plans over an independent, simulated mixed canvas."""
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from core import canvas_changes, ebpro_canvas_reader, ebpro_change_editor, part_changes
from core.canvas_changes import ChangeConflict
from core.ebpro_executor import EBProExecutor
from core.external_plc_blob import _read_slots


def bit(kind, x, addr):
    lamp = kind == "bit_lamp"
    return dict(type=kind, type_id=23 if lamp else 25, class_name="CPartObject",
                x=x, y=30, width=112, height=48, device="BenchS7", address=addr,
                label="RunFlag", mode="无" if lamp else "切换开关", style_guard_sha256="a" * 64,
                style_anchors=[[x + 10, 32], [x + 14, 34]],
                blob_properties=dict(label_enabled=True, label_state_1="AlarmBit",
                                     label_color="#1122aa", label_color_state_1="#11cc55",
                                     label_font="Arial", label_size=16, label_font_state_1="Arial",
                                     label_size_state_1=18, label_italic=False))


def number(x, addr, *, writable):
    return dict(type="numeric", type_id=29 if writable else 30, class_name="CPartObject",
                x=x, y=30, width=142, height=44, device="BenchS7", address=addr, style_guard_sha256="b" * 64,
                style_anchors=[[x + 12, 34]],
                blob_properties=dict(font_family="Arial", font_size=16, font_color="#ff2244",
                                     interior_color="#123456", frame_color="#177ab3", draw_frame=True,
                                     draw_interior=True, input_enabled=writable, data_format="32-bit Float"))


class MixedPage:
    def __init__(self):
        self.reset()

    def reset(self):
        self.rows = [bit("bit_lamp", 10, "DBnBit-100002"), bit("bit_switch", 180, "M-110"),
                     number(360, "DBDn-10028", writable=True), number(540, "DBDn-10016", writable=False)]
        self.devices = {"BenchS7": {"driver": "s7"}}
        self.selections = []
        self.writes = []
        self.after_edit = None

    def session(self):
        return nullcontext()

    def canvas(self):
        return canvas_changes.identify(dict(
            project="BenchParts", window_no=11, window_name="BenchPage", count=len(self.rows),
            plc_devices=deepcopy(self.devices), widgets=deepcopy(self.rows)), "test-session")

    def select(self, page, target):
        self.index = page["widgets"].index(target)
        self.selections.append(self.index)

    def edit_selected(self, action, changes, target):
        self.writes.append(self.index)
        fields = self.rows[self.index]["blob_properties"]
        for key, val in changes["properties"]["外观"].items():
            fields[key] = val.lower() if "_color" in key else val
        if self.after_edit:
            self.after_edit()


class LocalLampPage(MixedPage):
    """A real template and the calibrated longer first-state color record."""
    def __init__(self):
        super().__init__()
        root = Path(__file__).resolve().parents[1] / "templates"
        original = next(root.glob("bit_lamp_*.bin")).read_bytes()
        marker = ebpro_canvas_reader._PART_CLASS
        start = original.index(marker) + len(marker)
        offset = _read_slots(original, "bit_lamp", start, len(original))[6].end + 25
        custom = original[:offset] + bytes.fromhex("012468ad") + original[offset + 2:]
        self.samples = {"default": original, "#2468AD": custom}
        self.color = "default"

    def canvas(self):
        raw = self.samples[self.color]
        page = ebpro_canvas_reader.parse_clipboard_objects(raw, fields=True)
        page.update(project="BenchParts", window_no=page["source_window"], mode="native")
        return canvas_changes.identify(page, "test-session", raw)

    def edit_selected(self, action, changes, target):
        self.writes.append(self.index)
        self.color = changes["properties"]["外观"]["picture_color"]
        if self.after_edit:
            self.after_edit()


class PartPlanTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.executor = EBProExecutor()
        self.executor.asset_inbox = Path(work.name)
        self.page = MixedPage()
        port = patch.object(ebpro_change_editor, "ChangeEditor", return_value=self.page)
        port.start()
        self.addCleanup(port.stop)

    def item(self, index, **fields):
        ref = self.page.canvas()["widgets"][index]["object_ref"]
        return dict(object_ref=ref, changes={"properties": {"Style": fields}})

    def single(self, index, **fields):
        return self.executor.plan_hmi_change("update_object", **self.item(index, **fields))

    def batch(self, *items):
        return self.executor.plan_batch_update(list(items))["plan_id"]

    def apply(self, key, **options):
        return self.executor.apply_batch_update(key, confirm=True, **options)

    def test_two_state_captions_are_independent_and_read_back(self):
        for i in (0, 1):
            with self.subTest(i=i):
                original = deepcopy(self.page.rows[i])
                plan = self.single(i, 状态0文字颜色="#22beff", 状态1字号=20, label_color_state_1="#fec248")
                fields = dict(label_color="#22BEFF", label_size_state_1=20, label_color_state_1="#FEC248")
                self.assertEqual(plan["changes"], {"properties": {"外观": fields}})
                result = self.executor.apply_hmi_change(plan["plan_id"])
                self.assertEqual(result["confirmed"], 1)
                self.assertEqual(result["readback"]["address"], original["address"])
                self.assertEqual(result["readback"]["mode"], original["mode"])
                original["blob_properties"].update(label_color="#22beff", label_size_state_1=20,
                                                   label_color_state_1="#fec248")
                self.assertEqual(self.page.rows[i], original)

    def test_numeric_input_and_display_keep_access_format_and_position(self):
        self.page.rows[3].update(device="Local HMI", address="LW-42")
        for i in (2, 3):
            with self.subTest(i=i):
                expected = deepcopy(self.page.rows[i])
                plan = self.single(i, 文字颜色="#00cd23", 字号=18, 字体="Arial")
                out = self.executor.apply_hmi_change(plan["plan_id"])
                expected["blob_properties"].update(font_color="#00cd23", font_size=18)
                self.assertEqual(out["readback"]["blob_properties"], expected["blob_properties"])
                self.assertEqual(self.page.rows[i], expected)

    def test_lamp_image_is_independent_of_an_inactive_caption(self):
        lamp = self.page.rows[0]
        lamp.update(label="", device="Local HMI", address="LB-6", style_anchors=[[10, 30], [10, 30]])
        props = lamp["blob_properties"]
        props.update(label_enabled=False, label_state_1="", picture_color="default")
        with self.assertRaises(ValueError):
            self.single(0, picture_color="#112233")
        props["picture_color_state_1"] = "#34aabb"
        with self.assertRaises(ValueError):
            self.single(0, picture_color="#112233", label_size=18)
        with self.assertRaises(ValueError):
            self.single(1, picture_color="#112233")
        original = deepcopy(lamp)
        key = self.batch(self.item(0, picture_color="#889922", 状态1图片颜色="default"))
        self.assertEqual(self.apply(key)["state"], "applied")
        self.assertEqual(props["picture_color"], "#889922")
        self.assertEqual(props["picture_color_state_1"], "default")
        self.assertEqual(self.apply(key, restore=True)["state"], "restored")
        self.assertEqual(lamp, original)

    def test_verified_style_selection_is_used_only_for_a_part_style(self):
        with patch.object(self.page, "select_style", create=True, side_effect=self.page.select) as select:
            key = self.batch(self.item(1, label_color="#045ACD"))
            self.assertEqual(self.apply(key)["state"], "applied")
            select.assert_called_once()
            change = self.item(1)
            change["changes"] = {"description": "TempPV"}
            plan = self.executor.plan_hmi_change("update_object", **change)
            with patch.object(self.page, "edit_selected", side_effect=RuntimeError("blocked")):
                with self.assertRaises(ChangeConflict):
                    self.executor.apply_hmi_change(plan["plan_id"])
            select.assert_called_once()
            self.assertEqual(self.page.selections, [1, 1])

    def test_bad_requests_and_unreadable_originals_fail_before_modal(self):
        for i, fields in ((0, dict(label_color="#fff")), (0, dict(label_size=True)),
                          (1, dict(label_font_state_1="  ")), (1, dict(label_size_state_1=37)),
                          (1, dict(label_state_1="TempPV")), (1, dict(label_color=None)),
                          (2, dict(input_enabled=True)), (2, dict(font_size="16")),
                          (2, dict(font_color="default")), (0, dict(label_color="default")),
                          (3, dict(frame_color="#33AA00")), (3, dict(interior_color="#22BB11")),
                          (2, dict(font_size=16, 字号=14)), (2, dict(label_color="#123456")),
                          (3, dict(font_color=123)), (3, dict(font_family="A"*32))):
            with self.subTest(i=i, fields=fields), self.assertRaises(ValueError):
                self.single(i, **fields)
        for i, changes, key in ((0, dict(label_color="#111111"), "device"),
                                (1, dict(label_color="#222222"), "mode"),
                                (2, dict(font_size=18), "address")):
            with self.subTest(i=i, key=key), patch.dict(self.page.rows[i], {key: None}), self.assertRaises(ValueError):
                self.single(i, **changes)
        for i, changes, missing in ((0, dict(label_size=12), dict(label_enabled=False)),
                                    (0, dict(label_color_state_1="#001122"), dict(label_state_1="")),
                                    (1, dict(label_color="#002233"), dict(label_color="invalid")),
                                    (2, dict(font_color="#223344"), dict(input_enabled=1)),
                                    (2, dict(frame_color="#223344"), dict(draw_frame=False)),
                                    (3, dict(interior_color="#223344"), dict(draw_interior=False)),
                                    (3, dict(font_size=18), dict(data_format=None))):
            with self.subTest(i=i, missing=missing), patch.dict(self.page.rows[i]["blob_properties"], missing):
                with self.assertRaises(ValueError):
                    self.single(i, **changes)
        self.assertFalse(self.page.selections)
        self.assertFalse(self.executor._change_plans)

    def test_unrelated_native_tabs_keep_their_original_route(self):
        row = self.page.rows[2]
        legacy = {"properties": {"格式": {"1952": "16-bit Signed"}}}
        self.assertIs(part_changes.normalize(legacy, row), legacy)
        item = self.item(2, font_color="#123456")
        item["changes"]["properties"].update(legacy["properties"])
        with self.assertRaisesRegex(ValueError, "单独"):
            self.executor.plan_hmi_change("update_object", **item)
        item["changes"] = legacy
        plan = self.executor.plan_hmi_change("update_object", **item)
        self.assertEqual(plan["changes"], legacy)
        with self.assertRaises(ValueError):
            self.batch(item)
        self.assertFalse(self.page.selections)

    def test_unsupported_font_and_glyphs_rejected_before_selection(self):
        with patch.object(part_changes, "_missing_font_glyphs", return_value=("R",)):
            for i, fields in ((0, dict(label_font="Arial")), (1, dict(label_font_state_1="Arial")),
                              (2, dict(font_family="Arial"))):
                with self.subTest(i=i), self.assertRaisesRegex(ValueError, "字体"):
                    self.single(i, **fields)
        self.assertFalse(self.page.selections)

    def test_unverified_archive_rejected_even_with_readable_original_color(self):
        row = self.page.rows[1]
        for guard in (None, False, "a" * 63, "g" * 64, "a" * 65):
            with self.subTest(guard=guard), patch.dict(row, {"style_guard_sha256": guard}):
                if guard is None:
                    del row["style_guard_sha256"]
                with self.assertRaisesRegex(ValueError, "修改后的地址"):
                    self.single(1, label_color="#001122")
                with self.assertRaisesRegex(ValueError, "修改后的地址"):
                    self.batch(self.item(2, font_size=18), self.item(1, label_color="#001122"))
        self.assertFalse(self.page.selections)
        self.assertFalse(self.executor._change_plans)

    def test_local_lamp_change_keeps_public_selection_identity_and_verifies_variable_record(self):
        lamp = LocalLampPage()
        with patch.object(ebpro_change_editor, "ChangeEditor", return_value=lamp):
            page = lamp.canvas()
            self.assertTrue(page["verified_objects"])
            plan = self.executor.plan_hmi_change("update_object", object_ref=page["widgets"][0]["object_ref"],
                                                 changes={"properties": {"外观": {"picture_color": "#2468AD"}}})
            self.assertEqual(self.executor.apply_hmi_change(plan["plan_id"])["state"], "applied")
            custom = lamp.canvas()
            self.assertFalse(custom["verified_objects"])
            self.assertIsNone(custom["widgets"][0]["object_ref"]["layer"])
            key = self.batch(dict(object_ref=custom["widgets"][0]["object_ref"],
                                  changes={"properties": {"外观": {"picture_color": "default"}}}))

            def interrupted():
                raise RuntimeError("lost receipt")

            lamp.after_edit = interrupted
            self.assertEqual(self.apply(key)["state"], "needs_review")
            lamp.after_edit = None
            self.assertEqual(self.apply(key, resume=True)["state"], "applied")
            self.assertEqual(lamp.canvas(), page)
            self.assertEqual(self.apply(key, restore=True)["state"], "restored")
            self.assertEqual(lamp.canvas(), custom)
            self.assertEqual(lamp.writes, [0, 0, 0])

    def test_external_lamp_color_uses_private_page_proof_for_single_and_batch(self):
        from tests.test_external_plc_blob import expected_archive
        for driver, code, addr, expected in (("690000", 3, "21", "M-21"),
                                             ("500200", 10, "22", "HM-22"),
                                             ("150100", 0xC1, "RunFlag", "RunFlag")):
            lamp = LocalLampPage()
            lamp.samples = {name: expected_archive(raw, addr, source_code=code, driver=bytes.fromhex(driver))
                            for name, raw in lamp.samples.items()}
            with self.subTest(driver=driver), patch.object(ebpro_change_editor, "ChangeEditor", return_value=lamp):
                page = lamp.canvas()
                ref = page["widgets"][0]["object_ref"]
                patch_color = {"properties": {"外观": {"picture_color": "#2468AD"}}}
                plan = self.executor.plan_hmi_change("update_object", object_ref=ref, changes=patch_color)
                result = self.executor.apply_hmi_change(plan["plan_id"])
                self.assertEqual(result["readback"]["address"], expected)
                custom = lamp.canvas()
                key = self.batch(dict(object_ref=custom["widgets"][0]["object_ref"],
                                      changes={"properties": {"外观": {"picture_color": "default"}}}))
                self.assertEqual(self.apply(key)["state"], "applied")
                self.assertEqual(lamp.canvas(), page)
                self.assertEqual(self.apply(key, restore=True)["state"], "restored")
                self.assertEqual(lamp.canvas(), custom)

    def test_public_verified_flag_alone_cannot_replace_local_record_evidence(self):
        lamp = LocalLampPage()
        incomplete = dict(lamp.canvas())
        self.assertTrue(incomplete["verified_objects"])
        item = dict(object_ref=incomplete["widgets"][0]["object_ref"],
                    changes={"properties": {"外观": {"picture_color": "#2468AD"}}})
        with patch.object(self.page, "canvas", return_value=incomplete):
            with self.assertRaises(ChangeConflict):
                self.executor.plan_hmi_change("update_object", **item)
            with self.assertRaises(ChangeConflict):
                self.batch(item)
        self.assertFalse(self.page.selections)

    def test_single_plan_rechecks_device_table_before_selection(self):
        plan = self.single(1, label_color="#00ffaa")
        self.page.devices.clear()
        with self.assertRaises(ChangeConflict):
            self.executor.apply_hmi_change(plan["plan_id"])
        self.assertFalse(self.page.selections)

    def test_any_unrequested_edit_requires_review_on_mixed_page(self):
        for i, change in ((0, lambda row: row.update(label="TempPV")),
                          (0, lambda row: row.pop("style_guard_sha256")),
                          (0, lambda row: row["blob_properties"].update(label_state_1="SpeedSP")),
                          (1, lambda row: row.update(mode="复归型")),
                          (1, lambda row: row.update(address="M-119")),
                          (1, lambda row: row["blob_properties"].update(label_color_state_1="#722222")),
                          (2, lambda row: row["blob_properties"].update(input_enabled=1)),
                          (2, lambda row: row["blob_properties"].update(data_format="32-bit Signed")),
                          (2, lambda row: row["blob_properties"].pop("font_color")),
                          (2, lambda row: row["blob_properties"].update(frame_color="#22cc33")),
                          (3, lambda row: row.update(width=150)),
                          (3, lambda row: self.page.rows[0].update(device="BenchOther")),
                          (3, lambda row: self.page.devices.clear())):
            with self.subTest(i=i):
                self.page.reset()
                fields = {"label_color" if i < 2 else "font_color": "#004455"}
                plan = self.single(i, **fields)
                self.page.after_edit = lambda: change(self.page.rows[i])
                with self.assertRaises(ChangeConflict) as caught:
                    self.executor.apply_hmi_change(plan["plan_id"])
                self.assertEqual(caught.exception.details["state"], "needs_review")
                self.assertEqual(caught.exception.details["confirmed"], 0)

    def test_mixed_batch_recovery_preserves_both_states_and_originals(self):
        original = deepcopy(self.page.rows)
        key = self.batch(self.item(0, label_color_state_1="#143AD4"),
                         self.item(1, label_font="Arial", label_size_state_1=20),
                         self.item(2, font_size=18, font_color="#0123AB"),
                         self.item(3, font_color="#445566"))
        self.assertEqual(self.apply(key, limit=1)["state"], "paused")
        self.assertEqual(self.apply(key, resume=True)["confirmed"], 4)
        self.assertEqual(self.apply(key, restore=True)["state"], "restored")
        self.assertEqual(self.page.rows, original)
        self.assertEqual(self.page.writes, [0, 1, 2, 3, 3, 2, 1, 0])

    def test_pending_numeric_cannot_be_acknowledged_after_resize(self):
        key = self.batch(self.item(2, font_size=20), self.item(1, label_color="#112233"))
        self.page.after_edit = lambda: self.page.rows[2].update(width=159)
        self.assertEqual(self.apply(key)["state"], "needs_review")
        self.page.after_edit = None
        self.assertEqual(self.apply(key, resume=True)["state"], "needs_review")
        self.assertEqual(self.page.writes, [2])

    def test_pending_edit_cannot_ignore_a_protected_change(self):
        row = self.page.rows[1]
        row["style_guard_sha256"] = "9" * 64
        key = self.batch(self.item(1, label_color="#AABBCC"), self.item(2, font_size=18))
        self.page.after_edit = lambda: row.update(style_guard_sha256="7" * 64)
        self.assertEqual(self.apply(key)["state"], "needs_review")
        self.page.after_edit = None
        self.assertEqual(self.apply(key, resume=True)["state"], "needs_review")
        self.assertEqual(self.page.writes, [1])

    def test_missing_or_invalid_anchor_evidence_rejected_before_selection(self):
        row = self.page.rows[1]
        for points in (None, [[190, 32]], [[190, 32], [True, 36]], [[190, 32], [180, 78]]):
            with self.subTest(points=points), patch.dict(row, style_anchors=points):
                with self.assertRaisesRegex(ValueError, "锚点"):
                    self.single(1, label_size=20)
        self.assertFalse(self.page.selections)

    def test_single_rejects_anchor_drift_and_no_op_fonts_never_grant_movement(self):
        for i, fields, state, shift in (
            (0, dict(label_color="#3366FF"), 1, 1),
            (1, dict(label_size=16, label_color="#3366FF"), 0, 1),
            (1, dict(label_font="Arial", label_size_state_1=20), 0, 1),
            (1, dict(label_size=20), 1, 1),
            (2, dict(font_size=16, font_color="#3366FF"), 0, 1),
            (2, dict(font_size=22), 0, 150),
        ):
            with self.subTest(index=i, fields=fields, state=state):
                self.page.reset()
                key = self.single(i, **fields)["plan_id"]

                def move():
                    self.page.rows[i]["style_anchors"][state][0] += shift

                self.page.after_edit = move
                with self.assertRaisesRegex(ChangeConflict, "锚点"):
                    self.executor.apply_hmi_change(key)

    def test_visible_font_changes_allow_only_independent_recenter_and_exact_restore(self):
        before = deepcopy(self.page.rows)
        key = self.batch(self.item(1, label_size_state_1=22), self.item(2, font_size=22))

        def recenter():
            row = self.page.rows[self.page.index]
            row["style_anchors"][-1][0] += 3

        self.page.after_edit = recenter
        self.assertEqual(self.apply(key)["state"], "applied")
        self.assertEqual(self.page.rows[1]["style_anchors"], [[190, 32], [197, 34]])
        self.assertEqual(self.page.rows[2]["style_anchors"], [[375, 34]])

        def restore():
            i = self.page.index
            self.page.rows[i]["style_anchors"] = deepcopy(before[i]["style_anchors"])

        self.page.after_edit = restore
        self.assertEqual(self.apply(key, restore=True)["state"], "restored")
        self.assertEqual(self.page.rows, before)

    def test_interrupted_style_never_accepts_unrequested_anchor_movement(self):
        for fields in (dict(label_color="#003366"), dict(label_size=16, label_color="#003366"),
                       dict(label_size_state_1=22)):
            with self.subTest(fields=fields):
                self.page.reset()
                key = self.batch(self.item(1, **fields), self.item(2, font_size=22))
                point = self.page.rows[1]["style_anchors"][0]

                def interrupt():
                    point[1] += 1
                    raise RuntimeError("lost receipt")

                self.page.after_edit = interrupt
                self.assertEqual(self.apply(key)["state"], "needs_review")
                self.page.after_edit = None
                self.assertEqual(self.apply(key, resume=True)["state"], "needs_review")
                self.assertEqual(self.page.writes, [1])
                point[1] -= 1
                self.assertEqual(self.apply(key, resume=True)["state"], "applied")
                self.assertEqual(self.page.writes, [1, 2])

    def test_recovering_a_restore_requires_original_numeric_anchor(self):
        key = self.batch(self.item(2, font_size=22))
        point = self.page.rows[2]["style_anchors"][0]
        original = list(point)

        def recenter():
            point[1] += 2

        self.page.after_edit = recenter
        self.assertEqual(self.apply(key)["state"], "applied")
        self.assertEqual(self.apply(key, restore=True)["state"], "needs_review")
        self.page.after_edit = None
        self.assertEqual(self.apply(key, restore=True, resume=True)["state"], "needs_review")
        self.assertEqual(self.page.writes, [2, 2])
        point[:] = original
        self.assertEqual(self.apply(key, restore=True, resume=True)["state"], "restored")
        self.assertEqual(self.page.writes, [2, 2])

    def test_lost_receipt_confirms_only_matching_plc_state(self):
        def interrupt():
            raise RuntimeError("lost receipt")

        key = self.batch(self.item(1, label_color_state_1="#ABCDEF"), self.item(2, font_size=20))
        self.page.after_edit = interrupt
        self.assertEqual(self.apply(key)["state"], "needs_review")
        self.page.after_edit = None
        with patch.dict(self.page.rows[1], {"mode": "复归型"}):
            self.assertEqual(self.apply(key, resume=True)["state"], "needs_review")
        self.assertEqual(self.apply(key, resume=True)["state"], "applied")
        self.assertEqual(self.page.writes, [1, 2])
