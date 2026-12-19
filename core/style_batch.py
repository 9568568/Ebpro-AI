"""Reversible appearance updates. The caller serializes planning and execution."""
from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import time
from uuid import uuid4

from . import canvas_changes as single, part_changes, static_text_changes as text
from .canvas_changes import ChangeConflict, digest
from .layout_checkpoint import _safe_path
from .tool_catalog import BATCH_PLAN_PATTERN, check_change_arguments


_ID = re.compile(BATCH_PLAN_PATTERN)
_TTL = 30 * 86400
_VERSION = 1
_FIELDS = {
    "text": {"color", "font", "font_size", "alignment", "italic", "underline"},
    "rectangle": {"border_color", "fill_color"},
    "line": {"line_color"},
    **part_changes.FIELDS,
}


def _path(executor, key, *, create=False):
    if not isinstance(key, str) or not _ID.fullmatch(key):
        raise ValueError("批量外观计划编号无效。")
    # A dot cannot occur in a layout checkpoint ID. Reuse its path guards.
    return _safe_path(executor.asset_inbox, "style." + key, create=create)


@contextmanager
def _exclusive(key, timeout=0):
    """Also serialize two services accessing the same local recovery record."""
    import win32event
    handle = win32event.CreateMutex(None, False, "Local\\MaiiStyle-" + key)
    try:
        if win32event.WaitForSingleObject(handle, timeout) not in (0, 0x80):
            raise ChangeConflict("该批量外观计划正在执行，请查询进度。")
        try:
            yield
        finally:
            win32event.ReleaseMutex(handle)
    finally:
        handle.Close()


def _running(key):
    import win32con
    import win32event
    from pywintypes import error
    try:
        handle = win32event.OpenMutex(win32con.SYNCHRONIZE, False, "Local\\MaiiStyle-" + key)
    except error as exc:
        if exc.winerror == 2:
            return False
        raise
    handle.Close()
    return True


def _load(executor, key):
    import win32crypt
    from pywintypes import error
    path = _path(executor, key)
    try:
        # Windows denies replacement while a plain file handle is open. Only
        # hold the short I/O mutex here; status never waits for the editor.
        with _exclusive("io-" + key, 3000):
            raw_file = path.read_bytes()
        sealed = bytes.fromhex(json.loads(raw_file)["protected"])
        _, raw = win32crypt.CryptUnprotectData(sealed, key.encode(), None, None, 1)
        data = json.loads(raw)
        if data["version"] != _VERSION or data["plan_id"] != key:
            raise ValueError
        return data
    except (OSError, error, ValueError, TypeError, KeyError) as exc:
        raise ChangeConflict("批量外观计划不存在、不可读取或已损坏，请重新预检。") from exc


def _save(executor, data, *, create=False):
    from pywintypes import error
    try:
        _store(executor, data, create)
    except (OSError, error, ValueError) as exc:
        raise ChangeConflict("无法安全保存外观断点，请核对工作目录权限和剩余空间。") from exc


def _store(executor, data, create):
    """Persist only style deltas, positions and digests. Never save the canvas or captions."""
    import win32crypt
    key = data["plan_id"]
    path = _path(executor, key, create=create)
    # UI errors can include captions or local paths. Return details only to
    # the initiating caller and keep diagnostics out of the recovery file.
    raw = json.dumps({k: v for k, v in data.items() if k != "message"}, separators=(",", ":")).encode()
    sealed = win32crypt.CryptProtectData(raw, None, key.encode(), None, None, 1)
    tmp = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(json.dumps({"protected": sealed.hex()}).encode())
            stream.flush()
            os.fsync(stream.fileno())
        with _exclusive("io-" + key, 3000):
            if create:
                tmp.rename(path)
            else:
                tmp.replace(path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _expire(executor, root):
    # Prune only our own authenticated plans, never other checkpoint files.
    for path in root.glob("layout-style.*.json"):
        key = path.stem.removeprefix("layout-style.")
        if not _ID.fullmatch(key):
            continue
        try:
            if _path(executor, key).stat().st_mtime < time.time() - _TTL:
                with _exclusive(key):
                    _load(executor, key)
                    if path.stat().st_mtime < time.time() - _TTL:
                        path.unlink()
        except (ValueError, OSError):
            continue


def _report(data):
    out = {k: v for k, v in data.items() if not k.startswith("_") and k != "version"}
    out["items"] = [{k: v for k, v in item.items() if not k.startswith("_")} for item in data["items"]]
    out["next_index"] = (data["confirmed"] - 1 if data["restoring"] else data["confirmed"])
    if out["state"] in ("applied", "restored", "cancelled") or not 0 <= out["next_index"] < out["total"]:
        out["next_index"] = None
    if out["state"] == "running" and not _running(data["plan_id"]):
        # Only the durable journal survives a service interruption.
        out["state"] = "needs_review" if data["_pending"] else "paused"
    if data["_pending"] and out["next_index"] is not None:
        out["items"][out["next_index"]]["state"] = out["state"]
    return deepcopy(out)


def status(executor, plan_id):
    _path(executor, plan_id)
    return _report(_load(executor, plan_id))


def _page_id(page):
    if page["count"] != len(page["widgets"]):
        raise ChangeConflict("画布控件数量不完整。")
    return digest([page["project"], page["window_no"], page.get("window_name"), page["count"],
                   page.get("device_table_hash"), page.get("plc_devices")])


def _fingerprint(widget, *, exclude=()):
    # Do not include a session handle or page snapshot in a sibling identity.
    row = dict(widget)
    ref = row.pop("object_ref")
    row["layer"] = ref.get("layer")
    if exclude:
        row.pop("record_sha256", None)
        if row["type"] in part_changes.FIELDS:
            # _check_page separately verifies the original per-state anchors.
            row.pop("style_anchors", None)
        row["blob_properties"] = {k: v for k, v in (row.get("blob_properties") or {}).items()
                                  if k not in exclude}
        if row["type"] == "text" and {"font", "font_size", "italic"}.intersection(exclude):
            row.pop("width", None)
            row.pop("height", None)
    else:
        row["fingerprint"] = ref["fingerprint"]
    return digest(row)


def _style(page, index, keys):
    row = page["widgets"][index]
    fields = row.get("blob_properties") or {}
    if (row["type"] == "text" and not row.get("label")) or not keys <= fields.keys():
        raise ChangeConflict("无法核实控件内容或原始外观，请先单件核对。")
    if row["type"] == "text" and fields.get("annotation") is not False:
        raise ChangeConflict("无法确认文字在运行画面中显示，请核对仅作为批注选项。")
    if "fill_color" in keys and fields.get("filled") is not True:
        raise ValueError("未启用填充的矩形不能批量修改填充色。")
    result = {k: fields[k] for k in keys}
    for name in keys:
        if name.removesuffix("_state_1").endswith("color"):
            if not isinstance(result[name], str):
                raise ChangeConflict("无法核实控件原始颜色。")
            if result[name].startswith("#"):
                result[name] = result[name].upper()
    return result


def _adapter(kind):
    if kind == "text":
        return text
    if kind in part_changes.FIELDS:
        return part_changes
    from . import drawing_changes
    return drawing_changes


def _changes(kind, values):
    return {"properties": {_adapter(kind).TAB: values}}


def _prepare(executor, page, item):
    i = single._lookup(page, item["object_ref"])
    row = page["widgets"][i]
    kind = row["type"]
    changes = item["changes"]
    if kind not in _FIELDS or set(changes) != {"properties"}:
        raise ValueError("批量外观仅支持静态文字、矩形、线条、位开关、位灯和数值控件的 properties。")
    executor.validate_dialog_fields(changes, kind)
    adapter = _adapter(kind)
    normalized = adapter.normalize(changes, row)
    after = adapter.style(normalized)
    if not after or not after.keys() <= _FIELDS[kind] or normalized != _changes(kind, after):
        raise ValueError("请仅指定可回读的外观字段。")
    before = _style(page, i, after.keys())
    if adapter.normalize(_changes(kind, before), row) != _changes(kind, before):
        raise ValueError("原始外观无法按原值恢复。")
    entry = dict(index=i, type=kind, x=row["x"], y=row["y"], before=before, after=after, state="pending",
                 _size=[row["width"], row["height"]])
    if kind in part_changes.FIELDS:
        entry["_anchors"] = deepcopy(row["style_anchors"])
    return entry


def plan(executor, port, items):
    check_change_arguments("plan_batch_update", {"items": items})
    page = port.canvas()
    entries = [_prepare(executor, page, item) for item in items]
    if len({r["index"] for r in entries}) != len(entries):
        raise ValueError("同一控件只能出现一次，请合并外观字段。")
    # Keep the public object references intact until all selections have been
    # validated. Only the private comparisons use the per-record layer proof.
    part_styles = any(item["type"] in part_changes.FIELDS for item in entries)
    if part_styles:
        from .part_style_evidence import view
        page = view(page)
    for item in entries:
        item["_guard"] = _fingerprint(page["widgets"][item["index"]], exclude=item["after"])
    data = dict(version=_VERSION, plan_id=uuid4().hex, state="planned", window_no=page["window_no"],
                items=entries, total=len(entries), confirmed=0, restored=0, restoring=False,
                _scope=digest(page["scope"]), _page=_page_id(page), _pending=False, _part_styles=part_styles,
                _marks=[_fingerprint(w) for w in page["widgets"]])
    _save(executor, data, create=True)
    _expire(executor, _path(executor, data["plan_id"]).parent)
    return _report(data)


def _next(data):
    return data["items"][data["confirmed"] - int(data["restoring"])]


def _accept(data, item, *, skipped=False):
    if data["restoring"]:
        data["confirmed"] -= 1
        data["restored"] += 1
        item["state"] = "restored"
    else:
        data["confirmed"] += 1
        item["state"] = "unchanged" if skipped else "applied"
    data["_pending"] = False


def _check_page(data, page, *, allow_reopen=False):
    """Prove the whole prefix and reconcile at most one interrupted write."""
    if data.get("_part_styles", data.get("_local_parts")):
        from .part_style_evidence import view
        page = view(page)
    if _page_id(page) != data["_page"]:
        raise ChangeConflict("工程、窗口、控件数量或设备表已变化。")
    scope = digest(page["scope"])
    if scope != data["_scope"] and not allow_reopen:
        raise ChangeConflict("编辑器实例已变化，请核对并选择原工程实例。")
    marks = [_fingerprint(w) for w in page["widgets"]]
    changed = [i for i, pair in enumerate(zip(marks, data["_marks"], strict=True)) if pair[0] != pair[1]]
    if changed:
        if not data["_pending"] or changed != [_next(data)["index"]]:
            raise ChangeConflict("画布有计划外改动，请检查其他控件与图层。")
        item = _next(data)
        i = item["index"]
        row = page["widgets"][i]
        goal = item["before"] if data["restoring"] else item["after"]
        size = [row["width"], row["height"]]
        if (_fingerprint(row, exclude=goal) != item["_guard"] or min(size) < 1
                or data["restoring"] and size != item["_size"]
                or digest(_style(page, i, goal.keys())) != digest(goal)):
            raise ChangeConflict("目标回读与外观计划不一致，不能继续写入。")
        if (item["type"] in part_changes.FIELDS
                and not part_changes.anchors_match(row, item.get("_anchors"), item["before"], goal)):
            raise ChangeConflict("文字锚点回读与外观计划不一致，不能继续写入。")
        data["_marks"] = marks
        _accept(data, item)
    data["_scope"] = scope


class _ItemPort:
    """Reuse the verified page for planning. Single apply still reads before and after."""

    def __init__(self, executor, port, page, data):
        self.executor = executor
        self.data = data
        self.port = port
        self.initial = page
        self.last = None

    def __getattr__(self, key):
        return getattr(self.port, key)

    def canvas(self):
        if self.initial is not None:
            page, self.initial = self.initial, None
            return page
        current = self.port.canvas()
        if self.last is None:
            # Recheck decoded evidence too. A raw archive stamp can be stable
            # even when the current read lost a text field or device header.
            _check_page(self.data, current)
        self.last = current
        return self.last

    def edit_selected(self, action, changes, target):
        # A rejected preflight or selection must never be mistaken for an
        # interrupted write. Persist intent only after the selection proof.
        self.data["_pending"] = True
        _save(self.executor, self.data)
        return self.port.edit_selected(action, changes, target)


def _write(executor, port, page, data, item):
    goal = item["before"] if data["restoring"] else item["after"]
    ref = page["widgets"][item["index"]]["object_ref"]
    adapter = _ItemPort(executor, port, page, data)
    child = single.plan(executor, adapter, "update_object", object_ref=ref, changes=_changes(item["type"], goal))
    try:
        single.apply(executor, adapter, child["plan_id"])
        _check_page(data, adapter.last)
        if data["_pending"]:
            raise ChangeConflict("外观未发生预期变化。")
        return adapter.last
    finally:
        executor._change_plans.pop(child["plan_id"], None)


def apply(executor, port, plan_id, *, confirm=False, cancel=False, resume=False, restore=False, limit=None):
    check_change_arguments("apply_batch_update", dict(plan_id=plan_id, confirm=confirm, cancel=cancel,
                                                      resume=resume, restore=restore, limit=limit))
    with _exclusive(plan_id):
        data = _load(executor, plan_id)
        state = data["state"]
        if cancel:
            if confirm or resume or restore or limit is not None or state not in ("planned", "paused", "stopped"):
                raise ValueError("仅可单独取消未执行完的明确计划。")
            data["state"] = "cancelled"
            _save(executor, data)
            return _report(data)
        if not confirm:
            raise ValueError("执行、续跑或恢复批量外观须显式确认。")
        if restore:
            if data["restoring"] and not resume:
                raise ValueError("继续恢复请同时指定 resume 和 restore。")
            if state == "restored" or not (data["confirmed"] or data["_pending"] or data["restoring"]):
                raise ChangeConflict("没有可恢复的已核实操作。")
        elif (data["restoring"] or state in ("applied", "restored", "cancelled")
              or (state == "planned") == resume):
            raise ChangeConflict("计划状态不允许此次执行，中断后请显式续跑。")
        data.pop("message", None)
        try:
            page = port.canvas()
            _check_page(data, page, allow_reopen=bool((resume or restore) and executor.requested_instance))
            data.update(state="running", restoring=restore, _pending=False)
            _save(executor, data)
            steps = 0
            while data["confirmed"] != (0 if restore else data["total"]):
                if limit is not None and steps >= limit:
                    data["state"] = "paused"
                    break
                item = _next(data)
                if item["before"] == item["after"]:
                    _accept(data, item, skipped=True)
                else:
                    page = _write(executor, port, page, data, item)
                steps += 1
                _save(executor, data)
            else:
                data["state"] = "restored" if restore else "applied"
        except Exception as exc:
            data["state"] = "needs_review" if data["_pending"] else "stopped"
            data["message"] = ("批量外观已停止，请检查窗口、弹窗与画布，核对后再续跑。"
                               if not isinstance(exc, ChangeConflict) else str(exc))
        try:
            _save(executor, data)
        except ChangeConflict as exc:
            # A last successful pre-write record can still be reconciled.
            # Never tell the caller a failed checkpoint was durably committed.
            return dict(_report(data), state="needs_review", checkpoint_saved=False, message=str(exc))
        return _report(data)
