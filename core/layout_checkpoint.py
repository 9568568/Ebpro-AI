"""Append-only layout checkpoints. Never retry a paste or store project content."""
from collections import Counter
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import stat
import struct
from tempfile import NamedTemporaryFile

from . import ebpro_canvas_reader as reader, plc_profile
from .canvas_changes import ChangeConflict, digest, geometry
from .local_selection import PLAIN, header_size, local_export, selection, verify_prefix
from .plc_devices import project_devices
from .static_text_blob import resolve_text_widget


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}")
_BOUND = {"bit_switch", "bit_lamp", "numeric"}
_SUPPORTED = _BOUND | {"rectangle", "ellipse", "line", "date_time", "text", "function_key"}


class LayoutStopped(RuntimeError):
    """Cooperative stop after a verified prefix has been durably recorded."""

    def __init__(self, confirmed_count, total_count):
        self.confirmed_count = confirmed_count
        self.total_count = total_count
        super().__init__(f"已在断点停止，核实 {confirmed_count}/{total_count} 件。")


def _fields(widget):
    kind = widget["type"]
    props = widget.get("blob_properties") or {}
    tabs = widget.get("properties") or {}
    general = tabs.get("一般属性") or {}
    if (kind not in _SUPPORTED or widget.get("label_tag") or tabs.get("安全")
            or props.get("security_enabled") or props.get("security_address") or props.get("image_asset_id")):
        raise ValueError("断点生成不支持此控件、图片、文字标签或安全条件。")
    if kind == "text":
        return {"label": widget.get("label") or "文字"}
    if kind == "function_key":
        if widget.get("mode") != "切换基本窗口" or type(props.get("window_no")) is not int:
            raise ValueError("断点生成的功能键须指定切换基本窗口和目标页。")
        return {"mode": widget["mode"], "window_no": props["window_no"]}
    if kind not in _BOUND:
        return {}
    if not widget.get("address"):
        raise ValueError("断点生成须明确控件地址。")
    fields = dict(device=widget.get("device") or "Local HMI", address=widget["address"])
    if kind == "numeric":
        enabled = general.get("1206", props.get("input_enabled", True))
        fmt = tabs.get("格式", {}).get("1952", props.get("data_format", "16-bit Unsigned"))
        if type(enabled) is not bool or not isinstance(fmt, str):
            raise ValueError("断点生成须明确数值格式及输入权限。")
        fields.update(input_enabled=enabled, data_format=fmt)
    elif kind == "bit_switch":
        action = general.get("1151", widget.get("mode"))
        if not action:
            raise ValueError("断点生成须明确位开关动作。")
        fields.update(mode=action)
    return fields


def _clock_view(raw, entries):
    # 421s exported different +179..181 bytes for unchanged clocks across
    # two project copies. Normalize only our comparison copy, after matching
    # the native record, class boundary, clock geometry and both guards.
    if not any(row[0] == 0x4A for row in entries):
        return raw
    data = bytearray(raw)
    for (start, end), row in zip(_spans(raw, entries), entries, strict=True):
        if row[0] != 0x4A:
            continue
        if (end-start < 200 or not raw.startswith(reader._CLOCK_PREFIX, start)
                or reader._SHORT_RECT.unpack_from(raw, start+44) != tuple(row[1:])
                or raw[start+164:start+179] != bytes.fromhex("000000010000000100000100000400")
                or raw[start+182:start+184] != bytes(2)
                or raw[start+186:start+200] != bytes(8) + b"\1" + bytes(5)):
            raise ChangeConflict("断点时钟控件的记录、几何或保护字段不符。")
        data[start+179:start+182] = bytes(3)
    return bytes(data)


def _reopened_digest(raw):
    # Four 421s before/reopened page pairs differed at 10:14 (editor
    # source). Only a newly selected process/session may use this digest.
    return reader._archive_digest(raw[:10] + bytes(4) + raw[14:] if raw else raw)


def _active_page(executor, main):
    return reader._window_context(reader._editor_title(main), require_page=True,
                                  main_win=main, executor=executor)


def _capture(executor, number):
    """Read the active page without a clipboard fallback or an editor write."""
    with reader._editor(executor) as (_, main):
        page = _active_page(executor, main)
        if not page["project"] or page["window_no"] != number:
            raise ChangeConflict("断点目标与当前活动窗口不一致。")
        scope = reader._object_scope(main, page["project"])
        entries = reader._native_or_unavailable(executor, main, reader.enumerate_canvas_native, number)
        raw = reader._native_or_unavailable(executor, main, reader.read_canvas_native, number)
        if (_active_page(executor, main) != page or reader._object_scope(main, page["project"]) != scope
                or not isinstance(entries, list) or not isinstance(raw, bytes) or bool(entries) != bool(raw)):
            raise ChangeConflict("断点核验期间工程发生变化或无法完整读取原生画布。")
        return page, scope, entries, raw


def _safe_path(inbox, key, *, create=False):
    root = Path(inbox).resolve()
    folder = root / "_layout_checkpoints"
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"layout-{key}.json"
    for item in (folder, path):
        try:
            meta = item.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(meta.st_mode) or getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or item == folder and not stat.S_ISDIR(meta.st_mode)
                or item == path and not stat.S_ISREG(meta.st_mode)):
            raise ValueError("断点文件或目录不可用。")
    return path


def _spans(raw, entries):
    """Require one unambiguous, ordered MFC record per native enumeration row."""
    candidates = []
    for cls, pattern in ((reader._DRAW_CLASS, reader._DRAW_REFERENCE),
                         (reader._PART_CLASS, reader._MIXED_PART_REFERENCE)):
        pos = raw.find(cls, 86)
        if pos < 0:
            continue
        first = pos + len(cls)
        candidates.append((pos, first))
        candidates.extend((m.start(), m.end()) for m in pattern.finditer(raw, first+1)
                          if cls == reader._DRAW_CLASS or raw[m.end()] in reader._PART_TYPES)
    candidates.sort()
    if len(candidates) != len(entries) or candidates[0][0] != header_size(raw):
        raise ChangeConflict("断点归档记录数量或边界无法核实。")
    classes, spans = {}, []
    for i, (pos, start) in enumerate(candidates):
        kind = entries[i][0]
        cls = reader._DRAW_CLASS if kind in reader._DRAW_TYPES else reader._PART_CLASS
        # The supported checkpoint types are all flat. Each first class
        # declaration consumes an extra MFC index, including the first one.
        if cls in classes:
            marker = struct.pack("<H", 0x8000 | classes[cls])
        else:
            classes[cls] = i + len(classes) + 1
            marker = cls
        end = candidates[i+1][0] if i+1 < len(candidates) else len(raw)
        if start >= end or raw[start] != kind or raw[pos:start] != marker:
            raise ChangeConflict(f"断点第 {i+1} 件的归档边界或类引用不明确。")
        spans.append((start, end))
    return spans


def _signed_blob(executor, widget, signature, raw, span):
    """Verify the exact requested profile, not just any style with this PLC address."""
    from . import external_plc_blob

    profile = plc_profile.match(widget, plc_profile.validate_resources(), signature=signature)
    styled = widget.get("blob_properties") is not None or widget.get("mode")
    # Stock S7 lamps have a separate, calibrated register encoder. Require
    # it to reproduce every byte of the observed record from a local frame.
    lamp = (widget["type"] == "bit_lamp" and signature == external_plc_blob._S7_LAMP_DRIVER.hex()
            and not styled and not widget.get("properties")
            and all(widget.get(k) is None for k in ("description", "label", "label_tag")))
    if not lamp and (not profile or styled and "style" not in profile):
        raise ChangeConflict("断点外部控件的样式或地址未获签名核实。")
    device, offset = widget["device"], widget["address"].partition("-")[2]
    start, end = span
    body = raw[start:end]
    frame = plc_profile.frame(executor, widget)
    single = (raw[:6] + b"\1\0" + raw[8:24] + frame[24:40] + raw[40:header_size(raw)-2]
              + b"\1\0" + reader._PART_CLASS + body)
    try:
        if lamp:
            if (plc_profile.template("bit_lamp") != external_plc_blob.QUALIFIED_TEMPLATE_HASHES["bit_lamp"]
                    or plc_profile.single(single, "bit_lamp", device)[0] != signature
                    or not external_plc_blob.matches_register_seed("bit_lamp", frame, seed=single, device=device,
                                                                   seed_address=widget["address"])):
                raise ValueError
        elif "style" in profile:
            from .plc_styled import confirm
            confirm(profile, single, frame, device, offset)
        elif plc_profile.describe(single, frame, widget["type"], device, offset) != profile["shape"]:
            raise ValueError
    except (ValueError, struct.error) as exc:
        raise ChangeConflict("断点外部控件的样式、地址或受保护字段与签名不符。") from exc
    # For whole-page comparison only. This value must never be pasted.
    return frame[:PLAIN] + reader._PART_CLASS + body


def _validate_request(widgets, window_no, checkpoint_id, resume=False):
    if (not isinstance(checkpoint_id, str) or not _ID.fullmatch(checkpoint_id)
            or type(window_no) is not int or not 0 <= window_no <= 65535 or type(resume) is not bool
            or not widgets):
        raise ValueError("断点须提供目标页和 1–48 位字母数字、下划线或短横线标识，首位须为字母或数字。")


class _CheckpointProof:
    """The same read-only proof is required for a status check and a real resume."""

    def __init__(self, executor, widgets, window_no, checkpoint_id, page, scope):
        self.executor, self.number, self.key = executor, window_no, checkpoint_id
        self.widgets = deepcopy(widgets)
        self.fields = [_fields(w) for w in widgets]
        self.positions = [geometry(resolve_text_widget(w) if w["type"] == "text" else w) for w in widgets]
        self.path = _safe_path(executor.asset_inbox, checkpoint_id)
        self.page, self.scope = page, scope
        self.request = digest([checkpoint_id, self.page, self.widgets])
        self.confirmed = self.resumed = 0
        self.state = None

    def _restore(self):
        self.state = self._load()
        self.confirmed = self.state["confirmed"]

    def _load(self):
        try:
            if self.path.stat().st_size > 4096:
                raise ValueError
            data = json.loads(self.path.read_bytes())
            checksum = data.pop("checksum")
            if (checksum != digest(data) or data["version"] != 1
                    or type(data["confirmed"]) is not int or data["confirmed"] < 0
                    or type(data["size"]) is not int or data["size"] < 0
                    or any(not re.fullmatch("[0-9a-f]{64}", data[k]) for k in ("archive", "reopened", "scope"))
                    or not re.fullmatch("[0-9a-f]{32}" if data["confirmed"] else "", data["bounds"])):
                raise ValueError
            request = data["request"]
        except (OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ChangeConflict("断点不存在或已损坏，请核对工作区和原编号。", reason="invalid_checkpoint") from exc
        if request != self.request or data["confirmed"] > len(self.widgets):
            raise ChangeConflict("断点与工程、窗口或完整请求不匹配。", reason="request_mismatch")
        return data

    def _previous(self, raw, count):
        """Rebuild only the former envelope and count, never a widget byte."""
        previous = raw
        if count > self.confirmed:
            previous = b""
            if self.confirmed:
                start = header_size(raw)
                if not start < self.state["size"] < len(raw):
                    raise ChangeConflict("断点的原有归档长度与当前画布不一致。")
                previous = (raw[:24] + bytes.fromhex(self.state["bounds"]) + raw[40:start-2]
                            + struct.pack("<H", self.confirmed) + raw[start:self.state["size"]])
        current = digest(self.scope) == self.state["scope"]
        match = (reader._archive_digest(previous) == self.state["archive"] if current else
                 _reopened_digest(previous) == self.state["reopened"])
        if len(previous) != self.state["size"] or not match:
            raise ChangeConflict("断点记录的原有控件、设备表或图层已改变，请复核画布。")
        return previous

    @plc_profile.batch_resources()
    def _verify(self, entries, raw, *, recover):
        count = len(entries)
        if not self.confirmed <= count <= len(self.widgets):
            raise ChangeConflict("当前画布数量与断点不符，禁止重复生成。")
        if raw:
            verify_prefix(raw, self.number, count)
            raw = _clock_view(raw, entries)
        previous = self._previous(raw, count)
        if not count:
            return raw
        native = reader._canvas_from_entries(self.page, entries)["widgets"]
        records = reader.parse_clipboard_objects(raw, fields=True)["widgets"]
        devices = project_devices(raw, count)
        if devices is None or len(records) != count:
            raise ChangeConflict("断点无法核对完整设备表或控件清单。")
        multiplicity = Counter(map(geometry, native))
        signed, spans = {}, None
        for i, (row, observed) in enumerate(zip(native, records, strict=True)):
            expected = self.positions[i]
            n = 3 if expected[0] == "text" else 5
            if geometry(row) != geometry(observed) or geometry(row)[:n] != expected[:n] or row["type_id"] != observed["type_id"]:
                raise ChangeConflict(f"断点第 {i+1} 件的类型、位置或图层无法核对。")
            widget = self.widgets[i]
            for key, expected_value in self.fields[i].items():
                value = observed.get(key, (observed.get("blob_properties") or {}).get(key))
                if key == "label" and isinstance(value, str):
                    value = value.replace("\r\n", "\n").replace("\r", "\n")
                    expected_value = expected_value.replace("\r\n", "\n").replace("\r", "\n")
                if type(value) is not type(expected_value) or value != expected_value:
                    raise ChangeConflict(f"断点第 {i+1} 件 {key} 未验证或不一致。")
            if widget.get("device"):
                device = devices.get(widget["device"])
                if not device or multiplicity[expected] != 1:
                    raise ChangeConflict(f"断点第 {i+1} 件设备或目标位置无法唯一核实。")
                if (widget.get("blob_properties") is not None or widget.get("mode")
                        or recover and i >= self.confirmed):
                    if spans is None:
                        spans = _spans(raw, entries)
                    signed[i] = _signed_blob(self.executor, widget, device["signature"], raw, spans[i])
        if recover and count > self.confirmed:
            self._prove_tail(entries, raw, previous, signed)
        return raw

    def _prove_tail(self, entries, raw, previous, signed):
        """A missing receipt can be replaced only by a full independent byte comparison."""
        from .local_part_batch import _verify_page
        tail = self.widgets[self.confirmed:len(entries)]
        blobs = []
        for i, widget in enumerate(tail, self.confirmed):
            if i in signed:
                blobs.append(signed[i])
                continue
            if widget["type"] == "date_time":
                # An unacknowledged 421s clock also differs from its source
                # template outside the known volatile range. Never guess it.
                raise ChangeConflict("断点后有未确认的日期时间控件，请人工核对当前画布。",
                                     reason="unverified_clock")
            if widget.get("device") or widget.get("properties") or widget.get("blob_properties") is None:
                raise ChangeConflict("断点后存在未确认的属性或外部控件，已停止，请先核对画布。")
            if widget["type"] == "text":
                # The editor sizes labels to glyphs. We already checked the
                # requested origin, text and both live geometries in _verify.
                # Re-encode the original style at that origin and compare the
                # complete record, including styles outside exact_records().
                _, left, top, right, bottom = entries[i]
                if not (0 <= left <= right <= 65535 and 0 <= top <= bottom <= 65535):
                    raise ChangeConflict("断点后静态文字的尺寸无法核实。")
                resolved = resolve_text_widget(widget)
                widget = dict(resolved, width=right-left+1, height=bottom-top+1,
                              blob_properties=dict(resolved["blob_properties"], align_in_box=False))
            (_, blob), = self.executor._prepare_payloads(widget, absolute=True, stamp_clipboard_id=False)
            blobs.append(blob)
        prefix = local_export(previous) if previous else None
        expected = selection(blobs, prefix=prefix, entries=entries[:self.confirmed])
        _verify_page(self.number, local_export(raw), expected, self.widgets[:len(entries)])


class LayoutCheckpoint(_CheckpointProof):
    """Called under the executor lock, with validated, resolved widgets."""

    def __init__(self, executor, widgets, window_no, checkpoint_id, resume=False, *, expected_scope=None):
        _validate_request(widgets, window_no, checkpoint_id, resume)
        page, scope, entries, raw = _capture(executor, window_no)
        if expected_scope is not None and digest([page, scope]) != expected_scope:
            raise ChangeConflict("预检后工程或活动窗口已变化，未开始写入。")
        super().__init__(executor, widgets, window_no, checkpoint_id, page, scope)
        if not resume:
            if self.path.exists() or entries or raw:
                raise ChangeConflict("新建断点要求空白页和未使用的标识。已有任务请核对后使用原请求续建。")
            self._save(0, b"")
            return
        self._restore()
        raw = self._verify(entries, raw, recover=True)
        if len(entries) > self.confirmed or digest(self.scope) != self.state["scope"]:
            self._save(len(entries), raw)
        self.resumed = self.confirmed

    def _save(self, count, raw):
        data = dict(version=1, request=self.request, confirmed=count, size=len(raw),
                    bounds=raw[24:40].hex(), archive=reader._archive_digest(raw),
                    scope=digest(self.scope), reopened=_reopened_digest(raw))
        path = _safe_path(self.executor.asset_inbox, self.key, create=True)
        if path != self.path or self.state is not None and self._load() != self.state:
            raise ChangeConflict("断点已被其他任务更改，请重新核对。")
        tmp = None
        try:
            with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                tmp = Path(stream.name)
                stream.write(json.dumps(dict(data, checksum=digest(data))).encode())
                stream.flush()
                os.fsync(stream.fileno())
            if self.state is None:
                # Publish only if no process has claimed this ID in the meantime.
                if os.name == "nt":
                    tmp.rename(path)
                else:
                    os.link(tmp, path)
            else:
                tmp.replace(path)
        finally:
            if tmp:
                tmp.unlink(missing_ok=True)
        self.state, self.confirmed = data, count

    def check_target(self, main):
        """Pin this run's project, page and MDI child without exporting the canvas again."""
        if (_active_page(self.executor, main) != self.page
                or reader._object_scope(main, self.page["project"]) != self.scope):
            raise ChangeConflict("断点目标工程或活动窗口已变化，已停止后续写入。")

    def record(self, count):
        page, scope, entries, raw = _capture(self.executor, self.number)
        if page != self.page or scope != self.scope or type(count) is not int or len(entries) != count:
            raise ChangeConflict("断点目标工程、窗口或控件数量发生变化。")
        raw = self._verify(entries, raw, recover=False)
        if count > self.confirmed:
            self._save(count, raw)

    def report_progress(self, callback):
        """Publish only a verified, committed prefix. Completion beats a racing stop."""
        if callback is not None:
            try:
                callback(self.confirmed, len(self.widgets))
            except LayoutStopped:
                if self.confirmed < len(self.widgets):
                    raise

    def summary(self):
        return dict(checkpoint_id=self.key, confirmed_count=self.confirmed, total_count=len(self.widgets),
                    resumed_count=self.resumed, state="verified" if self.confirmed == len(self.widgets) else "in_progress")


def _query_widgets(widgets, raw, count):
    """Resolve only from the captured project table. Never open System Settings."""
    from .plc_address import resolve_widget

    if not raw:
        # Blank pages have no device table. A new request still goes through
        # the normal live driver checks before the first write.
        return widgets
    devices = project_devices(raw, count)
    if devices is None:
        raise ChangeConflict("无法核实当前工程的设备表。")
    for w in widgets:
        if (w.get("device") and w.get("blob_properties") is not None
                and devices.get(w["device"], {}).get("driver") != "s7"):
            raise ChangeConflict("无法核实样式所需的 S7 绝对寻址设备。")
    return [resolve_widget(w, devices) for w in widgets]


def _query_error(exc):
    # Never return a raw window title, local path, binding or template data.
    if isinstance(exc, ChangeConflict):
        return exc.details.get("reason", "canvas_conflict"), str(exc)
    code = getattr(exc, "details", {}).get("reason")
    if code == "modal_dialog" or "对话框" in str(exc) or "弹窗" in str(exc):
        return "modal_dialog", "编辑器有待处理的弹窗。请核对已放置的控件和弹窗内容，人工处理后重新查询。"
    if code == "editor_unresponsive":
        return code, "编辑器无响应，请等待恢复后重新查询。"
    if code in ("access_denied", "elevation_mismatch"):
        return code, "无法访问编辑器，请核对进程权限后重新查询。"
    if isinstance(exc, OSError):
        return "read_failed", "无法读取断点或画布，请核对工作区、文件权限和编辑器状态。"
    return "unverified", "无法独立证明当前进度，请核对原工程、当前页、完整请求和最后写入的控件。"


def inspect_checkpoint(executor, widgets, window_no, checkpoint_id):
    """Under the executor lock, inspect a complete bound request without advancing its checkpoint."""
    _validate_request(widgets, window_no, checkpoint_id)
    if executor.paste_mode == "clipboard" or executor.base_x or executor.base_y or executor.cascade_step:
        raise ValueError("断点查询需要原生画布和无偏移的绝对坐标。")
    checked, _, _ = executor._prepare_layout(widgets, window_no)
    result = dict(checkpoint_id=checkpoint_id, window_no=window_no, read_only=True,
                  total_count=len(checked), observed_count=None, recorded_count=None,
                  confirmed_count=None, recovered_count=None, remaining_count=None)
    try:
        page, scope, entries, raw = _capture(executor, window_no)
        count = result["observed_count"] = len(entries)
        widgets = _query_widgets(checked, raw, count)
        proof = _CheckpointProof(executor, widgets, window_no, checkpoint_id, page, scope)
        try:
            proof.path.stat()
        except FileNotFoundError:
            result["recorded_count"] = 0
            if count:
                raise ChangeConflict("找不到当前编号的断点且画布非空，请核对原编号和工作区。",
                                     reason="missing_checkpoint")
            return dict(result, state="not_started", next_action="generate", reason_code="empty_page",
                        reason="当前页为空且该编号无断点。可以用完整请求新建，写入前仍需通过设备检查。",
                        confirmed_count=0, recovered_count=0, remaining_count=len(checked))
        proof._restore()
        result["recorded_count"] = proof.confirmed
        proof._verify(entries, raw, recover=True)
        if proof._load() != proof.state:
            raise ChangeConflict("查询期间断点已变化，请重新查询。", reason="checkpoint_changed")
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, IndexError, struct.error) as exc:
        code, reason = _query_error(exc)
        return dict(result, state="needs_review", next_action="review", reason_code=code,
                    reason=reason + " 请勿直接重贴。")
    recovered = count - proof.confirmed
    result.update(confirmed_count=count, recovered_count=recovered, remaining_count=len(checked) - count)
    if count == len(checked) and not recovered:
        return dict(result, state="verified", next_action="done", reason_code="complete",
                    reason="断点与当前画布相符，无需再次写入。请另行核实工程保存状态。")
    reason = "已独立核实缺失回执的控件，进度尚未补记。" if recovered else "断点与当前进度相符。"
    return dict(result, state="resumable", next_action="resume",
                reason_code="unrecorded_tail" if recovered else "partial",
                reason=reason + "请用原编号和完整原请求加 resume=true 续建，勿仅提交剩余控件。")
