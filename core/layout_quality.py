"""Read-only geometry and style risks for a structurally verified page."""
from collections import defaultdict

from .layout_validator import _intersection, navigation_target, validate_layout


_RISKS = {
    "text_clip", "text_measurement_unavailable", "missing_font_glyph", "numeric_display_overflow",
    "effective_out_of_bounds", "clock_auto_resize", "small_touch_target", "control_overlap",
    "low_foreground_contrast", "missing_navigation_target", "static_nav_downgrade",
}
_RECT = ("x", "y", "width", "height")
_ALIGNED = {"bit_lamp", "numeric", "bit_switch", "function_key"}
_FOREGROUND = _ALIGNED | {"text", "date_time"}


def _alignment(group, warn):
    """Only flag an isolated offset from two or more exactly aligned, equal-size peers."""
    for axis in (0, 1):
        cross = 1 - axis
        lines = defaultdict(list)
        for index, box in group:
            lines[box[axis]].append((index, box))
        for pos, members in lines.items():
            if len(members) != 1:
                continue
            (index, box), = members
            for anchor, peers in lines.items():
                if len(peers) < 2 or not 3 <= abs(pos - anchor) <= min(8, box[axis + 2] // 4):
                    continue
                if all(abs(other[cross] - box[cross]) >= box[cross + 2] for _, other in peers):
                    warn("alignment_drift", index, peers[0][0])
                    break


def assess_quality(verified, native, size, numbers):
    """Pair already verified request styles with native bounds, never expose page content."""
    widgets, issues, fonts, obstacles = [], [], [], []
    targets, groups = set(), defaultdict(list)
    count = labeled = dual = lamps = 0

    def warn(code, index, other=None):
        nonlocal count
        count += 1
        if len(issues) < 20:
            item = dict(code=code, index=index)
            if other is not None and other != index:
                item["other_index"] = other
            issues.append(item)

    for index, (expected, actual) in enumerate(zip(verified, native, strict=True), 1):
        kind = expected["type"]
        props = dict(expected.get("blob_properties") or {})
        if kind == "text":
            # Native coordinates already include the resolved alignment and font.
            props.pop("align_in_box", None)
            props.pop("auto_font", None)
        box = tuple(actual[key] for key in _RECT)
        widget = {**expected, **dict(zip(_RECT, box)), "blob_properties": props}
        widgets.append(widget)
        if kind in _ALIGNED:
            groups[kind, box[2:]].append((index, box))
        if kind in _FOREGROUND or (kind == "rectangle" and props.get("filled", "fill_color" in props)):
            obstacles.append((index, kind, box))
        if (target := navigation_target(widget)) is not None:
            targets.add(target)
        if kind == "bit_lamp":
            lamps += 1
        font = props.get("font_size")
        if kind in ("bit_switch", "function_key", "bit_lamp") and props.get("label_enabled") is not False:
            first = bool((widget.get("label") or "").strip())
            second = bool((props.get("label_state_1") or "").strip())
            if first or second:
                font = props.get("label_size")
                if kind != "bit_lamp":
                    labeled += 1
                    if first and second:
                        dual += 1
                    else:
                        warn("button_state_label_missing", index)
        if type(font) is int:
            fonts.append(font)
            if font < 12:
                warn("small_font", index)

    report = validate_layout(widgets, *size, window_numbers=numbers, checkpointed=True)
    for issue in report["errors"] + report["warnings"]:
        code = issue["code"]
        if code in _RISKS:
            first = issue.get("widget_index") or issue["widget_indices"][0]
            warn(code, first, issue.get("other_widget_index") or issue.get("background_widget_index"))

    # Decoration behind a lamp and multiple displays of the same address are intentional.
    for i, kind, box in obstacles:
        if kind != "bit_lamp":
            continue
        area = box[2] * box[3]
        for j, other, peer in obstacles:
            if other in {"bit_lamp", "rectangle"} and j <= i:
                continue
            threshold = area * .5 if other == "rectangle" else min(area, peer[2] * peer[3]) * .15
            if _intersection(box, peer) >= threshold:
                warn("lamp_overlap", i, j)
    for group in groups.values():
        if len(group) >= 3:
            _alignment(group, warn)

    return dict(state="needs_review" if count else "clear", issue_count=count, issues=issues,
                min_font_size=min(fonts, default=None), lamp_count=lamps, labeled_button_count=labeled,
                dual_label_count=dual, navigation_target_count=len(targets))
