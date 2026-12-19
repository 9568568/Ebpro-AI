"""Read-only control catalog, template diagnostics, and semantic validation.

Only the existing pure schema validator is reused. No payload registration,
binary patching, clipboard access, executor imports, or desktop input occurs.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path

from pydantic import ValidationError

from core.template_schema import validate_schema
from .models import (BackendDefinition, BindingSlot, Capability, Diagnostic,
                     PLCBinding, TemplateFormat, TemplateResolution,
                     WidgetDefinition, WidgetInstance)


TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "templates"


def _object(properties):
    return {"type": "object", "properties": properties, "additionalProperties": False}


def _builtin_definitions():
    # These are domain definitions, intentionally separate from binary schemas.
    for type_id, name, access in (("bit_switch", "位状态设置", "read_write"),
                                  ("bit_lamp", "位状态指示灯", "read")):
        yield WidgetDefinition(
            type=type_id, display_name=name, category="bit",
            defaults={"geometry": {"width": 140, "height": 60}},
            property_schema=_object({
                "label": {"type": ["string", "null"]},
                "description": {"type": ["string", "null"]},
                # No mode enum has been verified for either template.
                "behavior": _object({}),
                "extensions": _object({"ebpro": _object({
                    "一般属性": _object({"1174": {"type": "string"}}),
                    "标签": _object({"1272": {"type": "boolean"}}),
                })}),
            }),
            binding_slots={"value": BindingSlot(access=access)},
            backend=BackendDefinition(template=type_id),
            capabilities={
                "geometry": Capability(status="verified" if type_id == "bit_switch" else "unverified",
                    detail="用户已验证坐标尺寸" if type_id == "bit_switch" else "双样本标定通过，实机放置仍需验证"),
                **{key: Capability(status="unverified", detail="现有执行器已实现，尚未完成此模板的实机属性验证")
                   for key in ("binding.value", "label", "description", "properties")},
                "mode": Capability(status="unsupported", detail="尚无经确认的控件专属模式枚举和映射"),
            },
        )


def _check_property_schema(schema, path="properties"):
    """Reject schema constructs V1 cannot enforce instead of ignoring them."""
    if not isinstance(schema, dict) or set(schema) - {"type", "enum", "properties", "additionalProperties"}:
        raise ValueError(f"Unsupported property schema at {path}")
    types = schema.get("type")
    types = types if isinstance(types, list) else [types]
    if not types or set(types) - {"object", "string", "boolean", "integer", "number", "null"}:
        raise ValueError(f"Unsupported property type at {path}")
    if "object" in types:
        if schema.get("additionalProperties") is not False or not isinstance(schema.get("properties"), dict):
            raise ValueError(f"Object schema must explicitly forbid unknown properties at {path}")
        for key, child in schema["properties"].items():
            _check_property_schema(child, f"{path}.{key}")
    if "enum" in schema and not isinstance(schema["enum"], list):
        raise ValueError(f"Invalid enum at {path}")


def _validate_properties(value, schema, path, issues):
    types = schema["type"]
    types = types if isinstance(types, list) else [types]
    kind = ("null" if value is None else "boolean" if isinstance(value, bool)
            else "string" if isinstance(value, str) else "integer" if isinstance(value, int)
            else "number" if isinstance(value, float) else "object" if isinstance(value, dict) else "invalid")
    if kind not in types and not (kind == "integer" and "number" in types):
        issues.append(Diagnostic(code="invalid_property", path=path, message=f"Expected {types}, got {kind}"))
        return
    if "enum" in schema and value not in schema["enum"]:
        issues.append(Diagnostic(code="invalid_property", path=path, message=f"Value is not in {schema['enum']}"))
    if kind == "object":
        for key, child in value.items():
            if key not in schema["properties"]:
                issues.append(Diagnostic(code="unsupported_property", path=f"{path}.{key}",
                                         message=f"Property {key!r} is not declared for this widget"))
            else:
                _validate_properties(child, schema["properties"][key], f"{path}.{key}", issues)


class WidgetRegistry:
    """Snapshot catalog. Query results are copies; refresh never writes files."""

    def __init__(self, template_dir: str | Path | None = None):
        self.template_dir = Path(template_dir) if template_dir is not None else TEMPLATE_DIR
        self._declared = {item.type: item for item in _builtin_definitions()}
        self._snapshot = ({}, {})
        self.refresh()

    def register(self, definition: WidgetDefinition):
        definition = WidgetDefinition.model_validate(definition.model_dump()).model_copy(deep=True)
        _check_property_schema(definition.property_schema)
        if definition.property_schema["type"] != "object":
            raise ValueError("Widget property schema must describe an object")
        declared = {**self._declared, definition.type: definition}
        self._publish(declared)
        self._declared = declared

    def refresh(self):
        self._publish(self._declared)

    def _publish(self, declared):
        definitions, templates = {}, {}
        for type_id, original in declared.items():
            resolution = self._inspect_template(original.backend.template)
            definition = original.model_copy(deep=True)
            definition.available = resolution.available
            definition.diagnostics = deepcopy(resolution.diagnostics)
            if any(c.status == "unverified" for c in definition.capabilities.values()):
                definition.diagnostics.append(Diagnostic(code="attributes_unverified", severity="warning",
                    message="模板可用性不代表业务属性已经实机验证；请检查各项 capabilities"))
            definitions[type_id], templates[type_id] = definition, resolution
        self._snapshot = definitions, templates

    def _inspect_template(self, name):
        root = self.template_dir.resolve()
        result = TemplateResolution(template=name, meta_path=root / f"{name}_meta.json",
                                    schema_path=root / f"{name}_schema.json")

        def error(code, message, path):
            result.diagnostics.append(Diagnostic(code=code, message=message, path=str(path)))

        schema, metadata = None, None
        if not result.schema_path.is_file():
            error("schema_missing", "模板 Schema 不存在", result.schema_path)
        else:
            try:
                schema = validate_schema(json.loads(result.schema_path.read_text(encoding="utf-8-sig")), name)
                result.binary_schema = schema
            except (ValueError, OSError, TypeError) as exc:
                error("schema_invalid", str(exc), result.schema_path)
        if not result.meta_path.is_file():
            error("template_missing", "模板 meta 文件不存在", result.meta_path)
        else:
            try:
                metadata = json.loads(result.meta_path.read_text(encoding="utf-8-sig"))
                if (not isinstance(metadata, dict) or metadata.get("version") != 1
                        or metadata.get("template") != name
                        or not isinstance(metadata.get("formats"), list) or not metadata["formats"]):
                    raise ValueError("模板 meta 版本、名称或格式列表无效")
            except (ValueError, OSError) as exc:
                error("metadata_invalid", str(exc), result.meta_path)
                metadata = None
        by_name = {entry["name"]: entry for entry in schema["formats"]} if schema else {}
        seen, seen_ids = set(), set()
        for entry in metadata["formats"] if metadata else []:
            try:
                if not isinstance(entry, dict):
                    raise ValueError("meta 格式条目必须是对象")
                recorded_id, format_name = entry.get("id"), entry.get("name")
                if (type(recorded_id) is not int or not 0xC000 <= recorded_id <= 0xFFFF
                        or not isinstance(format_name, str) or not format_name
                        or format_name in seen or recorded_id in seen_ids):
                    raise ValueError("meta 格式名或 ID 非法、重复")
                seen.add(format_name)
                seen_ids.add(recorded_id)
                filename = f"{name}_{recorded_id}.bin"
                if entry.get("file") != filename:
                    raise ValueError("meta 二进制文件名与模板及历史格式 ID 不匹配")
                path = root / filename
                if not path.resolve().is_relative_to(root):
                    raise ValueError("模板文件指向 templates 目录之外")
                if not path.is_file():
                    error("template_missing", "模板二进制文件不存在", path)
                    continue
                raw = path.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                result.formats.append(TemplateFormat(name=format_name, recorded_id=recorded_id,
                    path=path, byte_length=len(raw), sha256=digest))
                profile = by_name.get(format_name)
                if profile and len(raw) != profile["byte_length"]:
                    error("length_mismatch", f"模板长度 {len(raw)} != {profile['byte_length']}", path)
                if profile and not profile.get("sha256"):
                    error("sha256_missing", "Schema 缺少 SHA256，无法确认模板身份", result.schema_path)
                elif profile and digest != profile["sha256"]:
                    error("sha256_mismatch", "模板 SHA256 与 Schema 不匹配", path)
            except (ValueError, OSError) as exc:
                error("metadata_invalid", str(exc), result.meta_path)
        for missing in by_name.keys() - seen:
            error("format_missing", f"meta 缺少 Schema 格式 {missing!r}", result.meta_path)
        result.available = not result.diagnostics
        return result

    def list_widgets(self, backend="ebpro", include_unavailable=False) -> list[WidgetDefinition]:
        return [item.model_copy(deep=True) for _, item in sorted(self._snapshot[0].items())
                if item.backend.name == backend and (include_unavailable or item.available)]

    def get_widget(self, type_id) -> WidgetDefinition:
        try:
            return self._snapshot[0][type_id].model_copy(deep=True)
        except KeyError as exc:
            raise KeyError(f"Unknown widget type: {type_id}") from exc

    def resolve_template(self, type_id, backend="ebpro") -> TemplateResolution:
        definition = self.get_widget(type_id)
        if definition.backend.name != backend:
            raise ValueError(f"Unsupported backend {backend!r} for {type_id!r}")
        return self._snapshot[1][type_id].model_copy(deep=True)

    def get_input_schema(self, type_id) -> dict:
        definition = self.get_widget(type_id)
        schema = WidgetInstance.model_json_schema()
        schema["properties"]["type"] = {"type": "string", "const": definition.type}
        schema["properties"]["definition_version"] = {"type": "string", "const": definition.version,
                                                        "default": definition.version}
        schema["properties"]["properties"] = deepcopy(definition.property_schema)
        label_schema = schema["properties"]["properties"]["properties"].get("label")
        if label_schema is not None:
            label_schema["minLength"] = 1
        schema["x-capabilities"] = {key: value.model_dump() for key, value in definition.capabilities.items()}
        bindings = {}
        for name, slot in definition.binding_slots.items():
            binding = PLCBinding.model_json_schema()
            for key, values in (("device_id", slot.devices), ("area", slot.areas), ("data_type", slot.data_types)):
                binding["properties"][key]["enum"] = values
            binding["properties"]["bit_index"] = {"type": "null", "default": None}
            bindings[name] = binding
        schema["properties"]["bindings"] = _object(bindings)
        return schema

    def validate_widget(self, widget) -> list[Diagnostic]:
        try:
            # Reparse copies so mutated nested models cannot bypass validation.
            widget = WidgetInstance.model_validate(widget.model_dump() if isinstance(widget, WidgetInstance) else widget)
        except ValidationError as exc:
            return [Diagnostic(code="invalid_widget", message=str(exc))]
        try:
            definition = self.get_widget(widget.type)
        except KeyError:
            return [Diagnostic(code="unknown_widget_type", path="type", message=f"Unknown widget type: {widget.type}")]
        issues = [d for d in definition.diagnostics if d.severity == "error"]
        if widget.definition_version != definition.version:
            issues.append(Diagnostic(code="definition_version_mismatch", path="definition_version",
                                     message=f"Expected definition version {definition.version}"))
        props = widget.properties.model_dump()
        _validate_properties(props, definition.property_schema, "properties", issues)
        requested = []
        for key in ("label", "description"):
            if props[key] is not None:
                requested.append(key)
        if props["behavior"]:
            requested.extend(props["behavior"])
        if any(fields for tabs in props["extensions"].values() for fields in tabs.values()):
            requested.append("properties")
        for slot_name, binding in widget.bindings.items():
            slot = definition.binding_slots.get(slot_name)
            if slot is None:
                issues.append(Diagnostic(code="unsupported_binding_slot", path=f"bindings.{slot_name}",
                                         message=f"Unknown binding slot {slot_name!r}"))
                continue
            requested.append(slot.capability)
            for key, allowed in (("device_id", slot.devices), ("area", slot.areas), ("data_type", slot.data_types)):
                # V1 legacy conversion can represent only local LB boolean bits.
                value = getattr(binding, key)
                if value not in allowed:
                    issues.append(Diagnostic(code="unsupported_binding", path=f"bindings.{slot_name}.{key}",
                                             message=f"Unsupported {key}: {value!r}; allowed: {allowed}"))
            if binding.bit_index is not None:
                issues.append(Diagnostic(code="unsupported_binding", path=f"bindings.{slot_name}.bit_index",
                                         message="LB boolean bindings do not support word bit_index"))
        for key in sorted(set(requested)):
            capability = definition.capabilities.get(key)
            if capability is None or capability.status == "unsupported":
                issues.append(Diagnostic(code="unsupported_capability", path=key, message=f"Unsupported capability: {key}"))
            elif capability.status == "unverified":
                issues.append(Diagnostic(code="unverified_capability", severity="warning", path=key,
                                         message=f"{key}: {capability.detail}"))
        return issues
