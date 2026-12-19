"""Existing, literal Text/Comment objects on the Chinese 421s property sheet."""
import re

from .label_layout import HORIZONTAL_NAMES
from .numeric_blob import FONT_SIZES
from .static_text_blob import _missing_font_glyphs


TAB = "文字/批注"
_TABS = {TAB, "文字", "标签", "文本", "label", "text", "text/comment"}
_COMBOS = {"font": ("1547", "字体"), "font_size": ("1439", "尺寸"), "alignment": ("1051", "多行")}
_FLAGS = {"italic": "1780", "underline": "1781"}
_ALIASES = {
    "color": ("颜色", "文字颜色", "字体颜色", "文字色彩", "font_color", "text_color"),
    "font": ("字体", "fontname", "font_name"),
    "font_size": ("尺寸", "字号", "大小", "fontsize"),
    "alignment": ("多行", "水平", "水平对齐", "对齐", "多行对齐"),
    "italic": ("斜体", "1780"), "underline": ("下划线", "1781"),
}
_FIELDS = {alias: key for key, aliases in _ALIASES.items() for alias in (key, *aliases)}
_FIELDS.update({ident: key for key, (ident, _) in _COMBOS.items()})
# Keep the other native, editable fields on this sheet available by ID or name.
_NATIVE = {"仅作为批注使用 (不会显示于 HMI)": "1274",
           "闪烁": "1782", "预览实际的文字设置尺寸": "2783"}


def _value(key, value):
    if key in _FLAGS:
        if type(value) is not bool:
            raise ValueError("斜体和下划线须为 true 或 false。")
        return value
    if key == "color":
        if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
            raise ValueError("静态文字 color 须为 #RRGGBB。")
        return value.upper()
    if key == "font":
        if not isinstance(value, str) or not value.strip() or not value.isprintable() or len(value) > 64:
            raise ValueError("静态文字 font 须为已安装的字体名。")
        return value.strip()
    if key == "font_size":
        if isinstance(value, str) and re.fullmatch("[0-9]{1,3}", value):
            value = int(value)
        if type(value) is not int or value not in FONT_SIZES:
            raise ValueError("静态文字 font_size 须为 EBPro 原生字号。")
        return value
    if isinstance(value, str):
        value = HORIZONTAL_NAMES.get(value.casefold(), value)
        if value in HORIZONTAL_NAMES.values():
            return value
    raise ValueError("静态文字 alignment 须为 left、center、right 或对应的多行对齐选项。")


def style(changes):
    fields = (changes.get("properties") or {}).get(TAB, {})
    return {k: v for k, v in fields.items() if k in _ALIASES}


def check_font(changes, original):
    requested = style(changes)
    if not requested.keys() & {"font", "font_size"}:
        return
    values = {**(original.get("blob_properties") or {}), **requested}
    label = changes.get("label", original.get("label"))
    if label and values.get("font") and _missing_font_glyphs(label, values["font"], values.get("font_size", 16)):
        raise ValueError("所选字体无法完整显示静态文字，请更换字体。")


def normalize(changes, original):
    """Resolve aliases once at plan time, before selection or any modal UI."""
    output = dict(changes)
    tabs = {}
    for tab, fields in changes["properties"].items():
        if tab in ("安全", "轮廓"):
            tabs[tab] = fields
            continue
        if tab.strip().casefold() not in _TABS:
            raise ValueError("静态文字外观请使用 properties 下的「文字/批注」页，支持 color、font、font_size、alignment、italic、underline。")
        resolved = tabs.setdefault(TAB, {})
        for name, value in fields.items():
            if value is None:
                continue
            token = name.strip(" :：")
            key = _FIELDS.get(token.casefold())
            if token in ("1283", "内容"):
                if "label" in output or not isinstance(value, str):
                    raise ValueError("请用唯一的 label 字符串设置静态文字正文。")
                output["label"] = value
                continue
            if key is None:
                key = _NATIVE.get(token, token)
                if key not in _NATIVE.values():
                    raise ValueError("静态文字不支持该字段或控件序号，请用 color、font、font_size、alignment、italic、underline，正文用 label。")
                if key != "1782" and type(value) is not bool:
                    raise ValueError("静态文字复选框须为 true 或 false。")
            else:
                value = _value(key, value)
            if key in resolved:
                raise ValueError("静态文字同一属性不能重复指定。")
            resolved[key] = value
    output["properties"] = {tab: fields for tab, fields in tabs.items() if fields}
    if not output["properties"]:
        del output["properties"]
    if style(output) and output.keys() - {"properties", "label"}:
        raise ValueError("静态文字外观仅可与正文 label 一起更改。")
    check_font(output, original)
    return output


def write_style(executor, dlg, requested):
    """Called only on the already selected, owner-checked text tab."""
    import uiautomation as auto
    from .ebpro_canvas_reader import _color_swatch, _picker_color
    from .ebpro_change_editor import _verify_property_point

    panels = [c for c in dlg.GetChildren() if c.ClassName == "#32770" and c.Name == "文字标签"
              and not c.IsOffscreen and c.ProcessId == dlg.ProcessId]
    if len(panels) != 1:
        raise ValueError("无法唯一核对静态文字属性页。")
    panel, = panels
    # These are direct native children. Don't walk into a combo's edit or
    # enumerate its entire font list when looking for the next control.
    children = panel.GetChildren()

    def field(ident, kind, name):
        matches = [c for c in children if c.AutomationId == ident and c.ControlTypeName == kind
                   and not c.IsOffscreen and c.ProcessId == dlg.ProcessId]
        if len(matches) != 1:
            raise ValueError(f"无法唯一核对静态文字的{name}控件。")
        return matches[0]

    for ident, name in (("1545", "文字库"), ("1552", "字符串表")):
        check = field(ident, "CheckBoxControl", name)
        if check.GetTogglePattern().ToggleState != 0:
            raise ValueError("当前文字引用文字库或字符串表，不能按普通静态文字修改。")
    combos = {key: field(ident, "ComboBoxControl", name)
              for key, (ident, name) in _COMBOS.items() if key in requested}
    for key, combo in combos.items():
        _verify_property_point(dlg, combo, arrow=True)
        executor._write_dialog_control(combo, "ComboBoxControl", requested[key], option_name=_COMBOS[key][1])
    for key, ident in _FLAGS.items():
        if key in requested:
            control = field(ident, "CheckBoxControl", key)
            _verify_property_point(dlg, control)
            executor._write_dialog_control(control, "CheckBoxControl", requested[key])
    if "color" in requested:
        swatch = _color_swatch(executor, panel, "1988")
        _verify_property_point(dlg, swatch)
        _picker_color(executor, auto, dlg, dlg, swatch, requested["color"])
    for key, combo in combos.items():
        executor._wait_value(combo, "ComboBoxControl", str(requested[key]))
