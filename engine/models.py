"""Portable document and catalog models; no desktop or transport dependencies."""
from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

from pydantic import (BaseModel, ConfigDict, Field, StrictBool, StrictFloat,
                      StrictInt, StrictStr, StringConstraints, model_validator)


Identifier = Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$", max_length=128)]
Text = Annotated[str, StringConstraints(strict=True)]
NonNegativeInt = Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)]
PositiveInt = Annotated[int, Field(strict=True, gt=0, le=2**31 - 1)]
Scalar = StrictStr | StrictBool | StrictInt | StrictFloat | None


class EngineModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True, allow_inf_nan=False)


class WidgetGeometry(EngineModel):
    """Target logical pixels, never the executor's signed compensation values."""
    x: NonNegativeInt
    y: NonNegativeInt
    width: PositiveInt
    height: PositiveInt


class Canvas(EngineModel):
    width: PositiveInt
    height: PositiveInt
    unit: Literal["px"] = "px"


class PLCBinding(EngineModel):
    """Structured binding. Device/area support is checked by the registry."""
    device_id: Identifier
    area: Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Z][A-Z0-9_]*$")]
    address: NonNegativeInt
    data_type: Identifier
    bit_index: Annotated[int, Field(strict=True, ge=0, le=31)] | None = None


class WidgetProperties(EngineModel):
    label: Annotated[str, StringConstraints(strict=True, min_length=1)] | None = None
    description: Text | None = None
    behavior: dict[str, Scalar] = Field(default_factory=dict)
    # Backend -> tab -> exact control ID -> value. Definitions whitelist keys.
    extensions: dict[str, dict[str, dict[str, Scalar]]] = Field(default_factory=dict)


class WidgetInstance(EngineModel):
    id: Identifier
    type: Identifier
    definition_version: Identifier = "1.0"
    geometry: WidgetGeometry
    bindings: dict[str, PLCBinding] = Field(default_factory=dict)
    properties: WidgetProperties = Field(default_factory=WidgetProperties)


class ScreenDocument(EngineModel):
    schema_version: Literal["1.0"] = "1.0"
    id: Identifier
    name: Text
    canvas: Canvas
    widgets: list[WidgetInstance] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_layout(self):
        seen = set()
        for widget in self.widgets:
            if widget.id in seen:
                raise ValueError(f"Duplicate widget id: {widget.id}")
            seen.add(widget.id)
            rect = widget.geometry
            if rect.x + rect.width > self.canvas.width or rect.y + rect.height > self.canvas.height:
                raise ValueError(f"Widget {widget.id!r} is outside canvas bounds")
        return self


class Diagnostic(EngineModel):
    code: str
    message: str
    severity: Literal["error", "warning"] = "error"
    path: str = ""


class Capability(EngineModel):
    status: Literal["verified", "unverified", "unsupported"]
    detail: str


class BindingSlot(EngineModel):
    access: Literal["read", "write", "read_write"]
    devices: list[Identifier] = Field(default_factory=lambda: ["local_hmi"])
    areas: list[str] = Field(default_factory=lambda: ["LB"])
    data_types: list[str] = Field(default_factory=lambda: ["bool"])
    capability: str = "binding.value"


class BackendDefinition(EngineModel):
    name: Literal["ebpro"] = "ebpro"
    template: Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Za-z0-9_][A-Za-z0-9_-]*$", max_length=128)]


class WidgetDefinition(EngineModel):
    type: Identifier
    version: Identifier = "1.0"
    display_name: str
    category: str
    defaults: dict = Field(default_factory=dict)
    # Closed JSON Schema subset: object, string, boolean, integer, number,
    # null, enum, properties, additionalProperties=false. No UIA algorithms.
    property_schema: dict
    binding_slots: dict[str, BindingSlot] = Field(default_factory=dict)
    backend: BackendDefinition
    capabilities: dict[str, Capability]
    available: bool = False
    diagnostics: list[Diagnostic] = Field(default_factory=list)


class TemplateFormat(EngineModel):
    name: str
    recorded_id: int
    path: Path
    byte_length: int
    sha256: str


class TemplateResolution(EngineModel):
    template: str
    backend: str = "ebpro"
    meta_path: Path
    schema_path: Path
    available: bool = False
    formats: list[TemplateFormat] = Field(default_factory=list)
    binary_schema: dict = Field(default_factory=dict)
    diagnostics: list[Diagnostic] = Field(default_factory=list)
