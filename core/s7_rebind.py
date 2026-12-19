"""Confirmed in-place address edits for independently verified S7 controls."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from threading import Event
from typing import Callable
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from .canvas_changes import (
    NON_BLOCKING_SHAPES, ChangeConflict, _check_object_result, _lookup, digest, geometry, page_snapshot,
    remember_plan,
)
from .plc_tags import PLCTagStore
from .s7_bindings import S7Preview, preview_s7_bindings
from .s7_canvas import MAX_PAGE_CONTROLS, S7Page, _verified
from .s7_profiles import numeric_rebind_limit, switch_rebind_limit


@dataclass(frozen=True)
class RebindMonitor:
    plan_id: str
    stop: Event
    on_step: Callable[[str, int, int, int], None]


_monitor = ContextVar("s7_rebind_monitor", default=None)


@contextmanager
def monitor_rebind(monitor):
    """Attach local feedback only to this calling context and plan."""
    token = _monitor.set(monitor)
    try:
        yield
    finally:
        _monitor.reset(token)


class S7Binding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    object_ref: dict | None = None
    canvas_index: StrictInt | None = None
    binding_tag: str = Field(min_length=1, max_length=512)
    address: str = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def one_reference(self):
        if (self.object_ref is None) == (self.canvas_index is None):
            raise ValueError("每项请提供 object_ref 或预检的 canvas_index，二选一。")
        return self


class S7Rebind(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device: str = Field(min_length=1, max_length=128)
    tag_table: str = Field(pattern=r"^tags-[0-9a-f]{20}$")
    snapshot: str | None = Field(default=None, min_length=1, max_length=128)
    bindings: list[S7Binding] = Field(min_length=1, max_length=MAX_PAGE_CONTROLS)

    @model_validator(mode="after")
    def one_page(self):
        short = self.snapshot is not None
        if any((b.canvas_index is not None) != short for b in self.bindings):
            raise ValueError("短引用须在顶层提供 snapshot，每项使用 canvas_index，不能混用 object_ref。")
        return self


def _resolve_indices(canvas, request):
    """Rebuild references from the current native enumeration, not filtered row numbers."""
    if (not isinstance(canvas, dict) or canvas.get("ok", True) is not True
            or canvas.get("snapshot") != request.snapshot or not canvas.get("device_table_hash")
            or not canvas.get("scope") or not canvas.get("project") or type(canvas.get("window_no")) is not int):
        raise ChangeConflict("当前页快照或设备表与预检不符，请重新预检。")
    widgets = canvas.get("widgets")
    if (not isinstance(widgets, list) or canvas.get("count") != len(widgets)
            or not all(isinstance(w, dict) for w in widgets) or not _verified(canvas, widgets)):
        raise ChangeConflict("画布对象、指纹或图层无法核实，请重新预检。")
    # Recreate identify()'s snapshot evidence. Native enumeration and archive
    # layer order may differ, so neither is inferred from the other.
    keys = [geometry(w) for w in widgets]
    layers = [None] * len(widgets)
    identities = []
    for w, key in zip(widgets, keys):
        ref = w["object_ref"]
        layers[ref["layer"]] = key
        info = {"fingerprint": ref["fingerprint"]}
        if "other_fields" in ref:
            info.update(other_fields=ref["other_fields"], description=w.get("description"))
        identities.append(info)
    if page_snapshot(canvas["scope"], canvas["window_no"], keys, identities, layers,
                     canvas["device_table_hash"]) != request.snapshot:
        raise ChangeConflict("画布序号、控件指纹或图层与快照不一致，请重新预检。")
    seen = set()
    bindings = []
    for b in request.bindings:
        i = b.canvas_index
        if not 1 <= i <= len(widgets) or i in seen:
            raise ChangeConflict(f"canvas_index={i} 超出画布范围或重复，请使用预检返回的画布序号。")
        seen.add(i)
        bindings.append(S7Binding(object_ref=widgets[i-1]["object_ref"], binding_tag=b.binding_tag,
                                  address=b.address))
    return bindings


def _axis_hits(widgets, targets, axis, size):
    """Sweep edges before equal-coordinate centres, matching [start, end)."""
    events = []
    for i, widget in enumerate(widgets):
        if widget.get("type") in NON_BLOCKING_SHAPES:
            continue
        left, width = widget[axis], widget[size]
        events.append((left, 0, i))
        events.append((left + width, 0, i))
        if i in targets:
            events.append((left + width // 2, 1, i))
    active = 0
    hits = {}
    for _, query, i in sorted(events):
        if query:
            hits[i] = active
        else:
            active ^= 1 << i
    return hits


def _check_targets(canvas, edits):
    """Check all centres on one snapshot. Never reuse this across a write."""
    widgets = canvas["widgets"]
    # Unique layer numbers prove ref uniqueness. The sweep also depends
    # on positive dimensions, integer coordinates and distinct geometry.
    if not _verified(canvas, widgets):
        raise ChangeConflict("无法核实整页控件标识和位置。")
    targets = set()
    for edit in edits:
        i = edit["index"]
        if (i in targets or not 0 <= i < len(widgets)
                or widgets[i].get("type") not in ("bit_lamp", "numeric", "bit_switch")
                or widgets[i]["object_ref"] != edit["object_ref"]):
            raise ChangeConflict("控件标识或顺序与换绑计划不一致。")
        widget = widgets[i]
        if widget["type"] in ("numeric", "bit_switch"):
            current = {**widget, **(widget.get("blob_properties") or {})}
            changes = edit["changes"]
            switch = widget["type"] == "bit_switch"
            check = switch_rebind_limit if switch else numeric_rebind_limit
            limit = check(current, widget["object_ref"], changes["device"], changes["address"])
            expected = 0x19 if switch else (0x1D if current.get("input_enabled") else 0x1E)
            if limit or widget.get("type_id") != expected:
                raise ChangeConflict(limit or "无法核实控件类型或输入权限。")
        targets.add(i)
    horizontal = _axis_hits(widgets, targets, "x", "width")
    vertical = _axis_hits(widgets, targets, "y", "height")
    for i in targets:
        if horizontal[i] & vertical[i] != 1 << i:
            raise ChangeConflict(f"画布第 {i + 1} 件目标中心与其他控件重叠，请人工核对。")


def plan_rebind(executor, port, request):
    """Re-resolve every explicit selection against the pinned table and one fresh page."""
    canvas = None
    bindings = request.bindings
    if request.snapshot is not None:
        canvas = port.canvas(s7_evidence=True)
        bindings = _resolve_indices(canvas, request)
    ref = bindings[0].object_ref
    page = S7Page(project=ref.get("project"), window_no=ref.get("window_no"),
                  overrides=[dict(object_ref=b.object_ref, tag=b.binding_tag) for b in bindings])
    preview = S7Preview(device=request.device, addressing="absolute", tag_table=request.tag_table, canvas=page)

    def read(**options):
        nonlocal canvas
        if canvas is None:
            canvas = port.canvas(**options)
        return canvas

    report = preview_s7_bindings(PLCTagStore(executor.asset_inbox), preview, read_canvas=read)
    if not canvas.get("device_table_hash") or request.device not in canvas.get("s7_absolute_devices", ()):
        raise ChangeConflict("当前页未核实指定设备的西门子绝对寻址驱动。")
    rows = {digest(row["object_ref"]): row for row in report["rows"]}
    edits = []
    for binding in bindings:
        row = rows[digest(binding.object_ref)]
        if row["status"] == "blocked":
            raise ChangeConflict(f"画布第 {row['canvas_index']} 件无法换绑。{row['reason']}")
        if (row["status"] != "candidate" or row["address"] != binding.address
                or row["binding_tag"] != binding.binding_tag):
            raise ChangeConflict("点位选择或目标地址与预检不符，请重新预检。")
        if row["same_binding"]:
            raise ValueError("该控件已经绑定指定地址，无需重复修改。")
        index = row["canvas_index"] - 1
        widget = canvas["widgets"][index]
        if widget["object_ref"] != binding.object_ref:
            raise ChangeConflict("控件标识与画布不一致。")
        if not row["can_plan_rebind"]:
            raise ValueError(row["rebind_limit"])
        changes = dict(device=request.device, address=binding.address)
        executor.validate_dialog_fields(changes, widget["type"])
        edit = dict(index=index, object_ref=widget["object_ref"], current=row["current"],
                    changes=changes, tag=row["tag"], plc_address=row["plc_address"],
                    device_source=row["device_source"])
        if "current_point" in row:
            edit["current_point"] = row["current_point"]
        edits.append(edit)
    _check_targets(canvas, edits)
    return remember_plan(executor, dict(
        plan_id=uuid4().hex, action="rebind_s7", state="planned", confirmed=0, attempted=0,
        project=canvas["project"], window_no=canvas["window_no"], snapshot=canvas["snapshot"],
        scope=canvas["scope"], device_table_hash=canvas["device_table_hash"],
        table_id=request.tag_table, edits=edits))


def _read_page(port, entry):
    canvas = port.canvas(expected_page=(entry["project"], entry["window_no"]),
                         expected_scope=entry["scope"], s7_evidence=True)
    if (not canvas or any(canvas.get(k) != entry[k] for k in
                          ("project", "window_no", "scope", "device_table_hash"))
            or not canvas.get("snapshot") or canvas.get("count") != len(canvas["widgets"])
            or not _verified(canvas, canvas["widgets"])):
        raise ChangeConflict("画布、设备表或对象标识无法核对。")
    return canvas


def execute_rebind(executor, port, entry):
    """Within the shared lock and editor session. Stop on any inconclusive result."""
    monitor = _monitor.get()
    if monitor and monitor.plan_id != entry["plan_id"]:
        raise ChangeConflict("执行进度与当前换绑计划不一致。")
    if monitor and monitor.stop.is_set():
        return "stopped"
    PLCTagStore(executor.asset_inbox).load(entry["table_id"])
    before = _read_page(port, entry)
    if before["snapshot"] != entry["snapshot"]:
        raise ChangeConflict("画布快照与换绑计划不一致。")
    _check_targets(before, entry["edits"])
    for edit in entry["edits"]:
        index = edit["index"]
        if monitor:
            if monitor.stop.is_set():
                break
            monitor.on_step(entry["plan_id"], entry["confirmed"], len(entry["edits"]), index + 1)
        target = before["widgets"][index]
        ref = target["object_ref"]
        if (any(ref.get(k) != v for k, v in edit["object_ref"].items() if k != "snapshot")
                or _lookup(before, ref) != index):
            raise ChangeConflict("待换绑控件已变化。")
        if monitor and monitor.stop.is_set():
            break
        port.select(before, target)
        if monitor and monitor.stop.is_set():
            break
        # Never interrupt a property edit or its readback. A failure here
        # takes priority over a concurrent request to stop the next edit.
        entry["attempted"] += 1
        changes = edit["changes"]
        port.edit_selected("rebind_s7", changes, target)
        after = _read_page(port, entry)
        _check_object_result(executor, before, after, index, dict(
            action="update_object", changes=changes, expected={"count": before["count"]}))
        if any(a["object_ref"]["layer"] != b["object_ref"]["layer"]
               for a, b in zip(before["widgets"], after["widgets"], strict=True)):
            raise ChangeConflict("回读发现目标或兄弟控件的图层已变化。")
        edited = after["widgets"][index]
        if target["type"] == "bit_switch" and (
                edited["object_ref"].get("s7_switch_verified") is not True
                or edited["object_ref"].get("s7_switch_mode") != target["mode"]
                or edited.get("mode") != target["mode"]
                or edited.get("description") != target.get("description")
                or edited.get("security_device") or edited.get("security_address")
                or edited.get("write_device") or edited.get("write_address")):
            raise ChangeConflict("回读未核实位开关的原描述、动作模式或地址条件。")
        if target["type"] == "numeric" and (
                edited["object_ref"].get("s7_numeric_verified") is not True
                or any(edited["object_ref"].get(key) != ref.get(key)
                       for key in ("s7_input_enabled", "s7_numeric_format"))
                or any(edited.get(k) for k in ("write_address", "write_device", "security_address", "security_device"))
                or edited.get("description") != target["description"]
                or edited.get("blob_properties") != target.get("blob_properties")):
            raise ChangeConflict("回读未核实数值框的原描述、输入状态或资料格式。")
        if (any(edited.get(k) != v for k, v in changes.items())
                or edited["object_ref"].get("s7_other_fields") != ref["s7_other_fields"]
                or after["snapshot"] == before["snapshot"]):
            raise ChangeConflict("回读未核实新设备、地址或原控件的其他字段。")
        edit["readback"] = {k: edited[k] for k in ("device", "address", "object_ref")}
        entry["confirmed"] += 1
        before = after
    # Every successful edit invalidates all previous per-page references.
    # Sibling fingerprints were checked on every step, so issue only final
    # references in the receipt. Preserve each original ref in the plan.
    for edit in entry["edits"][:entry["confirmed"]]:
        edit["readback"]["object_ref"] = before["widgets"][edit["index"]]["object_ref"]
    entry["result_snapshot"] = before["snapshot"]
    return "applied" if entry["confirmed"] == len(entry["edits"]) else "stopped"
