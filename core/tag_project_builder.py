"""Generate append-only external pages or an explicitly requested demonstration."""
from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict

from . import ebpro_canvas_reader as reader
from .canvas_changes import geometry, paste_identity
from .data_sampling import MAX_GROUPS, validate_data_sampling
from .ebpro_executor import serialized
from .ebpro_table_import import _selected_editor
from .event_alarms import _alarm_values
from .layout_validator import validate_layout
from .overwrite_guard import require_confirmation
from .public_messages import public_text
from .static_text_blob import resolve_text_widget


class ProjectGenerationError(RuntimeError):
    """Keep page progress and the original window diagnostics on both transports."""

    def __init__(self, error, project, number, windows):
        message = f"{number} 号窗口生成中止。已核对 {len(windows)} 页。{public_text(error)}"
        super().__init__(message)
        self.details = {**getattr(error, "details", {}), "message": message, "project": project,
                        "window_no": number, "windows": windows}


def _subsystem_records(table, roles):
    groups, alarms, warnings = [], [], []
    next_address = None
    for tag in roles["metrics"]:
        address = tag["weintek_address"]
        area, offset = address.rsplit("-", 1)
        if not groups or address != next_address or len(groups[-1]["channels"]) == 32:
            if len(groups) == MAX_GROUPS:
                raise ValueError("点表需要超过 256 组非连续取样，请拆分点表。")
            groups.append(dict(description=f"{table['name']} · {tag['name']}", address=address,
                               interval_seconds=1, channels=[]))
        groups[-1]["channels"].append(dict(name=tag["name"], format=tag["data_type"]))
        next_address = f"{area}-{int(offset) + tag['width']}"
    for group in groups:
        validate_data_sampling(description=group["description"], address=group["address"],
                               interval_seconds=1, channel_formats=[c["format"] for c in group["channels"]])
    for tag in roles["alarms"]:
        address = tag["weintek_address"]
        if not re.fullmatch(r"LB-\d+", address) or int(address[3:]) > 12895:
            warnings.append(f"报警「{tag['name']}」使用 {address}，请在事件登录中手动关联此地址。")
            continue
        alarm = dict(address=address, trigger="ON", message=tag["comment"] or tag["name"])
        _alarm_values(alarm)
        alarms.append(alarm)
    return groups, alarms, warnings


def _check_layout(pages):
    for page in pages:
        layout = validate_layout(page["widgets"], page.get("width", 1024), page.get("height", 600))
        issues = [*layout["errors"], *(issue for issue in layout["warnings"] if issue["code"] == "control_overlap")]
        if issues:
            raise ValueError(f"「{page['name']}」布局未通过预检。{issues[0]['message']}")


class BindingError(RuntimeError):
    def __init__(self, widget, field, expected, observed):
        missing = observed is None
        reason = "未验证" if missing else "不一致"
        super().__init__(f"{widget['type']} ({widget['x']}, {widget['y']}) 的 {field} {reason}，"
                         f"预期 {expected!r}，回读 {observed!r}。")
        self.details = dict(verification="unverified" if missing else "mismatch",
                            widget_type=widget["type"], x=widget["x"], y=widget["y"],
                            field=field, expected=expected, observed=observed)


def _verify_bindings(expected, found, record_hashes):
    by_box = defaultdict(list)
    for widget in found:
        by_box[geometry(widget)].append(widget)
    for widget in expected:
        kind = widget["type"]
        if kind not in {"bit_switch", "bit_lamp", "numeric", "word_lamp", "set_word", "function_key", "trend_display", "alarm_table"}:
            continue
        box = geometry(widget)
        if len(by_box[box]) != 1:
            raise BindingError(widget, "unique_object", 1, len(by_box[box]))
        actual = by_box[box][0]
        fields = {}
        if kind in {"bit_switch", "bit_lamp", "numeric", "word_lamp", "set_word"}:
            fields["device"] = widget.get("device") or "Local HMI"
            fields["address"] = widget["address"]
        if kind in {"bit_switch", "function_key"}:
            fields["mode"] = widget.get("mode") or widget["properties"]["一般属性"]["1151"]
        if kind in {"trend_display", "alarm_table"}:
            fields["record_sha256"] = record_hashes[box]
        for key, value in fields.items():
            observed = actual.get(key)
            if type(observed) is not type(value) or observed != value:
                raise BindingError(widget, key, value, observed)
        props = actual.get("blob_properties")
        keys = {"numeric": ("input_enabled", "data_format"), "function_key": ("window_no",)}
        for key in keys.get(kind, ()):
            if kind == "numeric" and widget.get("device"):
                tabs = widget["properties"]
                value = tabs["格式"]["1952"] if key == "data_format" else tabs["一般属性"]["1206"]
            else:
                value = widget["blob_properties"][key]
            observed = props.get(key) if isinstance(props, dict) else None
            if type(observed) is not type(value) or observed != value:
                raise BindingError(widget, key, value, observed)


def _verify_page(project, page, actual, record_hashes):
    if not isinstance(actual, dict) or not project or actual.get("project") != project:
        raise RuntimeError("无法核对回读工程，或工程已变化。")
    if actual.get("ok", True) is not True or actual.get("window_no") != page["window_no"]:
        raise RuntimeError("回读窗口编号与规划不一致。")
    found = actual.get("widgets")
    if (not isinstance(found, list) or len(found) != len(page["widgets"])
            or type(actual.get("count")) is not int or actual["count"] != len(found)):
        raise RuntimeError("回读控件数量与规划不一致。")
    if (any(not isinstance(w, dict) or not isinstance(w.get("type"), str) for w in found)
            or Counter(w["type"] for w in found) != Counter(w["type"] for w in page["widgets"])):
        raise RuntimeError("回读控件类型与规划不一致。")

    # Text aligns within its box before insertion and the editor resizes it to its glyphs.
    expected = [resolve_text_widget(w) if w["type"] == "text" else w for w in page["widgets"]]
    if (any(type(w.get(k)) is not int for w in found for k in ("x", "y", "width", "height"))
            or Counter(paste_identity(w, ()) for w in found) != Counter(paste_identity(w, ()) for w in expected)):
        raise RuntimeError("回读控件位置或尺寸与规划不一致。")
    labels = {(w["x"], w["y"]) for w in expected if w["type"] == "text" and w.get("label")}
    if any(not isinstance(w.get("label"), str) for w in found
           if w["type"] == "text" and (w["x"], w["y"]) in labels):
        raise RuntimeError("回读缺少静态文字，无法核对。")
    if Counter(paste_identity(w, labels) for w in found) != Counter(paste_identity(w, labels) for w in expected):
        raise RuntimeError("回读静态文字与规划不一致。")
    _verify_bindings(expected, found, record_hashes)


def _check_import(receipt, project, count):
    indices = receipt.get("indices") if isinstance(receipt, dict) else None
    if (not isinstance(indices, list) or len(indices) != count or receipt.get("ok") is not True
            or receipt.get("project") != project or receipt.get("manager_closed") is not True
            or type(receipt.get("total_count")) is not int
            or any(type(i) is not int or not 1 <= i <= receipt["total_count"] for i in indices)
            or not (receipt.get("write_status") == "verified" or
                    (receipt.get("write_status") == "not_started" and receipt.get("imported_count") == 0))):
        raise RuntimeError("工程取样或报警配置未验证，已停止后续写入。")


def _check_active_page(executor, main, project, number, receipt):
    if (not isinstance(receipt, dict) or receipt.get("ok") is not True
            or receipt.get("project") != project or receipt.get("window_no") != number):
        raise RuntimeError("操作回执未确认目标工程和窗口。")
    # A successful native switch may return the requested number before activation.
    if main is not None:
        active = reader._window_context(reader._editor_title(main), require_page=True,
                                        main_win=main, executor=executor)
        if active["project"] != project or active["window_no"] != number:
            raise RuntimeError("当前活动工程或窗口与规划不一致。")


@serialized
def _write_weintek(executor, backend, table, plan, configure, progress_callback, confirm, confirmation_id):
    pages = plan["pages"]
    warnings = list(plan["warnings"])
    if any(not tag["local"] for tag in table["tags"]):
        warnings.append("外部 PLC 点位已映射到本机地址。四页生成未绑定外部设备，控件、取样和报警使用本机地址。")
    groups, alarms = [], []
    if configure:
        groups, alarms, skipped = _subsystem_records(table, plan["roles"])
        warnings.extend(skipped)
        if len(plan["roles"]["metrics"]) > 1:
            warnings.append(f"取样包含 {len(plan['roles']['metrics'])} 个测量点，趋势页显示首通道「{groups[0]['channels'][0]['name']}」。")
    elif plan["roles"]["metrics"] or plan["roles"]["alarms"]:
        warnings.append("已跳过取样与报警配置，请核对当前工程的第 1 组取样及事件登录。")
    record_hashes = {}
    for page in pages:
        for widget in page["widgets"]:
            checked = executor._validate_widget(widget)
            payloads = executor._prepare_payloads(checked, paste_index=0, stamp_clipboard_id=False, absolute=True)
            if widget["type"] in {"trend_display", "alarm_table"}:
                # Compare the entire calibrated record, excluding the per-copy archive header.
                raw = payloads[0][1]
                start = raw.index(reader._PART_CLASS, 40) + len(reader._PART_CLASS)
                record_hashes[geometry(widget)] = hashlib.sha256(raw[start:]).hexdigest()
    subsystems, windows = {}, []
    with _selected_editor(executor) as main:
        directory = backend.list_project_windows()
        project = directory["project"]
        existing = {w["window_no"]: w for w in directory["windows"]}
        overwrite, create = [], []
        for page in pages:
            number = page["window_no"]
            if number in existing:
                props = backend.get_window_properties(number)
                if (props["width"], props["height"]) != (1024, 600):
                    raise ValueError(f"{number} 号窗口尺寸与 1024×600 不符，请选择其他起始窗口。")
                overwrite.append(dict(window_no=number, name=existing[number].get("name") or props.get("name"),
                                      new_name=page["name"]))
            else:
                create.append(dict(window_no=number, name=page["name"]))
        stamps = backend.overwrite_stamps(project, [w["window_no"] for w in overwrite]) if overwrite else {}
        preview = require_confirmation(
            executor, main, "generate_project_from_tags", project, overwrite,
            confirm=confirm, confirmation_id=confirmation_id, table_id=table["table_id"],
            configure_subsystems=configure, create_windows=create, page_contents=stamps)
        if preview is not None:
            return {**preview, "windows": [], "create_windows": create, "warnings": warnings,
                    "configure_subsystems": configure}
        if groups:
            receipt = backend.import_data_sampling(groups, reuse_existing=True)
            _check_import(receipt, project, len(groups))
            subsystems["sampling"] = receipt
            if receipt["indices"][0] != 1:
                reason = f"本次趋势点属于第 {receipt['indices'][0]} 组取样；趋势控件当前只支持第 1 组。"
                warnings.append(reason)
                for widget in pages[-1]["widgets"]:
                    if widget["type"] == "trend_display":
                        rect = {k: widget[k] for k in ("x", "y", "width", "height")}
                        widget.clear()
                        widget.update(rect, type="text", label="趋势待关联", blob_properties={
                            "font": "黑体", "font_size": 20, "color": "#DCE8F0", "align_in_box": True,
                            "alignment": "置中对齐", "vertical_alignment": "center"})
        if alarms:
            subsystems["alarms"] = backend.import_event_alarms(alarms, reuse_existing=True)
            _check_import(subsystems["alarms"], project, len(alarms))
        # Create navigation destinations before writing any links.
        for page in pages:
            number = page["window_no"]
            if number in existing:
                continue
            try:
                created = backend.create_project_window(number, name=page["name"], width=1024, height=600,
                                                        background_color=page["background_color"])
                if (not isinstance(created, dict) or created.get("project") != project
                        or created.get("window_no") != number):
                    raise RuntimeError("新建窗口回执与目标不符。")
                if created.get("state") == "created_pending_activation":
                    actual = backend.read_active_canvas()
                    if (not isinstance(actual, dict) or actual.get("project") != project
                            or actual.get("window_no") != number or actual.get("count") != 0):
                        return {**created, "ok": False, "windows": [], "subsystems": subsystems,
                                "warnings": warnings, "project": project}
                elif created.get("ok") is not True:
                    raise RuntimeError("未确认创建成功。")
            except (RuntimeError, ValueError, OSError) as exc:
                raise ProjectGenerationError(exc, project, number, windows) from exc
        for page in pages:
            number = page["window_no"]
            pending = False
            try:
                active = backend.switch_project_window(number)
                _check_active_page(executor, main, project, number, active)
                if number in existing:
                    backend.update_window_properties(number, name=page["name"], background_color=page["background_color"])
                    cleared = backend.clear_active_canvas(_approved_page=(project, number, stamps[number]))
                    _check_active_page(executor, main, project, number, cleared)
                receipt = backend.place_widgets(page["widgets"], window_no=number, progress_callback=progress_callback)
                pending = isinstance(receipt, dict) and receipt.get("state") == "pending"
                if not pending and (not isinstance(receipt, dict) or receipt.get("ok", True) is not True
                                    or receipt.get("count") != len(page["widgets"])):
                    raise RuntimeError("未取得完整的控件写入回执，请核对当前画布。")
                actual = backend.read_active_canvas()
                _verify_page(project, page, actual, record_hashes)
            except (RuntimeError, ValueError, OSError) as exc:
                failure = ProjectGenerationError(exc, project, number, windows)
                if pending:
                    return {**receipt, **failure.details, "ok": False,
                            "message": str(failure) + public_text(receipt.get("message", "")),
                            "subsystems": subsystems, "weintek_csv": table["weintek_csv"],
                            "tag_bindings": plan["tag_bindings"], "warnings": warnings}
                raise failure from exc
            windows.append(dict(window_no=number, name=page["name"], count=actual["count"]))
        first = pages[0]["window_no"]
        try:
            _check_active_page(executor, main, project, first, backend.switch_project_window(first))
        except (RuntimeError, ValueError, OSError) as exc:
            warnings.append(f"四页已核对，未确认切回 {first} 号窗口，请勿重复生成。{public_text(exc)}")
    return dict(ok=True, windows=windows, project=project, subsystems=subsystems,
                weintek_csv=table["weintek_csv"],
                tag_bindings=plan["tag_bindings"], warnings=warnings)


def generate_project_from_tags(store, *, weintek, tag_table=None,
                               start_window_no=10, configure_subsystems=True, progress_callback=None,
                               confirm=False, confirmation_id=None, binding_mode="external_pages_only",
                               target_device=None, connections=None, preview_only=False, reviewed_plan=None):
    """外部设备仅新增页。四页演示必须显式选择 local_demo。"""
    from .tag_project_layout import plan_tag_project
    if type(start_window_no) is not int or not 10 <= start_window_no <= 1996:
        raise ValueError("起始窗口号须为 10–1996 的整数。")
    if type(configure_subsystems) is not bool:
        raise ValueError("是否配置子系统须为布尔值。")
    table = store.load(tag_table)
    if binding_mode == "external_pages_only":
        return _append_external(weintek.executor, weintek, table, start_window_no,
                                target_device, connections, progress_callback, preview_only, reviewed_plan)
    if binding_mode != "local_demo" or preview_only:
        raise ValueError("演示模式须显式传入 local_demo，不支持外部预览。")
    plan = plan_tag_project(table, start_window_no=start_window_no, binding_mode=binding_mode)
    _check_layout(plan["pages"])
    result = _write_weintek(weintek.executor, weintek, table, plan, configure_subsystems, progress_callback,
                             confirm, confirmation_id)
    return {**result, "brand": "weintek", "table_id": table["table_id"], "table_name": table["name"],
            "binding_mode": "local_demo" if any(not p["local"] for p in table["tags"]) else "local_hmi",
            "widget_count": sum(window["count"] for window in result["windows"])}


def _directory(backend, project=None):
    data = backend.list_project_windows()
    if (not data.get("project") or project is not None and data["project"] != project
            or not isinstance(data.get("windows"), list) or data.get("complete") is False):
        raise RuntimeError("工程已变更或窗口目录不完整")
    ids = [w["window_no"] for w in data["windows"]]
    if len(ids) != len(set(ids)) or not all(type(n) is int and 0 <= n <= 1999 for n in ids):
        raise RuntimeError("工程窗口目录无效")
    return data, set(ids)


def _scan_originals(backend, main, directory, originals):
    """Read only existing pages. A complete backend index can avoid page switches."""
    project = directory["project"]
    devices = directory.get("plc_devices")
    targets = set(directory.get("navigation_targets", ()))
    targets.update(directory.get("reserved", ()))
    active = directory.get("window_no")
    issues = []
    underlays = None
    if main is not None and directory.get("mode") == "native" and "navigation_targets" not in directory:
        from .ebpro_native_bridge import NativeOperationUnavailable, underlays_native
        ids = {entry["window_no"] for entry in directory["windows"]}
        try:
            underlays = underlays_native(main.ProcessId, backend.executor.ebpro_executable, ids)
        except NativeOperationUnavailable:
            # Interactive legacy preview retains its original, verified settings reader.
            # The strict current-page command never enters this branch.
            pass
    for window in directory["windows"]:
        n = window["window_no"]
        if n not in originals:
            continue
        if window.get("reserved"):
            targets.add(n)
        if n >= 3 and "navigation_targets" not in directory:
            targets.update(underlays[n] if underlays is not None else
                           backend.get_window_properties(n).get("underlay_windows", ()))
        if "navigation_targets" in window:
            targets.update(window["navigation_targets"])
            continue
        if "navigation_targets" in directory:
            continue
        _check_active_page(backend.executor, main, project, n, backend.switch_project_window(n))
        canvas = backend.read_active_canvas(expected_page=(project, n), plc_devices=True)
        if (not canvas or canvas.get("project") != project or canvas.get("window_no") != n
                or canvas.get("count") != len(canvas["widgets"])):
            raise RuntimeError("无法核实旧窗口导航")
        found = canvas.get("plc_devices")
        if found is not None:
            if devices is not None and devices != found:
                raise RuntimeError("扫描期间工程设备表变化")
            devices = found
        if (n == 3 and canvas.get("mode") == "native" and canvas.get("system_fast_selection_only")
                and canvas["count"] == 1 and canvas["widgets"][0].get("type_id") == 0x2C):
            targets.add(3)
            continue
        for w in canvas["widgets"]:
            if w["type"] in {"unknown", "combo_button", "direct_window", "indirect_window", "function_key"}:
                target = (w.get("blob_properties") or {}).get("window_no")
                if type(target) is int and 0 <= target <= 1999:
                    targets.add(target)
                else:
                    issues.append(f"{n} 号窗口存在未核实导航或复合对象，禁止分配新页")
    if active is not None and active in originals and "navigation_targets" not in directory:
        _check_active_page(backend.executor, main, project, active, backend.switch_project_window(active))
    if devices is None:
        from .plc_devices import settings_devices
        devices = settings_devices(backend.executor)
    if any(type(n) is not int or not 0 <= n <= 1999 for n in targets):
        issues.append("旧窗口导航编号不明确")
    return devices or {}, targets, issues


def _complete_external_fields(executor, page, actual):
    """Never fill a readback from a requested value. Use actual panels on unknown archives."""
    from .plc_panels import inspect_panel
    from decimal import Decimal
    planned = {geometry(w): w for w in page["widgets"] if w.get("device")}
    for index, item in enumerate(actual["widgets"], 1):
        widget = planned.get(geometry(item))
        if not widget:
            continue
        tabs = widget.get("properties", {})
        fmt = tabs.get("格式", {})
        props = item.get("blob_properties") or {}
        complete = bool(item.get("device") and item.get("address"))
        if item["type"] == "numeric":
            complete = complete and type(props.get("input_enabled")) is bool and bool(props.get("data_format"))
        elif item["type"] == "bit_switch":
            complete = complete and bool(item.get("mode"))
        if complete and not (set(fmt) - {"1952"}):
            continue
        if item.get("address") and item["address"] != widget["address"]:
            raise BindingError(widget, "address", widget["address"], item["address"])
        fields = inspect_panel(executor, actual, index)
        if (fields.get("safety") != "absent" or fields.get("separate_write")
                or fields.get("restriction") != "无" or fields.get("dynamic")
                or fields.get("conversion", "无") != "无"
                or fields.get("notification", "absent") != "absent"):
            raise RuntimeError("新增控件存在未核实的安全条件、独立写址、动态限制或转换")
        values = dict(device=fields["device"],
                      address=fields.get("primary_read_address") or fields.get("primary_write_address"))
        if item["type"] == "bit_switch":
            values["mode"] = fields["action"]
        if item["type"] == "numeric":
            values["blob_properties"] = dict(input_enabled=fields["input_enabled"],
                                              data_format=fields["data_format"])
            for cid, name in (("1200", "lower"), ("1203", "upper"), ("1197", "decimals")):
                if cid in fmt and (not fields.get("constant") or
                                   Decimal(fields[name]) != Decimal(fmt[cid])):
                    raise BindingError(widget, name, fmt[cid], fields.get(name))
        for key, value in values.items():
            if key == "blob_properties" and isinstance(item.get(key), dict):
                for k, v in item[key].items():
                    if k in value and v is not None and (value[k] != v or type(value[k]) is not type(v)):
                        raise BindingError(widget, k, v, value[k])
                value = {**item[key], **value}
            elif item.get(key) is not None and item[key] != value:
                raise BindingError(widget, key, item[key], value)
            item[key] = value


@serialized
def _append_external(executor, backend, table, start, target, connections, progress, preview_only, reviewed_plan=None):
    from .plc_driver_registry import check_resources
    from .tag_project_layout import plan_tag_project
    fingerprint = check_resources()
    with _selected_editor(executor) as main:
        directory, old = _directory(backend)
        project = directory["project"]
        devices, reserved, gaps = _scan_originals(backend, main, directory, old)
        props = directory.get("screen")
        if not props and old:
            reference = 10 if 10 in old else min((n for n in old if n >= 10), default=None)
            if reference is not None:
                props = backend.get_window_properties(reference)
        if not props:
            gaps.append("缺少工程基本窗口尺寸，预览暂按 1024×600 排版")
            props = dict(width=1024, height=600)
        plan = plan_tag_project(table, start, devices=devices, target_device=target, connections=connections,
                                width=props["width"], height=props["height"], reserved=old | reserved)
        pages = plan["pages"]
        blockers = gaps + plan["blockers"]
        windows, created = [], []
        totals = dict(external_fast_count=0, external_dialog_count=0, local_selection_count=0)
        result = dict(brand="weintek", project=project, table_id=table["table_id"], table_name=table["name"],
                      binding_mode=plan["binding_mode"], first_window_no=plan["first_window_no"],
                      tag_bindings=plan["tag_bindings"], windows=windows, created_windows=created,
                      planned_windows=[p["window_no"] for p in pages], warnings=[], blockers=blockers,
                      subsystems={}, widget_count=0)
        from .plc_estimate import estimate, plan_id
        result["paths"] = estimate(pages, devices)
        result["review_id"] = plan_id(project, table, devices, connections, pages, fingerprint)
        if reviewed_plan is not None and reviewed_plan != result["review_id"]:
            blockers.append("工程、规则、点表或分配结果已变化，请重新预览")
        if not pages and not blockers:
            blockers.append("未规划任何外部控件")
        if not blockers:
            _check_layout(pages)
        if preview_only or blockers:
            return dict(result, **totals, ok=False, state="blocked" if blockers else "preview", pages=pages)
        for page in pages:
            for widget in page["widgets"]:
                checked = executor._validate_widget(widget)
                executor._prepare_payloads(checked, paste_index=0, stamp_clipboard_id=False, absolute=True)

        old_names = {w["window_no"]: w.get("name") for w in directory["windows"]}

        def recheck(scan):
            current, ids = _directory(backend, project)
            if (ids != old.union(created) or check_resources() != fingerprint
                    or current.get("plc_devices") != directory.get("plc_devices")
                    or current.get("navigation_targets") != directory.get("navigation_targets")
                    or any(w.get("name") != old_names[w["window_no"]]
                           for w in current["windows"] if w["window_no"] in old_names)):
                raise RuntimeError("窗口目录或驱动规则已变化，停止生成")
            if scan:
                live, refs, errors = _scan_originals(backend, main, current, old)
                if errors or live != devices or refs != reserved:
                    raise RuntimeError("旧导航或设备表已变化，停止生成")
                if _directory(backend, project)[1] != ids:
                    raise RuntimeError("创建前页号已被占用")

        try:
            # Never call the demo overwrite, clear, import or update paths here.
            for page in pages:
                n = page["window_no"]
                recheck(True)
                receipt = backend.create_project_window(n, **{k: page[k] for k in
                                                       ("name", "width", "height", "background_color")})
                if (not isinstance(receipt, dict) or receipt.get("project") != project
                        or receipt.get("window_no") != n):
                    raise RuntimeError("新增窗口回执不匹配")
                if receipt.get("state") == "created_pending_activation":
                    observed = backend.read_active_canvas()
                    if not observed or (observed.get("project"), observed.get("window_no"), observed.get("count")) != (project, n, 0):
                        raise RuntimeError("新增窗口激活未确认")
                elif receipt.get("ok") is not True:
                    raise RuntimeError("未确认创建成功")
                created.append(n)
            for page in pages:
                n = page["window_no"]
                recheck(n == created[0])
                _check_active_page(executor, main, project, n, backend.switch_project_window(n))
                before = backend.read_active_canvas()
                if (not before or (before.get("project"), before.get("window_no"), before.get("count"))
                        != (project, n, 0) or before.get("widgets") != []):
                    raise RuntimeError("新增页已非空或目标改变，停止写入")
                receipt = backend.place_widgets(page["widgets"], window_no=n, progress_callback=progress)
                if not isinstance(receipt, dict):
                    raise RuntimeError("缺少控件写入回执")
                if receipt.get("state") in {"pending", "pasted_pending_position"}:
                    backend.read_active_canvas()
                    raise RuntimeError("存在未确认写入，请复核现场")
                if receipt.get("ok", True) is not True or receipt.get("count") != len(page["widgets"]):
                    raise RuntimeError("控件写入回执不完整")
                actual = backend.read_active_canvas()
                if not actual or (actual.get("project"), actual.get("window_no")) != (project, n):
                    raise RuntimeError("写后活动窗口不一致")
                _complete_external_fields(executor, page, actual)
                _verify_page(project, page, actual, {})
                counts = {k: receipt.get(k, 0) for k in totals}
                if (not all(type(v) is int and v >= 0 for v in counts.values())
                        or counts["external_fast_count"] + counts["external_dialog_count"]
                        != sum(bool(w.get("device")) for w in page["widgets"])):
                    raise RuntimeError("外部绑定写入路径计数与计划不符")
                for key in totals:
                    totals[key] += counts[key]
                result["widget_count"] += actual["count"]
                windows.append(dict(window_no=n, name=page["name"], count=actual["count"], **counts))
        except Exception as exc:
            failure = ProjectGenerationError(exc, project, n, list(windows))
            failure.details.update(state="needs_review", created_windows=list(created), **totals)
            raise failure from exc
        return dict(result, **totals, ok=True, state="verified")
