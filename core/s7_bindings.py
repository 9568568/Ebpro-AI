"""Read-only comparison of requested S7 bindings with an imported tag table."""
from collections import Counter, defaultdict
from typing import Literal, NamedTuple, get_args
from unicodedata import normalize

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from .plc_tags import checked_s7_register, point_aliases, tag_access
from .s7_canvas import S7Page, add_caption_hints, read_s7_page
from .s7_symbolic import SymbolIndex
from .s7_profiles import numeric_rebind_limit, switch_rebind_limit

S7Kind = Literal["bit_lamp", "bit_switch", "numeric", "word_lamp", "set_word"]


class S7Control(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    type: S7Kind
    tag: str | None = Field(default=None, min_length=1, max_length=512)
    label: str | None = Field(default=None, min_length=1, max_length=512)
    input_enabled: StrictBool | None = None
    data_format: str | None = Field(default=None, min_length=1, max_length=64)


class S7Preview(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    device: str = Field(min_length=1, max_length=128)
    addressing: Literal["absolute", "symbolic"]
    controls: list[S7Control] | None = Field(default=None, min_length=1, max_length=500)
    canvas: S7Page | None = None
    tag_table: str | None = None
    baseline_tag_table: str | None = Field(default=None, pattern=r"^tags-[0-9a-f]{20}$")

    @model_validator(mode="after")
    def check_source(self):
        if (self.controls is None) == (self.canvas is None):
            raise ValueError("请提供 controls 或明确指定 canvas 工程和页号，二者只能选一。")
        if self.baseline_tag_table is not None and (
                self.canvas is None or self.addressing != "absolute" or not self.tag_table
                or self.tag_table == self.baseline_tag_table):
            raise ValueError("两版点表对照须指定绝对寻址画布和不同的新、旧点表编号。")
        return self


def _label(text):
    # Preserve separators and indices. Motor[1] and Motor1 may be distinct.
    return normalize("NFKC", text).strip().casefold()


def _writing(control):
    return control.type in {"bit_switch", "set_word"} or (
        control.type == "numeric" and control.input_enabled is not False)


def _check(control, point, addressing):
    """Return the absolute span when known. Symbolic offsets are never inferred."""
    if point["local"]:
        raise ValueError("本机点位不能用于外部设备。")
    access = tag_access(point)
    span = None
    if addressing == "absolute":
        reg = None if point.get("symbolic") else checked_s7_register(point)
        if not reg:
            raise ValueError("缺少已解析的 S7 绝对地址，请使用 address_mode=s7_absolute 重新导入。")
        span = reg.s7_span
    bit = control.type in {"bit_lamp", "bit_switch"}
    if point["kind"] != ("bit" if bit else "word"):
        raise ValueError("控件和点位类型不匹配。")
    if control.input_enabled is not None and control.type != "numeric":
        raise ValueError("仅数值控件可指定 input_enabled。")
    if control.data_format and (bit or control.data_format != point["data_type"]):
        raise ValueError("控件与点位数据格式不一致。")
    if access == "read_only" and _writing(control):
        raise ValueError("只读点位不能用于写入控件。")
    if access == "write_only" and control.type != "set_word":
        raise ValueError("只写点位不能用于需要读取状态或数值的控件。")
    return span


def _flag_overlaps(rows, writers):
    # A byte, a word and a bit can target overlapping storage even when all
    # three editor register strings differ. Report all affected controls.
    # Bit sets avoid allocating a quadratic number of Python set entries when
    # a large page repeats the same command. Count all peers but return eight.
    conflicts = [0] * len(rows)
    for mask in set(writers.values()):
        if mask.bit_count() < 2:
            continue
        remaining = mask
        while remaining:
            bit = remaining & -remaining
            conflicts[bit.bit_length() - 1] |= mask ^ bit
            remaining ^= bit
    for row, peers in zip(rows, conflicts):
        if not peers:
            continue
        count = peers.bit_count()
        sample = []
        while peers and len(sample) < 8:
            bit = peers & -peers
            sample.append(bit.bit_length())
            peers ^= bit
        row.pop("address")
        row.pop("binding_tag")
        row.update(status="conflict", conflict_count=count, conflicts_with=sample,
                   reason="多个写入控件的目标相同或地址范围重叠，请检查是否有意共用。")


def _matches(control, row, tags, labels):
    # Explicit references never fall back to a plausible-looking caption.
    if control is not None and control.tag:
        return tags.get(control.tag.casefold(), []), "tag", control.tag
    if "current" not in row:
        return labels.get(_label(control.label or ""), []), "label", control.label
    # A description and visible label may disagree. Keep both candidates.
    found = {}
    for field in ("description", "label"):
        value = row["current"].get(field)
        if isinstance(value, str) and value.strip():
            for point in labels.get(_label(value), []):
                found.setdefault(point["name"], (point, field, value))
    if not found:
        return [], None, None
    _, source, text = next(iter(found.values()))
    return [entry[0] for entry in found.values()], source, text


def _source_rows(request, read_canvas):
    if request.canvas is None:
        return None, [({}, control) for control in request.controls], []
    summary, rows, widgets = read_s7_page(request.canvas, read_canvas, get_args(S7Kind))
    pairs = []
    for row in rows:
        current = row["current"]
        tag = row.pop("override_tag", None)
        control = None
        if "status" not in row:
            control = S7Control(type=current["type"], tag=tag,
                                input_enabled=current.get("input_enabled") if current["type"] == "numeric" else None,
                                data_format=current.get("data_format") if current["type"] not in {"bit_lamp", "bit_switch"} else None)
        elif tag:
            row["requested_tag"] = tag
        pairs.append((row, control))
    return summary, pairs, widgets


def _rebind_limit(row, summary, request):
    if row["same_binding"]:
        return "设备和地址相同，无需换绑。"
    if request.addressing != "absolute":
        return "符号路径仅供预检，尚未标定原位换绑。"
    if row["current"]["type"] not in ("bit_lamp", "numeric", "bit_switch"):
        return "目前仅支持位灯和已标定的数值框、位开关原位换绑。"
    if request.device not in summary.get("s7_absolute_devices", ()):
        return "画布未核实目标设备的西门子绝对寻址驱动，请检查别名和工程设备配置。"
    if row["writing"] and (row.get("access_inferred") or row["access"] != "read_write"):
        return "可写控件换绑要求点表明确标注 RW 读写权限。"
    if row["current"]["type"] == "bit_switch":
        return switch_rebind_limit(row["current"], row["object_ref"], request.device, row["address"])
    if row["current"]["type"] == "numeric":
        return numeric_rebind_limit(row["current"], row["object_ref"], request.device, row["address"])
    if not row["object_ref"].get("s7_other_fields"):
        return "原设备或位灯样式未经核实，无法校验换绑后保留的字段。"
    if not row["address"].startswith(("I-", "Q-", "M-", "DBnBit-")):
        return "位灯换绑仅支持已核实的 I、Q、M、DBnBit 四个目标区。"
    return None


def _current_point(control, points):
    """Audit the existing address independently of the proposed change."""
    if not points:
        return dict(status="not_listed", reason="本次点表未列出该设备的对应绝对地址。")
    if len(points) != 1:
        return dict(status="ambiguous", candidate_count=len(points),
                    candidates=[p["name"] for p in points[:8]])
    point = points[0]
    try:
        _check(control, point, "absolute")
    except ValueError as exc:
        return dict(status="blocked", reason=str(exc))
    comment = point.get("comment", "")
    result = dict(status="matched", tag=point["name"], plc_address=point["original_address"],
                  comment=comment[:512], access=tag_access(point),
                  device_source="table" if point.get("device") else "request")
    if len(comment) > 512:
        result["comment_truncated"] = True
    return result


def _device_points(table, device):
    for point in table["tags"]:
        if not point.get("device") or point["device"].casefold() == device.casefold():
            yield point


class _Version(NamedTuple):
    addresses: dict
    names: dict
    words_by_byte: dict


def _version_index(table, device):
    """Never compare local demo allocations or incomplete device exports."""
    addresses, names, words = defaultdict(list), {}, defaultdict(list)
    for point in _device_points(table, device):
        reg = None if point["local"] or point.get("symbolic") else checked_s7_register(point)
        if not reg:
            raise ValueError("两版对照需要已解析的西门子绝对地址点表，请核对设备和导入模式。")
        addresses[point["register_address"]].append(point)
        names[point["name"].casefold()] = point
        # A BOOL may share a byte with a BYTE, WORD or DWORD even when
        # their EBPro register strings differ. Keep data blocks distinct.
        span = reg.s7_span
        if span.bits > 1:
            for byte in range(span.start // 8, (span.start + span.bits) // 8):
                words[span.area, byte].append(point["name"])
    if not names:
        raise ValueError("点表中没有当前设备可对照的绝对地址，请检查设备别名。")
    return _Version(addresses, names, words)


def _table_change(address, control, old, new, aliases):
    """Trace a verified control through the old address, then the exact name.

    This independent report never supplies a tag selector or a planned edit.
    """
    previous = old.addresses
    addresses, names = new.addresses, new.names
    old_point = _current_point(control, previous.get(address, ()))
    result = dict(baseline_point=old_point)
    if old_point["status"] != "matched":
        return dict(result, status=old_point["status"], reason=old_point.get("reason") or "旧表中该地址不唯一。")
    name = old_point["tag"]
    target = names.get(name.casefold())
    at_old_address = addresses.get(address, ())
    if len(at_old_address) > 1:
        return dict(result, status="ambiguous", reason="新表中原地址对应多条记录，请核对设备列。")
    if at_old_address and at_old_address[0]["name"] != name:
        result["reused_by"] = at_old_address[0]["name"]
    if not target:
        return dict(result, status="missing", reason="新表中没有原点位名，请核对是否改名或删除。")
    if target["name"] != name:
        return dict(result, status="ambiguous", reason="新旧点位名大小写不同，请核对原表。")
    if len(aliases[name.casefold()]) != 1:
        return dict(result, status="ambiguous", reason="新表中该名称同时是其他点位的地址，请核对别名。")
    destination = target["register_address"]
    new_point = _current_point(control, addresses[destination])
    if new_point["status"] != "matched":
        return dict(result, status=new_point["status"],
                    reason=new_point.get("reason") or "新表中同名点位的目标地址不唯一。")
    result.update(target_point=new_point, target_register=destination,
                  verify_device="request" in (old_point["device_source"], new_point["device_source"]),
                  access_changed=old_point["access"] != new_point["access"],
                  comment_changed=previous[address][0].get("comment", "") != target.get("comment", ""))
    for side, point in (("source", previous[address][0]), ("target", target)):
        if side == "target" and destination == address:
            break
        span = checked_s7_register(point).s7_span
        for version, table in (("baseline", old), ("current", new)):
            shared = list(dict.fromkeys(
                tag for byte in range(span.start // 8, (span.start + span.bits + 7) // 8)
                for tag in table.words_by_byte.get((span.area, byte), ()) if tag != name))
            if shared:
                result.setdefault("shared_words", []).append(
                    dict(side=side, version=version, tags=shared))
    if destination == address:
        return dict(result, status="unchanged")
    if destination in previous:
        result["formerly_used_by"] = [p["name"] for p in previous[destination]]
    return dict(result, status="moved")


def _selector(tags, point):
    # A name can also be another point's address. Only return a selector
    # that resolves uniquely through the very same index as an explicit tag.
    return next((s for s in (point["name"], point["original_address"], point["address"])
                 if len(tags[s.casefold()]) == 1 and len(s) <= 512), None)


def s7_point_options(store, *, table_id, device, addressing, control, canvas_row=None):
    """Desktop picker for one control. Always preview the full page after selection."""
    if addressing not in ("absolute", "symbolic") or not table_id or not device.strip():
        raise ValueError("请先指定点表、目标设备和寻址方式。")
    control = S7Control.model_validate(control)
    points = list(_device_points(store.load(table_id), device))
    tags = defaultdict(list)
    symbols = SymbolIndex() if addressing == "symbolic" else None
    for point in points:
        if symbols:
            symbols.add(point)
        for alias in point_aliases(point):
            tags[alias].append(point)
    options = []
    for point in points:
        info = {}
        selector = _selector(tags, point)
        try:
            if selector is None:
                raise ValueError("名称和地址均有别名冲突，请先在点表中消除歧义。")
            if symbols and not symbols.describe(point, info):
                raise ValueError(info["reason"])
            _check(control, point, addressing)
        except ValueError as exc:
            selector, reason = None, str(exc)
        else:
            reason = ""
        limit = None
        if (selector and canvas_row and addressing == "absolute"
                and control.type in ("bit_switch", "numeric")):
            current, ref = canvas_row["current"], canvas_row["object_ref"]
            if _writing(control) and point.get("access") != "read_write":
                limit = "可写控件换绑要求点表明确标注 RW 读写权限。"
            else:
                check = switch_rebind_limit if control.type == "bit_switch" else numeric_rebind_limit
                limit = check(current, ref, device, point["register_address"])
        options.append(dict(name=point["name"], address=point["original_address"],
                            register=point.get("register_address", ""), device=point.get("device", ""),
                            data_type=point.get("plc_data_type") or point["data_type"],
                            comment=point.get("comment", ""), access=tag_access(point),
                            selector=selector, reason=reason, rebind_limit=limit))
    return options


def preview_s7_bindings(store, request: S7Preview, *, read_canvas=None):
    """Read the table first. Only an explicit canvas request can access the editor."""
    device = request.device
    if not device.isprintable() or device.casefold() == "local hmi":
        raise ValueError("请指定工程中的西门子外部设备名称。")
    table = store.load(request.tag_table)
    comparison = None
    if request.baseline_tag_table:
        baseline = store.load(request.baseline_tag_table)
        comparison = (_version_index(baseline, device), _version_index(table, device))
    summary, pairs, widgets = _source_rows(request, read_canvas)
    tags, labels = defaultdict(list), defaultdict(list)
    symbols = SymbolIndex() if request.addressing == "symbolic" else None
    # Only look up addresses proved by the S7 reader for this exact device.
    # A local demo address, tag name or symbolic path must never enter this index.
    audit = []
    if summary and request.addressing == "absolute" and device in summary.get("s7_absolute_devices", ()):
        audit = [(row, control) for row, control in pairs
                 if control and row["current"]["device"] == device and (
                     control.type == "bit_lamp" and row["object_ref"].get("s7_other_fields")
                     or control.type == "numeric" and row["object_ref"].get("s7_numeric_verified") is True
                     or control.type == "bit_switch" and row["object_ref"].get("s7_switch_verified") is True)]
    existing = {row["current"]["address"]: [] for row, _ in audit}
    for point in _device_points(table, device):
        if symbols:
            symbols.add(point)
        if existing and point.get("register_address") in existing:
            existing[point["register_address"]].append(point)
        for alias in point_aliases(point):
            tags[alias].append(point)
        for alias in {_label(point["name"]), _label(point.get("comment", ""))} - {""}:
            labels[alias].append(point)

    rows, writers = [], defaultdict(int)
    for index, (row, control) in enumerate(pairs, 1):
        row["index"] = index
        rows.append(row)
        if control is None:
            # Keep a partial readback useful for manual inspection, but never
            # emit a device address or binding selector from unverified data.
            if row.get("requested_tag"):
                continue
            hints, _, _ = _matches(None, row, tags, labels)
            if hints:
                row.update(review_names=[p["name"] for p in hints[:8]], review_count=len(hints))
            continue
        row.update(control=control.model_dump(exclude_none=True), writing=_writing(control))
        matches, source, text = _matches(control, row, tags, labels)
        if not matches:
            row.update(status="unmatched", reason="当前设备下找不到唯一对应的点位名称、地址或注释。")
            if symbols and not control.tag:
                current = row.get("current", {})
                symbols.hint(row, control.label, current.get("description"), current.get("label"))
            continue
        if len(matches) > 1:
            row.update(status="ambiguous", candidate_count=len(matches),
                       candidates=[p["name"] for p in matches[:8]])
            continue
        point = matches[0]
        selector = _selector(tags, point)
        if selector is None:
            row.update(status="ambiguous", reason="名称和地址均有别名冲突，请在点表中使用唯一名称。")
            continue
        row.update(tag=point["name"], plc_address=point["original_address"],
                   table_device=point.get("device"), device_source="table" if point.get("device") else "request",
                   data_type=point["data_type"], access=tag_access(point),
                   matched_from=source, matched_by="tag" if control.tag else (
                       "name" if _label(point["name"]) == _label(text) else "comment"))
        try:
            if symbols and not symbols.describe(point, row):
                continue
            span = _check(control, point, request.addressing)
        except ValueError as exc:
            row.update(status="blocked", reason=str(exc))
            continue
        row.update(status="candidate", binding_tag=selector,
                   address=point.get("register_address") or point["address"])
        if control.type == "numeric" and control.input_enabled is False:
            row["generation_limit"] = (
                "只读数值显示须明确禁用输入，未标定组合通过属性窗口设置。"
                "生成后请核对 input_enabled 为 false。")
        if span:
            row["storage_bits"] = span.bits
        if row["writing"]:
            if not point.get("access"):
                row["access_inferred"] = True
            marker = 1 << (index - 1)
            if span:
                for bit in range(span.start, span.start + span.bits):
                    writers[span.area, bit] |= marker
            else:
                writers[point["address"].casefold()] |= marker
    _flag_overlaps(rows, writers)
    report = dict(preview_only=True, editor_verified=False, table_id=table["table_id"], device=device,
                  addressing=request.addressing, total=len(rows),
                  counts=dict(Counter(r["status"] for r in rows)), rows=rows)
    if summary is not None:
        report["canvas"] = summary
        if comparison:
            report["baseline_tag_table"] = request.baseline_tag_table
            for row, control in audit:
                change = _table_change(row["current"]["address"], control, *comparison, tags)
                row["table_change"] = change
                if change["status"] == "moved":
                    point = comparison[1].names[change["target_point"]["tag"].casefold()]
                    proposal = dict(row, address=change["target_register"], same_binding=False,
                                    writing=_writing(control), access=tag_access(point),
                                    access_inferred=not point.get("access"))
                    if limit := _rebind_limit(proposal, summary, request):
                        change["rebind_limit"] = limit
            summary["table_change_counts"] = dict(Counter(
                row["table_change"]["status"] for row, _ in audit))
        if audit:
            for row, control in audit:
                row["current_point"] = _current_point(control, existing[row["current"]["address"]])
                if (row["current_point"]["status"] == "matched" and row["status"] == "candidate"
                        and row.get("matched_from") in ("description", "label")
                        and row["address"] != row["current"]["address"]):
                    row["caption_mismatch"] = True
            summary["current_point_counts"] = dict(Counter(
                row["current_point"]["status"] for row, _ in audit))
        add_caption_hints(rows, widgets, lambda text: labels.get(_label(text), []))
        for row in rows:
            if row["status"] == "candidate":
                current = row["current"]
                row["same_binding"] = (current["device"] == device and current["address"] == row["address"])
                limit = _rebind_limit(row, summary, request)
                row["can_plan_rebind"] = limit is None
                if limit:
                    row["rebind_limit"] = limit
    return report
