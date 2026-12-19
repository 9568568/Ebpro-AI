"""Estimate external bindings in one layout request without touching the editor."""
from collections import defaultdict
from math import ceil, floor

from .ebpro_executor import EBProExecutor
from .plc_batch import binding
from .plc_profile import batch_resources, validate_resources
from .plc_registers import is_register_shorthand


_HINTS = {
    "single_item_group": "同页同设备、同地址区和同样式的控件合并为一次请求。单件仍须走属性窗口。",
    "unsupported_size": "用 get_ebpro_environment 查询 external_styles。尺寸须与标定样式完全一致。",
    "unsupported_style": "保留原样式时核对支持的属性。允许采用预设样式时，用点表和 auto_style=true。",
    "additional_fields": "检查文字、动作和描述。不要为提速删除必要字段。",
    "unsupported_properties": "核对 properties。若无需指定属性页，可用点表和 auto_style=true 选择标定样式。",
    "device_name": "核对工程中的实际设备名。高速路径要求 ASCII 设备名。",
    "unsupported_address": "核对点表地址、数据宽度和驱动范围。未标定偏移须使用属性窗口。",
    "unsupported_binding": "核对驱动和寄存器区。未标定组合须使用属性窗口。",
    "security_binding": "保留安全条件并核对属性窗口。不要为提速移除保护。",
}


def _timed_binding(widget):
    area = (widget.get("address") or "").partition("-")[0]
    if widget["type"] == "bit_lamp":
        return area == "DBnBit" and not widget.get("properties")
    return widget.get("blob_properties") is not None and (
        (widget["type"] == "numeric" and area in ("DBn", "DBDn"))
        or (widget["type"] == "bit_switch" and area == "M"))


def _timing(first, fast, local):
    # Rounded fit to two uninterrupted 421s runs of four S7 pages. The measured
    # (first, fast, local, mean generation seconds) observations were
    # (5,31,82,40.86), (3,17,52,24.35), (4,12,66,30.94), (1,11,62,9.29).
    # This is a planning allowance, not a confidence interval or a timeout.
    seconds = 7.15 * first + 0.14 * fast + 0.01 * local
    return dict(min=floor(seconds * .6), max=ceil(seconds * 1.3),
                basis="按中文 421s 四页 S7 实测粗估整页原生生成，须首件通过。"
                      "不含 AI、网络、保存、重开和编译。续建时不能作为剩余时间。")


def _reason(widget, profiles):
    if not widget.get("device") or (widget.get("properties") or {}).get("安全"):
        return "security_binding"
    if widget.get("blob_properties"):
        return "unsupported_style"
    if any(widget.get(key) is not None for key in ("label", "description", "mode", "label_tag")):
        return "additional_fields"
    if not widget["device"].isascii():
        return "device_name"
    area = widget["address"].partition("-")[0]
    choices = [p for p in profiles if p["area"] == area and p["kind"] == widget["type"]]
    if not choices:
        return "unsupported_binding"
    size = widget["width"], widget["height"]
    matches = [p for p in choices if size in p["sizes"]]
    if not matches:
        return "unsupported_size"
    if not any(p["properties"] == (widget.get("properties") or {}) for p in matches):
        return "unsupported_properties"
    return "unsupported_address"


def performance_plan(widgets):
    """Native-path upper bound. The actual driver, catalog and first piece still need live proof."""
    groups = defaultdict(list)
    fallback = defaultdict(list)
    external = 0
    local = 0
    comparable = True
    with batch_resources():
        for index, raw in enumerate(widgets, 1):
            # A layout with invalid geometry can still return its normal validation report.
            if any(type(raw.get(key)) is not int for key in ("x", "y", "width", "height")):
                comparable = False
                continue
            widget = EBProExecutor._validate_widget({"type": "bit_switch", **raw})
            if not EBProExecutor._has_device_binding(widget):
                local += 1
                if (widget["type"] not in {"text", "rectangle", "line", "function_key", "date_time"}
                        or widget.get("properties") or widget.get("label_tag")):
                    comparable = False
                continue
            external += 1
            comparable = comparable and _timed_binding(widget)
            profiles = validate_resources()
            candidate = binding(widget, profiles)
            if candidate and not candidate.register_area and is_register_shorthand(widget["address"]):
                # Compact register names are also valid tag names. Without
                # live driver evidence, do not count these as fast symbols.
                fallback["unsupported_address"].append(index)
                continue
            if candidate:
                # Register seeds are keyed by group and display. Symbolic types will be
                # resolved by the live catalog and may split an estimated group further.
                groups[candidate.group, candidate.display].append(index)
            else:
                fallback[_reason(widget, profiles)].append(index)
    first = fast = 0
    for indices in groups.values():
        if len(indices) == 1:
            fallback["single_item_group"].extend(indices)
        else:
            first += 1
            fast += len(indices) - 1
    suggestions = [_HINTS[reason] for reason in fallback]
    if fast:
        suggestions.append("保持整页一次生成，首件须在当前工程和窗口回读。完成后核对实际高速与属性窗口计数。")
    estimate = _timing(first, fast, local) if first and comparable and not fallback else None
    if external and not estimate:
        suggestions.append("此组合缺少可比耗时基准，请参考实际回执 timings_ms.generation。")
    return dict(estimate_only=True, external_count=external, fast_candidate_count=fast,
                fast_rate_percent=round(100 * fast / external, 2) if external else None,
                estimated_seconds=estimate, suggestions=suggestions,
                first_piece_count=first, dialog_count=external-fast,
                fallback_reasons=[dict(reason=reason, count=len(indices), widget_indices=indices)
                                  for reason, indices in fallback.items()])
