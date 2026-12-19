"""Style-only edits for existing 421s drawings with a readable original."""
from .drawing_blob import rgb


TAB = "形状"
_KEYS = {"rectangle": {"fill_color", "border_color"}, "line": {"line_color"}}
_ALIASES = {"填充色": "fill_color", "边框色": "border_color", "线条颜色": "line_color"}


def style(changes):
    return (changes.get("properties") or {}).get(TAB, {})


def normalize(changes, original):
    properties = changes.get("properties") or {}
    if not any(name.strip().casefold() in (TAB, "shape") for name in properties):
        return changes
    if len(properties) != 1 or set(changes) != {"properties"}:
        raise ValueError("请单独计划图形颜色修改。")
    kind = original["type"]
    current = original.get("blob_properties") or {}
    resolved = {}
    for field, value in next(iter(properties.values())).items():
        key = _ALIASES.get(field, field)
        if key not in _KEYS[kind] or key in resolved:
            raise ValueError("矩形支持 fill_color、border_color，线条支持 line_color，每项只能指定一次。")
        if key not in current:
            raise ValueError("无法核实原始图形颜色，已停止修改。")
        if key == "fill_color" and current.get("filled") is not True:
            raise ValueError("矩形未启用填充，不能直接修改填充色。")
        rgb(value, key)
        resolved[key] = value.upper()
    if not resolved:
        raise ValueError("请指定图形颜色。")
    return {"properties": {TAB: resolved}}
