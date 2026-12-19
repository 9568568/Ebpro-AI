"""Check planned control geometry and text before writing a page."""
from __future__ import annotations

import re

from pywintypes import error as WindowsError

from .ascii_blob import ascii_preview
from .bit_switch_blob import MODES as BIT_SWITCH_MODES
from .date_time_blob import clock_extent
from .hmi_roles import NUMERIC_VALUE, mode_family, mode_label
from .numeric_blob import _windows_font_extent, numeric_extent, numeric_preview, required_signed_integer_slots
from .public_messages import public_text
from .label_layout import HORIZONTAL_NAMES
from .layout_errors import field_issue
from .static_text_blob import _missing_font_glyphs, resolve_text_widget, text_lines
from .set_word_blob import MODES as SET_WORD_MODES, NON_BUTTON_MODES

_BUTTONS = {"bit_switch", "function_key", "set_word", "combo_button", "multi_state_switch"}
_INTERACTIVE = _BUTTONS | {"numeric", "ascii", "option_list", "slider", "alarm_table", "trend_display",
                           "history_data_display", "event_display", "recipe_view", "operation_log", "xy_plot", "table",
                           "direct_window", "indirect_window", "moving_shape"}
_LABEL_CONTROLS = _BUTTONS | {"bit_lamp", "word_lamp"}
_VALUE_CONTROLS = {"numeric", "ascii", "option_list"}
_DROPDOWN_ARROW_WIDTH = 24
_SAFE_FONTS = {"arial", "黑体", "仿宋"}
_ROLE_TYPES = {"param_input": "numeric", "dropdown_select": "option_list", "live_clock": "date_time"}
_NAVIGATION = {"function_key", "bit_switch", "set_word", "combo_button"}
_ACTION_TYPES = _NAVIGATION | {"option_list"}
_REFERENCE_TYPES = {"param_input": {"numeric"}, "readonly_metric": {"numeric"},
                    "icon": {"picture", "bit_lamp", "word_lamp", "ellipse", "polygon"},
                    "page_nav": _NAVIGATION}
_RECT_FIELDS = ("x", "y", "width", "height")
_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")
_TABLE_TYPES = {"table", "alarm_table", "event_display", "operation_log", "history_data_display", "recipe_view"}
_DISPLAY_RANGE = re.compile(r"[+-]?\d+(?:\.\d+)?\s*[~～]\s*[+-]?\d+(?:\.\d+)?")
_TABLE_DATE_TIME = re.compile(
    r"(?:\d{2,4}[-/.]\d{1,2}[-/.]\d{1,2}(?:[ T]+\d{1,2}[:：]\d{2}(?:[:：]\d{2})?)?"
    r"|\d{1,2}[:：]\d{2}(?:[:：]\d{2})?)"
)


def _text_samples(widget, kind, props):
    if kind == "numeric":
        return [numeric_preview(props)]
    if kind == "ascii":
        return [ascii_preview(props)]
    if kind == "option_list" and (options := props.get("options")):
        if not isinstance(options, list) or not all(isinstance(option, str) for option in options):
            raise ValueError("options 必须是单行文字列表。")
        return [(option, props.get("font_family", "仿宋"), props.get("font_size", 16)) for option in options]
    label = widget.get("label")
    if kind == "text" and label:
        return [(label, props.get("font", "仿宋"), props.get("font_size", 16))]
    if kind == "word_lamp" and props.get("label_enabled") is not False:
        states = {"0": label} if label else {}
        states.update((key.removeprefix("label_state_"), value) for key, value in props.items()
                      if re.fullmatch(r"label_state_[0-9]+", key))
        return [(value, props.get(f"label_font_{state}", "仿宋"), props.get(f"label_size_{state}", 16))
                for state, value in states.items() if value]
    if kind in _LABEL_CONTROLS and props.get("label_enabled") is not False:
        font = props.get("label_font", "仿宋")
        size = props.get("label_size", 16)
        states = [value for key, value in props.items() if re.fullmatch(r"label_state_[0-9]+", key)]
        return [(value, font, size) for value in (label, *states) if value]
    return []


def _inside(small, large, pad=0):
    x, y, w, h = small
    lx, ly, lw, lh = large
    return lx - pad <= x <= x + w <= lx + lw + pad and ly - pad <= y <= y + h <= ly + lh + pad


def _intersection(a, b):
    x, y, w, h = a
    bx, by, bw, bh = b
    return max(0, min(x + w, bx + bw) - max(x, bx)) * max(0, min(y + h, by + bh) - max(y, by))


def _center(rect):
    x, y, w, h = rect
    return x + w / 2, y + h / 2


def _action_enabled(kind, widget):
    mode = widget.get("mode")
    if mode is None or kind not in {"set_word", "bit_switch"}:
        return True
    if not isinstance(mode, str):
        return False
    if kind == "bit_switch":
        return mode in BIT_SWITCH_MODES and BIT_SWITCH_MODES[mode] < 5
    return mode in SET_WORD_MODES and SET_WORD_MODES[mode] not in NON_BUTTON_MODES


def _static_action_warnings(records, extents, canvas_width, canvas_height, detected):
    labels = []
    nav_labels = []
    captions = set()
    actions = [rect for _, kind, rect, widget, _ in records
               if kind in _ACTION_TYPES and _action_enabled(kind, widget)]
    fields = [rect for _, kind, rect, _, _ in records if kind in _VALUE_CONTROLS]
    indicators = [rect for _, kind, rect, _, _ in records if kind in {"bit_lamp", "word_lamp"}]
    data_cells = fields + indicators

    def row_caption(label, box):
        # A label next to a real lamp or a numbered row with multiple data cells
        # is common in status tables. Keep ordinary sidebar text in the check.
        x, y, width, height = box
        if any(0 <= x - (lx + lw) <= 16 and abs(y + height / 2 - (ly + lh / 2)) <= 10
               for lx, ly, lw, lh in indicators):
            return True
        if not re.search(r"\D\s*\d+$", label.strip()):
            return False
        return sum(cx >= x + width and cy <= y + height and cy + ch >= y
                   for cx, cy, _, ch in data_cells) >= 2

    tables = [rect for _, kind, rect, _, _ in records if kind in _TABLE_TYPES]
    for element in detected:
        if element.get("semantic_role") == "data_table":
            rect = tuple(element.get(key) for key in _RECT_FIELDS)
            if all(type(value) is int for value in rect) and min(rect[2:]) > 0:
                tables.append(rect)
    for index, kind, rect, widget, props in records:
        label = widget.get("label")
        if kind != "text" or not isinstance(label, str) or not 1 <= len(label.strip()) <= 14:
            continue
        if "\n" in label or "\r" in label or NUMERIC_VALUE.fullmatch(label.strip()):
            continue
        sample = label, props.get("font", "仿宋"), props.get("font_size", 16)
        w, h = extents.get((*sample, True), rect[2:]) if all(isinstance(v, (str, int)) for v in sample) else rect[2:]
        label_rect = (*rect[:2], min(w, rect[2]), min(h, rect[3]))
        if not any(_intersection(label_rect, area) for area in actions):
            labels.append((index, label_rect))
            if not _TABLE_DATE_TIME.fullmatch(label.strip()) and not any(
                    _inside(label_rect, area, 2) for area in tables):
                nav_labels.append((index, label_rect))
                if row_caption(label, rect) or _DISPLAY_RANGE.fullmatch(label.strip()):
                    captions.add(index)

    for index, kind, rect, _, _ in records:
        if kind != "rectangle" or not (48 <= rect[2] <= 220 and 22 <= rect[3] <= 56):
            continue
        if any(_intersection(rect, area) for area in actions):
            continue
        contained = [label for _, label in labels if _inside(label, rect, 2)]
        if len(contained) != 1:
            continue
        cx, cy = _center(rect)
        lx, ly = _center(contained[0])
        if abs(cx - lx) <= rect[2] * .2 and abs(cy - ly) <= rect[3] * .2:
            yield dict(code="static_button_downgrade", widget_index=index,
                       message=f"第 {index} 个矩形看起来是按钮，内部只有静态文字，请核对是否需要可点击控件。")

    for region, axis, candidates in (
        ("底部", 0, [(idx, box) for idx, box in nav_labels if box[1] >= canvas_height * .86]),
        ("侧边", 1, [(idx, box) for idx, box in nav_labels
                    if (box[0] + box[2] <= canvas_width * .19 or box[0] >= canvas_width * .81)
                    and not any(abs(_center(box)[1] - _center(field)[1]) <= max(box[3], field[3]) / 2
                                and abs(_center(box)[0] - _center(field)[0]) <= canvas_width * .21
                                for field in fields)]),
    ):
        cross = 1 - axis
        for _, anchor in candidates:
            group = sorted((box[axis], idx, box[axis] + box[axis + 2]) for idx, box in candidates
                           if abs(_center(box)[cross] - _center(anchor)[cross]) <= 12)
            aligned, end = [], -1
            for start, idx, limit in group:
                if start >= end:
                    aligned.append((start, idx))
                    end = limit
            spacings = [b[0] - a[0] for a, b in zip(aligned, aligned[1:])]
            if (len(aligned) >= 3 and max(spacings) <= 1.8 * min(spacings)
                    and (axis == 0 or min(spacings) >= 26)):
                # Keep the original spacing evidence. Removing captions before
                # grouping can turn unrelated headings and ranges into a menu.
                indices = [idx for _, idx in aligned if idx not in captions]
                if len(indices) < 3:
                    continue
                yield dict(code="static_nav_downgrade", widget_indices=indices,
                           message=f"{region}有 {len(indices)} 个排列成组的静态标签，请核对导航或模式切换功能。")
                break


def _reference_layout_warnings(records, detected, canvas_width, canvas_height):
    for role, types in _REFERENCE_TYPES.items():
        targets = []
        for element in detected:
            rect = tuple(element.get(key) for key in _RECT_FIELDS)
            if element.get("semantic_role") == role and all(type(v) is int for v in rect) and min(rect[2:]) > 0:
                targets.append((element, rect))
        candidates = [(idx, box) for idx, kind, box, widget, _ in records
                      if kind in types and _action_enabled(kind, widget)]
        # Assign at most one widget to each distinct reference region.
        matches = []
        for i, (_, rect) in enumerate(targets):
            cx, cy = _center(rect)
            for idx, box in candidates:
                bx, by = _center(box)
                coverage = _intersection(rect, box) / min(rect[2] * rect[3], box[2] * box[3])
                dx, dy = abs(cx - bx), abs(cy - by)
                if coverage >= .55 and dx <= max(canvas_width * .03, rect[2] * .38) and dy <= max(
                        canvas_height * .025, rect[3] * .38):
                    matches.append((dx / canvas_width + dy / canvas_height, i, idx))
        matched, used = set(), set()
        for _, i, idx in sorted(matches):
            if i not in matched and idx not in used:
                matched.add(i)
                used.add(idx)
        for i, (element, rect) in enumerate(targets):
            if i not in matched:
                x, y, w, h = rect
                yield dict(code="reference_layout_drift", semantic_role=role, element_id=element.get("id"),
                           x=x, y=y, width=w, height=h,
                           message=f"参考图区域 ({x}, {y}, {w}, {h}) 没有位置匹配的 {role} 控件，请核对区块位置。")


def _luminance(color):
    if not isinstance(color, str) or not _HEX_COLOR.fullmatch(color):
        return None
    channels = [value / 255 for value in bytes.fromhex(color[1:])]
    linear = [value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4
              for value in channels]
    return sum(value * weight for value, weight in zip(linear, (.2126, .7152, .0722)))


def _contrast_warnings(records):
    backgrounds = []
    for index, kind, coords, widget, props in records:
        if kind == "rectangle" and props.get("filled", "fill_color" in props) is True:
            backgrounds.append((index, coords, _luminance(props.get("fill_color"))))
        elif kind == "picture":
            backgrounds.append((index, coords, None))
        own_color = None
        if kind in {"text", "date_time"}:
            colors = [props.get("color", "#000000")]
        elif kind in _VALUE_CONTROLS:
            colors = [props.get("font_color", "#000000")]
            if "interior_color" in props and props.get("draw_interior") is not False:
                own_color = props["interior_color"]
            elif props.get("use_vector") is not False or props.get("draw_interior") is not False:
                continue
        elif (kind in _LABEL_CONTROLS and props.get("label_enabled") is not False
              and not props.get("image_asset_id")
              and (props.get("image") == "none" or
                   props.get("use_picture") is False and props.get("use_vector") is False)):
            colors = [props.get(key, "#000000") for key, label in
                      (("label_color", widget.get("label")), ("label_color_state_1", props.get("label_state_1")))
                      if label]
        else:
            continue
        if kind == "date_time" and props.get("transparent") is not True:
            continue
        if own_color is None:
            background_index, background = next(
                ((j, light) for j, box, light in reversed(backgrounds)
                 if _inside(coords, box, 2) or _intersection(coords, box) >= .85 * coords[2] * coords[3]),
                (None, None))
        else:
            background_index, background = index, _luminance(own_color)
        if background is None:
            continue
        for color in dict.fromkeys(value for value in colors if isinstance(value, str)):
            foreground = _luminance(color)
            if foreground is None:
                continue
            ratio = (max(background, foreground) + .05) / (min(background, foreground) + .05)
            if ratio < 4.5:
                yield dict(code="low_foreground_contrast", widget_index=index, background_widget_index=background_index,
                           contrast_ratio=round(ratio, 2), min_contrast_ratio=4.5,
                           message=f"第 {index} 个控件的文字与底色对比度为 {ratio:.2f}:1，建议提高至 4.5:1。")


def _role_warnings(records, detected):
    for element in detected:
        role = element.get("semantic_role")
        if not isinstance(role, str) or role not in _ROLE_TYPES:
            continue
        expected = _ROLE_TYPES[role]
        region = tuple(element.get(key) for key in ("x", "y", "width", "height"))
        if any(type(value) is not int for value in region) or min(region[2:]) < 1:
            continue
        if any(kind == expected and (kind != "numeric" or props.get("input_enabled") is not False)
               and (_inside(coords, region, 5) or _inside(region, coords, 5))
               for _, kind, coords, _, props in records):
            continue
        x, y, width, height = region
        yield dict(code="static_input_downgrade", semantic_role=role, expected_type=expected,
                   x=x, y=y, width=width, height=height,
                   message=f"区域 ({x}, {y}, {width}, {height}) 缺少可用的 {expected} 控件，请核对交互用途。")


def _local_role_warnings(records):
    frames = [coords for _, kind, coords, _, _ in records
              if kind == "rectangle" and 45 <= coords[2] <= 260 and 21 <= coords[3] <= 65]
    momentary = []
    for index, kind, coords, widget, props in records:
        label = widget.get("label")
        if not isinstance(label, str):
            continue
        if kind == "text" and NUMERIC_VALUE.fullmatch(label.strip()) and any(
                _inside(coords, frame, -1) for frame in frames):
            yield dict(code="static_input_downgrade", widget_index=index,
                       message=f"第 {index} 个控件在输入外观内显示固定数值，请核对是否需要 numeric 输入。")
        if kind == "bit_switch" and widget.get("mode") in (None, "复归型", "瞬时型"):
            family = mode_family(label)
            if family is not None and isinstance(widget.get("address"), str) and widget["address"]:
                momentary.append((index, family, mode_label(label), coords, widget["address"].strip().casefold()))
    for offset, (index, family, label, (x, y, w, h), address) in enumerate(momentary):
        for other, peer_family, peer_label, (ox, oy, ow, oh), peer_address in momentary[offset + 1:]:
            if (family == peer_family and label != peer_label and address != peer_address
                    and abs(y + h / 2 - oy - oh / 2) <= min(h, oh) / 2
                    and abs(x + w / 2 - ox - ow / 2) <= max(w, ow) * 3):
                yield dict(code="non_exclusive_mode_pair", widget_index=index, other_widget_index=other,
                           message=f"第 {index} 和 {other} 个控件采用独立的瞬时模式位，请核对互斥联动或共享模式字。")


def navigation_target(widget):
    props = widget.get("blob_properties") or {}
    if (widget.get("type") == "function_key" and isinstance(props, dict)
            and (widget.get("mode") or "切换基本窗口") in {"切换基本窗口", "切换公共窗口", "弹出窗口"}
            and type(props.get("window_no")) is int):
        return props["window_no"]
    return None


def validate_layout(widgets: list[dict], canvas_width: int = 1024, canvas_height: int = 600, *,
                    detected_elements: list[dict] | None = None, window_numbers: set[int] | None = None,
                    checkpointed: bool = False) -> dict:
    if any(type(value) is not int or not 1 <= value <= 4096 for value in (canvas_width, canvas_height)):
        raise ValueError("画布宽高须为 1–4096 的整数。")
    if not isinstance(widgets, list) or len(widgets) > 500 or not all(isinstance(w, dict) for w in widgets):
        raise ValueError("widgets 须为最多包含 500 个控件对象的列表。")
    if detected_elements is not None and (not isinstance(detected_elements, list)
            or len(detected_elements) > 500 or not all(isinstance(item, dict) for item in detected_elements)):
        raise ValueError("detected_elements 须为最多包含 500 个候选对象的列表。")
    errors, warnings, rects, records = [], [], [], []
    text_rects = []
    extents, glyphs = {}, {}
    bitmap_area = 0
    for index, widget in enumerate(widgets, start=1):
        kind = widget.get("type", "bit_switch")
        if not isinstance(kind, str):
            kind = ""
        props = widget.get("blob_properties") or {}
        coords = tuple(widget.get(key) for key in ("x", "y", "width", "height"))
        if any(type(value) is not int for value in coords) or min(coords[2:]) <= 0:
            errors.append(dict(code="out_of_bounds", widget_index=index,
                               message=f"第 {index} 个控件需要整数坐标和正宽高。"))
            continue
        x, y, width, height = coords
        right, bottom = x + width, y + height
        if x < 0 or y < 0 or right > canvas_width or bottom > canvas_height:
            errors.append(dict(code="out_of_bounds", widget_index=index,
                               message=f"第 {index} 个控件超出 {canvas_width}×{canvas_height} 画布。"))
        if kind == "rectangle" and min(width, height) < 2:
            errors.append(dict(code="thin_rectangle_divider", widget_index=index,
                               message=f"第 {index} 个矩形重开工程时可能塌缩，请使用原生 line 绘制分隔线。"))
        if kind in _BUTTONS and _action_enabled(kind, widget) and (width < 40 or height < 36):
            warnings.append(dict(code="small_touch_target", widget_index=index, min_width=40, min_height=36,
                                 message=f"第 {index} 个控件触控区域偏小，建议放大到至少 40×36 像素，降低现场误触风险。"))
        visible_area = max(0, min(right, canvas_width) - max(x, 0)) * max(0, min(bottom, canvas_height) - max(y, 0))
        covers_most_of_canvas = visible_area * 5 >= canvas_width * canvas_height * 3
        if kind == "picture" or (kind == "bit_lamp" and covers_most_of_canvas):
            bitmap_area += visible_area
        if kind in ("picture", "bit_lamp") and covers_most_of_canvas:
            warnings.append(dict(code="fullscreen_bitmap_warning", widget_index=index,
                                 message=f"第 {index} 个控件覆盖画布至少 60%。请拆成局部素材与原生控件，整页文字使用原生文字。"))
        if not isinstance(props, dict):
            warnings.append(dict(code="text_measurement_unavailable", widget_index=index,
                                 message=f"第 {index} 个控件的文字属性格式不正确。"))
            continue
        records.append((index, kind, coords, widget, props))
        target = navigation_target(widget)
        if window_numbers is not None and target is not None and target not in window_numbers:
            warnings.append(dict(code="missing_navigation_target", widget_index=index, window_no=target,
                               message=f"第 {index} 个导航键指向不存在的窗口 {target}，请先创建目标窗口或修改编号。"))
        has_label = bool(widget.get("label") or props.get("label_state_1"))
        skin = props.get("image_asset_id")
        if ((has_label and props.get("label_enabled") is False and kind in _BUTTONS | {"bit_lamp"})
                or (kind in _BUTTONS and skin and not (has_label or widget.get("label_tag")))):
            warnings.append(dict(code="unbaked_chinese_check", widget_index=index,
                                 message=f"请核对第 {index} 个控件的皮肤。带文字的按钮应使用无字皮肤和原生 label。"))
        try:
            measured = []
            effective = resolve_text_widget(widget) if kind == "text" else widget
            samples = _text_samples(effective, kind, effective.get("blob_properties") or {})
            if (kind == "numeric" and (required := required_signed_integer_slots(props)) is not None
                    and required > props.get("integer_digits", 4)):
                warnings.append(dict(code="numeric_display_overflow", widget_index=index,
                                     min_integer_digits=required,
                                     message=f"第 {index} 个数值的整数区需要 {required} 位（含负号），"
                                             "否则极值可能显示为星号。请增加显示位数或缩小数值范围。"))
            if kind == "text" and samples and not props.get("annotation"):
                lines = text_lines(*samples[0])
                block_width = max(w for w, _ in lines)
                extents[(*samples[0], True)] = (block_width, sum(h for _, h in lines))
                line_y = effective["y"]
                align = props.get("alignment", "置中对齐")
                align = HORIZONTAL_NAMES.get(align, align)
                for line_width, line_height in lines:
                    free = block_width - line_width
                    line_x = effective["x"] + (free if align == "右对齐" else free // 2 if align == "置中对齐" else 0)
                    if line_width > 1:
                        text_rects.append((index, (line_x, line_y, line_width, line_height)))
                    line_y += line_height
            fonts = sorted({font for _, font, _ in samples
                            if isinstance(font, str) and font.casefold() not in _SAFE_FONTS})
            if fonts:
                warnings.append(dict(code="unverified_font_family", widget_index=index,
                                     message=f"第 {index} 个控件的字体未验证重开兼容性：{', '.join(fonts)}。"
                                             "可使用已验证的 Arial、黑体或仿宋。"))
            padding = props.get("label_padding_left", 0) if kind in _LABEL_CONTROLS else 0
            if type(padding) is not int or not 0 <= padding < width:
                raise ValueError("请检查按钮左侧留白，须小于控件宽度。")
            if kind == "option_list" and samples and widget.get("mode") != "清单":
                padding += _DROPDOWN_ARROW_WIDTH
            for sample in samples:
                if kind == "numeric":
                    measured.append(numeric_extent(props))
                    continue
                key = (*sample, kind == "text")
                if key not in extents:
                    text, font, size = sample
                    extents[key] = _windows_font_extent(font, size, text, allow_substitute=True, static=key[-1])
                measured.append(extents[key])
            missing = {}
            for sample in samples:
                if sample not in glyphs:
                    glyphs[sample] = _missing_font_glyphs(*sample)
                for char in glyphs[sample]:
                    missing.setdefault(sample[1], {})[char] = None
            for font, chars in missing.items():
                display = "、".join(f"{char!r} (U+{ord(char):04X})" for char in chars)
                fix = "，或启用 rasterize 后验证实际显示" if kind == "text" else ""
                warnings.append(dict(code="missing_font_glyph", widget_index=index, font=font,
                                     missing_chars=list(chars),
                                     message=f"第 {index} 个控件的字体 {font} 缺少 {display}，请选择包含这些字符的字体{fix}。"))
            min_width = max((w for w, _ in measured), default=0) + padding
            min_height = max((h for _, h in measured), default=0)
            if kind in {"text", "numeric", "date_time"}:
                actual_w, actual_h = clock_extent(props) if kind == "date_time" else (min_width, min_height)
                if checkpointed and kind == "date_time" and (actual_w > width or actual_h > height):
                    errors.append(dict(code="clock_auto_resize", widget_index=index,
                                       suggested_width=max(actual_w, width), suggested_height=max(actual_h, height),
                                       message=f"第 {index} 个时钟至少需要 {actual_w}×{actual_h} 像素。"
                                               "请扩大控件并检查位置，避免编辑器自动扩展后与断点布局不符。"))
                if (0 <= x and 0 <= y and right <= canvas_width and bottom <= canvas_height
                        and (effective["x"] + actual_w > canvas_width or effective["y"] + actual_h > canvas_height)):
                    (errors if checkpointed else warnings).append(dict(code="effective_out_of_bounds", widget_index=index,
                                       width=actual_w, height=actual_h, suggested_width=actual_w, suggested_height=actual_h,
                                       message=f"第 {index} 个控件按字号显示需 {actual_w}×{actual_h} 像素，"
                                               f"超出 {canvas_width}×{canvas_height} 画布，请移动控件或缩小字号。"))
            if min_width > width or min_height > height:
                warnings.append(dict(code="text_clip", widget_index=index,
                                     min_width=min_width, min_height=min_height, suggested_width=min_width, suggested_height=min_height,
                                     message=f"第 {index} 个控件文字可能被裁切，建议至少 {min_width}×{min_height} 像素或缩小字号。"))
        except (ValueError, TypeError, KeyError, OverflowError, OSError, WindowsError) as exc:
            warnings.append(dict(code="text_measurement_unavailable", widget_index=index,
                                 message=f"第 {index} 个控件无法测量文字。{public_text(exc)}"))
        if kind in _INTERACTIVE | {"text"} and _action_enabled(kind, widget):
            rects.append((index, kind, x, y, right, bottom))

    for offset, (index, kind, x, y, right, bottom) in enumerate(rects):
        for other, other_kind, ox, oy, oright, obottom in rects[offset + 1:]:
            if "text" in (kind, other_kind) and "numeric" not in (kind, other_kind):
                continue
            if x < oright and ox < right and y < obottom and oy < bottom:
                warnings.append(dict(code="control_overlap", widget_index=index, other_widget_index=other,
                                     message=f"第 {index} 与第 {other} 个控件发生重叠，请检查间距。"))
    overlapping_text = set()
    for offset, (first, a) in enumerate(text_rects):
        for second, b in text_rects[offset + 1:]:
            width = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
            height = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
            if first != second and min(width, height) >= 2 and width * height >= min(
                    a[2] * a[3], b[2] * b[3]) * .04:
                overlapping_text.add((first, second))
    for first, second in sorted(overlapping_text):
        warnings.append(dict(code="control_overlap", widget_index=first, other_widget_index=second,
                             message=f"第 {first} 与第 {second} 个文字控件叠字，请调整位置。"))
    warnings.extend(_local_role_warnings(records))
    warnings.extend(_static_action_warnings(records, extents, canvas_width, canvas_height, detected_elements or ()))
    if detected_elements:
        warnings.extend(_role_warnings(records, detected_elements))
        warnings.extend(_reference_layout_warnings(records, detected_elements, canvas_width, canvas_height))
    warnings.extend(_contrast_warnings(records))
    if bitmap_area * 10 >= canvas_width * canvas_height * 7:
        warnings.append(dict(code="cumulative_bitmap_warning",
                             message="本页图片累计覆盖面积达到画布的 70% 或以上。请用原生控件绘制背景和布局，仅保留必要的局部图片。"))
    for issue in [*errors, *(item for item in warnings if item["code"] in
                            {"missing_navigation_target", "effective_out_of_bounds"})]:
        i = issue["widget_index"] - 1
        widget = widgets[i]
        path = ["widgets", i]
        expected = f"控件完整位于 {canvas_width}×{canvas_height} 画布内。"
        actual = {k: widget.get(k) for k in _RECT_FIELDS}
        if issue["code"] == "missing_navigation_target":
            path.extend(("blob_properties", "window_no"))
            actual, expected = issue["window_no"], "工程中已有的目标窗口编号。"
        elif issue["code"] == "thin_rectangle_divider":
            key = "width" if widget["width"] < 2 else "height"
            path.append(key)
            actual, expected = widget[key], "矩形宽高至少为 2 像素。"
        elif issue["code"] == "clock_auto_resize":
            expected = f"时钟至少预留 {issue['suggested_width']}×{issue['suggested_height']} 像素。"
        elif issue["code"] == "effective_out_of_bounds":
            actual.update(width=issue["width"], height=issue["height"])
        issue.update(field_issue(path, actual, issue["message"], expected))
    return dict(ok=not errors, errors=errors, warnings=warnings,
                summary=dict(widget_count=len(widgets), error_count=len(errors), warning_count=len(warnings),
                             canvas_width=canvas_width, canvas_height=canvas_height))
