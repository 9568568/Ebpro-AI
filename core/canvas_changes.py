"""Snapshot-bound changes. Only the executor can issue and consume a plan."""
from collections import Counter
from copy import deepcopy
import hashlib
import json
import struct
from uuid import uuid4

from .clipboard_translation import exact_records
from .public_messages import public_text
from . import drawing_changes, part_changes, static_text_changes


class ChangeConflict(ValueError):
    def __init__(self, message, **details):
        super().__init__(public_text(message))
        self.details = {"message": str(self), **details}


def digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def record_info(data, records=None):
    """Bind a record to its verified geometry, independent of selection header bytes."""
    if records is None:
        records = exact_records(data)
    if not records:
        return []
    result = []
    for model, offsets, start, end in records:
        if not model["rectangles"]:
            return []
        left, top, right, bottom = (struct.unpack_from("<i", data, offsets[i])[0]
                                    for i in model["rectangles"][0])
        key = (model["kind"], left, top, right-left+1, bottom-top+1)
        raw = data[start:end]
        info = {"fingerprint": hashlib.sha256(raw).hexdigest()}
        if key[0] in ("bit_switch", "bit_lamp") and raw[1:4] == b"\xff\xfe\xff":
            stop = 5 + raw[4] * 2
            if stop <= len(raw):
                info["description"] = raw[5:stop].decode("utf-16-le")
                info["other_fields"] = hashlib.sha256(raw[:1] + raw[stop:]).hexdigest()
        result.append((key, info))
    return result


def geometry(widget):
    return tuple(widget.get(k) for k in ("type", "x", "y", "width", "height"))


def paste_identity(widget, label_points, *, labels=True):
    kind, x, y, width, height = geometry(widget)
    if kind != "text":
        return kind, x, y, width, height
    # Static text is resized to its glyphs when the editor inserts it.
    if labels and (x, y) in label_points:
        label = widget.get("label")
        if label is not None:
            label = label.replace("\r\n", "\n").replace("\r", "\n")
        return kind, x, y, label
    return kind, x, y


def page_snapshot(scope, window_no, keys, identities, layer_order, device_table_hash=None):
    evidence = [scope, window_no, keys, identities, list(layer_order)]
    if device_table_hash is not None:
        evidence.append(device_table_hash)
    return digest(evidence)


def identify(canvas, scope, archive=None, *, verified_records=None, device_table_hash=None):
    widgets = canvas["widgets"]
    records = record_info(archive, verified_records) if archive else []
    keys = [geometry(w) for w in widgets]
    complete = bool(records) and Counter(k for k, _ in records) == Counter(keys)
    by_key = dict(records) if complete else {}
    counts = Counter(keys)
    identities = []
    for w, key in zip(widgets, keys):
        info = by_key.get(key) if counts[key] == 1 else None
        identities.append(info or {"fingerprint": digest(w)})
        if info and "description" in info:
            w["description"] = info["description"]
    verified = complete and all(n == 1 for n in counts.values())
    layers = {key: n for n, (key, _) in enumerate(records)} if verified else {}
    snapshot = page_snapshot(scope, canvas["window_no"], keys, identities, layers, device_table_hash)
    for widget, info in zip(widgets, identities):
        widget["object_ref"] = dict(project=canvas["project"], window_no=canvas["window_no"],
                                    scope=scope, snapshot=snapshot, layer=layers.get(geometry(widget)), **info)
        # Description is already a property of the widget.
        widget["object_ref"].pop("description", None)
    from .part_style_evidence import attach
    result = {**canvas, "snapshot": snapshot, "scope": scope,
              "verified_objects": verified or not widgets and archive == b""}
    return attach(result, archive)


def window_restriction(audit, number):
    numbers = [w["window_no"] for w in audit["windows"]]
    if number not in numbers and not audit.get("complete"):
        return "窗口目录无法完整核对，请人工复核。"
    if number not in numbers:
        raise ValueError("工程中没有目标窗口。")
    if not 10 <= number <= 1999 or number in audit.get("reserved", ()):
        raise ValueError("系统保留窗口不能删除。")
    if number == audit.get("startup"):
        raise ValueError("工程启动页不能删除。")
    if len([n for n in numbers if 10 <= n <= 1999 and n not in audit.get("reserved", ())]) < 2:
        raise ValueError("请至少保留一个可用窗口。")
    for ref in audit["references"]:
        if ref.get("target") == number:
            return "请先解除引用。" + ref["source"]
    if not audit.get("complete") or audit.get("startup") not in numbers:
        return "窗口引用或启动页无法完整核对，请人工复核。"
    return None


NON_BLOCKING_SHAPES = frozenset({"rectangle", "ellipse", "line"})


def selection_point(widget):
    """Use the same point for overlap checks and the actual editor click."""
    kind, x, y, width, height = geometry(widget)
    if kind == "rectangle" and (widget.get("blob_properties") or {}).get("filled") is False:
        return x + width // 2, y  # The hollow center belongs to the object behind it.
    return x + width // 2, y + height // 2


def _lookup(canvas, ref):
    if not isinstance(ref, dict) or not ref.get("fingerprint"):
        raise ValueError("请提供读取画布时返回的控件标识。")
    if any(ref.get(k) != canvas.get(k) for k in ("project", "window_no", "scope", "snapshot")):
        raise ChangeConflict("画布已变化，请重新读取并制定计划。")
    matches = [i for i, w in enumerate(canvas["widgets"]) if w["object_ref"] == ref]
    if len(matches) != 1:
        raise ChangeConflict("无法唯一识别目标控件，请重新核对画布。")
    index = matches[0]
    widget = canvas["widgets"][index]
    kind, x, y, width, height = geometry(widget)
    has_numeric_type = (type(widget.get("type_id")) is int
                        and widget.get("class_name") in ("CPartObject", "CDrawObject"))
    if ((not kind or kind == "unknown") and not has_numeric_type
            or not all(type(v) is int for v in (x, y, width, height))
            or min(width, height) < 1):
        raise ChangeConflict("目标控件的类型或位置无法核对。")
    hit_x, hit_y = selection_point(widget)
    for j, other in enumerate(canvas["widgets"]):
        if j == index:
            continue
        if geometry(other) == geometry(widget):
            raise ChangeConflict("目标位置存在相同类型和尺寸的控件，请人工核对。")
        if other.get("type") in NON_BLOCKING_SHAPES:
            continue
        _, left, top, w, h = geometry(other)
        if any(type(v) is not int for v in (left, top, w, h)):
            if other.get("type") in (None, "unknown", kind):
                raise ChangeConflict("同页有控件的位置无法核对，无法唯一识别目标。")
            continue  # The single-object copy must still match the unique target.
        if left <= hit_x < left + w and top <= hit_y < top + h:
            point = "上边框" if hit_y == y and height > 1 else "中心"
            raise ChangeConflict(f"目标{point}与其他控件重叠，请人工核对。")
    return index


def _scope(audit):
    return digest({k: v for k, v in audit.items() if k != "active"})


def _part_context(page):
    return [page.get(k) for k in ("window_name", "plc_devices", "device_table_hash", "verified_objects")]


def _part_snapshot(page):
    # A stable archive hash alone cannot prove that every binding was decoded.
    from .part_style_evidence import view
    page = view(page)
    return digest([_part_context(page), page["widgets"]])


def _binding_devices(executor, port, canvas, ref, fields, entry, *, applying=False):
    """Bind an update to both its original header and any independent settings evidence."""
    from .plc_address import unverified_register_devices
    from .plc_devices import xd_settings

    header = canvas.get("plc_devices")
    stamp = digest(header)
    if applying:
        if stamp != entry["device_snapshot"]:
            raise ChangeConflict("目标 PLC 设备表已变化，请重新预检。")
        # Normalization can remove leading zeros. Recheck the original lookup
        # even if the planned spelling is now short enough to skip it.
        names = entry.get("settings_targets")
    else:
        entry["device_snapshot"] = stamp
        names = sorted(unverified_register_devices(fields, header))
    if not names:
        return header

    with port.session():
        try:
            settings = xd_settings(executor, header, names)
        except ValueError as exc:
            if applying:
                raise ChangeConflict(str(exc)) from None
            raise
        current = port.canvas()
        _lookup(current, ref)
        if digest(current.get("plc_devices")) != stamp:
            raise ChangeConflict("读取系统参数期间画布设备表已变化，请重新预检。")
    if applying:
        if digest(settings) != entry["settings_snapshot"]:
            raise ChangeConflict("系统参数中的 PLC 设备表已变化，请重新预检。")
    else:
        entry.update(settings_targets=names, settings_snapshot=digest(settings))
    # Do not invent a clipboard signature or upgrade unrelated devices.
    return {**(header or {}), **{name: settings[name] for name in names}}


def plan(executor, port, action, *, object_ref=None, window_no=None, changes=None):
    if action not in ("update_object", "delete_object", "delete_window"):
        raise ValueError("请选择修改控件、删除控件或删除工程窗口。")
    if action != "update_object" and changes is not None:
        raise ValueError("删除计划不能同时指定修改字段。")
    entry = {"plan_id": uuid4().hex, "action": action, "state": "planned", "confirmed": 0}
    if action == "delete_window":
        if object_ref is not None or type(window_no) is not int:
            raise ValueError("删除工程窗口须单独指定窗口编号。")
        with port.session():
            audit = port.window_audit(window_no)
        reason = window_restriction(audit, window_no)
        entry.update(window_no=window_no, project=audit["project"], snapshot=_scope(audit),
                     expected={"absent_window": window_no})
        if reason:
            entry.update(state="needs_review", message=public_text(reason))
    else:
        if window_no is not None:
            raise ValueError("控件计划的窗口由控件标识确定。")
        canvas = port.canvas()
        i = _lookup(canvas, object_ref)
        if action == "update_object":
            executor.validate_dialog_fields(changes, canvas["widgets"][i].get("type"))
            if canvas["widgets"][i].get("type") == "text" and "properties" in changes:
                changes = static_text_changes.normalize(changes, canvas["widgets"][i])
            if canvas["widgets"][i].get("type") in ("line", "rectangle"):
                changes = drawing_changes.normalize(changes, canvas["widgets"][i])
            if canvas["widgets"][i].get("type") in part_changes.FIELDS:
                changes = part_changes.normalize(changes, canvas["widgets"][i])
                if part_changes.style(changes):
                    entry["part_snapshot"] = _part_snapshot(canvas)
            from .plc_address import resolve_widget
            devices = canvas.get("plc_devices")
            if "address" in changes or "安全" in changes.get("properties", {}):
                devices = _binding_devices(executor, port, canvas, object_ref, changes, entry)
            changes = resolve_widget(changes, devices, canvas["widgets"][i])
            if canvas["widgets"][i].get("type") in (None, "unknown") and set(changes) != {"properties"}:
                raise ValueError("该控件类型仅支持通过 properties 指定属性页和字段。")
        entry.update(project=canvas["project"], object_ref=deepcopy(object_ref), changes=deepcopy(changes),
                     expected={"count": canvas["count"] - int(action == "delete_object"),
                               "index": i, **(changes or {})})
    return remember_plan(executor, entry)


def remember_plan(executor, entry):
    journal = executor._change_plans
    if len(journal) >= 256:
        del journal[next(iter(journal))]
    journal[entry["plan_id"]] = entry
    return deepcopy(entry)


def _window_list(audit):
    return [(w["window_no"], w["name"]) for w in audit["windows"]]


def _saved_field(name, value):
    if name == "address":
        area, _, number = value.rpartition("-")
        # Editors may normalize decimal addresses by dropping leading zeros.
        return area, (number.lstrip("0") or "0") if number.isdecimal() else number
    return value.replace("\r\n", "\n")


def _binding_behavior(target, changes):
    """Compare known behavior before/after, with explicit property overrides."""
    props = changes.get("properties") or {}
    general = props.get("一般属性", {})
    expected = {}
    if target["type"] == "numeric":
        old = target.get("blob_properties") or {}
        display = props.get("格式", {})
        expected["input_enabled"] = general.get("1206", general.get("启用输入功能", old.get("input_enabled")))
        expected["data_format"] = display.get("1952", display.get("资料格式", old.get("data_format")))
    elif target["type"] == "bit_switch":
        expected["mode"] = general.get("1151", changes.get("mode", target.get("mode")))
    return {key: value for key, value in expected.items() if value is not None}


def _check_binding(executor, port, before, after, index, changes):
    """Verify the committed external address independently of the fields sent to OK."""
    from .plc_registers import is_register_shorthand
    from .plc_tags import _control_kind

    target, edited = before["widgets"][index], after["widgets"][index]
    props = changes.get("properties") or {}
    bindings = {}
    for prefix, request in (("", changes), ("security_", props.get("安全", {}))):
        if "address" in request:
            device, area, value = executor.dialog_address(request)
            if device != "Local HMI":
                bindings[prefix] = (request, device, area, value)
    if not bindings:
        return None
    if before.get("plc_devices") != after.get("plc_devices"):
        raise ChangeConflict("换址期间 PLC 设备表已变化。")
    behavior = _binding_behavior(target, changes) if "" in bindings else {}

    def check(observed):
        for prefix, (request, device, area, value) in bindings.items():
            name, address = observed.get(prefix + "device"), observed.get(prefix + "address")
            if name and name != device:
                raise ChangeConflict("换址后回读的 PLC 设备与计划不一致。")
            if not address:
                continue
            # Only a returned register area can disambiguate compact names
            # such as D10 from an actual symbolic tag with the same spelling.
            if area is None and "-" in address and is_register_shorthand(value):
                _, area, value = executor.dialog_address(
                    request, register_panel=True, expected_kind="bit" if prefix else _control_kind(target["type"]))
            expected = f"{area}-{value}" if area else value
            if address != expected and (not area or _saved_field("address", address) != _saved_field("address", expected)):
                raise ChangeConflict("换址后回读的 PLC 地址与计划不一致。")
        for field, expected in behavior.items():
            actual = observed.get(field)
            if actual is not None and (actual != expected or type(actual) is not type(expected)):
                raise ChangeConflict(f"换址后回读的 {field} 与计划不一致。")

    keys = [prefix + field for prefix in bindings for field in ("device", "address")]
    observed = {k: edited.get(k) for k in keys}
    observed.update({k: edited.get("mode") if k == "mode" else (edited.get("blob_properties") or {}).get(k)
                     for k in behavior})
    check(observed)
    source = "canvas"
    if any(v is None or v == "" for v in observed.values()):
        # A mixed page may expose only the device name. Read the saved
        # selection in a *new* property dialog, then check page stability.
        read = getattr(port, "read_binding", None)
        panel = read(after, index + 1) if callable(read) else None
        if not isinstance(panel, dict):
            raise ChangeConflict("画布未返回完整 PLC 地址，属性回读未能确认。")
        current = port.canvas()
        if any(current.get(k) != after.get(k) for k in ("project", "window_no", "scope", "snapshot", "plc_devices")):
            raise ChangeConflict("核对 PLC 属性期间画布或设备已变化。")
        primary = "primary_write_address" if edited["type"] == "bit_switch" else "primary_read_address"
        values = dict(device=panel.get("device"), address=panel.get(primary),
                      security_device=panel.get("safety_device"), security_address=panel.get("safety_address"),
                      mode=panel.get("action"), input_enabled=panel.get("input_enabled"),
                      data_format=panel.get("data_format"))
        observed = {k: values[k] for k in observed}
        if any(v is None or v == "" for v in observed.values()):
            raise ChangeConflict("属性窗口未返回完整 PLC 绑定信息。")
        check(observed)
        source = "property_dialog"
    return dict(source=source, **observed)


def _check_text_style(port, after, target, edited, changes, requested):
    target = getattr(port, "original_text", None) or target
    expected = {**(target.get("blob_properties") or {}), **requested}
    label = changes.get("label", target.get("label"))
    observed = edited.get("blob_properties") or {}
    source = "canvas"
    if edited.get("label") is None or expected.keys() - observed.keys():
        # A mixed page can lack fields. Only a fresh, checked copy of the
        # committed object may provide them, never the old selection or request.
        read = getattr(port, "read_static_text", None)
        if not callable(read):
            raise ChangeConflict("静态文字属性回读不完整。")
        _lookup(after, edited["object_ref"])
        picked = read(after, edited)
        if ((edited.get("label") is not None and edited["label"] != picked.get("label"))
                or any((picked.get("blob_properties") or {}).get(k) != v for k, v in observed.items())):
            raise ChangeConflict("静态文字单件回读与画布不一致。")
        edited, observed = picked, picked.get("blob_properties") or {}
        source = "selection"
    if (label is None or edited.get("label") is None
            or _saved_field("label", edited["label"]) != _saved_field("label", label)):
        raise ChangeConflict("静态文字正文回读与计划不一致。")
    for key, value in expected.items():
        actual = observed.get(key)
        if key == "color" and isinstance(actual, str):
            actual, value = actual.upper(), value.upper()
        if type(value) is not type(actual) or actual != value:
            raise ChangeConflict(f"静态文字 {key} 回读与计划不一致。")
    return {"source": source, "blob_properties": dict(observed)}


def _check_part_style(before, after, target, edited, requested):
    if digest(_part_context(before)) != digest(_part_context(after)):
        raise ChangeConflict("外观修改期间页面、设备表或控件识别状态已变化。")
    if not part_changes.anchors_match(edited, target["style_anchors"], target["blob_properties"], requested):
        raise ChangeConflict("文字锚点超出控件边界或未改字体和字号的状态发生移位。")

    def evidence(widget):
        # The edited record and its fingerprint necessarily change. Only the
        # explicitly requested fields may differ in the decoded object.
        row = dict(widget)
        row["layer"] = row.pop("object_ref").get("layer")
        row.pop("record_sha256", None)
        row.pop("style_anchors")  # Already checked independently for each state.
        return row

    expected = evidence(target)
    current = evidence(edited)
    observed = dict(current.get("blob_properties") or {})
    for key in requested:
        if (key.removesuffix("_state_1").endswith("_color") and isinstance(observed.get(key), str)
                and observed[key].startswith("#")):
            observed[key] = observed[key].upper()
    expected["blob_properties"] = {**expected["blob_properties"], **requested}
    current["blob_properties"] = observed
    if digest(current) != digest(expected):
        raise ChangeConflict("控件外观、正文、动作或 PLC 绑定回读与计划不一致。")
    result = {k: edited[k] for k in ("device", "address", "mode", "blob_properties") if k in edited}
    return {"source": "canvas", **result}


def _check_object_result(executor, before, after, index, entry, *, port=None):
    if (any(before[k] != after[k] for k in ("project", "scope", "window_no"))
            or after["count"] != entry["expected"]["count"]):
        raise ChangeConflict("控件数量或窗口与计划不一致。")
    if "part_snapshot" in entry:
        # Template identity may change when a new font or image color adds
        # bytes. Compare complete native records and layers on both sides.
        from .part_style_evidence import view
        before, after = view(before), view(after)
    original, current = before["widgets"], after["widgets"]
    updating = entry["action"] == "update_object"
    readdress = False
    text_style = {}
    drawing_style = {}
    part_style = {}
    if updating:
        target, edited = original[index], current[index]
        changes = entry["changes"]
        if target["type"] == "text":
            text_style = static_text_changes.style(changes)
        elif target["type"] in ("line", "rectangle"):
            drawing_style = drawing_changes.style(changes)
        elif target["type"] in part_changes.FIELDS:
            part_style = part_changes.style(changes)
        # The editor may grow an object to fit its new text or library caption.
        resize = target["type"] == "text" and ("label" in changes or text_style.keys() & {"font", "font_size", "italic"})
        span = 3 if "label_tag" in changes or resize else 5
        if (geometry(edited)[:span] != geometry(target)[:span]
                or edited.get("type_id") != target.get("type_id")
                or edited.get("class_name") != target.get("class_name")):
            raise ChangeConflict("修改后的控件类型或位置与计划不一致。")
        # Explicit per-tab properties are applied last and may override a
        # shorthand field. Otherwise check independent canvas values when present.
        requested = {k: changes[k] for k in ("label", "label_tag", "description", "mode", "device") if k in changes}
        if "address" in changes:
            device, area, number = executor.dialog_address(changes)
            requested["device"] = device
            if device == "Local HMI":
                requested["address"] = f"{area}-{number}" if area else number
            elif set(changes) <= {"device", "address"}:
                from .part_style_evidence import check_offset_change

                readdress = True
                check_offset_change(before, after, index, device, area)
                # Changing the primary address must not edit an existing
                # caption, notification, safety binding or display setting.
                keys = ("description", "label", "label_tag", "security_device", "security_address",
                        "notification_device", "notification_address")
                if target["type"] == "bit_lamp":
                    keys += ("mode",)
                for key in keys:
                    if target.get(key) is not None and target[key] != edited.get(key):
                        raise ChangeConflict(f"换址后回读的 {key} 发生变化。")
                props = edited.get("blob_properties") or {}
                for key, value in (target.get("blob_properties") or {}).items():
                    # Address, input and format allow an independent dialog read below.
                    if key in ("device", "plc_device", "address", "input_enabled", "data_format") or value is None:
                        continue
                    if value != props.get(key) or type(value) is not type(props.get(key)):
                        raise ChangeConflict(f"换址后回读的 {key} 发生变化。")
        for name, value in requested.items():
            actual = edited.get(name)
            if (not changes.get("properties") and actual is not None
                    and _saved_field(name, actual) != _saved_field(name, value)):
                raise ChangeConflict(f"修改后的 {name} 与计划不一致。")
        if (set(changes) == {"description"} and "other_fields" in target["object_ref"]
                and "other_fields" in edited["object_ref"]
                and edited["object_ref"]["other_fields"] != target["object_ref"]["other_fields"]):
            raise ChangeConflict("目标控件的其他内容发生变化。")

    old_siblings = [w for j, w in enumerate(original) if j != index]
    new_siblings = [w for j, w in enumerate(current) if not updating or j != index]
    if part_style or readdress:
        # Even incomplete mixed pages expose more than geometry. Compare all
        # decoded sibling evidence, excluding the shared page snapshot.
        def siblings(rows):
            return digest([{k: v for k, v in row.items() if k != "object_ref"} for row in rows])

        if siblings(old_siblings) != siblings(new_siblings):
            raise ChangeConflict("修改期间其他控件的内容发生变化。")
    if part_style:
        entry["readback"] = _check_part_style(before, after, target, edited, part_style)
    complete = before["verified_objects"] and after["verified_objects"]
    for old, new in zip(old_siblings, new_siblings, strict=True):
        if geometry(old) != geometry(new) or old.get("type_id") != new.get("type_id"):
            raise ChangeConflict("其他控件或图层顺序发生变化。")
        if complete:
            changed = old["object_ref"]["fingerprint"] != new["object_ref"]["fingerprint"]
        else:
            # A page can become fully readable after deletion, or less readable
            # after a device change. Compare the fields available in both.
            changed = any(old.get(k) is not None and new.get(k) is not None and old[k] != new[k]
                          for k in ("description", "label", "address"))
            if (text_style or drawing_style) and old.get("blob_properties"):
                changed |= old["blob_properties"] != new.get("blob_properties")
        if changed:
            raise ChangeConflict("其他控件的内容发生变化。")
    if complete:
        old_layers = [w for w in sorted(original, key=lambda w: w["object_ref"]["layer"])
                      if updating or w is not original[index]]
        new_layers = sorted(current, key=lambda w: w["object_ref"]["layer"])
        for old, new in zip(old_layers, new_layers, strict=True):
            if updating and old is original[index] and new is current[index]:
                continue
            if geometry(old) != geometry(new):
                raise ChangeConflict("其他控件或图层顺序发生变化。")
    if updating and ("address" in changes or "安全" in changes.get("properties", {})):
        if result := _check_binding(executor, port, before, after, index, changes):
            entry["readback"] = result
    if drawing_style:
        observed = edited.get("blob_properties") or {}
        expected = {**target["blob_properties"], **{k: v.lower() for k, v in drawing_style.items()}}
        if observed != expected:
            raise ChangeConflict("图形颜色或原始样式回读与计划不一致。")
        entry["readback"] = {"source": "canvas", "blob_properties": dict(observed)}
    if text_style:
        result = _check_text_style(port, after, target, edited, changes, text_style)
        if "readback" in entry:
            entry["readback"]["text_style"] = result
        else:
            entry["readback"] = result


def apply(executor, port, plan_id, *, confirm=False, cancel=False):
    entry = executor._change_plans.get(plan_id)
    if not entry or entry["state"] != "planned":
        raise ChangeConflict("计划不存在或已结束，请重新核对。", **{
            k: entry[k] for k in ("state", "confirmed", "plan_id") if entry and k in entry})
    if cancel and confirm:
        raise ValueError("请仅选择确认或取消。")
    if cancel:
        entry["state"] = "cancelled"
        return deepcopy(entry)
    if entry["action"].startswith("delete_") and confirm is not True:
        raise ValueError("删除须显式确认。")
    if entry["action"] == "rebind_s7" and confirm is not True:
        raise ValueError("西门子原位换绑须显式确认。")
    if entry["action"] in {"rebind_plc_mw", "rebind_plc_lamp"} and confirm is not True:
        raise ValueError("同区换绑须显式确认。")
    if entry["action"] in {"rebind_plc_mw", "rebind_plc_lamp", "rebind_s7"}:
        from .plc_driver_registry import check_resources
        check_resources()
    writing = False
    try:
        with port.session():
            if entry["action"] in {"rebind_plc_mw", "rebind_plc_lamp"}:
                from .plc_rebind import execute
                execute(executor, entry)
            elif entry["action"] == "rebind_s7":
                from .s7_rebind import execute_rebind
                if execute_rebind(executor, port, entry) == "stopped":
                    entry.update(state="stopped", stop_requested=True)
                    return deepcopy(entry)
            elif entry["action"] == "delete_window":
                number = entry["window_no"]
                audit = port.window_audit(number)
                if number not in {w["window_no"] for w in audit["windows"]}:
                    raise ChangeConflict("目标窗口已变化，请重新制定计划。")
                try:
                    reason = window_restriction(audit, number)
                except ValueError as exc:
                    raise ChangeConflict(str(exc)) from None
                if reason:
                    raise ChangeConflict(reason, state="needs_review", confirmed=0, plan_id=plan_id)
                if _scope(audit) != entry["snapshot"]:
                    raise ChangeConflict("工程窗口或引用已变化，请重新制定计划。")
                if audit["active"] == number:
                    replacement = audit["startup"]
                    writing = True
                    port.switch(replacement)
                    check = port.window_audit(number)
                    if check["active"] != replacement or _scope(check) != entry["snapshot"]:
                        raise ChangeConflict("切换后的工程状态需要复核。")
                    entry["switched_to"] = replacement
                writing = True
                port.delete_window(audit, number)
                after = port.directory()
                if (not after["complete"] or after["scope"] != audit["scope"] or _window_list(after) !=
                        [row for row in _window_list(audit) if row[0] != number]):
                    raise ChangeConflict("删除后窗口目录与计划不一致。")
                entry["confirmed"] = 1
                remaining = port.window_audit()
                if (not remaining["complete"] or remaining["scope"] != audit["scope"]
                        or remaining["startup"] != audit["startup"]
                        or remaining["pages"] != {k:v for k,v in audit["pages"].items() if k != number}
                        or remaining.get("macros") != audit.get("macros")):
                    raise ChangeConflict("删除后其他页面或工程设置发生变化。")
            else:
                before = port.canvas()
                i = _lookup(before, entry["object_ref"])
                target = before["widgets"][i]
                if "part_snapshot" in entry and entry["part_snapshot"] != _part_snapshot(before):
                    raise ChangeConflict("控件外观、绑定或页面证据已变化，请重新核对。")
                if "device_snapshot" in entry:
                    from .plc_address import resolve_widget
                    devices = _binding_devices(executor, port, before, entry["object_ref"],
                                               entry["changes"], entry, applying=True)
                    if resolve_widget(entry["changes"], devices, target) != entry["changes"]:
                        raise ChangeConflict("目标 PLC 驱动或地址已变化，请重新预检。")
                select_style = getattr(port, "select_style", None) if "part_snapshot" in entry else None
                selected = (select_style if callable(select_style) else port.select)(before, target)
                if "settings_targets" in entry:
                    from .plc_devices import check_xd_targets, project_devices
                    selected_devices = project_devices(selected, 1)
                    try:
                        check_xd_targets(selected_devices, entry["settings_targets"])
                    except ValueError as exc:
                        raise ChangeConflict(str(exc)) from None
                writing = True
                port.edit_selected(entry["action"], entry["changes"], target)
                after = port.canvas()
                _check_object_result(executor, before, after, i, entry, port=port)
    except Exception as exc:
        writing = writing or bool(entry.get("attempted"))
        entry["state"] = ("needs_review" if writing or isinstance(exc, ChangeConflict)
                          and exc.details.get("state") == "needs_review" else "stopped")
        if writing:
            # A second pre-existing plan must not continue an uncertain operation.
            for pending in executor._change_plans.values():
                if pending["state"] == "planned" and pending["project"] == entry["project"]:
                    pending["state"] = "stopped"
            reason = public_text(exc) if isinstance(exc, (ValueError, RuntimeError)) else ""
            raise ChangeConflict((reason + " " if reason else "") + "执行结果待复核，请核对工程后重新制定计划。",
                                 state="needs_review", confirmed=entry["confirmed"], plan_id=plan_id,
                                 **({"switched_to": entry["switched_to"]} if "switched_to" in entry else {})) from None
        raise
    entry["state"] = "applied"
    if entry["action"] != "rebind_s7":
        entry["confirmed"] = 1
    return deepcopy(entry)
