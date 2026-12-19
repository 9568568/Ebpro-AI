"""Offline control engine V1. Existing UI/API/executor integrations are unchanged."""
from .models import (BackendDefinition, BindingSlot, Canvas, Capability, Diagnostic,
                     PLCBinding, ScreenDocument, TemplateFormat, TemplateResolution,
                     WidgetDefinition, WidgetGeometry, WidgetInstance, WidgetProperties)
from .registry import WidgetRegistry
from .adapter import (EngineValidationError, UnverifiedCapabilityWarning,
                      screen_to_legacy, widget_to_legacy)

__all__ = ["BackendDefinition", "BindingSlot", "Canvas", "Capability", "Diagnostic", "PLCBinding",
           "ScreenDocument", "TemplateFormat", "TemplateResolution", "WidgetDefinition",
           "WidgetGeometry", "WidgetInstance", "WidgetProperties", "WidgetRegistry",
           "EngineValidationError", "UnverifiedCapabilityWarning", "screen_to_legacy", "widget_to_legacy"]
