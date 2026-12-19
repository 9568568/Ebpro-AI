"""Read-only inventory. No selection tokens, archives or change-plan credentials."""
from dataclasses import asdict, dataclass

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from . import ebpro_native_bridge as bridge
from .canvas_changes import ChangeConflict
from .ebpro_canvas_reader import _editor, _native_or_unavailable
from .plc_address import decode
from .plc_driver_registry import driver_key, rule_for
from .plc_evidence import level, references
from .plc_object_tree import read_tree
from .plc_panels import inspect_panel
from .plc_reconcile import archive_hints, geometry, needs_archive, reconcile


class InspectPLC(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project: str = Field(min_length=1, max_length=512)
    window_no: StrictInt = Field(ge=0, le=1999)
    driver: str = Field(default="", max_length=128)
    canvas_index: StrictInt | None = Field(default=None, ge=1, le=1024)


@dataclass(frozen=True)
class InventoryPage:
    window_no: int
    objects: list
    tree_rows: list
    gaps: list
    coverage: dict
    read_only: bool = True


def _readback(widget, panel):
    """Merge the selected part only. Never fill a field from a directory hint."""
    props = widget.get("blob_properties") or {}
    role = "primary_write_address" if widget["type_id"] == 25 else "primary_read_address"
    pairs = {"device": (widget.get("device"), panel.get("device")),
             "address": (widget.get("address"), panel.get(role))}
    if widget["type_id"] in (29, 30):
        for key in ("input_enabled", "data_format"):
            pairs[key] = props.get(key), panel.get(key)
    elif widget["type_id"] == 25:
        pairs["mode"] = widget.get("mode"), panel.get("action")
    result = dict(sources={}, missing=[], conflicts=[])
    for key, (canvas_value, panel_value) in pairs.items():
        direct = canvas_value not in (None, "")
        checked = panel_value not in (None, "")
        if direct and checked and (type(canvas_value) is not type(panel_value) or canvas_value != panel_value):
            result["conflicts"].append(key)
        elif direct or checked:
            result[key] = panel_value if checked else canvas_value
            result["sources"][key] = "both" if checked and direct else "property_dialog" if checked else "canvas"
        else:
            result["missing"].append(key)
    return result


def inventory(request, canvas, rows, gap=None, panel=None):
    objects, gaps = reconcile(canvas, rows, gap)
    devices = (canvas or {}).get("plc_devices") or {}
    requested_driver = driver_key(request.driver)
    for obj in objects:
        candidate = obj["candidate"]
        fields = panel if request.canvas_index == obj["canvas_index"] else None
        hint = (candidate or {}).get("address")
        observed = None
        if fields:
            obj["properties"] = fields
            widget = canvas["widgets"][obj["canvas_index"] - 1]
            obj["readback"] = _readback(widget, fields)
            observed = fields.get("primary_write_address" if obj["type_id"] == 25 else "primary_read_address")
            if fields.get("unverified_fields"):
                obj["risks"].append("panel_partial")
            if obj["readback"]["conflicts"]:
                obj["risks"].append("panel_canvas_conflict")
        # 421s prefixes the displayed tree symbol with its type, but the
        # property combo echoes only the path. Never strip arbitrary prefixes.
        symbol_echo = (fields and not fields.get("area") and observed and obj["type_id"] in (23, 25)
                       and hint == "BOOL-" + observed)
        if fields and candidate and (
                "description" in fields and fields["description"] != candidate["description"]
                or observed and hint and observed != hint and not symbol_echo):
            obj["risks"].append("panel_tree_conflict")
        if fields and ("panel_tree_conflict" in obj["risks"] or "panel_canvas_conflict" in obj["risks"]):
            fields = None
            hint = None
        if fields:
            hint = observed
        obj["references"] = references(fields or {})
        if not fields or fields.get("safety") != "absent":
            obj["risks"].append("safety_present_or_unknown")
        if fields:
            for key in ("dynamic", "separate_write", "input_enabled"):
                if fields.get(key):
                    obj["risks"].append(key)
            if fields.get("conversion") not in (None, "无"):
                obj["risks"].append("scaling")
            if fields.get("restriction") != "无":
                obj["risks"].append("restricted_or_unknown")
        info = devices.get(fields.get("device"), {}) if fields else {}
        driver = info.get("driver", "")
        conflict = bool(requested_driver and requested_driver != driver)
        if fields and conflict:
            obj["risks"].append("driver_conflict" if driver else "driver_unverified")
        rule = rule_for(driver) if driver and not conflict else None
        known = bool(rule and not rule.get("preview_only"))
        fmt = (fields or {}).get("data_format") or ""
        if hint and known and obj["type_id"] in (29, 30) and not fmt.startswith(("16-bit", "32-bit")):
            known = False
            obj["risks"].append("width_unverified")
        if hint and not known:
            obj["risks"].append("raw_only")
        if hint and known:
            try:
                words = 2 if fmt.startswith("32-bit") else 1
                obj["interpretation"] = asdict(decode(driver, hint, endpoint=info.get("endpoint", ""),
                                                      station=info.get("station", ""), words=words))
                if (fields and fields.get("primary_write") == "confirmed" and not fields.get("separate_write")
                        and obj["interpretation"]["read_only"]):
                    obj["risks"].append("read_only_destination")
            except ValueError:
                known = False
                obj["risks"].append("address_unresolved")
                obj["risks"].append("raw_only")
        if fields and observed and not fields.get("area"):
            obj["risks"].append("symbol_catalog_unverified")
        obj["level"] = level(candidate=bool(hint), verified=bool(fields and fields.get("area")), known=known).name
    coverage = dict(native=len(objects), tree=len(rows),
                    candidates=sum(bool(o["candidate"]) for o in objects),
                    ambiguous=sum("ambiguous_family" in o["risks"] for o in objects),
                    properties=sum("properties" in o for o in objects), archive_hints=0)
    return InventoryPage(request.window_no, objects, rows, gaps, coverage)


def _supplement(executor, main, page, before, result):
    # Ordinary whole-page capture clears a live user selection. Only the
    # guarded command checks for an empty selection inside the editor thread.
    try:
        raw = _native_or_unavailable(executor, main, bridge.active_archive_native, page[1])
    except (bridge._EditorSessionStopped, bridge.EditorPolicyDenied):
        raise
    except RuntimeError:
        raw = None
    if geometry(executor, page) != before:
        raise ChangeConflict("读取原生地址期间画布变化，请重新读取")
    hints = archive_hints(raw, main.NativeWindowHandle, page[1], result["objects"])
    if hints is None:
        result["archive_issue"] = dict(code="archive_unverified",
                                       message="无法核对原生地址。请确认活动窗口未最小化、没有已选控件，或逐件核对属性。")
        return
    # A read-only hint cannot fill missing tree rows or prove permissions.
    for obj in result["objects"]:
        if hint := hints.get(obj["canvas_index"]):
            obj["archive_hint"] = hint
    result["coverage"]["archive_hints"] = len(hints)


def inspect(executor, request):
    from comtypes import COMError
    import win32gui

    page = request.project, request.window_no
    with _editor(executor) as (_, main):
        before = geometry(executor, page)
        try:
            rows, gap = read_tree(main.NativeWindowHandle, request.window_no)
        except (OSError, RuntimeError, LookupError, COMError, win32gui.error):
            rows, gap = [], "tree_unavailable"
        fields = None
        panel_gap = None
        if request.canvas_index and before:
            if geometry(executor, page) != before:
                raise ChangeConflict("属性核对前页面已变化")
            try:
                fields = inspect_panel(executor, before, request.canvas_index, partial=True)
            except ChangeConflict as exc:
                panel_gap = str(exc)
        if geometry(executor, page) != before:
            raise ChangeConflict("盘点期间画布变化，请重新读取")
        if fields:
            from .ebpro_canvas_reader import read_active_canvas
            observed = read_active_canvas(executor, expected_page=page, expected_scope=before["scope"],
                                          plc_devices=True)
            keys = ("type_id", "x", "y", "width", "height")
            if (geometry(executor, page) != before or len(observed["widgets"]) != len(before["widgets"])
                    or any(a[k] != b[k] for a, b in zip(observed["widgets"], before["widgets"]) for k in keys)):
                raise ChangeConflict("读取设备表期间画布变化")
            before = observed
        result = asdict(inventory(request, before, rows, gap, fields))
        if result["objects"] and not rows:
            result["tree_issue"] = dict(
                code=gap or "tree_rows_missing",
                message="当前页有控件，但未读到目录子项。请显示目录树并展开当前窗口节点，"
                        "或传入从 1 开始的 canvas_index 核对单件属性。archive_hint 仅供对照。")
        if (request.canvas_index is None and 10 <= request.window_no <= 1999
                and any(map(needs_archive, result["objects"]))):
            _supplement(executor, main, page, before, result)
        if panel_gap:
            result["gaps"].append("panel_unverified")
            result["panel_issue"] = dict(canvas_index=request.canvas_index, reason=panel_gap)
        return result
