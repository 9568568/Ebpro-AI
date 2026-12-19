"""One background page writer per service, with independent progress snapshots."""
from collections import OrderedDict
from contextlib import nullcontext
from contextvars import copy_context
from copy import deepcopy
from dataclasses import dataclass
from secrets import token_hex
from threading import Event, Lock, Thread
from time import monotonic

from core.layout_checkpoint import LayoutStopped


def _interval(value):
    if type(value) in (int, float) and 0 <= value < float("inf"):
        return value
    return None


def _estimate(value):
    if isinstance(value, dict):
        low, high = _interval(value.get("min")), _interval(value.get("max"))
        return (low + high) / 2 if low is not None and high is not None and high >= low else None
    return _interval(value)


def _receipt(result, total):
    """Retain only public counts and timings. Never keep the request, exception or UI state."""
    if (not isinstance(result, dict) or result.get("ok", True) is not True or result.get("state") == "pending"
            or type(result.get("count")) is not int or result["count"] != total):
        raise ValueError("未取得完整的画面生成回执。")
    summary = dict(ok=True, count=total)
    for key in ("binding_count", "external_fast_count", "external_dialog_count", "label_fast_count",
                "label_dialog_count", "local_selection_count", "local_selection_batches"):
        if type(result.get(key)) is int:
            summary[key] = result[key]
    if result.get("mode") in ("native", "clipboard"):
        summary["mode"] = result["mode"]
    if timings := result.get("timings_ms"):
        summary["timings_ms"] = {k: timings[k] for k in ("preflight", "generation")
                                 if _interval(timings.get(k)) is not None}
    if checkpoint := result.get("checkpoint"):
        if (checkpoint.get("state") != "verified" or checkpoint.get("confirmed_count") != total
                or checkpoint.get("total_count") != total):
            raise ValueError("未确认完整断点。")
        summary["checkpoint"] = dict(state="verified", confirmed_count=total, total_count=total)
        if type(checkpoint.get("resumed_count")) is int:
            summary["checkpoint"]["resumed_count"] = checkpoint["resumed_count"]
    return summary


@dataclass
class _Job:
    task_id: str
    layout_id: str
    window_no: int
    total: int
    resume: bool
    started: float
    estimate: float | None
    state: str = "queued"
    confirmed: int = 0
    initial: int | None = None
    ended: float | None = None
    result: dict | None = None
    error: str | None = None
    retry_action: str | None = None

    def snapshot(self):
        elapsed = (self.ended if self.ended is not None else monotonic()) - self.started
        remaining = self.total - self.confirmed
        eta = None
        if self.state == "completed":
            eta = 0
        elif self.state in ("queued", "running"):
            # A preflight estimate covers the full page, never a resumed suffix.
            if not self.resume and self.estimate and self.estimate > elapsed:
                eta = self.estimate - elapsed
            elif self.initial is not None and self.confirmed > self.initial:
                eta = elapsed * remaining / (self.confirmed - self.initial)
        action = "poll" if self.ended is None else "audit" if self.state == "completed" else "check_progress"
        data = dict(ok=self.state != "failed", task_id=self.task_id, layout_id=self.layout_id,
                    state=self.state, window_no=self.window_no, resume=self.resume, next_action=action,
                    confirmed_count=self.confirmed, total_count=self.total, remaining_count=remaining,
                    elapsed_seconds=round(elapsed, 3), eta_seconds=round(eta, 2) if eta is not None else None)
        if self.result is not None:
            data["result"] = deepcopy(self.result)
        if self.error:
            data["error"] = self.error
        return data


class LayoutJobs:
    """The registry lock never guards editor calls or waits for the executor."""
    limit = 32
    lifetime = 1800

    def __init__(self):
        self._jobs = OrderedDict()
        self._active = None
        self._closed = False
        self._lock = Lock()
        self._idle = Event()
        self._idle.set()

    def _expire(self):
        cutoff = monotonic() - self.lifetime
        while self._jobs:
            end = next(iter(self._jobs.values())).ended
            if end is None or end > cutoff:
                break
            self._jobs.popitem(last=False)

    def _latest(self, layout_id):
        return next((j for j in reversed(self._jobs.values()) if j.layout_id == layout_id), None)

    def _find(self, task_id, layout_id):
        if (task_id is None) == (layout_id is None) or type(task_id if layout_id is None else layout_id) is not str:
            raise ValueError("请仅提供 task_id 或 layout_id 其中一个。")
        self._expire()
        job = self._jobs.get(task_id) if task_id is not None else self._latest(layout_id)
        if job is None:
            raise ValueError("任务不存在或已过期，请用原请求查询断点，勿直接重贴。")
        return job

    def submit(self, layout_id, window_no, total_count, operation, *, resume=False, estimated_seconds=None,
               execution_scope=None):
        if (type(layout_id) is not str or not layout_id or type(window_no) is not int
                or type(total_count) is not int or total_count <= 0 or not callable(operation)
                or type(resume) is not bool):
            raise ValueError("后台生成需要预检编号、目标窗口和完整布局。")
        with self._lock:
            if self._closed:
                raise RuntimeError("服务正在关闭，不再接受生成任务。")
            self._expire()
            previous = self._latest(layout_id)
            # A lost reply from a stopped resume must not restart the writer. Only a
            # later read-only canvas check can authorize the matching kind of retry.
            if previous and previous.retry_action != ("resume" if resume else "generate"):
                return previous.snapshot()
            if self._active is not None:
                raise RuntimeError("已有后台生成任务，请先查询进度，勿重复提交。")
            job = _Job(token_hex(16), layout_id, window_no, total_count, resume,
                       monotonic(), _estimate(estimated_seconds))
            # Propagate the initiating client's editor selection to this one call.
            worker = Thread(target=copy_context().run, args=(self._run, job, operation, execution_scope),
                            name="layout-writer", daemon=True)
            self._active = job
            self._idle.clear()
            try:
                worker.start()
            except RuntimeError:
                self._active = None
                self._idle.set()
                raise RuntimeError("未能启动后台生成任务。") from None
            while len(self._jobs) >= self.limit:
                self._jobs.popitem(last=False)
            self._jobs[job.task_id] = job
            return job.snapshot()

    def reviewed(self, task_id, next_action):
        """Bind a read-only checkpoint decision to the task observed before that read."""
        with self._lock:
            job = self._jobs.get(task_id)
            if job and job.state in ("stopped", "failed"):
                job.retry_action = next_action if next_action in ("generate", "resume") else None

    def _run(self, job, operation, execution_scope):
        def check_wait():
            with self._lock:
                if job.state == "stopping":
                    raise LayoutStopped(0, job.total)

        def progress(confirmed_count, total_count):
            with self._lock:
                if (self._active is not job or type(total_count) is not int or total_count != job.total
                        or type(confirmed_count) is not int or not job.confirmed <= confirmed_count <= job.total):
                    raise ValueError("断点计数不一致。")
                if job.initial is None:
                    job.initial = confirmed_count if job.resume else 0
                job.confirmed = confirmed_count
                if job.state == "stopping" and confirmed_count < total_count:
                    raise LayoutStopped(confirmed_count, total_count)

        result = error = None
        state = "failed"
        try:
            with execution_scope(check_wait) if execution_scope is not None else nullcontext():
                with self._lock:
                    if job.state == "stopping":
                        raise LayoutStopped(0, job.total)
                    job.state = "running"
                receipt = _receipt(operation(progress), job.total)
            result, state = receipt, "completed"
        except LayoutStopped:
            state = "stopped"
        except Exception as exc:
            details = getattr(exc, "details", None)
            if isinstance(details, dict) and details.get("reason") == "modal_dialog":
                error = "请人工核对编辑器弹窗和已放置控件，处理后查询断点，勿重贴。"
            else:
                error = "未确认本页全部写入。请核对工程与活动页，查询断点后再决定是否续建。"
        finally:
            with self._lock:
                if state == "completed":
                    job.confirmed = job.total
                job.ended, job.state, job.error, job.result = monotonic(), state, error, result
                self._active = None
                self._idle.set()

    def get(self, *, task_id=None, layout_id=None):
        with self._lock:
            return self._find(task_id, layout_id).snapshot()

    def stop(self, *, task_id=None, layout_id=None):
        with self._lock:
            job = self._find(task_id, layout_id)
            if self._active is job:
                job.state = "stopping"
            return job.snapshot()

    def close(self):
        with self._lock:
            self._closed = True
            if self._active is not None:
                self._active.state = "stopping"

    def wait(self, timeout=None):
        return self._idle.wait(timeout)

    def reopen(self):
        with self._lock:
            if self._active is not None:
                raise RuntimeError("请等待当前任务停止。")
            self._closed = False
