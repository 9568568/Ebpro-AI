"""Inspect one explicitly selected editor page for read-only S7 matching."""
from collections import Counter

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from .canvas_changes import ChangeConflict, digest, geometry

# The exact-record reader accepts at most 1024 objects per archive.
MAX_PAGE_CONTROLS = 1024


class S7Override(BaseModel):
    model_config = ConfigDict(extra="forbid")
    object_ref: dict
    tag: str = Field(min_length=1, max_length=512)


class S7Page(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project: str = Field(min_length=1, max_length=512)
    window_no: StrictInt = Field(ge=0, le=1999)
    snapshot: str | None = Field(default=None, min_length=1, max_length=128)
    scope: str | None = Field(default=None, min_length=1, max_length=128)
    overrides: list[S7Override] = Field(default_factory=list, max_length=MAX_PAGE_CONTROLS)

    @model_validator(mode="after")
    def check_target(self):
        if not self.project.strip() or (self.scope is None) != (self.snapshot is None):
            raise ValueError("请填写工程名。复核指定画布时须同时提供 scope 和 snapshot。")
        if any(not entry.tag.strip() or not entry.object_ref for entry in self.overrides):
            raise ValueError("逐件指定点位需要完整的 object_ref 和非空 tag。")
        return self


_OBSERVED = ("type", "x", "y", "width", "height", "description", "label", "device",
             "address", "mode", "security_device", "security_address", "write_device", "write_address")


def _verified(canvas, widgets):
    if canvas.get("verified_objects") is not True:
        return False
    layers, boxes = set(), set()
    for widget in widgets:
        ref = widget.get("object_ref")
        if (not isinstance(ref, dict) or not isinstance(ref.get("fingerprint"), str)
                or not ref["fingerprint"] or type(ref.get("layer")) is not int
                or type(ref.get("window_no")) is not int
                or any(ref.get(k) != canvas[k] for k in ("project", "window_no", "scope", "snapshot"))):
            return False
        box = geometry(widget)
        if not all(type(v) is int for v in box[1:]) or min(box[3:]) < 1:
            return False
        layers.add(ref["layer"])
        boxes.add(box)
    return layers == set(range(len(widgets))) and len(boxes) == len(widgets)


def read_s7_page(target, read_canvas, supported_types):
    """Use a single fresh read. Never switch pages or accept a client-supplied canvas."""
    if read_canvas is None:
        raise ValueError("当前入口不支持活动画布读取。")
    overrides = {}
    scope, snapshot = target.scope, target.snapshot
    for override in target.overrides:
        ref = override.object_ref
        if (ref.get("project") != target.project or type(ref.get("window_no")) is not int
                or ref["window_no"] != target.window_no
                or any(not isinstance(ref.get(k), str) or not ref[k] for k in ("scope", "snapshot", "fingerprint"))):
            raise ChangeConflict("指定控件的工程、页号或快照信息不完整或不匹配。")
        if scope is None:
            scope, snapshot = ref["scope"], ref["snapshot"]
        if (scope, snapshot) != (ref["scope"], ref["snapshot"]):
            raise ChangeConflict("指定控件来自不同的画布快照，请重新读取。")
        key = digest(ref)
        if key in overrides:
            raise ValueError("同一控件只能指定一次 tag。")
        overrides[key] = override.tag.strip()
    canvas = read_canvas(expected_page=(target.project, target.window_no), expected_scope=scope,
                         s7_evidence=True)
    if not isinstance(canvas, dict) or canvas.get("ok", True) is not True:
        raise RuntimeError("无法读取活动画布。")
    if (canvas.get("project") != target.project or type(canvas.get("window_no")) is not int
            or canvas["window_no"] != target.window_no):
        raise ChangeConflict("当前工程或活动页与预检目标不一致，请重新选窗。")
    if any(not isinstance(canvas.get(k), str) or not canvas[k] for k in ("scope", "snapshot")):
        raise ChangeConflict("缺少画布快照或实例标识，无法核对本次读取。")
    if snapshot is not None and (snapshot != canvas["snapshot"] or scope != canvas["scope"]):
        raise ChangeConflict("画布或编辑器实例已变化，请重新读取画布。")
    widgets = canvas.get("widgets")
    if (not isinstance(widgets, list) or type(canvas.get("count")) is not int or canvas["count"] != len(widgets)
            or any(not isinstance(w, dict) or "type" not in w
                   or w["type"] is not None and not isinstance(w["type"], str) for w in widgets)):
        raise RuntimeError("画布回读数量或控件类型不完整，已停止预检。")
    # Clipboard-only reads may leave a class undecoded (type=None). Count it
    # separately, keep readable fields for review and disable all selectors.
    verified = all(w["type"] not in (None, "", "unknown") for w in widgets) and _verified(canvas, widgets)
    if not verified and target.overrides:
        raise ChangeConflict("无法核对画布中的对象标识，不能指定逐件点位。")

    rows, skipped = [], Counter()
    for index, widget in enumerate(widgets, 1):
        kind = widget["type"] or "unknown"
        if kind not in supported_types:
            skipped[kind] += 1
            continue
        if len(rows) >= MAX_PAGE_CONTROLS:
            raise ValueError(f"当前页可关联控件超过 {MAX_PAGE_CONTROLS} 件，未生成不完整预检。")
        current = {k: widget[k] for k in _OBSERVED if k in widget}
        props = widget.get("blob_properties")
        if isinstance(props, dict):
            current.update({k: props[k] for k in ("input_enabled", "data_format", "write_address",
                                                  "security_address", "security_condition") if k in props})
        row = dict(canvas_index=index, current=current)
        rows.append(row)
        if verified:
            ref = widget["object_ref"]
            row["object_ref"] = ref
            if overrides and (tag := overrides.pop(digest(ref), None)):
                row["override_tag"] = tag
        if not verified:
            row.update(status="unverified", reason="整页对象标识未通过核对。")
        elif any(not isinstance(current.get(k), str) or not current[k].strip() for k in ("device", "address")):
            row.update(status="unverified", reason="未读到原设备或原地址。")
        elif kind == "numeric" and type(current.get("input_enabled")) is not bool:
            row.update(status="unverified", reason="未读到数值控件的输入权限。")
        elif kind in {"numeric", "word_lamp", "set_word"} and (
                not isinstance(current.get("data_format"), str) or not current["data_format"].strip()):
            row.update(status="unverified", reason="未读到控件数据格式。")
    if overrides:
        raise ChangeConflict("指定的控件已变化、属于其他工程或不支持关联，请重新读取。")
    summary = {k: canvas[k] for k in ("project", "window_no", "snapshot", "scope", "count")}
    summary.update(verified_objects=verified, skipped=dict(skipped))
    if verified and canvas.get("s7_absolute_devices"):
        summary["s7_absolute_devices"] = canvas["s7_absolute_devices"]
    return summary, rows, widgets


def _box(widget):
    _, x, y, w, h = geometry(widget)
    if all(type(n) is int for n in (x, y, w, h)) and w > 0 and h > 0:
        return x, y, x + w, y + h
    return None


def add_caption_hints(rows, widgets, lookup):
    """Show nearby static captions for human review only, never as binding inputs."""
    if len(widgets) > MAX_PAGE_CONTROLS or not any(w["type"] == "text" for w in widgets):
        return
    objects = []
    for index, widget in enumerate(widgets, 1):
        if widget["type"] in {"rectangle", "ellipse", "line", "polygon"}:
            continue
        if bounds := _box(widget):
            objects.append((index, widget, bounds))
    for row in rows:
        if (row["status"] not in {"unmatched", "unverified"} or row.get("review_names")
                or row.get("control", {}).get("tag") or row.get("requested_tag")):
            continue
        bounds = _box(row["current"])
        if not bounds:
            continue
        x, y, right, bottom = bounds
        nearest = {}
        for index, widget, (x0, y0, x1, y1) in objects:
            # Only direct neighbours with at least half of the shorter edge
            # aligned. Do not jump past another widget to find a matching label.
            if (0 <= x - x1 <= 96 and
                    2 * (min(bottom, y1) - max(y, y0)) >= min(bottom-y, y1-y0)):
                side, gap = "left", x - x1
            elif (0 <= y - y1 <= 48 and
                  2 * (min(right, x1) - max(x, x0)) >= min(right-x, x1-x0)):
                side, gap = "above", y - y1
            else:
                continue
            previous = nearest.get(side)
            if previous is None or gap < previous[0]:
                nearest[side] = (gap, index, widget)
            elif gap == previous[0]:
                nearest[side] = (gap, None, None)  # tied, no reliable neighbour
        for side, (gap, index, widget) in nearest.items():
            if not widget or widget["type"] != "text":
                continue
            label = widget.get("label")
            if not isinstance(label, str) or not 1 <= len(label.strip()) <= 512:
                continue
            matches = lookup(label)
            if matches:
                row.setdefault("caption_hints", []).append(dict(
                    canvas_index=index, side=side, gap_px=gap, label=label,
                    review_names=[p["name"] for p in matches[:8]], review_count=len(matches)))
