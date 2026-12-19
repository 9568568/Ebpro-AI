"""Expand declarative page components into native EBPro widget requests."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import math
import re

from .asset_themes import get_theme
from .label_layout import HORIZONTAL_NAMES
from .layout_errors import item_error, nested_entry
from .numeric_blob import (_windows_font_extent, DECIMAL_PLACES, INTEGER_DIGITS,
                           integer_display_slots, numeric_preview)
from .set_word_blob import DATA_FORMATS as WORD_FORMATS
from .static_text_blob import _missing_font_glyphs
from .numeric_blob import LOCAL_WORD_AREAS
from .bit_switch_blob import LOCAL_BIT_AREAS

DEFAULT_BLOCK_THEME = "dark_high_contrast"
_WORD = re.compile(r"(?:" + "|".join(map(re.escape, LOCAL_WORD_AREAS)) + r")-[0-9]{1,5}", re.I)
_BIT = re.compile(r"(?:" + "|".join(map(re.escape, LOCAL_BIT_AREAS)) + r")-[0-9]{1,5}", re.I)


def _widget(kind, box, *, label=None, address=None, mode=None, **properties):
    result = {"type": kind, **dict(zip(("x", "y", "width", "height"), box)),
              "blob_properties": properties}
    for key, value in (("label", label), ("address", address), ("mode", mode)):
        if value is not None:
            result[key] = value
    return result


def _plate(box, theme, *, fill=None, radius=0):
    return _widget("rectangle", box, filled=True, fill_color=fill or theme.card,
                   border_color=theme.edge, border_width=1, corner_radius=radius)


def _fit(caption, font, box, size, *, padding=0, static=False):
    _, _, width, height = box
    for candidate in range(size, 7, -1):
        w, h = _windows_font_extent(font, candidate, caption, allow_substitute=True, static=static)
        if w + padding <= width and h <= height:
            return candidate
    raise ValueError(f"文字区域太小：{caption[:30]}。")


def _caption(caption):
    if not isinstance(caption, str) or not caption.strip() or len(caption) > 100 or not caption.isprintable():
        raise ValueError("组件标题和标签须为 1–100 个可显示字符。")
    return caption


def _text(box, caption, color, size, *, align="左对齐"):
    _caption(caption)
    font = next((face for face in ("Arial", "黑体", "仿宋")
                 if not _missing_font_glyphs(caption, face, size)), None)
    if font is None:
        raise ValueError(f"Arial、黑体和仿宋均无法完整显示：{caption[:30]}。")
    return _widget("text", box, label=caption, font=font, font_size=_fit(caption, font, box, size, static=True),
                   color=color, alignment=HORIZONTAL_NAMES.get(align, align), align_in_box=True,
                   rasterize=any(ord(char) > 127 and not "\u3400" <= char <= "\u9fff" for char in caption))


def _address(value, pattern, name):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f"{name} 须使用本机地址（address）。")
    return value


def _split(start, length, count, gap=0):
    space = length - (count - 1) * gap
    if count < 1 or space < count:
        raise ValueError("组件项数量超过可用区域。")
    for i in range(count):
        a, b = i * space // count, (i + 1) * space // count
        yield start + a + i * gap, b - a


def _items(items, limit=20):
    if not isinstance(items, list) or not 1 <= len(items) <= limit:
        raise ValueError(f"组件须包含 1–{limit} 项。")
    return items


def _button(kind, box, label, theme, *, mode=None, address=None, asset=None, icon_padding=0, **props):
    _caption(label)
    font, padding = "黑体", icon_padding if icon_padding else (20 if asset else 0)
    if type(padding) is not int or padding < 0:
        raise ValueError("图标留白须为非负整数。")
    if _missing_font_glyphs(label, font, 14):
        font = "仿宋"
    if _missing_font_glyphs(label, font, 14):
        raise ValueError(f"按钮字体黑体和仿宋均无法完整显示：{label[:30]}。")
    size = _fit(label, font, box, 14, padding=padding + 4)
    if asset:
        props["image_asset_id"] = asset
    return _widget(kind, box, label=label, address=address, mode=mode, label_font=font,
                   label_size=size, label_color=theme.header_text, label_padding_left=padding,
                   **({"use_picture": False, "use_vector": False} if not asset else {}), **props)


def _header_bar(box, theme, *, title, subtitle=None, image_asset_id=None,
                status_address="LB-0", status_label="就绪"):
    x, y, w, h = box
    if w < 335 or h < 46 or subtitle and h < 57:
        raise ValueError("顶栏空间不足。")
    widgets = [_plate(box, theme, fill=theme.header)]
    title_x = x + 12
    if image_asset_id:
        side = min(36, h - 12)
        widgets.append(_widget("picture", (title_x, y + (h - side) // 2, side, side),
                               image_asset_id=image_asset_id))
        title_x += side + 10
    clock_w = 110
    status = (x + w - 224, y + (h - 32) // 2, 92, 32)
    title_w = status[0] - title_x - 12
    widgets.append(_text((title_x, y + 4, title_w, 30 if subtitle else h - 8),
                         title, theme.header_text, 20))
    if subtitle:
        widgets.append(_text((title_x, y + 34, title_w, h - 38), subtitle, theme.header_text, 10))
    widgets.append(_widget("bit_lamp", status, address=_address(status_address, _BIT, "状态地址"),
                           label=_caption(status_label), label_size=16,
                           label_color=theme.header_text, label_color_state_1=theme.header_text))
    widgets.append(_widget("date_time", (x + w - clock_w - 10, y + (h - 30) // 2, clock_w, 30),
                           font="Arial", font_size=15, color=theme.clock, transparent=True,
                           show_time=True, show_date=False, show_weekday=False))
    return widgets


def _nav_bar(box, theme, *, items, position="bottom", active=0):
    x, y, w, h = box
    entries = [dict(item) for item in _items(items, 16)]
    if position not in ("bottom", "left") or type(active) is not int or not 0 <= active < len(entries):
        raise ValueError("导航位置或活动项无效。")
    horizontal = position == "bottom"
    widgets = [_plate(box, theme, fill=theme.header)]
    for i, ((origin, length), item) in enumerate(zip(
            _split(x if horizontal else y, w if horizontal else h, len(entries)), entries)):
        with nested_entry("items", i, item):
            bounds = (origin, y, length, h) if horizontal else (x, origin, w, length)
            left, top, bw, bh = bounds
            if bw < 40 or bh < 36:
                raise ValueError("导航项空间不足。")
            if i == active:
                widgets.append(_plate(bounds, theme, fill=theme.card))
                mark = (left + 7, top + 1, bw - 14, 1) if horizontal else (left + 1, top + 6, 1, bh - 12)
                widgets.append(_widget("line", mark, line_color=theme.clock, line_width=2))
            destination = item["window_no"]
            if type(destination) is not int or not 0 <= destination <= 65535:
                raise ValueError("window_no 须为有效的导航窗口号。")
            asset = item.get("image_asset_id")
            if asset:
                widgets.append(_widget("picture", (left + 8, top + (bh - 18) // 2, 18, 18), image_asset_id=asset))
            widgets.append(_button("function_key", bounds, item["label"], theme, mode="切换基本窗口",
                                   window_no=destination, icon_padding=31 if asset else 0))
    return widgets


def _scaled_integer(value, decimals, name):
    if value is None:
        return None
    if type(value) not in (float, int) or abs(value) > 2147483648 or not math.isfinite(value):
        raise ValueError(f"{name} 须为有效数值。")
    try:
        raw = Decimal(str(value)) * 10 ** decimals
        if raw == raw.to_integral_value():
            return int(raw)
    except InvalidOperation:
        pass
    raise ValueError(f"{name} 超出指定小数精度。")


def _number(box, theme, address, digits, decimals, editable, value, size, *,
            device_min=None, device_max=None, step=None):
    address = _address(address, _WORD, "数值地址")
    if type(digits) is not int or digits not in INTEGER_DIGITS:
        raise ValueError("integer_digits 须在允许的整数位范围内。")
    if type(decimals) is not int or decimals not in DECIMAL_PLACES:
        raise ValueError("decimal_places 须在允许的小数位范围内。")
    initial = _scaled_integer(value, decimals, "demo_value")
    lower = _scaled_integer(device_min, decimals, "device_min")
    upper = _scaled_integer(device_max, decimals, "device_max")
    increment = _scaled_integer(step, decimals, "step")
    specified = [v for v in (lower, upper, initial) if v is not None]
    signed = any(v < 0 for v in specified)
    explicit = signed or any(v is not None for v in (lower, upper, increment))
    data_format = None
    magnitude = 10 ** (digits + decimals) - 1
    if explicit:
        magnitude = max(magnitude, abs(initial or 0))
        if increment is not None and (not editable or increment <= 0):
            raise ValueError("步进须为正，并用于可编辑的数值。")
        if signed:
            data_format = "16-bit Signed"
        else:
            data_format = "16-bit Unsigned"
        _, low, high = WORD_FORMATS[data_format]
        if any(not low <= v <= high for v in (*specified, increment or 0)):
            data_format = "32-bit Signed"
            _, low, high = WORD_FORMATS[data_format]
        lower = max(low, -magnitude) if lower is None and signed else 0 if lower is None else lower
        upper = min(high, magnitude) if upper is None else upper
        if (not low <= lower <= upper <= high or initial is not None and not lower <= initial <= upper
                or increment is not None and not 0 < increment <= high):
            raise ValueError("数值初值、上下限或步进超出同一数据格式的范围。")
        digits = max(digits, integer_display_slots(lower, decimals), integer_display_slots(upper, decimals))
        if digits not in INTEGER_DIGITS:
            raise ValueError("数值范围超出可显示位数。")
    elif initial is not None and not 0 <= initial <= min(65535, magnitude):
        raise ValueError("演示初值超出当前数值格式。")
    props = dict(integer_digits=digits, decimal_places=decimals, font_family="Arial",
                 input_enabled=editable, font_color=theme.primary, use_vector=False,
                 draw_interior=False, draw_frame=False, horizontal_position="left")
    if explicit:
        props.update(data_format=data_format, device_min=lower, device_max=upper)
    x, y, width, height = box
    step_size, step_gap = 40, 4
    if increment is not None:
        width -= 2 * (step_size + step_gap)
        if width < 36 or height < 36:
            raise ValueError("数值区域须为每个步进按钮预留至少 40×36 像素。")
        box = (x, y, width, height)
    preview, font, _ = numeric_preview(props)
    props["font_size"] = _fit(preview, font, box, size)
    widgets = [_widget("numeric", box, address=address, **props)]
    if initial is not None:
        format_props = {"data_format": data_format} if explicit else {}
        widgets.append(_widget("set_word", box, address=address,
                               mode="当窗口打开时设置", value=initial, **format_props))
    if increment is not None:
        for i, (symbol, mode, limits) in enumerate((
                ("-", "递减 (JOG-)", {"min_value": lower}), ("+", "递加 (JOG+)", {"max_value": upper}))):
            button = (x + width + step_gap + i * (step_size + step_gap), y, step_size, height)
            widgets.extend((_plate(button, theme, fill=theme.header, radius=4),
                            _button("set_word", button, symbol, theme, mode=mode, address=address,
                                    value=increment, data_format=data_format, **limits)))
    return widgets


def _metric_card(box, theme, *, label, address, integer_digits=4, decimal_places=0, unit="", demo_value=None,
                 device_min=None, device_max=None):
    x, y, w, h = box
    if w < 96 or h < 65:
        raise ValueError("指标卡空间不足。")
    unit_w = min(60, w // 3) if unit else 0
    widgets = [
        _plate(box, theme, radius=8),
        _text((x + 10, y + 5, w - 20, 24), label, theme.secondary, 13),
        *_number((x + 10, y + 30, w - 20 - unit_w, h - 36), theme, address,
                 integer_digits, decimal_places, False, demo_value, 25,
                 device_min=device_min, device_max=device_max),
    ]
    if unit:
        widgets.append(_text((x + w - 10 - unit_w, y + 30, unit_w, h - 36), unit, theme.secondary, 12))
    return widgets


def _form_card(box, theme, *, title, rows, columns=1):
    x, y, w, h = box
    rows = _items(rows, 32)
    if type(columns) is not int or columns not in (1, 2) or w < columns * 158 or h < 78:
        raise ValueError("表单须有一列或两列，并留出足够空间。")
    widgets = [_plate(box, theme, radius=8), _text((x + 12, y + 4, w - 24, 27), title, theme.primary, 15),
               _widget("line", (x + 10, y + 34, w - 20, 1), line_color=theme.divider)]
    per_column = (len(rows) + columns - 1) // columns
    ys = list(_split(y + 41, h - 48, per_column, 4))
    xs = list(_split(x + 12, w - 24, columns, 12))
    for i, row in enumerate(rows):
        if isinstance(row, (list, tuple)) and len(row) == 6:
            row = dict(zip(("label", "address", "integer_digits", "decimal_places", "unit", "demo_value"), row))
        with nested_entry("rows", i, row):
            if not isinstance(row, dict):
                raise ValueError("表单行须为对象或六项参数列表。")
            col_x, col_w = xs[i % columns]
            row_y, row_h = ys[i // columns]
            if row_h < 30:
                raise ValueError("表单行须留出至少 30 像素的高度。")
            label_w = col_w * (26 if row.get("step") is not None else 36) // 100
            unit_w = col_w * 20 // 100 if row.get("unit") else 0
            input_box = (col_x + label_w + 8, row_y, col_w - label_w - unit_w - 16, row_h)
            value_box = (input_box[0] + 5, row_y + 2, input_box[2] - 10, row_h - 4)
            widgets.extend((_text((col_x, row_y, label_w, row_h), row["label"], theme.secondary, 12),
                            _plate(input_box, theme, fill=theme.preview, radius=4)))
            widgets.extend(_number(value_box, theme, row["address"], row.get("integer_digits", 4),
                                   row.get("decimal_places", 0), True, row.get("demo_value"), 16,
                                   device_min=row.get("device_min"), device_max=row.get("device_max"),
                                   step=row.get("step")))
            if unit_w:
                widgets.append(_text((col_x + col_w - unit_w, row_y, unit_w, row_h),
                                     row["unit"], theme.secondary, 11, align="右对齐"))
    return widgets


def _mode_button(bounds, item, theme, address):
    label = _caption(item["label"])
    # Register values below or above the middle state are clamped to inactive states.
    # An offset around each option supports arbitrary values without a dense state table.
    selected = f"● {label}"
    font = next((face for face in ("黑体", "仿宋") if not _missing_font_glyphs(selected, face, 14)), None)
    if font is None:
        selected = label
        font = next((face for face in ("黑体", "仿宋") if not _missing_font_glyphs(label, face, 14)), None)
    if font is None:
        raise ValueError("模式标签包含无法显示的字符。")
    padding = item.get("icon_padding", 20 if item.get("image_asset_id") else 0)
    if type(padding) is not int or padding < 0 or padding >= bounds[2]:
        raise ValueError("模式图标留白须小于按钮宽度。")
    left, top, width, height = bounds
    caption_box = (left + padding, top, width - padding, height)
    size = _fit(selected, font, caption_box, 14, padding=4)
    lamp_props = {}
    for state in range(3):
        lamp_props.update({f"label_state_{state}": selected if state == 1 else label,
                           f"label_font_{state}": font, f"label_size_{state}": size,
                           f"label_color_{state}": theme.clock if state == 1 else theme.secondary})
    asset = item.get("image_asset_id")
    backdrop = [_widget("picture", bounds, image_asset_id=asset)] if asset else []
    return [*backdrop,
            _widget("word_lamp", caption_box, address=address, mode="数据", picture_kind="none",
                    state_count=3, value_offset=item["value"] - 1, **lamp_props),
            _widget("set_word", bounds, address=address, mode="写入常数", value=item["value"],
                    label_enabled=False, use_picture=False, use_vector=False)]


def _button_bar(box, theme, *, items, mode_address=None):
    x, y, w, h = box
    entries = [dict(item) for item in _items(items, 16)]
    widgets = [_plate(box, theme, fill=theme.header)]
    used = set()
    for i, ((left, width), item) in enumerate(zip(_split(x + 8, w - 16, len(entries), 6), entries)):
        with nested_entry("items", i, item):
            bounds = (left, y + 5, width, h - 10)
            if width < 40 or h < 46:
                raise ValueError("操作按钮须至少为 40×36。")
            asset = item.get("image_asset_id")
            if not asset:
                widgets.append(_plate(bounds, theme, radius=4))
            if "value" in item:
                address = _address(mode_address, _WORD, "模式地址")
                value = item["value"]
                if type(value) is not int or not 0 <= value <= 65535 or value in used:
                    raise ValueError("模式值须为不重复的 0–65535 整数。")
                used.add(value)
                widgets.extend(_mode_button(bounds, item, theme, address))
                continue
            else:
                mode = item.get("mode", "复归型")
                widget = _button("bit_switch", bounds, item["label"], theme, mode=mode,
                                 address=_address(item["address"], _BIT, "命令地址"),
                                 asset=asset, icon_padding=item.get("icon_padding", 0))
            widgets.append(widget)
    return widgets


def _pipe_connector(box, theme, *, points, dash=False, arrow=False, nodes=False, color=None):
    x, y, w, h = box
    points = _items(points, 32)
    if len(points) < 2 or any(type(flag) is not bool for flag in (dash, arrow, nodes)):
        raise ValueError("工艺管线须包含至少两个端点，样式开关须为布尔值。")
    if any(not isinstance(point, (list, tuple)) or len(point) != 2
           or any(type(v) is not int for v in point)
           or not (0 <= point[0] < w and 0 <= point[1] < h) for point in points):
        raise ValueError("管线端点须位于组件内部。")
    color = color or theme.clock
    if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        raise ValueError("管线颜色须为 #RRGGBB。")
    widgets = []
    for (a, b), (c, d) in zip(points, points[1:]):
        if (a == c) == (b == d):
            raise ValueError("管线只接受水平或垂直的不重合端点。")
        widgets.append(_widget("line", (x + min(a, c), y + min(b, d), abs(a - c) + 1, abs(b - d) + 1),
                               line_color=color, line_width=1 if dash else 2,
                               line_style="dash" if dash else "solid"))
    if nodes:
        for a, b in points[:-1] if arrow else points:
            widgets.append(_widget("ellipse", (x + a - 4, y + b - 4, 9, 9), filled=False,
                                   border_color=color, border_width=1))
    if arrow:
        direction = "right" if c > a else "left" if c < a else "down" if d > b else "up"
        widgets.append(_widget("polygon", (x + c - 4, y + d - 4, 9, 9),
                               filled=True, fill_color=color, border_color=color, direction=direction))
    return widgets


def _chart(kind, box, theme, *, address=None, title=None, **props):
    widgets = []
    if title:
        x, y, w, h = box
        if w < 105 or h < 60:
            raise ValueError("带标题的图表空间不足。")
        widgets.extend((_plate(box, theme, radius=8),
                        _text((x + 12, y + 6, w - 24, 27), title, theme.primary, 14)))
        box = x + 12, y + 39, w - 24, h - 50
    if kind == "bar_graph":
        address = _address(address, _WORD, "棒图地址")
        props = {"foreground_color": theme.clock, "background_color": theme.card, "frame_color": theme.edge,
                 "use_vector": False, "draw_interior": True, **props}
    elif address is not None:
        raise ValueError("趋势图使用工程资料取样设置。")
    return [*widgets, _widget(kind, box, address=address, **props)]


_BUILDERS = {"header_bar": _header_bar, "nav_bar": _nav_bar, "metric_card": _metric_card,
             "form_card": _form_card, "button_bar": _button_bar, "pipe_connector": _pipe_connector}


def _check_box(box, canvas_width, canvas_height):
    for key, value in zip(("x", "y", "width", "height"), box):
        if type(value) is not int:
            raise ValueError(f"{key} 须为整数。")
    x, y, w, h = box
    if x < 0 or y < 0 or w < 1 or h < 1 or x + w > canvas_width or y + h > canvas_height:
        raise ValueError("组件超出画布或尺寸无效。")


def expand_hmi_blocks(blocks, *, theme=DEFAULT_BLOCK_THEME, canvas_width=1024, canvas_height=600) -> list[dict]:
    palette = get_theme("industrial_black" if theme == DEFAULT_BLOCK_THEME else theme)
    if any(type(v) is not int or not 1 <= v <= 4096 for v in (canvas_width, canvas_height)):
        raise ValueError("画布宽高须为 1–4096 的整数。")
    if not isinstance(blocks, list) or len(blocks) > 100 or not all(isinstance(b, dict) for b in blocks):
        raise ValueError("blocks 须为最多包含 100 个组件对象的列表。")
    widgets = []
    for i, block in enumerate(blocks, 1):
        try:
            args = dict(block)
            kind = args.pop("type")
            alignment = args.pop("alignment", None)
            if alignment is not None:
                alignment = HORIZONTAL_NAMES.get(alignment, alignment)
                if alignment not in HORIZONTAL_NAMES.values():
                    raise ValueError("alignment 支持 left、center、right 或左对齐、置中对齐、右对齐。")
            if not isinstance(kind, str):
                raise ValueError("组件类型须为文字。")
            box = tuple(args.pop(key) for key in ("x", "y", "width", "height"))
            _check_box(box, canvas_width, canvas_height)
            if kind in ("bar_graph", "trend_display"):
                emitted = _chart(kind, box, palette, **args)
            else:
                if kind not in _BUILDERS:
                    raise ValueError("type 须为支持的组件类型。")
                emitted = _BUILDERS[kind](box, palette, **args)
            for widget in emitted:
                if alignment is not None and widget["type"] == "text":
                    widget["blob_properties"]["alignment"] = alignment
                _check_box(tuple(widget[key] for key in ("x", "y", "width", "height")), canvas_width, canvas_height)
            widgets.extend(emitted)
            if len(widgets) > 500:
                raise ValueError("展开后最多支持 500 个控件。")
        except (KeyError, TypeError, ValueError) as exc:
            raise item_error("blocks", i - 1, block, exc) from exc
    return widgets
