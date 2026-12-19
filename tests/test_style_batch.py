"""Batch lifecycle tests with a real change journal and a simulated editor."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from copy import deepcopy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from core import canvas_changes as changes, ebpro_change_editor as editor, style_batch as batch
from core.ebpro_executor import EBProExecutor


class Page:
    def __init__(self):
        self.project = "BenchStyle"
        self.scope = "bench-session"
        self.number = 10
        self.name = "BenchPage"
        self.rows = [
            dict(type="text", type_id=21, class_name="CPartObject", label="RunFlag", x=x, y=32,
                 width=90, height=24, blob_properties=dict(color="#1122aa", font="Arial", annotation=False,
                                                           font_size=16, alignment="左对齐"))
            for x in (10, 220, 430)
        ]
        self.rows.append(dict(type="bit_lamp", type_id=23, class_name="CPartObject",
                              x=10, y=200, width=48, height=48, address="LB-8"))
        self.selections = []
        self.writes = []
        self.reads = 0
        self.before = self.after = None

    def session(self):
        return nullcontext()

    def canvas(self):
        self.reads += 1
        return changes.identify(dict(project=self.project, window_no=self.number, window_name=self.name, count=len(self.rows),
                                     widgets=deepcopy(self.rows)), self.scope)

    def select(self, page, target):
        self.index = page["widgets"].index(target)
        self.selections.append((self.index, target["object_ref"]["snapshot"]))

    def edit_selected(self, action, fields, target):
        if self.before:
            self.before()
        row = self.rows[self.index]
        style, = fields["properties"].values()
        row["blob_properties"].update({k: (v.lower() if k.endswith("color") and row["type"] != "text" else v)
                                       for k, v in style.items()})
        if "font_size" in style:
            row.update(width=90 + style["font_size"] - 16, height=24 + style["font_size"] - 16)
        if "italic" in style:
            row.update(width=95 if style["italic"] else 90)
        self.writes.append(self.index)
        if self.after:
            self.after()


class BatchTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.inbox = Path(folder.name)
        self.page = Page()
        port = patch.object(editor, "ChangeEditor", return_value=self.page)
        port.start()
        self.addCleanup(port.stop)
        self.restart()

    def restart(self):
        self.executor = EBProExecutor()
        self.executor.asset_inbox = self.inbox

    def items(self, *indices):
        page = self.page.canvas()
        return [dict(object_ref=page["widgets"][i]["object_ref"],
                     changes={"properties": {"Label": {"Color": "#336699"}}}) for i in indices]

    def plan(self, *indices):
        return self.executor.plan_batch_update(self.items(*indices))["plan_id"]

    def apply(self, key, **params):
        return self.executor.apply_batch_update(key, confirm=True, **params)

    def test_confirmation_cancel_and_stale_request(self):
        key = self.plan(1, 0)
        with self.assertRaises(ValueError):
            self.executor.apply_batch_update(key)
        for options in ({"cancel": True}, {"resume": True}, {"restore": True}, {"limit": True},
                        {"limit": 0}, {"limit": 101}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.apply(key, **options)
        cancelled = self.executor.apply_batch_update(key, cancel=True)
        self.assertEqual(cancelled["state"], "cancelled")
        with self.assertRaises(changes.ChangeConflict):
            self.apply(key, resume=True)
        old = self.items(0, 1)
        self.page.rows[2]["label"] = "TempPV"
        with self.assertRaises(changes.ChangeConflict):
            self.executor.plan_batch_update(old)
        self.assertFalse(self.page.selections)

    def test_invalid_late_item_never_starts_writing(self):
        for bad in ({"label": "AlarmBit"}, {"properties": {"安全": {"address": "LB-9"}}},
                    {"properties": {"文字/批注": {"内容": "RunFlag", "颜色": "#112233"}}}):
            req = self.items(0, 1)
            req[1]["changes"] = bad
            with self.assertRaises(ValueError):
                self.executor.plan_batch_update(req)
        for indices in ((1, 1), (0, 3), ()):
            with self.assertRaises(ValueError):
                self.plan(*indices)
        del self.page.rows[1]["blob_properties"]["color"]
        with self.assertRaises(changes.ChangeConflict):
            self.plan(0, 1)
        self.assertFalse(self.page.selections)
        self.assertFalse(list(self.inbox.rglob("*.json")))

    def test_italic_and_drawing_colors_apply_and_restore_in_order(self):
        self.page.rows[0]["blob_properties"].update(italic=False, underline=False)
        self.page.rows[1] = dict(type="rectangle", type_id=4, class_name="CDrawObject", x=220, y=32, width=90,
                                 height=24, blob_properties=dict(filled=True, border_color="#627384",
                                                                fill_color="#abcdef", border_width=2))
        self.page.rows[2] = dict(type="line", type_id=2, class_name="CDrawObject", x=430, y=32, width=90,
                                 height=1, blob_properties=dict(line_color="#aabbcc", line_width=1))
        original = deepcopy(self.page.rows)
        req = self.items(0, 1, 2)
        req[0]["changes"] = {"properties": {"标签": {"斜体": True, "下划线": True}}}
        req[1]["changes"] = {"properties": {"Shape": {"填充色": "#224455", "border_color": "#114477"}}}
        req[2]["changes"] = {"properties": {"形状": {"line_color": "#1133ee"}}}
        key = self.executor.plan_batch_update(req)["plan_id"]
        self.assertEqual(self.apply(key)["state"], "applied")
        self.assertEqual(self.page.rows[0]["width"], 95)
        self.assertTrue(self.page.rows[0]["blob_properties"]["underline"])
        self.assertEqual(self.page.rows[2]["blob_properties"]["line_color"], "#1133ee")
        self.assertEqual(self.apply(key, restore=True)["state"], "restored")
        self.assertEqual(self.page.rows, original)
        self.assertEqual(self.page.writes, [0, 1, 2, 2, 1, 0])
        self.page.rows[1]["blob_properties"]["filled"] = False
        req[1]["object_ref"] = self.page.canvas()["widgets"][1]["object_ref"]
        with self.assertRaisesRegex(ValueError, "填充"):
            self.executor.plan_batch_update([req[1]])

    def test_hollow_frame_preflight_checks_the_click_instead_of_the_interior(self):
        self.page.rows[1] = dict(type="rectangle", type_id=4, class_name="CDrawObject",
                                 x=5, y=22, width=100, height=44,
                                 blob_properties=dict(filled=False, border_color="#112233"))

        def plan():
            req = self.items(1)
            req[0]["changes"] = {"properties": {"形状": {"border_color": "#ABCDE0"}}}
            return self.executor.plan_batch_update(req)

        self.assertEqual(changes.selection_point(self.page.rows[1]), (55, 22))
        self.assertEqual(plan()["state"], "planned")
        self.page.rows[1]["blob_properties"]["filled"] = True
        with self.assertRaisesRegex(changes.ChangeConflict, "中心"):
            plan()
        self.page.rows[1]["blob_properties"]["filled"] = False
        self.page.rows[0]["y"] = 12
        with self.assertRaisesRegex(changes.ChangeConflict, "上边框"):
            plan()
        self.assertFalse(self.page.selections)

    def test_italic_restore_rejects_wrong_original_size(self):
        self.page.rows[0]["blob_properties"]["italic"] = False
        req = self.items(0)
        req[0]["changes"] = {"properties": {"文字/批注": {"italic": True}}}
        key = self.executor.plan_batch_update(req)["plan_id"]
        self.assertEqual(self.apply(key)["state"], "applied")
        self.page.after = lambda: self.page.rows[0].update(width=98)
        self.assertEqual(self.apply(key, restore=True)["state"], "needs_review")
        self.assertEqual(self.apply(key, restore=True, resume=True)["state"], "needs_review")
        self.assertEqual(self.page.writes, [0, 0])

    def test_missing_readback_cannot_advance_or_retry_until_proven(self):
        key = self.plan(0, 1)
        self.page.after = lambda: self.page.rows[0]["blob_properties"].pop("color")
        self.assertEqual(self.apply(key)["state"], "needs_review")
        self.page.after = None
        self.assertEqual(self.apply(key, resume=True)["state"], "needs_review")
        self.assertEqual(self.page.writes, [0])
        self.page.rows[0]["blob_properties"]["color"] = "#336699"
        self.assertEqual(self.apply(key, resume=True)["state"], "applied")
        self.assertEqual(self.page.writes, [0, 1])

    def test_pending_without_style_change_still_checks_siblings(self):
        key = self.plan(1, 2)

        def fail():
            raise RuntimeError("modal")

        self.page.before = fail
        self.assertEqual(self.apply(key)["state"], "needs_review")
        self.page.before = None
        self.page.rows[0]["blob_properties"]["color"] = "#667788"
        self.assertEqual(self.apply(key, resume=True)["state"], "needs_review")
        self.assertFalse(self.page.writes)

    def test_each_item_gets_fresh_reference_without_extra_planning_reads(self):
        req = self.items(1, 0, 2)
        req[1]["changes"] = {"properties": {"文字/批注": {"尺寸": 18}}}
        req[2]["changes"] = {"properties": {"标签": {"颜色": "#1122AA"}}}
        original = deepcopy(self.page.rows)
        self.page.reads = 0
        plan = self.executor.plan_batch_update(req)
        self.assertEqual(self.page.reads, 1)
        plan["items"][0]["after"]["color"] = "#000000"
        result = self.apply(plan["plan_id"])
        self.assertEqual((result["state"], result["confirmed"]), ("applied", 3))
        self.assertEqual(result["items"][2]["state"], "unchanged")
        self.assertEqual(self.page.writes, [1, 0])
        self.assertNotEqual(self.page.selections[0][1], self.page.selections[1][1])
        self.assertEqual(self.page.reads, 6)
        self.assertEqual(self.page.rows[1]["blob_properties"]["color"], "#336699")
        self.assertEqual(self.page.rows[0]["width"], 92)
        self.assertFalse(self.executor._change_plans)
        with self.assertRaises(changes.ChangeConflict):
            self.apply(plan["plan_id"])
        result = self.apply(plan["plan_id"], restore=True)
        self.assertEqual((result["state"], result["confirmed"]), ("restored", 0))
        self.assertEqual(self.page.writes, [1, 0, 0, 1])
        original[1]["blob_properties"]["color"] = "#1122AA"
        self.assertEqual(self.page.rows, original)

    def test_chunk_resume_and_reverse_prefix_after_restart(self):
        key = self.plan(2, 1, 0)
        partial = self.apply(key, limit=1)
        self.assertEqual((partial["state"], partial["confirmed"]), ("paused", 1))
        self.restart()
        self.assertEqual(self.executor.get_batch_update_status(key), partial)
        with self.assertRaises(changes.ChangeConflict):
            self.apply(key)
        self.assertEqual(self.apply(key, resume=True, limit=1)["confirmed"], 2)
        restored = self.apply(key, restore=True, limit=1)
        self.assertEqual((restored["state"], restored["restored"]), ("paused", 1))
        with self.assertRaises(changes.ChangeConflict):
            self.apply(key, resume=True)
        last = self.apply(key, resume=True, restore=True)
        self.assertEqual((last["state"], last["restored"], last["confirmed"]), ("restored", 2, 0))
        self.assertEqual(self.page.writes, [2, 1, 1, 2])

    def test_interruption_before_write_keeps_verified_prefix(self):
        key = self.plan(0, 1, 2)

        def fail():
            if self.page.index == 1:
                raise RuntimeError("dialog blocked")

        self.page.before = fail
        failed = self.apply(key)
        self.assertEqual((failed["state"], failed["confirmed"]), ("needs_review", 1))
        self.assertEqual(self.page.writes, [0])
        self.page.before = None
        self.assertEqual(self.apply(key, resume=True)["state"], "applied")
        self.assertEqual(self.page.writes, [0, 1, 2])

    def test_commit_then_lost_receipt_does_not_replay(self):
        key = self.plan(0, 1)

        def fail():
            raise RuntimeError("readback interrupted")

        self.page.after = fail
        failed = self.apply(key)
        self.assertEqual((failed["state"], failed["confirmed"]), ("needs_review", 0))
        self.assertEqual(self.page.writes, [0])
        self.page.after = None
        self.restart()
        self.assertEqual(self.apply(key, resume=True)["state"], "applied")
        self.assertEqual(self.page.writes, [0, 1])

    def test_process_exit_between_write_and_confirmation_recovers_reverse(self):
        class Interrupted(BaseException):
            pass

        key = self.plan(1, 2)

        def exit_editor():
            raise Interrupted

        self.page.after = exit_editor
        with self.assertRaises(Interrupted):
            self.apply(key)
        self.restart()
        self.assertEqual(self.executor.get_batch_update_status(key)["state"], "needs_review")
        with self.assertRaises(Interrupted):
            self.apply(key, restore=True)
        self.page.after = None
        result = self.apply(key, restore=True, resume=True)
        self.assertEqual(result["state"], "restored")
        self.assertEqual(self.page.writes, [1, 1])

    def test_uncertain_item_and_sibling_drift_block_both_directions(self):
        key = self.plan(0, 1, 2)

        def disturb():
            self.page.rows[3]["address"] = "LB-12"

        self.page.after = disturb
        self.assertEqual(self.apply(key)["state"], "needs_review")
        self.page.after = None
        for field, value in (("address", "LB-12"), ("label", "AlarmBit"), ("x", 12)):
            previous = deepcopy(self.page.rows)
            self.page.rows[3]["address"] = "LB-8"
            self.page.rows[3 if field == "address" else 0][field] = value
            self.assertEqual(self.apply(key, resume=True)["state"], "needs_review")
            self.assertEqual(self.apply(key, restore=True)["state"], "needs_review")
            self.page.rows = previous
        self.assertEqual(self.page.writes, [0])

    def test_paused_wrong_project_page_or_unselected_instance_never_writes(self):
        key = self.plan(0, 1)
        self.apply(key, limit=1)
        for k, v in (("number", 11), ("scope", "new-session"), ("project", "BenchOther")):
            with patch.object(self.page, k, v):
                self.assertEqual(self.apply(key, resume=True)["state"], "stopped")
        self.assertEqual(self.page.writes, [0])
        self.page.scope = "new-session"
        self.executor._selected_instance = {"hwnd": 1, "pid": 2}
        with patch.object(self.page, "name", "OtherPage"):
            self.assertEqual(self.apply(key, resume=True)["state"], "stopped")
        self.assertEqual(self.page.writes, [0])
        self.assertEqual(self.apply(key, resume=True)["state"], "applied")
        self.assertEqual(self.page.writes, [0, 1])

    def test_pending_target_cannot_become_a_hidden_annotation(self):
        from core import ebpro_canvas_reader, static_text_blob
        raw = next((Path(__file__).resolve().parents[1] / "templates").glob("text_*.bin")).read_bytes()

        def text_row(color, annotation):
            data = static_text_blob.patch_properties(raw, raw, dict(
                label="RunFlag", blob_properties=dict(color=color, annotation=annotation)))
            row, = ebpro_canvas_reader.parse_clipboard_objects(data, fields=True)["widgets"]
            self.assertIs(row["blob_properties"]["annotation"], annotation)
            return row

        self.page.rows[0] = text_row("#1122AA", False)
        self.page.rows[1]["x"] = 640
        key = self.plan(0, 1)
        def lost_receipt():
            self.page.rows[0] = text_row("#336699", True)
            raise RuntimeError("lost receipt")
        self.page.after = lost_receipt
        self.assertEqual(self.apply(key)["state"], "needs_review")
        self.page.after = None
        self.assertEqual(self.apply(key, resume=True)["state"], "needs_review")
        with self.assertRaisesRegex(changes.ChangeConflict, "批注"):
            self.plan(0)
        self.assertEqual(self.page.writes, [0])

    def test_status_while_editor_lock_is_held_and_writer_exclusion(self):
        key = self.plan(0, 1)
        entered, release = Event(), Event()

        def hold():
            entered.set()
            if not release.wait(5):
                raise RuntimeError("timeout")

        self.page.before = hold
        with ThreadPoolExecutor(2) as pool:
            task = pool.submit(self.apply, key)
            try:
                self.assertTrue(entered.wait(5))
                self.assertTrue(self.executor.is_busy)
                info = pool.submit(self.executor.get_batch_update_status, key).result(2)
                self.assertEqual(info["state"], "running")
                second = EBProExecutor()
                second.asset_inbox = self.inbox
                with self.assertRaises(changes.ChangeConflict):
                    second.apply_batch_update(key, confirm=True)
            finally:
                release.set()
            self.assertEqual(task.result(5)["state"], "applied")

    def test_checkpoint_is_bound_to_id_and_contains_no_original_content(self):
        key, other = self.plan(0), self.plan(1)
        path = batch._path(self.executor, key)
        sealed = path.read_bytes()
        for source in (sealed, json.dumps(batch._load(self.executor, key)).encode()):
            for token in (b"RunFlag", b"LB-8", b"BenchStyle", b"bench-session"):
                self.assertNotIn(token, source)
        path.write_bytes(batch._path(self.executor, other).read_bytes())
        with self.assertRaises(changes.ChangeConflict):
            self.apply(key)
        path.write_bytes(sealed[:-3])
        with self.assertRaises(changes.ChangeConflict):
            self.apply(key)
        self.assertFalse(self.page.writes)

    def test_checkpoint_failure_after_commit_does_not_duplicate_edit(self):
        key = self.plan(0, 1)
        publish = batch._store

        def interrupted(*args):
            if self.page.writes:
                raise OSError("storage unavailable")
            return publish(*args)

        with patch.object(batch, "_store", interrupted):
            result = self.apply(key)
            self.assertEqual(result["state"], "needs_review")
            self.assertFalse(result["checkpoint_saved"])
        self.assertEqual(self.page.writes, [0])
        self.assertEqual(self.executor.get_batch_update_status(key)["state"], "needs_review")
        self.assertEqual(self.apply(key, resume=True)["state"], "applied")
        self.assertEqual(self.page.writes, [0, 1])

    def test_crash_after_last_reverse_receipt_can_be_finalized(self):
        key = self.plan(0)
        self.apply(key)
        publish = batch._store

        def interrupt_completion(executor, data, create):
            if data["state"] == "restored":
                raise KeyboardInterrupt
            return publish(executor, data, create)

        with patch.object(batch, "_store", interrupt_completion), self.assertRaises(KeyboardInterrupt):
            self.apply(key, restore=True)
        progress = self.executor.get_batch_update_status(key)
        self.assertEqual((progress["state"], progress["next_index"]), ("paused", None))
        self.assertEqual(self.apply(key, restore=True, resume=True)["state"], "restored")
        self.assertEqual(self.page.writes, [0, 0])

    def test_expiry_only_prunes_authenticated_style_files(self):
        key = self.plan(1)
        path = batch._path(self.executor, key)
        other = path.with_name("layout-Demo.json")
        other.write_text("{}", encoding="utf8")
        os.utime(path, (1, 1))
        os.utime(other, (1, 1))
        self.plan(2)
        self.assertFalse(path.exists())
        self.assertTrue(other.is_file())
