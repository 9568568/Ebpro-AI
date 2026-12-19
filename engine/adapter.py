"""Explicitly validated conversion to existing executor dictionaries only."""
from __future__ import annotations

import warnings

from .models import Diagnostic, ScreenDocument, WidgetInstance
from .registry import WidgetRegistry


class EngineValidationError(ValueError):
    def __init__(self, diagnostics: list[Diagnostic]):
        self.diagnostics = diagnostics
        super().__init__("; ".join(f"{d.code} ({d.path}): {d.message}" for d in diagnostics))


class UnverifiedCapabilityWarning(UserWarning):
    """Conversion requested explicitly despite missing real-editor verification."""


def widget_to_legacy(widget: WidgetInstance | dict, registry: WidgetRegistry, *,
                     allow_unverified: bool = False) -> dict:
    widget = WidgetInstance.model_validate(widget.model_dump() if isinstance(widget, WidgetInstance) else widget)
    diagnostics = registry.validate_widget(widget)
    errors = [d for d in diagnostics if d.severity == "error"]
    unverified = [d for d in diagnostics if d.code == "unverified_capability"]
    if errors or (unverified and not allow_unverified):
        raise EngineValidationError(errors + ([] if allow_unverified else unverified))
    if unverified:
        warnings.warn("; ".join(d.message for d in unverified), UnverifiedCapabilityWarning, stacklevel=2)
    result = {"type": registry.get_widget(widget.type).backend.template, **widget.geometry.model_dump()}
    # Registry semantics are separate from this backend's concrete limitations.
    # A future definition must not silently broaden this legacy V1 conversion.
    for slot_name, binding in widget.bindings.items():
        if (slot_name != "value" or binding.device_id != "local_hmi" or binding.area != "LB"
                or binding.data_type != "bool" or binding.bit_index is not None):
            raise EngineValidationError([Diagnostic(code="unsupported_legacy_binding", path=f"bindings.{slot_name}",
                message="V1 adapter supports only value=local_hmi/LB/bool without bit_index")])
        result["address"] = f"{binding.area}-{binding.address}"
    for key in ("label", "description"):
        value = getattr(widget.properties, key)
        if value is not None:
            result[key] = value
    if "mode" in widget.properties.behavior:
        result["mode"] = widget.properties.behavior["mode"]
    if set(widget.properties.behavior) - {"mode"}:
        raise EngineValidationError([Diagnostic(code="unsupported_legacy_property", path="properties.behavior",
                                               message="Legacy adapter only maps behavior.mode")])
    if set(widget.properties.extensions) - {"ebpro"}:
        raise EngineValidationError([Diagnostic(code="unsupported_legacy_property", path="properties.extensions",
                                               message="Legacy adapter only maps ebpro extensions")])
    if widget.properties.extensions.get("ebpro"):
        result["properties"] = widget.properties.extensions["ebpro"]
    return result


def screen_to_legacy(document: ScreenDocument | dict, registry: WidgetRegistry, *,
                     allow_unverified: bool = False) -> list[dict]:
    """No execution, counter resets, or inference of omitted canvas/device data."""
    document = ScreenDocument.model_validate(document.model_dump() if isinstance(document, ScreenDocument) else document)
    return [widget_to_legacy(widget, registry, allow_unverified=allow_unverified) for widget in document.widgets]
