"""Field-level diagnostics shared by layout checks and generation."""
import re
from contextlib import contextmanager

if __package__:
    from .public_messages import public_error_details, public_text
else:
    from public_messages import public_error_details, public_text


FUNCTION_KEY_LABEL_FIELDS = {"font": "label_font", "font_size": "label_size"}


def misplaced_widget_property(path, kind, blob_fields):
    key = path[-1]
    replacement = FUNCTION_KEY_LABEL_FIELDS.get(key) if kind == "function_key" else None
    if replacement:
        return (f"function_key 请使用 {replacement}。"
                f"字段 {replacement} 请放在 widgets[{path[1]}].blob_properties.{replacement} 中。")
    if key in blob_fields:
        return f"字段 {key} 请放在 widgets[{path[1]}].blob_properties.{key} 中。"
    return None


class LayoutInputError(ValueError):
    def __init__(self, issues):
        self.issues = public_error_details(issues)
        super().__init__(" ".join(f"{issue['field']}：{issue['message']}" for issue in self.issues))


def field_issue(path, actual, message, expected=None):
    field = ""
    index = None
    for part in path:
        if isinstance(part, int):
            if index is None:
                index = part
            field += f"[{part}]"
        else:
            field += ("." if field else "") + str(part)
    return public_error_details(dict(index=index, field=field, actual=actual,
                                     message=message, expected=expected or message))


@contextmanager
def nested_entry(name, index, entry):
    try:
        yield
    except (KeyError, ValueError, TypeError) as exc:
        exc.layout_entry = (name, index, entry)
        raise


def item_error(collection, index, item, exc):
    message = public_text(exc)
    keys = re.findall(r"[a-zA-Z_]\w*", str(exc), re.ASCII)
    if isinstance(exc, KeyError):
        keys = [str(exc.args[0])]
        message = "缺少必填字段。"
    elif isinstance(exc, TypeError):
        message = "请核对组件必填字段、可选字段及参数类型。"
    path = [collection, index]
    if nested := getattr(exc, "layout_entry", None):
        name, subindex, item = nested
        path.extend((name, subindex))
    actual = item
    properties = item.get("blob_properties") if isinstance(item, dict) else None
    if isinstance(properties, dict) and any(key in properties for key in keys):
        key = next(k for k in keys if k in properties)
        path.extend(("blob_properties", key))
        actual = properties[key]
    elif isinstance(item, dict):
        key = next((k for k in keys if k in item), None)
        if key is None and (isinstance(exc, KeyError) or "required keyword-only argument" in str(exc)):
            key = keys[-1]
        if key:
            path.append(key)
            actual = item.get(key)
    caption = "组件" if collection == "blocks" else "控件"
    return LayoutInputError([field_issue(path, actual, f"第 {index + 1} 个{caption}：{message}", message)])
