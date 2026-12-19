"""One-use approvals for replacing existing pages, always under the executor lock."""
from contextlib import contextmanager
from contextvars import ContextVar
from secrets import token_urlsafe
from time import monotonic

from .canvas_changes import ChangeConflict, digest


_owner = ContextVar("overwrite_owner", default=None)
_LIFETIME = 600
_MAX_PENDING = 128


@contextmanager
def confirmation_scope(owner):
    token = _owner.set(owner)
    try:
        yield
    finally:
        _owner.reset(token)


def require_confirmation(executor, main, action, project, windows, *, confirm, confirmation_id, **options):
    """Preview before any edit. A changed plan or editor cannot reuse an approval."""
    if type(confirm) is not bool or (confirmation_id is not None and not isinstance(confirmation_id, str)):
        raise ValueError("confirm 须为布尔值，confirmation_id 须为字符串。")
    if not project:
        raise ValueError("未识别到目标工程，已停止操作。")
    if not windows and not confirm and confirmation_id is None:
        return None
    if confirm != (confirmation_id is not None):
        raise ValueError("确认覆盖须同时提供 confirm=true 和预览返回的 confirmation_id。")
    identity = (str(main.NativeWindowHandle), str(main.ProcessId)) if main is not None else executor.requested_instance
    selected = executor._requested_selection()
    project_id = selected.get("project_id") if isinstance(selected, dict) else None
    fingerprint = digest([action, identity, project_id, project, windows, options])
    pending = executor._overwrite_confirmations
    now = monotonic()
    for key in [key for key, (_, _, deadline) in pending.items() if deadline <= now]:
        del pending[key]
    if confirm:
        record = pending.get(confirmation_id)
        if not record or record[:2] != (_owner.get(), fingerprint):
            raise ChangeConflict("确认已失效或目标已变化，未执行覆盖，请重新预览。", state="confirmation_invalid")
        del pending[confirmation_id]
        return None

    if len(pending) >= _MAX_PENDING:
        del pending[next(iter(pending))]
    confirmation_id = token_urlsafe(24)
    pending[confirmation_id] = (_owner.get(), fingerprint, now + _LIFETIME)
    return dict(ok=False, state="confirmation_required", action=action, project=project,
                overwrite_windows=windows, confirmation_id=confirmation_id, expires_in_seconds=_LIFETIME,
                message="尚未写入。请向用户展示将清空的页面，获得明确同意后用原参数、confirm=true 和本次 confirmation_id 再调用。")
