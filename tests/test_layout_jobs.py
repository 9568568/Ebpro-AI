"""Background jobs exercise only in-memory counters, no editor or network."""
from contextvars import ContextVar
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from server.layout_jobs import LayoutJobs


def complete(progress):
    progress(4, 4)
    return {"ok": True, "count": 4}


class LayoutJobTests(TestCase):
    def setUp(self):
        self.jobs = LayoutJobs()
        self.started, self.release = Event(), Event()
        self.addCleanup(self.cleanup_jobs)

    def cleanup_jobs(self):
        self.jobs.close()
        self.release.set()
        self.assertTrue(self.jobs.wait(5))

    def run_blocked(self, progress):
        progress(0, 4)
        progress(1, 4)
        self.started.set()
        self.release.wait(5)
        progress(2, 4)
        return complete(progress)

    def test_poll_during_write_same_job_and_lost_reply(self):
        selected = ContextVar("selected", default=None)
        seen = []

        def generate(progress):
            result = self.run_blocked(progress)
            seen.append(selected.get())
            return result

        token = selected.set("Demo10")
        try:
            job = self.jobs.submit("first", 10, 4, generate)
        finally:
            selected.reset(token)
        self.assertTrue(self.started.wait(3))
        status = self.jobs.get(task_id=job["task_id"])
        self.assertEqual(status["state"], "running")
        self.assertEqual(status["next_action"], "poll")
        self.assertEqual((status["confirmed_count"], status["remaining_count"]), (1, 3))
        self.assertEqual(self.jobs.get(layout_id="first")["task_id"], job["task_id"])
        repeated = Mock()
        self.assertEqual(self.jobs.submit("first", 10, 4, repeated)["task_id"], job["task_id"])
        with self.assertRaises(RuntimeError):
            self.jobs.submit("second", 11, 4, repeated)
        self.assertFalse(self.jobs.wait(0))
        self.release.set()
        self.assertTrue(self.jobs.wait(3))
        final = self.jobs.submit("first", 10, 4, repeated)
        self.assertEqual(final["task_id"], job["task_id"])
        self.assertEqual(final["state"], "completed")
        self.assertEqual((final["next_action"], final["remaining_count"], final["eta_seconds"]), ("audit", 0, 0))
        self.assertEqual(seen, ["Demo10"])
        repeated.assert_not_called()

    def test_cooperative_stop_only_takes_effect_at_next_confirmed_prefix(self):
        job = self.jobs.submit("first", 10, 4, self.run_blocked)
        self.assertTrue(self.started.wait(3))
        stopping = self.jobs.stop(layout_id="first")
        self.assertEqual(stopping["state"], "stopping")
        self.assertEqual(stopping["confirmed_count"], 1)
        self.assertEqual(self.jobs.submit("first", 10, 4, complete)["state"], "stopping")
        self.release.set()
        self.assertTrue(self.jobs.wait(3))
        old = self.jobs.get(task_id=job["task_id"])
        self.assertEqual((old["state"], old["confirmed_count"], old["next_action"]), ("stopped", 2, "check_progress"))
        self.assertNotIn("result", old)

        self.started.clear()
        self.release.clear()
        self.assertEqual(self.jobs.submit("first", 10, 4, complete, resume=True), old)
        self.jobs.reviewed(job["task_id"], "resume")
        resumed = self.jobs.submit("first", 10, 4, self.run_blocked, resume=True)
        self.assertNotEqual(resumed["task_id"], job["task_id"])
        self.assertTrue(self.started.wait(3))
        self.assertEqual(self.jobs.get(layout_id="first")["task_id"], resumed["task_id"])
        self.assertEqual(self.jobs.stop(task_id=job["task_id"]), old)
        self.release.set()
        self.assertTrue(self.jobs.wait(3))
        self.assertEqual(self.jobs.get(layout_id="first")["state"], "completed")

    def test_review_is_bound_to_the_previous_attempt_and_matching_action(self):
        def fail(progress):
            raise RuntimeError("AlarmBit")

        first = self.jobs.submit("first", 10, 4, fail, resume=True)
        self.assertTrue(self.jobs.wait(3))
        repeated = Mock()
        for action in (None, "review", "done", "generate"):
            self.jobs.reviewed(first["task_id"], action)
            reply = self.jobs.submit("first", 10, 4, repeated, resume=True)
            self.assertEqual((reply["state"], reply["task_id"]), ("failed", first["task_id"]))
        second = self.jobs.submit("first", 10, 4, fail)
        self.assertNotEqual(second["task_id"], first["task_id"])
        self.assertTrue(self.jobs.wait(3))
        self.jobs.reviewed(first["task_id"], "resume")
        self.assertEqual(self.jobs.submit("first", 10, 4, repeated, resume=True)["task_id"], second["task_id"])
        self.jobs.reviewed(second["task_id"], "resume")
        self.jobs.reviewed(second["task_id"], None)
        self.assertEqual(self.jobs.submit("first", 10, 4, repeated, resume=True)["task_id"], second["task_id"])
        repeated.assert_not_called()

    def test_last_receipt_wins_over_racing_stop(self):
        def last_batch(progress):
            self.jobs.stop(layout_id="first")
            return complete(progress)

        self.jobs.submit("first", 10, 4, last_batch)
        self.assertTrue(self.jobs.wait(3))
        self.assertEqual(self.jobs.stop(layout_id="first")["state"], "completed")

    def test_shutdown_stops_at_boundary_and_rejects_submissions_until_restart(self):
        self.jobs.submit("first", 10, 4, self.run_blocked)
        self.assertTrue(self.started.wait(3))
        self.jobs.close()
        self.assertEqual(self.jobs.get(layout_id="first")["state"], "stopping")
        with self.assertRaises(RuntimeError):
            self.jobs.reopen()
        self.release.set()
        self.assertTrue(self.jobs.wait(3))
        self.assertEqual(self.jobs.get(layout_id="first")["state"], "stopped")
        with self.assertRaises(RuntimeError):
            self.jobs.submit("second", 11, 4, complete)
        self.jobs.reopen()
        self.jobs.submit("second", 11, 4, complete)
        self.assertTrue(self.jobs.wait(3))
        self.assertEqual(self.jobs.get(layout_id="second")["state"], "completed")

    def test_history_expiry_and_limits_do_not_evict_active_writer(self):
        with patch("server.layout_jobs.monotonic", return_value=100) as clock:
            self.jobs.limit = 2
            for name in ("one", "two"):
                self.jobs.submit(name, 10, 4, complete)
                self.assertTrue(self.jobs.wait(3))
            self.jobs.submit("three", 10, 4, self.run_blocked)
            self.assertTrue(self.started.wait(3))
            with self.assertRaises(ValueError):
                self.jobs.get(layout_id="one")
            self.assertEqual(self.jobs.get(layout_id="two")["state"], "completed")
            clock.return_value += self.jobs.lifetime
            with self.assertRaises(ValueError):
                self.jobs.get(layout_id="two")
            self.assertEqual(self.jobs.get(layout_id="three")["state"], "running")
            self.release.set()
            self.assertTrue(self.jobs.wait(3))

    def test_eta_uses_preflight_then_excludes_preexisting_progress_on_resume(self):
        def resumed(progress):
            progress(2, 4)
            progress(3, 4)
            self.started.set()
            self.release.wait(5)
            return complete(progress)

        with patch("server.layout_jobs.monotonic", return_value=40) as clock:
            request = self.jobs.submit("one", 10, 4, self.run_blocked, estimated_seconds={"min": 4, "max": 8})
            self.assertEqual(request["eta_seconds"], 6)
            self.assertTrue(self.started.wait(3))
            clock.return_value += 2
            self.assertEqual(self.jobs.get(layout_id="one")["eta_seconds"], 4)
            self.release.set()
            self.assertTrue(self.jobs.wait(3))
            self.release.clear()
            self.started.clear()
            request = self.jobs.submit("two", 10, 4, resumed, resume=True, estimated_seconds=90)
            self.assertIsNone(request["eta_seconds"])
            self.assertTrue(self.started.wait(3))
            clock.return_value += 3
            self.assertEqual(self.jobs.get(layout_id="two")["eta_seconds"], 3)
            self.release.set()
            self.assertTrue(self.jobs.wait(3))
            clock.return_value += 1
            self.assertEqual(self.jobs.get(layout_id="two")["elapsed_seconds"], 3)

    def test_failures_are_counted_and_sanitized(self):
        def fail(progress):
            progress(1, 4)
            raise RuntimeError("TempPV")

        def modal(progress):
            error = RuntimeError("AlarmBit")
            error.details = {"reason": "modal_dialog", "title": "RunFlag"}
            raise error

        self.jobs.submit("first", 10, 4, fail)
        self.assertTrue(self.jobs.wait(3))
        failed = self.jobs.get(layout_id="first")
        self.assertFalse(failed["ok"])
        self.assertEqual((failed["state"], failed["confirmed_count"]), ("failed", 1))
        self.assertNotIn("TempPV", str(failed))
        self.jobs.submit("second", 10, 4, modal)
        self.assertTrue(self.jobs.wait(3))
        blocked = self.jobs.get(layout_id="second")
        self.assertIn("弹窗", blocked["error"])
        self.assertNotIn("AlarmBit", str(blocked))
        self.assertNotIn("RunFlag", str(blocked))

    def test_incomplete_or_inconsistent_receipts_cannot_complete(self):
        for i, operation in enumerate((
                lambda p: dict(ok=False, count=4),
                lambda p: dict(count=2),
                lambda p: dict(count=4, checkpoint={"state": "in_progress"}),
                lambda p: p(3, 4) or p(2, 4) or complete(p),
                lambda p: p(2, 8) or complete(p))):
            self.jobs.submit(str(i), 10, 4, operation)
            self.assertTrue(self.jobs.wait(3))
            status = self.jobs.get(layout_id=str(i))
            self.assertEqual(status["state"], "failed")
            self.assertNotIn("result", status)

    def test_completed_status_is_detached_and_drops_private_fields(self):
        def result(progress):
            return dict(complete(progress), mode="native", external_fast_count=3, external_dialog_count=1,
                        warnings=["TempPV"], tag_bindings=[{"tag": "MotorCmd"}],
                        timings_ms={"generation": 45, "label": "RunFlag"},
                        checkpoint=dict(confirmed_count=4, total_count=4, resumed_count=2,
                                        state="verified", label="AlarmBit"))

        self.jobs.submit("first", 10, 4, result)
        self.assertTrue(self.jobs.wait(3))
        info = self.jobs.get(layout_id="first")
        self.assertEqual(info["result"]["external_fast_count"], 3)
        self.assertEqual(info["result"]["timings_ms"], {"generation": 45})
        for word in ("MotorCmd", "TempPV", "RunFlag", "AlarmBit"):
            self.assertNotIn(word, str(info))
        info["result"]["checkpoint"]["resumed_count"] = 3
        self.assertEqual(self.jobs.get(layout_id="first")["result"]["checkpoint"]["resumed_count"], 2)

    def test_invalid_lookup_and_thread_start_failure_do_not_lock_registry(self):
        for operation in (self.jobs.get, self.jobs.stop):
            with self.assertRaises(ValueError):
                operation()
            with self.assertRaises(ValueError):
                operation(layout_id="first", task_id="second")
        with patch("server.layout_jobs.Thread.start", side_effect=RuntimeError("TempPV")):
            with self.assertRaisesRegex(RuntimeError, "未能启动"):
                self.jobs.submit("first", 10, 4, complete)
        self.assertTrue(self.jobs.wait(0))
        self.jobs.submit("first", 10, 4, complete)
        self.assertTrue(self.jobs.wait(3))
