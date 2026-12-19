"""Reversible appearance edits for existing numeric and two-state controls."""
import re

from . import bit_lamp_blob, bit_switch_blob, numeric_blob
from .drawing_blob import rgb
from .static_text_blob import _missing_font_glyphs


TAB = "外观"
_BIT = {"label_color", "label_font", "label_size", "label_color_state_1",
        "label_font_state_1", "label_size_state_1"}
_PICTURE = {"picture_color", "picture_color_state_1"}
_BIT_FONTS = (("label_font", "label_size"), ("label_font_state_1", "label_size_state_1"))
_NUMERIC_FONTS = (("font_family", "font_size"),)
FIELDS = {
    "bit_lamp": _BIT | _PICTURE,
    "bit_switch": _BIT,
    "numeric": {"font_family", "font_size", "font_color"},
}
_ALIASES = {
    "字体": "font_family", "字号": "font_size", "文字颜色": "font_color",
    "状态0图片颜色": "picture_color", "状态1图片颜色": "picture_color_state_1",
    **{f"状态{state}{name}": "label_" + key + suffix
       for state, suffix in ((0, ""), (1, "_state_1"))
       for name, key in (("文字颜色", "color"), ("字体", "font"), ("字号", "size"))},
}


def style(changes):
    return ((changes or {}).get("properties") or {}).get(TAB, {})


def _value(key, value):
    field = key.removesuffix("_state_1")
    if field.endswith("_color"):
        if key in _PICTURE and value == "default":
            return value
        rgb(value, key)
        return value.upper()
    if field.endswith("_size"):
        if type(value) is not int or value not in numeric_blob.FONT_SIZES:
            raise ValueError(f"{key} 须为 EBPro 支持的整数字号。")
        return value
    if (not isinstance(value, str) or not value.isprintable() or not value.strip()
            or value != value.strip() or len(value.encode("utf-16-le")) > 62):
        raise ValueError(f"{key} 须为已安装的字体名。")
    return value


def _valid_anchors(row):
    anchors = row.get("style_anchors")
    count = 1 if row["type"] == "numeric" else 2
    if not isinstance(anchors, list) or len(anchors) != count:
        return False
    x, y = row["x"], row["y"]
    for point in anchors:
        if (not isinstance(point, list) or len(point) != 2 or any(type(v) is not int for v in point)
                or not x <= point[0] < x + row["width"] or not y <= point[1] < y + row["height"]):
            return False
    return True


def anchors_match(row, original, before, goal):
    """Only a real font change may recenter its own caption within the part.

    A restore passes the original values as both before and goal, so that
    every state must also return to its original anchor after a restart.
    """
    if not _valid_anchors(row) or not isinstance(original, list) or len(original) != len(row["style_anchors"]):
        return False
    fonts = _NUMERIC_FONTS if row["type"] == "numeric" else _BIT_FONTS
    for old, current, keys in zip(original, row["style_anchors"], fonts, strict=True):
        if old != current and not any(k in goal and goal[k] != before.get(k) for k in keys):
            return False
    return True


def _check_binding(row, props):
    # This per-object guard covers non-editable bytes. The address and
    # function fields must independently match the selected property page.
    guard = row.get("style_guard_sha256")
    if not isinstance(guard, str) or not re.fullmatch("[0-9a-f]{64}", guard):
        raise ValueError("原始外观或修改后的地址无法可靠核对，请先检查控件样式和设备。")
    if not _valid_anchors(row):
        raise ValueError("无法核实原始文字锚点，请先核对控件。")
    if not all(isinstance(row.get(k), str) and row[k].strip() for k in ("device", "address")):
        raise ValueError("无法核实原设备与地址，请先核对控件绑定。")
    kind = row["type"]
    if kind == "numeric":
        if (type(props.get("input_enabled")) is not bool
                or props.get("data_format") not in numeric_blob.DATA_FORMATS):
            raise ValueError("无法核实数值控件的读写属性或数据格式。")
    elif kind == "bit_switch" and row.get("mode") not in bit_switch_blob.MODES:
        raise ValueError("无法核实位开关的动作。")
    elif kind == "bit_lamp" and row.get("mode") not in bit_lamp_blob.MODES:
        raise ValueError("无法核实位灯的显示模式。")


def _check_font(current, fields, label, font, size):
    if font not in fields and size not in fields:
        return
    face = _value(font, fields.get(font, current.get(font)))
    points = _value(size, fields.get(size, current.get(size)))
    if _missing_font_glyphs(label, face, points):
        raise ValueError("所选字体无法显示完整文字，请更换字体。")


def normalize(changes, original):
    """Leave native property tabs alone. Style requests cannot change a binding."""
    tabs = changes.get("properties") or {}
    if not any(tab.strip().casefold() in (TAB, "style") for tab in tabs):
        return changes
    if set(changes) != {"properties"} or len(tabs) != 1:
        raise ValueError("请单独计划外观修改，不可同时换址或更改其他属性。")
    kind = original["type"]
    current = original.get("blob_properties") or {}
    _check_binding(original, current)
    fields = {}
    for name, value in next(iter(tabs.values())).items():
        key = _ALIASES.get(name, name)
        if key not in FIELDS[kind] or key in fields:
            raise ValueError(f"{kind} 外观不支持该字段或字段重复，可用 {', '.join(sorted(FIELDS[kind]))}。")
        if key not in current:
            raise ValueError(f"无法核实原始外观 {key}，已停止修改。")
        _value(key, current[key])
        fields[key] = _value(key, value)
    if not fields:
        raise ValueError("请指定外观字段。")
    if kind == "numeric":
        _check_font(current, fields, "0123456789.-", "font_family", "font_size")
    if fields.keys() & _PICTURE:
        # Only a recognized image with two independently readable states can
        # expose these fields. Its label may be disabled.
        for key in _PICTURE:
            _value(key, current.get(key))
    if fields.keys() & _BIT:
        if current.get("label_enabled") is not True or original.get("label_tag"):
            raise ValueError("位控件须已启用普通文字标签，不能修改未启用的标签或文字库。")
        for suffix, label in (("", original.get("label")), ("_state_1", current.get("label_state_1"))):
            if not any("label_" + key + suffix in fields for key in ("color", "font", "size")):
                continue
            if not isinstance(label, str) or not label.strip():
                raise ValueError("无法核实对应状态的标签正文，请先核对该状态。")
            _check_font(current, fields, label, "label_font" + suffix, "label_size" + suffix)
    return {"properties": {TAB: fields}}
