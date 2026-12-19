"""Strict, opt-in current-page append. No activation, fallback, save, or retry."""
import struct

from . import ebpro_native_bridge as bridge
from .ebpro_canvas_reader import parse_clipboard_objects, _PART_CLASS
from .ebpro_executor import serialized
from .plc_baseline import stable, verify_page
from .plc_driver_registry import checked_profiles, check_resources
from .plc_profile import batch_resources, describe, digest, encode, frame, match, single


@batch_resources()
def page_records(raw, number):
    parsed = parse_clipboard_objects(raw, fields=True)
    page = verify_page(raw, dict(scope="active", window_no=number, widgets=parsed["widgets"]))
    return page, parsed["widgets"], [raw[s:e] for s, e in page.spans]


def rectangle(w):
    return w["x"], w["y"], w["x"] + w["width"], w["y"] + w["height"]


def _verified_display(ex, page, record, row, profiles, signature):
    """A readable address is not proof that an existing part is a calibrated display."""
    props = row.get("blob_properties") or {}
    if props.get("input_enabled") is not False or not props.get("data_format"):
        raise ValueError("静默追加要求逐件核实原有数值显示的输入权限和资料格式")
    widget = {k: row[k] for k in ("type", "device", "address", "x", "y", "width", "height")}
    widget["properties"] = {"一般属性": {"1206": False}, "格式": {"1952": props["data_format"]}}
    profile = match(widget, profiles, signature=signature)
    if not profile or profile["shape"]["part"] != 30:
        raise ValueError("原有数值显示的尺寸、地址或格式未获高速标定")
    local = frame(ex, widget)
    raw = page.raw
    sample = raw[:24] + local[24:40] + raw[40:page.marker-2] + b"\x01\x00" + _PART_CLASS + record
    offset = widget["address"].partition("-")[2]
    if describe(sample, local, "numeric", widget["device"], offset) != profile["shape"]:
        raise ValueError("原有数值显示的保护字段不符")
    return profile, sample, local


@batch_resources()
def prepare(ex, raw, number, widgets, props):
    if not 1 <= len(widgets) <= 50 or props["underlay_windows"]:
        raise ValueError("静默追加仅支持无底层窗口的 1–50 件")
    profiles, fingerprint = checked_profiles()
    page, existing, records = page_records(raw, number)
    if not existing or len(existing) + len(widgets) > 1024:
        raise ValueError("缺少首件或超出容量")
    if any(o.get("address") is None or o.get("device") is None or o["type_id"] != 30 for o in existing):
        raise ValueError("静默追加要求全部原件均可核实")
    source = existing[0]
    from .plc_devices import project_devices
    devices = project_devices(raw, len(existing)) or {}
    signature = devices.get(source["device"], {}).get("signature")
    if not signature:
        raise ValueError("首件驱动签名未知")
    if any(o["device"] != source["device"] for o in existing):
        raise ValueError("只允许已核实的同一设备")
    known = {(o.get("device"), o.get("address")) for o in existing}
    boxes = [rectangle(o) for o in existing]
    blobs, predictions = [], []
    if len(known) != len(existing):
        raise ValueError("原有外部地址重复")
    source_profile, seed, source_frame = _verified_display(ex, page, records[0], source, profiles, signature)
    for row, record in zip(existing[1:], records[1:], strict=True):
        _verified_display(ex, page, record, row, profiles, signature)
    for widget in widgets:
        w = ex._validate_widget(widget)
        p = match(w, profiles, signature=signature)
        if p != source_profile or source["device"] != w["device"]:
            raise ValueError("静默路径缺少同组已核实首件")
        key = w["device"], w["address"]
        x, y, r, b = rectangle(w)
        if (key in known or x < 0 or y < 0 or r > props["width"] or b > props["height"]
                or any(x < right and r > left and y < bottom and b > top for left, top, right, bottom in boxes)):
            raise ValueError("静默目标地址重复、越界或重叠")
        boxes.append((x, y, r, b))
        known.add(key)
        blob = encode(p, seed, source_frame, frame(ex, w), w["device"],
                      source["address"].split("-")[1], w["address"].split("-")[1])
        predictions.append(single(blob, w["type"], w["device"])[1])
        blobs.append(ex._stamp_unique_clipboard_id(blob))
    return fingerprint, page.device_hash, blobs, records + predictions


def merged_numeric(ex, blobs, number):
    """Only a single, flat CPartObject class. Round-trip before dispatch."""
    if not blobs or len(blobs) > 50:
        raise ValueError("合并件数越界")
    first = blobs[0]
    pos = first.index(_PART_CLASS)
    if any(b.find(_PART_CLASS) != pos or b.count(_PART_CLASS) != 1
           or b[14:24] != first[14:24] or b[40:pos] != first[40:pos]
           or b[pos+len(_PART_CLASS)] != 30 for b in blobs):
        raise ValueError("设备表、页面或记录类型变化，拒绝合并")
    header = bytearray(first[:pos])
    bounds = [struct.unpack_from("<4i", b, 24) for b in blobs]
    struct.pack_into("<H", header, pos-2, len(blobs))
    struct.pack_into("<4i", header, 24, *(op(v) for v, op in zip(zip(*bounds), (min,min,max,max))))
    records = [b[pos+len(_PART_CLASS):] for b in blobs]
    raw = ex._stamp_unique_clipboard_id(bytes(header) + _PART_CLASS + b"\x01\x80".join(records))
    if page_records(raw, number)[2] != records:
        raise ValueError("多选归档边界复核失败")
    return raw


@serialized
def append_verified(ex, widgets, *, window_no, snapshot):
    import win32gui as gui
    if not ex.requested_instance:
        raise ValueError("必须选择编辑器实例")
    hwnd, pid = ex.requested_instance
    ex._verify_editor_target(hwnd, pid)
    title = gui.GetWindowText(hwnd)
    args = pid, ex.ebpro_executable, window_no
    before = bridge.active_archive_native(*args)
    if digest(stable(before)) != snapshot:
        raise ValueError("当前页快照过期")
    props = bridge.get_window_properties_native(*args)
    fp, devices, blobs, expected = prepare(ex, before, window_no, widgets, props)
    # Only the 50-display selection with two existing displays passed
    # independent 421s reopen/compile qualification.
    profiles, live_fp = checked_profiles()
    if live_fp != fp:
        raise RuntimeError("标定资源变化")
    merged = (len(blobs) == 50 and len(expected) == 52 and
              all(len(w["address"].split("-")[1]) == 3 and (w["width"], w["height"]) == (144, 39)
                  and 50 in (match(w, profiles) or {}).get("merge_counts", ()) for w in widgets))
    outgoing = [merged_numeric(ex, blobs, window_no)] if merged else blobs
    ex._verify_editor_target(hwnd, pid)
    if check_resources() != fp or props != bridge.get_window_properties_native(*args):
        raise RuntimeError("写前资源或窗口属性变化")
    try:
        receipt = bridge.paste_blobs_native(pid, ex.ebpro_executable, outgoing, window_no=window_no,
                                           active_guard=(title, before))
        ex._verify_editor_target(hwnd, pid)
        page, observed, records = page_records(bridge.active_archive_native(*args), window_no)
        if (receipt["active_window"] != window_no or receipt["pasted"] != len(outgoing)
                or records != expected or page.device_hash != devices
                or any((a.get("address"), a.get("device")) != (w["address"], w["device"])
                       for a, w in zip(observed[-len(widgets):], widgets, strict=True))):
            raise RuntimeError("静默追加回读不一致")
    except Exception as exc:
        raise RuntimeError("needs_review，已停止，请核对当前页，禁止重复写入") from exc
    return dict(ok=True, count=len(blobs), external_fast_count=len(blobs), external_dialog_count=0,
                native_archives=len(outgoing))
