"""Authenticated loopback REST/SSE service and a stdio-to-SSE client bridge."""
from __future__ import annotations

import asyncio
from functools import partial, wraps
from contextlib import asynccontextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import threading
from weakref import WeakKeyDictionary
from time import perf_counter
from typing import Annotated, Literal, Optional

if __package__ in (None, "") and not getattr(sys, "frozen", False):
    # Clients also launch this module by its file path from another directory.
    source_root = str(Path(__file__).resolve().parents[1])
    if source_root not in sys.path:
        sys.path.insert(0, source_root)

if __name__ == '__main__' and '--stdio-bridge' in sys.argv:
    import argparse
    from core.tool_catalog import TOOL_PROFILES
    from server.stdio_client import run_stdio_bridge
    parser = argparse.ArgumentParser()
    parser.add_argument("--stdio-bridge", action="store_true")
    parser.add_argument("--tool-profile", choices=TOOL_PROFILES)
    asyncio.run(run_stdio_bridge(tool_profile=parser.parse_args().tool_profile))
    raise SystemExit

from core.runtime_paths import api_key_path as _runtime_api_key_path, app_dir as _runtime_app_dir, bundle_root as _runtime_bundle_root, is_frozen as _runtime_is_frozen
from server.stdio_client import load_or_create_api_key, run_stdio_bridge

ROOT = _runtime_bundle_root()
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import anyio
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StrictBool, StrictInt, StrictStr, ValidationError
from PySide6.QtCore import QThread, Signal
from starlette.responses import JSONResponse, RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
import uvicorn

from core.ebpro_canvas_reader import EditorBusy
from core.ebpro_executor import EBProExecutor, EditorDependencyError, serialized, serialized_scope
from core.ebpro_native_bridge import editor_build_status
from core.editor_windows import EditorWindowError, window_permissions
from core.canvas_changes import ChangeConflict, digest
from server.prepared_layouts import PreparedLayouts, active_scope
from server.layout_jobs import LayoutJobs
from server.layout_coverage import AuditReceipts, project_scope
from core.overwrite_guard import confirmation_scope
from server.editor_sessions import EditorClient, RestTargets
from core.tool_catalog import (
    BATCH_PLAN_PATTERN, BATCH_UPDATE_MAX, BATCH_UPDATE_PARAMETERS, ChangeAction, check_change_arguments,
)
from core.data_sampling import MAX_GROUPS
from core.event_alarms import MAX_ALARMS
from core import ebpro_preview, image_detector, image_splitter, layout_validator
from core.hmi_blocks import DEFAULT_BLOCK_THEME, expand_hmi_blocks
from core.layout_errors import LayoutInputError, field_issue, item_error, misplaced_widget_property
from server.request_log import RequestLog
from core.asset_library import AssetLibrary, save_clipboard_to_library
from core.plc_tags import PLCTagStore, bind_plc_tags, apply_tag_properties, has_tag_reference, strip_null_tags
from core.s7_bindings import S7Control, S7Preview, preview_s7_bindings as compare_s7_bindings
from core.s7_rebind import S7Binding, S7Rebind
from core.s7_canvas import S7Page
from core.plc_inventory import InspectPLC
from core.tag_project_builder import ProjectGenerationError, generate_project_from_tags as build_tag_project
from core.asset_themes import DEFAULT_THEME
from core.hmi_backend import BackendManager
from core.version import APP_VERSION
from core.mcp_installer import SERVICE
from core.ebpro_knowledge import list_docs as list_kb_docs, read_doc as read_kb_doc, search_docs as search_kb_docs
from core.ebpro_uia_probe import run_probe_action
from core.public_messages import editor_next_action, editor_receipt, public_error_details, public_text
from core.tool_catalog import (
    ALIASES, CORE_INSTRUCTIONS, MCP_INSTRUCTIONS, TOOL_PROFILE_HEADER, TOOL_ROUTES,
    compact_schema, field_guidance, resolve_tool_profile, visible_tool_names,
)
from core.ebpro_knowledge import query_docs as query_kb_docs
from core import (
    alarm_display_blob,
    alarm_table_blob,
    ascii_blob,
    bar_graph_blob,
    bit_lamp_blob,
    bit_switch_blob,
    combo_button_blob,
    date_time_blob,
    ellipse_blob,
    event_display_blob,
    flow_block_blob,
    function_key_blob,
    history_data_display_blob,
    line_blob,
    meter_blob,
    numeric_blob,
    operation_log_blob,
    option_list_blob,
    pie_chart_blob,
    polygon_blob,
    recipe_view_blob,
    rectangle_blob,
    set_word_blob,
    slider_blob,
    static_picture_blob,
    static_text_blob,
    table_blob,
    trend_display_blob,
    word_lamp_blob,
    direct_window_blob,
    indirect_window_blob,
    multi_state_switch_blob,
    moving_shape_blob,
    xy_plot_blob,
)

HOST = "127.0.0.1"
PORT = int(os.environ.get("MAII_PORT", "18888"))

_BLOB_CAPABILITY_MODULES = dict((
    ("bit_lamp", bit_lamp_blob), ("bit_switch", bit_switch_blob),
    ("numeric", numeric_blob), ("word_lamp", word_lamp_blob),
    ("text", static_text_blob), ("picture", static_picture_blob),
    ("function_key", function_key_blob), ("set_word", set_word_blob),
    ("ascii", ascii_blob), ("bar_graph", bar_graph_blob),
    ("meter", meter_blob), ("option_list", option_list_blob),
    ("slider", slider_blob), ("trend_display", trend_display_blob),
    ("alarm_display", alarm_display_blob), ("combo_button", combo_button_blob),
    ("alarm_table", alarm_table_blob), ("pie_chart", pie_chart_blob),
    ("rectangle", rectangle_blob), ("ellipse", ellipse_blob),
    ("line", line_blob), ("date_time", date_time_blob),
    ("polygon", polygon_blob), ("history_data_display", history_data_display_blob),
    ("event_display", event_display_blob), ("flow_block", flow_block_blob),
    ("recipe_view", recipe_view_blob), ("operation_log", operation_log_blob),
    ("xy_plot", xy_plot_blob), ("table", table_blob),
    ("direct_window", direct_window_blob), ("indirect_window", indirect_window_blob),
    ("multi_state_switch", multi_state_switch_blob), ("moving_shape", moving_shape_blob)
))

OptionText = Annotated[StrictStr, Field(min_length=1, max_length=option_list_blob.MAX_OPTION_TEXT_UNITS)]
OptionTextList = Annotated[list[OptionText], Field(min_length=1, max_length=option_list_blob.MAX_OPTIONS)]


class WidgetItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: str = "bit_switch"
    x: int = Field(strict=True, ge=0, le=2147483647)
    y: int = Field(strict=True, ge=0, le=2147483647)
    width: int = Field(strict=True, gt=0, le=2147483647)
    height: int = Field(strict=True, gt=0, le=2147483647)
    label: Optional[str] = ""
    label_tag: str | None = None
    address: Optional[str] = ""
    device: str | None = None
    tag: str | None = Field(default=None, exclude=True)
    mode: Optional[str] = None
    description: Optional[str] = None
    properties: Optional[dict[str, dict[str, str | int | float | bool | None]]] = None
    blob_properties: dict[str, str | int | bool | FiniteFloat | OptionTextList] | None = None

    def placement_fields(self) -> dict:
        # Injecting an omitted label as "" can enable a blank state caption
        # and prevents both local selections and external sample matching.
        # Keep explicit empty strings, False and zero. The default type is real.
        return {"type": self.type, **self.model_dump(exclude_unset=True, exclude_none=True)}


class EditorSelectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hwnd: int | None = Field(default=None, strict=True, gt=0)
    project: str | None = Field(default=None, min_length=1)


class ChangePlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: ChangeAction
    object_ref: dict | None = None
    window_no: StrictInt | None = None
    changes: dict | None = None


class ChangeApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan_id: StrictStr
    confirm: StrictBool = False
    cancel: StrictBool = False


class BatchUpdateItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    object_ref: dict = Field(min_length=1)
    changes: dict = Field(min_length=1)


BatchUpdateItems = Annotated[list[BatchUpdateItem], Field(min_length=1, max_length=BATCH_UPDATE_MAX)]
BatchUpdateId = Annotated[StrictStr, Field(pattern=BATCH_PLAN_PATTERN)]
BatchUpdateLimit = Annotated[StrictInt, Field(ge=1, le=BATCH_UPDATE_MAX)]


class BatchUpdatePlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: BatchUpdateItems


class BatchUpdateStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan_id: BatchUpdateId


class BatchUpdateApplyRequest(BatchUpdateStatusRequest):
    confirm: StrictBool = False
    cancel: StrictBool = False
    resume: StrictBool = False
    restore: StrictBool = False
    limit: BatchUpdateLimit | None = None


class LayoutOptions(BaseModel):
    auto_style: StrictBool = False
    layout_id: StrictStr | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")


class GenerateLayoutRequest(LayoutOptions):
    model_config = ConfigDict(extra="forbid")
    background: StrictBool = False
    stop_task_id: StrictStr | None = Field(default=None, min_length=1, max_length=100)
    widgets: list[WidgetItem] = Field(default_factory=list, max_length=500)
    blocks: list[dict] | None = Field(default=None, max_length=100)
    theme: str = DEFAULT_BLOCK_THEME
    reset_cascade: bool = False
    window_no: int | None = Field(default=None, strict=True, ge=0, le=65535)
    canvas_width: int = Field(default=1024, strict=True, ge=1, le=4096)
    canvas_height: int = Field(default=600, strict=True, ge=1, le=4096)
    detected_elements: list[dict] | None = Field(default=None, max_length=500)
    tag_table: str | None = None
    auto_bind_tags: bool = False
    checkpoint_id: StrictStr | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")
    resume: StrictBool = False


class SaveProjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    output_path: StrictStr | None = None
    overwrite: StrictBool = False


class ValidateLayoutRequest(LayoutOptions):
    model_config = ConfigDict(extra="forbid")
    prepare: StrictBool = False
    check: Literal["preflight", "progress", "audit", "task", "coverage"] = "preflight"
    audit_ids: list[Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{32}$")]] | None = Field(
        default=None, min_length=1, max_length=32)
    task_id: StrictStr | None = Field(default=None, min_length=1, max_length=100)
    widgets: list[dict] = Field(default_factory=list, max_length=500)
    blocks: list[dict] | None = Field(default=None, max_length=100)
    theme: str = DEFAULT_BLOCK_THEME
    window_no: int | None = Field(default=None, strict=True, ge=0, le=65535)
    reset_cascade: bool = Field(default=False, strict=True)
    canvas_width: int = Field(default=1024, strict=True, ge=1, le=4096)
    canvas_height: int = Field(default=600, strict=True, ge=1, le=4096)
    detected_elements: list[dict] | None = Field(default=None, max_length=500)
    tag_table: str | None = None
    auto_bind_tags: bool = False
    checkpoint_id: StrictStr | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")
    resume: StrictBool = False


class ImportTagsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_path: str
    table_name: str | None = None
    address_mode: Literal["auto", "s7_absolute"] = "auto"
    device_filter: str | None = None
    driver: StrictStr | None = None
    target_device: StrictStr | None = None
    gx_overrides: dict[str, dict[str, str | int | float]] | None = None


class OverwriteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: StrictBool = False
    confirmation_id: StrictStr | None = None


class ProjectSymbol(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: StrictStr
    access: Literal["RO", "RW"]


class ProjectConnection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    driver: StrictStr | None = None
    endpoint: StrictStr | None = None
    station: StrictStr | StrictInt | None = None
    symbols: dict[str, ProjectSymbol] | None = None


class TagProjectRequest(OverwriteRequest):
    binding_mode: Literal["external_pages_only", "local_demo"] = "external_pages_only"
    target_device: StrictStr | None = None
    connections: dict[str, ProjectConnection] | None = None
    preview_only: StrictBool = False
    tag_table: str | None = None
    start_window_no: StrictInt = Field(default=10, ge=10, le=1996)
    configure_subsystems: StrictBool = True


SamplingGroups = Annotated[list[dict], Field(min_length=1, max_length=MAX_GROUPS)]
EventAlarms = Annotated[list[dict], Field(min_length=1, max_length=MAX_ALARMS)]


class LabelEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[StrictStr, Field(min_length=1)]
    description: StrictStr | None = None
    text: StrictStr | None = None
    texts: list[StrictStr] | None = None
    states: list[list[StrictStr]] | None = None


LabelEntries = Annotated[list[LabelEntry], Field(min_length=1)]


class LabelLibraryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entries: LabelEntries


class ImportDataSamplingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    groups: SamplingGroups


class ImportEventAlarmsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alarms: EventAlarms


MacroName = Annotated[StrictStr, Field(min_length=1, max_length=64)]
MacroCode = Annotated[StrictStr, Field(min_length=1)]
MacroId = Annotated[StrictInt, Field(ge=1, le=255)]
MacroPeriod = Annotated[FiniteFloat, Field(strict=True, ge=0.1, le=86400)]


MACRO_FIELDS = "允许的字段为 name, code, macro_id, periodic_seconds, run_on_startup。"


class UpsertMacroRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: MacroName
    code: MacroCode
    macro_id: MacroId | None = None
    periodic_seconds: MacroPeriod | None = None
    run_on_startup: StrictBool = False


class ProbeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str
    params: dict = Field(default_factory=dict)


class SimulationPreviewRequest(BaseModel):
    overwrite: StrictBool = False
    model_config = ConfigDict(extra="forbid")
    output_name: str | None = None
    window_no: int | None = Field(default=None, strict=True, ge=0, le=65535)
    navigation: list[list[StrictInt]] | None = Field(default=None, max_length=12)
    timeout_seconds: int = Field(default=90, strict=True, ge=15, le=180)

    def options(self):
        return self.model_dump(exclude=set() if self.overwrite else {"overwrite"})


class SwitchWindowRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    window_no: int = Field(strict=True, ge=0, le=65535)


class PlaceLibraryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: str
    x: int = Field(strict=True, ge=0, le=65535)
    y: int = Field(strict=True, ge=0, le=65535)
    window_no: int | None = Field(default=None, strict=True, ge=0, le=65535)
    theme: str = DEFAULT_THEME


class SaveClipboardRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=64)
    category: str = "我的收藏"


_StrictInteger = Annotated[int, Field(strict=True)]


class WindowPropertyChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    width: _StrictInteger | None = None
    height: _StrictInteger | None = None
    background_color: str | None = None
    start_x: _StrictInteger | None = None
    start_y: _StrictInteger | None = None
    underlay_windows: list[_StrictInteger] | None = None


class CreateWindowRequest(WindowPropertyChanges):
    window_no: _StrictInteger


class UpdateWindowRequest(WindowPropertyChanges):
    window_no: _StrictInteger | None = None
    include_timings: bool = False


class PicturePairItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    off_png: str
    on_png: str


class SingleImportAssetRequest(PicturePairItem):
    project_file: str | None = None


class BatchImportAssetsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pairs: list[PicturePairItem] = Field(min_length=1, max_length=200)
    include_timings: bool = False


class _SplitRectangle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: FiniteFloat = Field(strict=True, ge=0)
    y: FiniteFloat = Field(strict=True, ge=0)
    width: FiniteFloat = Field(strict=True, gt=0)
    height: FiniteFloat = Field(strict=True, gt=0)


class TextBoxItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: int = Field(strict=True, ge=0)
    y: int = Field(strict=True, ge=0)
    width: int = Field(strict=True, gt=0)
    height: int = Field(strict=True, gt=0)


class SplitComponentItem(_SplitRectangle):
    name: str
    kind: image_splitter.ComponentKind
    snap: bool = Field(default=True, strict=True)
    on_style: image_splitter.OnStyle | None = None
    strip_text: Optional[bool] = Field(default=None, strict=True)
    text_box: Optional[TextBoxItem] = None
    text_inset: Optional[int] = Field(default=None, strict=True, ge=0, le=64)


class EraseRegionItem(_SplitRectangle):
    fill: str = "auto"


class SplitReferenceImageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_image: str
    output_dir: str
    components: list[SplitComponentItem] = Field(min_length=1, max_length=image_splitter.MAX_COMPONENTS)
    erase_regions: list[EraseRegionItem] | None = None
    canvas_width: int = Field(default=1024, strict=True, ge=1, le=4096)
    canvas_height: int = Field(default=600, strict=True, ge=1, le=4096)
    fit_mode: image_splitter.FitMode = "contain"
    coord_space: image_splitter.CoordSpace = "canvas"
    snap_edges: bool = Field(default=True, strict=True)
    erase_mode: image_splitter.EraseMode = "auto"
    strip_text: bool = Field(default=True, strict=True)
    include_background: bool = Field(default=False, strict=True)


class DetectElementsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_image: str
    canvas_width: int = Field(default=1024, strict=True, ge=1, le=4096)
    canvas_height: int = Field(default=600, strict=True, ge=1, le=4096)
    fit_mode: image_splitter.FitMode = "contain"
    output_name: str | None = None
    max_elements: int = Field(default=120, strict=True, ge=1, le=image_detector.MAX_ELEMENTS)


class APIKeyMiddleware:
    """Pure ASGI middleware: protect the SSE stream AND message POSTs."""
    def __init__(self, app, api_key: str):
        self.app, self.api_key = app, api_key.encode("utf-8")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            supplied = dict(scope.get("headers", [])).get(b"x-api-key", b"")
            if not secrets.compare_digest(supplied, self.api_key):
                await JSONResponse({"detail": "Invalid or missing X-API-Key"}, status_code=401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


_STRUCTURED_ERRORS = (ChangeConflict, EditorWindowError, ebpro_preview.PreviewIssue, ProjectGenerationError)


def _error_action(cause, detail):
    # Generation wraps even a failed instance selection in a list of layout issues.
    # Use the original exception instead of scanning user-supplied layout fields.
    if isinstance(cause, (EditorBusy, ebpro_preview.PreviewBusy)):
        detail = {"reason": "editor_busy"}
    elif isinstance(cause, _STRUCTURED_ERRORS):
        detail = cause.details
    elif isinstance(cause, (ValueError, RuntimeError)):
        detail = str(cause)
    return editor_next_action(detail, error=True)


class PublicFastMCP(FastMCP):
    def __init__(self, name, *, executor, api_key, tool_profile=None, **kwargs):
        self.tool_profile = resolve_tool_profile(tool_profile)
        kwargs.setdefault("instructions", CORE_INSTRUCTIONS if self.tool_profile == "core" else MCP_INSTRUCTIONS)
        super().__init__(name, **kwargs)
        self._api_key = api_key
        self._executor = executor
        self._clients = WeakKeyDictionary()

    def editor_client(self):
        try:
            session = self.get_context().session
        except ValueError:
            # In-process call_tool outside the transport has no ServerSession.
            session = asyncio.current_task()
        return self._clients.setdefault(session, EditorClient())

    async def list_tools(self):
        # An explicit bridge preference only applies to this authenticated
        # request, even if other clients already use the same desktop service.
        try:
            request = self.get_context().request_context.request
        except ValueError:
            request = None  # In-process discovery, outside an MCP session.
        profile = request.headers.get(TOOL_PROFILE_HEADER) if request is not None else None
        visible = visible_tool_names(profile or self.tool_profile)
        return [tool.model_copy(update={"inputSchema": compact_schema(tool.inputSchema),
                                        "outputSchema": compact_schema(tool.outputSchema)})
                for tool in await super().list_tools() if tool.name in visible]

    async def call_tool(self, name, arguments):
        try:
            if name in BATCH_UPDATE_PARAMETERS:
                # FastMCP otherwise parses JSON strings and discards extra
                # arguments before the tool can check explicit confirmation.
                try:
                    check_change_arguments(name, arguments)
                except ValueError as exc:
                    raise ToolError(str(exc)) from None
            if name == "upsert_ebpro_macro":
                try:
                    UpsertMacroRequest.model_validate(arguments or {})
                except ValidationError as exc:
                    raise ToolError(public_text(exc.errors(include_input=False)[0]["msg"]) + " " + MACRO_FIELDS) from None
            if name == "generate_hmi_widgets":
                name = ALIASES[name]
            client = self.editor_client()
            scope = (client.editor_request(self._executor)
                     if isinstance(self._executor, EBProExecutor) else nullcontext())
            with scope, confirmation_scope(client):
                return await super().call_tool(name, arguments)
        except ToolError as exc:
            # FastMCP keeps the original exception as the cause. Keep isError
            # true and return parseable JSON for a blocked operation.
            cause = exc.__cause__
            action = _error_action(cause, None)
            if action or isinstance(cause, _STRUCTURED_ERRORS):
                result = dict(cause.details) if isinstance(cause, _STRUCTURED_ERRORS) else {"message": str(cause)}
                if action:
                    result["next_action"] = action
                body = json.dumps(public_error_details(result, api_key=self._api_key), ensure_ascii=False)
                raise ToolError(body if action else f"Error executing tool {name}: {body}") from None
            raise ToolError(public_text(exc, api_key=self._api_key)) from None


def create_app(executor: EBProExecutor, api_key: str, log_callback=None, restart_callback=None,
               *, tool_profile=None) -> FastAPI:
    def log(message):
        if log_callback is not None:
            log_callback(public_text(message, api_key=api_key))

    rest_targets = RestTargets()
    prepared_pages = PreparedLayouts()
    receipts = AuditReceipts()
    jobs = LayoutJobs()

    @asynccontextmanager
    async def lifespan(app):
        jobs.reopen()
        try:
            yield
        finally:
            jobs.close()
            await asyncio.to_thread(jobs.wait)

    async def request_editor(request: Request,
                             x_maii_editor_hwnd: Annotated[int | None, Header(gt=0)] = None,
                             x_maii_editor_target: Annotated[str | None, Header(max_length=4096)] = None):
        if not isinstance(executor, EBProExecutor):
            yield
            return
        client = rest_targets.lookup(request, x_maii_editor_hwnd, x_maii_editor_target)
        context = (client.editor_request(executor) if client else
                   executor.editor_request(x_maii_editor_hwnd, selection=None))
        try:
            context.__enter__()
        except ValueError as exc:
            raise HTTPException(422, public_text(exc)) from exc
        try:
            with confirmation_scope(client):
                yield
        finally:
            context.__exit__(None, None, None)

    app = FastAPI(title="Maii Studio", version=APP_VERSION, dependencies=[Depends(request_editor)],
                  lifespan=lifespan)
    app.state.layout_jobs = jobs
    app.add_middleware(APIKeyMiddleware, api_key=api_key)
    app.add_middleware(RequestLog)
    app.state.accepting_requests = True
    app.state.executor = executor
    inbox = getattr(executor, "asset_inbox", None)
    library = AssetLibrary(inbox if isinstance(inbox, (Path, str)) else None)
    app.state.asset_library = library
    backends = BackendManager(executor)
    app.state.backend_manager = backends
    weintek = backends.backends["weintek"]

    def dependency_status(exc):
        # A runtime failure is not evidence that the editor is closed. Never
        # substitute an unverified window when constructing a status receipt.
        return dict(ebpro_running=None, active_backends=[], backend=None, instances=[],
                    selected_instance=None, service_pid=os.getpid(), busy=weintek.is_busy,
                    templates=[], has_modal_dialog=None, active_window_title="",
                    environment_error=dict(code=exc.code, message=str(exc)),
                    **editor_build_status(None, blocked=str(exc)))

    @app.exception_handler(EditorDependencyError)
    async def editor_dependency_error(request, exc):
        # Explicit HWND selection resolves the project in the request dependency,
        # before the endpoint itself can produce a diagnostic response.
        if request.url.path == TOOL_ROUTES["get_ebpro_environment"][1]:
            return JSONResponse(dependency_status(exc))
        return JSONResponse({"detail": dict(code=exc.code, message=str(exc))}, status_code=503)

    @app.exception_handler(StarletteHTTPException)
    async def public_http_error(request, exc):
        error = StarletteHTTPException(exc.status_code, public_error_details(exc.detail, api_key=api_key), exc.headers)
        detail = error.detail
        if isinstance(detail, list) and detail:
            detail = detail[0]
        if isinstance(detail, dict):
            detail = detail.get("message") or detail.get("msg")
        if isinstance(detail, str):
            request.state.request_error = detail[:240]
        if error.status_code in (409, 422, 503) and (action := _error_action(exc.__cause__, error.detail)):
            # Keep string, list and object detail shapes intact for existing clients.
            return JSONResponse({"detail": error.detail, "next_action": public_text(action, api_key=api_key)},
                                status_code=error.status_code, headers=error.headers)
        return await http_exception_handler(request, error)

    @app.exception_handler(RequestValidationError)
    async def public_validation_error(request, exc):
        if request.url.path in {TOOL_ROUTES[name][1] for name in BATCH_UPDATE_PARAMETERS}:
            # Invalid item lists can contain the entire screen and references.
            errors = [{k: e[k] for k in ("type", "loc", "msg")} for e in exc.errors()]
            return JSONResponse(status_code=422, content={"detail": public_error_details(errors, api_key=api_key)})
        if request.url.path == "/api/assets/split":
            errors = public_error_details(jsonable_encoder(exc.errors()))
            for item in errors:
                if "text_box" in item["loc"]:
                    item["msg"] += " text_box 须使用当前组件内的相对坐标 [0..width, 0..height]，请先减去组件自身的 x、y。"
            return JSONResponse(status_code=422, content={"detail": errors})
        if request.url.path == "/api/macros/upsert":
            errors = public_error_details(jsonable_encoder(exc.errors()))
            for item in errors:
                item.pop("input", None)
                item["msg"] += " " + MACRO_FIELDS
            return JSONResponse(status_code=422, content={"detail": errors})
        if request.url.path in {"/api/generate", "/api/layout/validate"}:
            issues = layout_model_issues(exc, request_body=exc.body)
            request.state.request_error = issues[0]["field"] + "：" + issues[0]["message"]
            return JSONResponse(status_code=422, content={"detail": issues})
        return JSONResponse(status_code=422, content={"detail": public_error_details(jsonable_encoder(exc.errors()))})

    def layout_model_issues(exc, prefix=(), *, request_body=None, widget=None):
        issues = []
        for err in exc.errors():
            path = [*prefix, *(part for part in err["loc"] if part != "body")]
            actual = None if err["type"] == "missing" else jsonable_encoder(err.get("input"))
            message = err["msg"]
            if err["type"] == "extra_forbidden" and len(path) == 3 and path[0] == "widgets":
                current = widget
                if current is None and isinstance(request_body, dict):
                    raw_widgets = request_body.get("widgets")
                    if isinstance(raw_widgets, list) and type(path[1]) is int and path[1] < len(raw_widgets):
                        current = raw_widgets[path[1]]
                if isinstance(current, dict):
                    kind = current.get("type", "bit_switch")
                    module = _BLOB_CAPABILITY_MODULES.get(kind) if isinstance(kind, str) else None
                    fields = module.capabilities().get("blob_properties", {}) if module else {}
                    message = misplaced_widget_property(path, kind, fields) or message
            issue = field_issue(path, actual, message)
            issue.update(type=err["type"], loc=list(err["loc"]), msg=issue["message"])
            issues.append(public_error_details(issue))
        return issues

    from core.plc_profile import batch_resources

    @batch_resources()
    def layout_items(widgets, *, preflight_only=False):
        items = []
        templates = {}
        for index, widget in enumerate(widgets):
            try:
                item = WidgetItem.model_validate(widget)
                checked = EBProExecutor._validate_widget(item.placement_fields())
                EBProExecutor.validate_local_properties(checked, templates)
            except ValidationError as exc:
                issues = layout_model_issues(exc, ("widgets", index), widget=widget)
                if preflight_only:
                    # Geometry errors belong to the existing 200/errors layout report.
                    issues = [issue for issue in issues if issue["loc"] not in
                              (["x"], ["y"], ["width"], ["height"])]
                if issues:
                    raise LayoutInputError(issues) from exc
                continue
            except (ValueError, FileNotFoundError, TypeError) as exc:
                raise item_error("widgets", index, widget, exc) from exc
            items.append(item)
        return items

    def template_capabilities(templates):
        from core.template_vault import read_template_bytes, read_template_text

        blob_capabilities = {}
        root = (ROOT / "templates").resolve()
        for name, encoder in _BLOB_CAPABILITY_MODULES.items():
            if name not in templates:
                continue
            try:
                metadata = json.loads(read_template_text(f"{name}_meta.json", root))
                matches = [entry for entry in metadata["formats"] if entry["name"] == "EBClipboardObject"]
                if len(matches) != 1:
                    continue
                entry = matches[0]
                if entry["file"] != f"{name}_{int(entry['id'])}.bin":
                    continue
                template = read_template_bytes(entry["file"], root)
                if hashlib.sha256(template).hexdigest() == encoder.TEMPLATE_HASH:
                    blob_capabilities[name] = encoder.capabilities()
            except (OSError, TypeError, KeyError, ValueError):
                continue
        return blob_capabilities

    def editor_environment():
        from core.ebpro_executor import editor_instances
        try:
            states = backends.status()
            instances = editor_instances()
        except EditorDependencyError as exc:
            return dependency_status(exc)
        active = [name for name, state in states.items() if state["running"]]
        result = {"ebpro_running": states["weintek"]["running"],
                  "active_backends": active,
                  "busy": any(state["busy"] for state in states.values()), "paste_index": executor.paste_index,
                  "base_x": executor.base_x, "base_y": executor.base_y,
                  "backend": active[0] if active else None}
        selected = getattr(executor, "requested_instance", None)
        match = next((r for r in instances if (r["hwnd"], r["pid"]) == selected and
                      (not isinstance(executor, EBProExecutor) or executor.matches_requested_instance(r))), None)
        target = match if selected else (instances[0] if len(instances) == 1 else None)
        editor_state = ebpro_preview.editor_status(target["hwnd"] if target else 0)
        editor_state["modal_check_error"] = public_error_details(editor_state.get("modal_check_error"), api_key=api_key)
        result.update(editor_state)
        result.update(window_permissions(target["pid"] if target else None))
        blocked = None
        if selected and match is None and isinstance(executor, EBProExecutor):
            result["selection_stale"] = True
            blocked = result["window_access_warning"] = "选择的编辑器或工程已变化，请重新选择。"
        elif target is None and len(instances) > 1:
            blocked = "有多个编辑器实例，请先选择目标工程。"
        result.update(instances=instances, selected_instance=match, service_pid=os.getpid(), environment_error=None)
        if isinstance(executor, EBProExecutor):
            result.update(executor.editor_compatibility(target, result, blocked=blocked))
        else:
            result.update(editor_build_status(None, blocked="当前后端无法核实编辑器版本。"))
        return result

    app.state.editor_environment = editor_environment

    # Briefly reuse the catalog for successive lightweight polls. Editor state
    # remains live. Explicit capability queries rescan the catalog.
    catalog_snapshot = (0., ())
    def environment(include_capabilities=True, types=None):
        nonlocal catalog_snapshot
        result = editor_receipt(editor_environment())
        if result["environment_error"]:
            return result
        expires, cached = catalog_snapshot
        if not include_capabilities and types is None and perf_counter() < expires:
            templates = list(cached)
        else:
            templates = weintek.list_available_templates()
            catalog_snapshot = (perf_counter() + 3., tuple(templates))
        result["templates"] = templates
        if include_capabilities or types is not None:
            selected = set(templates)
            if types is not None:
                selected.intersection_update(types)
            available = template_capabilities(selected)
            result["blob_capabilities"] = available
            if {"numeric", "bit_switch"}.intersection(available):
                from core.plc_styled import available_styles
                result["external_styles"] = available_styles(available)
            if types is not None:
                from core.ebpro_executor import BLOB_ENCODERS
                if available:
                    result["field_guidance"] = {k: field_guidance(k, cap) for k, cap in available.items()}
                missing = set(types) - available.keys()
                if missing:
                    result["unavailable_types"] = sorted(missing & BLOB_ENCODERS.keys())
                    result["unknown_types"] = sorted(public_text(t) for t in missing - BLOB_ENCODERS.keys())
        return result

    def expand_request_blocks(request):
        if request.blocks is None:
            return []
        expanded = expand_hmi_blocks(request.blocks, theme=request.theme, canvas_width=request.canvas_width,
                                     canvas_height=request.canvas_height)
        if len(request.widgets) + len(expanded) > 500:
            raise ValueError("展开后最多支持 500 个控件。")
        return expanded

    def layout_widgets(request):
        originals = [{**item.placement_fields(), "tag": item.tag} if isinstance(item, WidgetItem) else dict(item)
                     for item in request.widgets]
        widgets = originals
        bindings, table = [], None
        blocks = strip_null_tags(request.blocks)
        if request.tag_table is not None or request.auto_bind_tags or has_tag_reference(originals) or has_tag_reference(blocks):
            table = PLCTagStore(executor.asset_inbox).load(request.tag_table)
            bound = bind_plc_tags(originals, blocks, table=table, auto_bind=request.auto_bind_tags,
                                  auto_style=request.auto_style)
            widgets, blocks, bindings = bound["widgets"], bound["blocks"], bound["tag_bindings"]
        widgets = [{k:v for k,v in item.items() if k != "tag"} for item in widgets]
        expanded = expand_request_blocks(request.model_copy(update={"widgets":widgets, "blocks":blocks}))
        if table:
            apply_tag_properties(expanded, table, bindings)
        return widgets, expanded, bindings, table

    def preflight(request, widgets):
        windows = None
        has_navigation = any(layout_validator.navigation_target(item) is not None for item in widgets)
        if has_navigation and weintek.is_running():
            try:
                windows = {item["window_no"] for item in weintek.list_project_windows()["windows"]}
            except (RuntimeError, OSError):
                pass
        result = layout_validator.validate_layout(widgets, request.canvas_width, request.canvas_height,
                                                 detected_elements=request.detected_elements, window_numbers=windows,
                                                 checkpointed=request.checkpoint_id is not None)
        if has_navigation and windows is None:
            result["warnings"].append({"code": "navigation_targets_unverified",
                                       "message": "未取得工程窗口列表，请在编辑器中核对导航目标。"})
            result["summary"]["warning_count"] = len(result["warnings"])
        return result

    def editor_request(func):
        @wraps(func)
        def within_request(*args, **kwargs):
            with executor.editor_request() if isinstance(executor, EBProExecutor) else nullcontext():
                return editor_receipt(func(*args, **kwargs))
        return within_request

    @editor_request
    def generate(request: GenerateLayoutRequest):
        if request.stop_task_id is not None:
            if set(request.model_dump(exclude_defaults=True)) != {"stop_task_id"}:
                raise ValueError("安全停止只接受 stop_task_id，不可混入生成参数。")
            return jobs.stop(task_id=request.stop_task_id)
        if request.background:
            if not app.state.accepting_requests:
                raise RuntimeError("服务正在关闭，不再接受生成任务。")
            if request.layout_id is None:
                raise ValueError("后台生成要求先用 prepare=true 预检并提供 layout_id。")
            original = request.model_copy(update={"background": False})
            number, count, estimate = prepared_pages.task_info(original)
            # The worker inherits this request's editor selection. All real page,
            # binding and checkpoint checks run under the ordinary executor lock.
            return jobs.submit(request.layout_id, number, count,
                               lambda progress: use_prepared(executor, original, progress=progress),
                               execution_scope=partial(serialized_scope, executor),
                               resume=request.resume, estimated_seconds=estimate)
        if request.layout_id is not None:
            return use_prepared(executor, request)
        return write_layout(request)

    def write_layout(request, *, prepared=None, progress=None):
        if not app.state.accepting_requests:
            raise RuntimeError("服务正在关闭，不再接受生成任务。")
        started = perf_counter()
        widgets, expanded, bindings, _ = layout_widgets(request)
        items = layout_items([*widgets, *expanded])
        if not items:
            raise ValueError("请至少提供一个控件或组件。")
        warnings = [
            f"第 {index} 个控件是面积较大的局部 picture（{item.width}×{item.height}）。"
            "请检查是否应使用原生 trend_display、alarm_table，或将区域拆成内部子控件。"
            for index, item in enumerate(items, start=1)
            if item.type == "picture" and item.width * item.height > 180_000
            and (item.x > 0 or item.y > 0 or item.width < 1024 or item.height < 600)
        ]
        widgets = [item.placement_fields() for item in items]
        layout = preflight(request, widgets)
        if prepared:
            layout_key, fingerprint, scope = prepared
            check_unchanged(widgets, fingerprint)
            check_target_window_size(request, layout)
            if not ready(request, layout) or active_scope(executor, request.window_no) != scope:
                raise ValueError("预检后的目标页面或布局检查结果已变化，请重新核对。")
        if blocked := [issue for issue in layout["errors"]
                       if request.checkpoint_id is not None or issue["code"] == "thin_rectangle_divider"]:
            raise LayoutInputError(blocked)
        validated = perf_counter()
        warnings.extend(issue["message"] for group in ("errors", "warnings") for issue in layout[group])
        log(f"外部请求：生成 {len(items)} 个控件。")
        kwargs = {"progress_callback": log, "reset_first": request.reset_cascade}
        if prepared:
            kwargs["expected_layout_scope"] = scope
        if progress is not None:
            kwargs["checkpoint_progress"] = progress
        if request.window_no is not None:
            kwargs["window_no"] = request.window_no
        if request.resume or request.checkpoint_id is not None:
            if request.checkpoint_id is None or request.window_no is None:
                raise ValueError("断点生成和续建都需要提供 checkpoint_id 和 window_no。")
            kwargs.update(checkpoint_id=request.checkpoint_id, resume=request.resume)
        result = weintek.place_widgets(widgets, **kwargs)
        count = result.get("count") if isinstance(result, dict) else None
        pending = isinstance(result, dict) and result.get("state") == "pending" and result.get("ok") is False
        if type(count) is not int or not 0 <= count <= len(items) or not pending and count != len(items):
            raise RuntimeError("未取得完整的写入确认，请核对当前画布后再继续。")
        resp = {"ok": not pending, "count": count,
                "paste_index": result.get("paste_index", executor.paste_index),
                "warnings": warnings,
                "timings_ms": {"preflight": round((validated - started) * 1000, 2),
                               "generation": round((perf_counter() - validated) * 1000, 2)}}
        for key in ("mode", "external_fast_count", "external_dialog_count", "label_fast_count", "label_dialog_count",
                    "local_selection_count", "local_selection_batches", "checkpoint"):
            if key in result:
                resp[key] = result[key]
        if pending:
            resp.update(state="pending", sent_count=result["sent_count"], confirmed_count=count, message=result["message"])
        if prepared:
            resp.update(layout_id=layout_key, binding_count=len(bindings))
        elif bindings or request.tag_table is not None or request.auto_bind_tags:
            resp["tag_bindings"] = bindings
        return resp

    @app.get("/")
    def index():
        return {"service": "Maii Studio", "status": "/api/status", "mcp_sse": "/mcp/"}

    def tool_route(name):
        method, path, _ = TOOL_ROUTES[name]
        return app.api_route(path, methods=[method])

    @tool_route("select_ebpro_instance")
    def select_ebpro_instance_api(request: Request, response: Response, selection: EditorSelectionRequest):
        result = editor_api(executor.resolve_instance, selection.hwnd, selection.project)
        result["editor_target"] = rest_targets.select(request, response, result["selected_instance"])
        return result

    @tool_route("get_ebpro_environment")
    def status(types: Annotated[list[str] | None, Query()] = None, include_capabilities: bool = True):
        return environment(include_capabilities, [] if types == [""] else types)

    @editor_request
    def editor_operation(operation, *args, **kwargs):
        if not app.state.accepting_requests:
            raise RuntimeError("服务正在关闭，不再接受画布操作。")
        return operation(*args, **kwargs)

    def timed_stage(operation, stage, include_timings, *args, **kwargs):
        start = perf_counter()
        result = operation(*args, **kwargs)
        if include_timings:
            return {**result, "timings_ms": {stage: round((perf_counter() - start) * 1000, 2)}}
        return result

    def editor_api(operation, *args, **kwargs):
        try:
            return editor_operation(operation, *args, **kwargs)
        except ChangeConflict as exc:
            raise HTTPException(409, public_error_details(exc.details)) from exc
        except (EditorWindowError, ebpro_preview.PreviewIssue, ProjectGenerationError) as exc:
            raise HTTPException(503, public_error_details(exc.details)) from exc
        except ebpro_preview.PreviewBusy as exc:
            raise HTTPException(503, {"message": str(exc), "retry_after": exc.retry_after},
                                headers={"Retry-After": str(exc.retry_after)}) from exc
        except ebpro_preview.RenderPending as exc:
            raise HTTPException(503, {"message": str(exc), "render_stable": False}) from exc
        except LayoutInputError as exc:
            raise HTTPException(422, exc.issues) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(503, str(exc)) from exc

    @tool_route("configure_data_sampling")
    def import_data_sampling_api(request: ImportDataSamplingRequest):
        return editor_api(weintek.import_data_sampling, request.groups)

    @tool_route("configure_event_alarms")
    def import_event_alarms_api(request: ImportEventAlarmsRequest):
        return editor_api(weintek.import_event_alarms, request.alarms)

    @tool_route("read_label_library")
    def read_label_library_api():
        return editor_api(weintek.read_label_library)

    @tool_route("configure_label_library")
    def configure_label_library_api(request: LabelLibraryRequest):
        return editor_api(weintek.configure_label_library, [entry.model_dump(exclude_unset=True) for entry in request.entries])

    @tool_route("upsert_ebpro_macro")
    def upsert_macro_api(request: UpsertMacroRequest):
        return editor_api(weintek.upsert_ebpro_macro, **request.model_dump())

    @tool_route("plan_hmi_change")
    def plan_change_api(request: ChangePlanRequest):
        return editor_api(executor.plan_hmi_change, **request.model_dump())

    @tool_route("apply_hmi_change")
    def apply_change_api(request: ChangeApplyRequest):
        return editor_api(executor.apply_hmi_change, **request.model_dump())

    @tool_route("plan_batch_update")
    def plan_batch_update_api(request: BatchUpdatePlanRequest):
        return editor_api(executor.plan_batch_update, **request.model_dump())

    @tool_route("apply_batch_update")
    def apply_batch_update_api(request: BatchUpdateApplyRequest):
        return editor_api(executor.apply_batch_update, **request.model_dump())

    @tool_route("get_batch_update_status")
    def batch_update_status_api(request: BatchUpdateStatusRequest):
        return editor_api(executor.get_batch_update_status, request.plan_id)

    @tool_route("read_active_canvas")
    def canvas_api(include_timings: bool = False):
        return editor_api(timed_stage, weintek.read_active_canvas, "canvas_readback", include_timings)

    @tool_route("save_project")
    def save_project_api(request: SaveProjectRequest | None = None):
        options = request.model_dump(exclude_none=True, exclude_defaults=True) if request else {}
        return editor_api(ebpro_preview.save_project, executor, **options)

    @tool_route("capture_simulation_preview")
    def simulation_preview_api(request: SimulationPreviewRequest):
        return editor_api(ebpro_preview.capture_simulation_preview, executor, **request.options())

    @tool_route("clear_active_canvas")
    def clear_canvas_api(request: OverwriteRequest | None = None):
        return editor_api(weintek.clear_active_canvas, **(request.model_dump(exclude_defaults=True) if request else {}))

    @tool_route("list_project_windows")
    def windows_api():
        return editor_api(weintek.list_project_windows)

    @tool_route("switch_project_window")
    def switch_window_api(request: SwitchWindowRequest):
        return editor_api(weintek.switch_project_window, request.window_no)

    @tool_route("create_project_window")
    def create_window_api(request: CreateWindowRequest):
        return editor_api(weintek.create_project_window, **request.model_dump(exclude_unset=True))

    @tool_route("get_window_properties")
    def get_window_properties_api(window_no: Annotated[int, Query(ge=3, le=1999)] | None = None):
        return editor_api(weintek.get_window_properties, window_no)

    @tool_route("update_window_properties")
    def update_window_properties_api(request: UpdateWindowRequest):
        return editor_api(timed_stage, weintek.update_window_properties, "window_properties", request.include_timings,
                          **request.model_dump(exclude_none=True, exclude={"include_timings"}))

    def place_catalog_item(*args, **kwargs):
        backend = backends.detect_active_backend() or weintek
        return backend.place_library_item(library, *args, **kwargs)

    @tool_route("list_asset_library")
    def list_library_api(query: str = "", category: str = "", pack: str = "", theme: str = DEFAULT_THEME,
                         limit: Annotated[int, Query(ge=1, le=500)] = 50,
                         offset: Annotated[int, Query(ge=0)] = 0):
        return editor_api(library.list_page, query, category, pack=pack, theme=theme, limit=limit, offset=offset)

    @tool_route("place_library_item")
    def place_library_api(request: PlaceLibraryRequest):
        return editor_api(place_catalog_item, **request.model_dump(), progress_callback=log)

    @tool_route("save_clipboard_to_library")
    def save_clipboard_api(request: SaveClipboardRequest):
        return editor_api(save_clipboard_to_library, executor, library, request.name, request.category)

    @app.get("/api/tags")
    def tags_api():
        return editor_api(PLCTagStore(executor.asset_inbox).list)

    @tool_route("import_plc_tags")
    def import_tags_api(request: ImportTagsRequest):
        return editor_api(PLCTagStore(executor.asset_inbox).import_file, **request.model_dump())

    @tool_route("inspect_plc_bindings")
    def inspect_plc_api(request: InspectPLC):
        return editor_api(executor.inspect_plc_bindings, request)

    @tool_route("preview_s7_bindings")
    def preview_s7_api(request: S7Preview):
        return editor_api(compare_s7_bindings, PLCTagStore(executor.asset_inbox), request,
                          read_canvas=weintek.read_active_canvas)

    @tool_route("plan_s7_rebind")
    def plan_s7_api(request: S7Rebind):
        return editor_api(executor.plan_s7_rebind, request)

    def build_from_tags(request: TagProjectRequest):
        return build_tag_project(PLCTagStore(executor.asset_inbox), weintek=weintek,
                                 **request.model_dump(), progress_callback=log)

    @tool_route("generate_project_from_tags")
    def tag_project_api(request: TagProjectRequest):
        return editor_api(build_from_tags, request)

    def split_assets(request: SplitReferenceImageRequest):
        if not app.state.accepting_requests:
            raise RuntimeError("服务正在关闭，不再接受参考图拆分。")
        return image_splitter.split_reference_image(
            **request.model_dump(exclude_none=True), asset_inbox=executor.asset_inbox)

    @tool_route("split_reference_image")
    def split_assets_api(request: SplitReferenceImageRequest):
        try:
            return split_assets(request)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (OSError, RuntimeError) as exc:
            raise HTTPException(503, str(exc)) from exc

    def detect_assets(request: DetectElementsRequest):
        if not app.state.accepting_requests:
            raise RuntimeError("服务正在关闭，不再接受参考图检测。")
        return image_detector.detect_reference_elements(**request.model_dump(), asset_inbox=executor.asset_inbox)

    @tool_route("detect_reference_elements")
    def detect_assets_api(request: DetectElementsRequest):
        try:
            return detect_assets(request)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (OSError, RuntimeError) as exc:
            raise HTTPException(503, str(exc)) from exc

    @tool_route("generate_hmi_layout")
    def generate_api(request: GenerateLayoutRequest):
        try:
            return generate(request)
        except EditorWindowError as exc:
            log(f"API 生成失败：{exc}")
            raise HTTPException(503, exc.details) from exc
        except (ValueError, FileNotFoundError) as exc:
            log(f"API 生成失败：{exc}")
            raise HTTPException(422, layout_details(exc)) from exc
        except Exception as exc:
            log(f"API 生成失败：{exc}")
            raise HTTPException(503, str(exc)) from exc

    def layout_details(exc):
        if isinstance(exc, LayoutInputError):
            return exc.issues
        return [field_issue(["layout"], None, public_text(exc))]

    @editor_request
    def validate_layout_request(request: ValidateLayoutRequest):
        if request.check == "coverage":
            if set(request.model_dump(exclude_defaults=True)) != {"check", "audit_ids"}:
                raise ValueError("跨页点表核查只接受 check=coverage 和 audit_ids。")
            return receipts.coverage(request.audit_ids)
        if request.audit_ids is not None:
            raise ValueError("audit_ids 仅用于 check=coverage。")
        if request.check == "task":
            if set(request.model_dump(exclude_defaults=True)) - {"check", "task_id", "layout_id"}:
                raise ValueError("任务查询仅接受 task_id 或 layout_id。")
            return jobs.get(task_id=request.task_id, layout_id=request.layout_id)
        if request.task_id is not None:
            raise ValueError("task_id 仅用于 check=task 查询。")
        retry_task = None
        if (request.check == "progress" and request.layout_id and
                set(request.model_dump(exclude_defaults=True)) == {"check", "layout_id"}):
            # Old clients may reconnect with just the page ID. Do not wait on the
            # writer or claim live canvas verification while the batch is active.
            try:
                live = jobs.get(layout_id=request.layout_id)
            except ValueError:
                live = None
            if live and live["next_action"] == "poll":
                return dict(ok=True, checkpoint=dict(live, read_only=True, source="task"))
            if live and live["next_action"] == "check_progress":
                retry_task = live["task_id"]
                jobs.reviewed(retry_task, None)
        if not app.state.accepting_requests:
            raise RuntimeError("服务正在关闭，不再接受布局预检。")
        try:
            if request.layout_id is not None:
                if request.check == "preflight":
                    raise ValueError("查询已预检布局请传 check=progress 或 check=audit。")
                report = use_prepared(executor, request)
                if retry_task:
                    jobs.reviewed(retry_task, report["checkpoint"]["next_action"])
                return report
            if request.check != "preflight" or request.prepare:
                return inspect_layout(executor, request)
        except EditorWindowError as exc:
            if exc.details.get("reason") != "modal_dialog":
                raise
            # A modal may block scope verification even before resolving a short ID.
            # Do not expose any cached content or report a count on an unverified target.
            section = "audit" if request.check == "audit" else "checkpoint"
            return {"ok": False, section: {
                "state": "needs_review", "next_action": "review", "read_only": True,
                "reason_code": "modal_dialog", "reason": "请先人工核对弹窗和已放置控件，处理后再查询，勿重贴。"}}
        return layout_report(request)

    def ready(request, report):
        target = report["target_window"]
        return (report["ok"] and target["verified"]
                and (target["width"], target["height"]) == (request.canvas_width, request.canvas_height))

    def check_unchanged(widgets, fingerprint):
        if digest(widgets) != fingerprint:
            raise ValueError("点表绑定或展开后的控件已发生变化，请重新预检，勿直接重贴。")

    @serialized
    def use_prepared(ex, request, *, progress=None):
        source, fingerprint, scope = prepared_pages.get(ex, request)
        if isinstance(request, GenerateLayoutRequest):
            original = GenerateLayoutRequest(**source, resume=request.resume)
            return write_layout(original, prepared=(request.layout_id, fingerprint, scope), progress=progress)
        if request.resume:
            raise ValueError("只读查询不能同时发起续建。")
        original = ValidateLayoutRequest(**source, check=request.check)
        report = inspect_layout(ex, original, fingerprint=fingerprint)
        if active_scope(ex, original.window_no) != scope:
            raise ValueError("核验期间工程或活动页发生变化。")
        return report

    @serialized
    def inspect_layout(ex, request, *, fingerprint=None):
        from core.layout_checkpoint import inspect_checkpoint
        from core.layout_audit import audit_layout

        number, key = request.window_no, request.checkpoint_id
        if number is None or (request.check != "audit" and key is None):
            raise ValueError("整页核验需要 window_no，准备或查询断点还需要 checkpoint_id。")
        if request.resume or (request.prepare and request.check != "preflight"):
            raise ValueError("准备布局、只读查询和续建须分开调用。")
        widgets, expanded, bindings, table = layout_widgets(request)
        items = layout_items([*widgets, *expanded])
        bound = [item.placement_fields() for item in items]
        if not bound:
            raise ValueError("请提供完整的非空布局或有效的 layout_id。")
        if fingerprint is not None:
            check_unchanged(bound, fingerprint)
        if request.check == "audit":
            project = project_scope(ex, number) if table and bindings else None
            audit = audit_layout(ex, bound, number)
            if project and audit["ok"] and audit["plc_count"]:
                if project != project_scope(ex, number):
                    raise ValueError("验收期间工程发生变化，请重新核对。")
                audit["audit_id"] = receipts.record(project, table, number, bound, bindings)
            return dict(ok=audit["ok"], audit=audit)
        if request.check == "progress":
            progress = inspect_checkpoint(ex, bound, number, key)
            return dict(ok=progress["state"] != "needs_review", checkpoint=progress)

        from core.plc_preflight import performance_plan
        scope = active_scope(ex, number)
        report = preflight(request, bound)
        check_target_window_size(request, report)
        report.update(performance=performance_plan(bound), binding_count=len(bindings),
                      auto_style_count=sum(bool(b.get("auto_style")) for b in bindings))
        if not ready(request, report):
            report["ok"] = False
            return report
        progress = report["checkpoint"] = inspect_checkpoint(ex, bound, number, key)
        if progress["state"] == "needs_review":
            report["ok"] = False
            return report
        if active_scope(ex, number) != scope:
            raise ValueError("预检期间工程或活动页发生变化。")
        source = request.model_dump(exclude={"prepare", "check", "resume", "layout_id", "task_id", "audit_ids"})
        report["layout_id"] = prepared_pages.put(scope, source, bound,
                                                 estimated_seconds=report["performance"]["estimated_seconds"])
        report["expires_in_seconds"] = prepared_pages.lifetime
        return report

    def layout_report(request):
        widgets, expanded, bindings, _ = layout_widgets(request)
        items = layout_items([*widgets, *expanded], preflight_only=True)
        result = preflight(request, [*widgets, *expanded])
        if len(items) == len(widgets) + len(expanded):
            from core.plc_preflight import performance_plan
            result["performance"] = performance_plan([item.placement_fields() for item in items])
        if request.resume or request.checkpoint_id is not None:
            if request.checkpoint_id is None or request.window_no is None:
                raise ValueError("断点生成和续建都需要提供 checkpoint_id 和 window_no。")
            result["checkpoint"] = {"checkpoint_id": request.checkpoint_id, "resume": request.resume,
                                    "state": "not_checked"}
        if request.window_no is not None:
            check_target_window_size(request, result)
        if request.blocks is not None:
            result["expanded_widgets"] = expanded
        if bindings or request.tag_table is not None or request.auto_bind_tags:
            result["tag_bindings"] = bindings
            result["bound_widgets"] = widgets
        return result

    def check_target_window_size(request, result):
        number = request.window_no
        target = {"window_no": number, "verified": False}
        result["target_window"] = target
        warning = "target_window_size_unverified"
        try:
            if not weintek.is_running():
                message = f"编辑器未连接，未核对 {number} 号窗口的实际尺寸。"
            else:
                props = weintek.get_window_properties(number)
                if not isinstance(props, dict):
                    raise ValueError("未取得目标窗口的设置。")
                width, height = props.get("width"), props.get("height")
                if (props.get("window_no") != number or type(width) is not int or type(height) is not int
                        or min(width, height) <= 0):
                    raise ValueError("未取得目标窗口的有效尺寸。")
                target.update(verified=True, width=width, height=height)
                if (width, height) == (request.canvas_width, request.canvas_height):
                    return
                warning = "target_window_size_mismatch"
                message = (f"{number} 号窗口实际为 {width}×{height}，本次布局按 "
                           f"{request.canvas_width}×{request.canvas_height} 预检。请按实际宽高预检后再生成。")
        except (RuntimeError, OSError, ValueError) as exc:
            message = f"未能核对 {number} 号窗口的实际尺寸。{public_text(exc)}"
        result["warnings"].append({"code": warning, "message": message, "window_no": number})
        result["summary"]["warning_count"] = len(result["warnings"])

    @tool_route("validate_hmi_layout")
    def validate_layout_api(request: ValidateLayoutRequest):
        try:
            return validate_layout_request(request)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(422, layout_details(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from exc

    @tool_route("import_bit_lamp_asset")
    def import_single_asset_api(request: SingleImportAssetRequest):
        return editor_api(executor.import_bit_lamp_asset, **request.model_dump())

    @tool_route("import_picture_assets_batch")
    def import_assets_batch_api(request: BatchImportAssetsRequest):
        if not app.state.accepting_requests:
            raise HTTPException(503, "服务正在关闭，不再接受素材导入。")
        try:
            return timed_stage(import_batch, "asset_preparation", request.include_timings, request.pairs)
        except (ValueError, FileNotFoundError) as exc:
            log(f"批量导入素材失败：{exc}")
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:
            log(f"批量导入素材失败：{exc}")
            raise HTTPException(503, str(exc)) from exc

    @tool_route("query_ebpro_docs")
    def list_docs_api(query: str = '', doc_name: str | None = None):
        try:
            return query_kb_docs(query,doc_name)
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from exc

    @tool_route("search_ebpro_docs")
    def search_docs_api(q: str, limit: int = 8):
        try:
            return search_kb_docs(q, limit=limit)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @tool_route("read_ebpro_doc")
    def read_docs_api(path: str, start_line: int = 1, max_lines: int = 200):
        try:
            return read_kb_doc(path, start_line=start_line, max_lines=max_lines)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/restart")
    def restart_api():
        if not callable(restart_callback):
            raise HTTPException(503, "当前运行模式不支持远程重启。")
        log("收到远程热重启指令，准备重启应用…")
        threading.Timer(0.15, restart_callback).start()
        return {"ok": True, "restarting": True}

    @app.post("/api/probe")
    def probe_api(request: ProbeRequest):
        if not app.state.accepting_requests:
            raise HTTPException(503, "服务正在关闭，不再接受探测任务。")
        try:
            return run_probe_action(executor, request.action, request.params)
        except (ValueError, FileNotFoundError) as exc:
            log(f"探测失败：{exc}")
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:
            log(f"探测失败：{exc}")
            raise HTTPException(503, str(exc)) from exc

    # Mounting at /mcp with sse_path='/' yields /mcp/ for SSE and
    # /mcp/messages/ for the POST endpoint advertised inside that stream.
    mcp = PublicFastMCP("Maii Studio", executor=executor, api_key=api_key, tool_profile=tool_profile,
                        host=HOST, port=PORT, sse_path="/", message_path="/messages/")

    @mcp.tool()
    async def query_ebpro_docs(query: str = '', doc_name: str | None = None) -> dict:
        """查目录、检索片段；传 doc_name 读取全文。"""
        return await anyio.to_thread.run_sync(query_kb_docs,query,doc_name)

    @mcp.tool()
    async def list_ebpro_docs() -> dict:
        """List all local offline EasyBuilder Pro V6.10.02 reference docs."""
        return await anyio.to_thread.run_sync(list_kb_docs)

    @mcp.tool()
    async def search_ebpro_docs(query: str, limit: int = 8) -> dict:
        """Search local offline EasyBuilder Pro V6.10.02 docs (objects, macros, system registers LB/LW-9000+, JS SDK, hotkeys)."""
        return await anyio.to_thread.run_sync(partial(search_kb_docs, query, limit=limit))

    @mcp.tool()
    async def read_ebpro_doc(path: str, start_line: int = 1, max_lines: int = 200) -> dict:
        """Read a specific local offline EasyBuilder Pro reference markdown file."""
        return await anyio.to_thread.run_sync(partial(read_kb_doc, path, start_line=start_line, max_lines=max_lines))

    @mcp.tool()
    async def select_ebpro_instance(hwnd: int | None = None, project: str | None = None) -> dict:
        "只为当前 MCP 会话选择工程，按工程名或窗口句柄指定，省略两项可取消选择。"
        selection = EditorSelectionRequest(hwnd=hwnd, project=project)
        result = await editor_tool(executor.resolve_instance, selection.hwnd, selection.project)
        mcp.editor_client().select(result["selected_instance"])
        return result

    @mcp.tool()
    async def get_ebpro_environment(include_capabilities: bool = False, types: list[str] | None = None) -> dict:
        "读取连接与模板；用 types 按需查控件属性。"
        return await anyio.to_thread.run_sync(environment, include_capabilities, types)

    async def editor_tool(operation, *args, **kwargs):
        with anyio.CancelScope(shield=True):
            return await anyio.to_thread.run_sync(
                partial(editor_operation, operation, *args, **kwargs), abandon_on_cancel=False)

    @mcp.tool()
    async def plan_hmi_change(action: ChangeAction,
                              object_ref: dict | None = None, window_no: StrictInt | None = None,
                              changes: dict | None = None) -> dict:
        """跨驱动单件换址、外观或删除计划。用最新 object_ref，换址用 update_object 和 changes.device、changes.address。
        寄存器勿加 VAR://。信捷 MTX XD/XL 位灯用 X10000、Y10000、HM0，数值用 HD0。
        changes 还支持 label、mode、description、properties。静态文字用 properties.文字/批注 的 color、font、font_size、alignment (left/center/right)、italic、underline，正文用 label。
        矩形用 properties.形状 的 border_color、fill_color（须已填充），线条用 line_color。颜色用 #RRGGBB。
        有 style_guard_sha256 时可单独改 properties.外观，字段见 plan_batch_update。删整窗用 window_no。"""
        return await editor_tool(executor.plan_hmi_change, action, object_ref=object_ref,
                                 window_no=window_no, changes=changes)

    @mcp.tool()
    async def apply_hmi_change(plan_id: str, confirm: StrictBool = False, cancel: StrictBool = False) -> dict:
        """执行或取消一次性计划。删除和 S7 换绑需显式确认，结果待复核时停止。"""
        return await editor_tool(executor.apply_hmi_change, plan_id, confirm=confirm, cancel=cancel)

    @mcp.tool()
    async def plan_batch_update(items: BatchUpdateItems) -> dict:
        """跨驱动批量外观计划，同页 1–100 件，保留本机和外部 PLC 绑定。每项传同一次 read_active_canvas 得到的 object_ref 和 changes，同一对象只传一次。
        changes.properties 下「文字/批注」支持普通静态文字的 color、font、font_size、alignment、italic、underline，须确认未启用仅作为批注。
        「形状」支持矩形 border_color、fill_color（须已填充）及线条 line_color。颜色用 #RRGGBB。
        有 style_guard_sha256 时用「外观」。位开关和位灯普通标签用 label_font、label_size、label_color，状态 1 加 _state_1 后缀。
        标准位灯图片用 picture_color、picture_color_state_1，可用 default 还原。数值显示与输入用 font_family、font_size、font_color。"""
        return await editor_tool(executor.plan_batch_update, items=[item.model_dump() for item in items])

    @mcp.tool()
    async def apply_batch_update(plan_id: BatchUpdateId, confirm: StrictBool = False, cancel: StrictBool = False,
                                 resume: StrictBool = False, restore: StrictBool = False,
                                 limit: BatchUpdateLimit | None = None) -> dict:
        """核对计划后传 confirm=true 执行。limit 限制本次件数。出错或超时先查 get_batch_update_status 核对现场。续跑用 resume=true，撤回已核实的修改用 restore=true，继续撤回时同时传两项，均须确认。仅取消计划用 cancel=true。"""
        return await editor_tool(executor.apply_batch_update, plan_id=plan_id, confirm=confirm, cancel=cancel,
                                 resume=resume, restore=restore, limit=limit)

    @mcp.tool()
    async def get_batch_update_status(plan_id: BatchUpdateId) -> dict:
        """只读查询批量修改的进度、已核实件数与断点。先核对结果，勿重复执行已完成的计划。"""
        return await editor_tool(executor.get_batch_update_status, plan_id)

    @mcp.tool()
    async def read_active_canvas(include_timings: bool = False) -> dict:
        "读取活动页控件与坐标；兼容模式会更新剪贴板。"
        return await editor_tool(timed_stage, weintek.read_active_canvas, "canvas_readback", include_timings)

    @mcp.tool()
    async def save_project(output_path: str | None = None, overwrite: StrictBool = False) -> dict:
        "保存工程到工作区；覆盖同名工程须显式指定 overwrite=true。"
        options = {} if output_path is None else {"output_path": output_path}
        if overwrite:
            options["overwrite"] = True
        return await editor_tool(ebpro_preview.save_project, executor, **options)

    @mcp.tool()
    async def capture_simulation_preview(
        output_name: str | None = None, window_no: int | None = None,
        navigation: list[list[StrictInt]] | None = None, overwrite: StrictBool = False,
        timeout_seconds: Annotated[int, Field(strict=True, ge=15, le=180)] = 90,
    ) -> dict:
        "离线模拟会保存当前工程。要求不保存时禁止调用，请用 read_active_canvas 核对。overwrite 只控制 PNG 覆盖，navigation 为模拟器客户区点击坐标。"
        request = SimulationPreviewRequest(output_name=output_name, window_no=window_no, navigation=navigation,
                                          overwrite=overwrite, timeout_seconds=timeout_seconds)
        return await editor_tool(ebpro_preview.capture_simulation_preview, executor, **request.options())

    @mcp.tool()
    async def clear_active_canvas(confirm: StrictBool = False, confirmation_id: StrictStr | None = None) -> dict:
        "先预览待清空页。用户同意后带 confirm=true 与本次 confirmation_id 执行，不保存工程。"
        request = OverwriteRequest(confirm=confirm, confirmation_id=confirmation_id)
        return await editor_tool(weintek.clear_active_canvas, **request.model_dump(exclude_defaults=True))

    @mcp.tool()
    async def list_project_windows() -> dict:
        "列出工程窗口编号、名称与活动状态。"
        return await editor_tool(weintek.list_project_windows)

    @mcp.tool()
    async def list_asset_library(
        query: str = "", category: str = "", pack: str = "", theme: str = DEFAULT_THEME,
        limit: Annotated[int, Field(strict=True, ge=1, le=500)] = 50,
        offset: Annotated[int, Field(strict=True, ge=0)] = 0,
    ) -> dict:
        "按名称、分类或素材包分页查找素材。"
        return await editor_tool(library.list_page, query, category, pack=pack, theme=theme,
                                 limit=limit, offset=offset)

    @mcp.tool()
    async def place_library_item(
        item_id: str, x: Annotated[int, Field(strict=True, ge=0, le=65535)],
        y: Annotated[int, Field(strict=True, ge=0, le=65535)],
        window_no: Annotated[int, Field(strict=True, ge=0, le=65535)] | None = None,
        theme: str = DEFAULT_THEME,
    ) -> dict:
        "将素材放到指定页面坐标。复制收藏保留原设备地址与安全条件。"
        return await editor_tool(place_catalog_item, item_id, x, y,
                                 window_no=window_no, theme=theme, progress_callback=log)

    @mcp.tool(name="save_clipboard_to_library")
    async def save_clipboard_to_library_tool(name: str, category: str = "我的收藏") -> dict:
        """收藏已在编辑器中复制的控件、组合块或图片。分类可用“自定义”或“组合块”。"""
        return await editor_tool(save_clipboard_to_library, executor, library, name, category)

    @mcp.tool()
    async def import_plc_tags(file_path: str, table_name: str | None = None,
                              address_mode: Literal["auto", "s7_absolute"] = "auto",
                              device_filter: str | None = None, driver: str | None = None,
                              target_device: str | None = None,
                              gx_overrides: dict[str, dict[str, str | int | float]] | None = None) -> dict:
        """跨驱动点表导入。支持 CSV/TSV/XLSX、GX Works2 两列注释、TwinCAT TPY、CODESYS V3 XML、Sysmac NJ/NX TXT、汇川 H3U 六列 CSV、S7 SDF。
        信捷 XD/XL 用 driver='xd'，西门子绝对地址可用 address_mode=s7_absolute。target_device 补设备，device_filter 筛选设备。
        GX 表用 gx_overrides 按地址覆盖 data_type、access、min、max、mode。核对 warnings 后将 table_id 传给 generate_project_from_tags 的 tag_table。weintek_csv 仅供本机演示。"""
        return await editor_tool(PLCTagStore(executor.asset_inbox).import_file, file_path, table_name,
                                 address_mode=address_mode, device_filter=device_filter,
                                 driver=driver, target_device=target_device, gx_overrides=gx_overrides)

    @mcp.tool()
    async def inspect_plc_bindings(project: str, window_no: StrictInt, driver: str = "",
                                   canvas_index: StrictInt | None = None) -> dict:
        """跨驱动只读盘点当前页的寄存器或符号绑定。先 read_active_canvas，缺字段时指定从 1 开始的 canvas_index 单件补读位灯、位开关或数值框属性，读完取消。driver 和 archive_hint 仅作提示。"""
        request = InspectPLC(project=project, window_no=window_no, driver=driver, canvas_index=canvas_index)
        return await editor_tool(executor.inspect_plc_bindings, request)

    @mcp.tool()
    async def preview_s7_bindings(device: str, addressing: Literal["absolute", "symbolic"],
                                  controls: Annotated[list[S7Control], Field(min_length=1, max_length=500)] | None = None,
                                  tag_table: str | None = None, canvas: S7Page | None = None,
                                  baseline_tag_table: str | None = None) -> dict:
        """西门子 S7 专项只读预检。跨驱动点表用 import_plc_tags，存量绑定用 inspect_plc_bindings，建页用 generate_project_from_tags。
        提供 controls 或 canvas={project,window_no}。后者读取当前画布，可能替换剪贴板。绝对寻址画布可另传 baseline_tag_table 旧表编号，对照 tag_table 新表。"""
        request = S7Preview(device=device, addressing=addressing, controls=controls, tag_table=tag_table,
                            canvas=canvas, baseline_tag_table=baseline_tag_table)
        return await editor_tool(compare_s7_bindings, PLCTagStore(executor.asset_inbox), request,
                                 read_canvas=weintek.read_active_canvas)

    @mcp.tool()
    async def plan_s7_rebind(device: str, tag_table: str, bindings: list[S7Binding],
                             snapshot: str | None = None) -> dict:
        """西门子 S7 专项换绑计划。跨驱动单件换址用 plan_hmi_change，批量外观用 plan_batch_update。
        选择 preview_s7_bindings 中 can_plan_rebind=true 的行。顶层传 canvas.snapshot，各项传 canvas_index（从 1 起）、binding_tag、address。
        也可省略 snapshot，各项用完整 object_ref 替代 canvas_index。复核后用 apply_hmi_change 显式确认。"""
        request = S7Rebind(device=device, tag_table=tag_table, bindings=bindings, snapshot=snapshot)
        return await editor_tool(executor.plan_s7_rebind, request)

    @mcp.tool()
    async def generate_project_from_tags(tag_table: str | None = None, start_window_no: StrictInt = 10,
                                         configure_subsystems: StrictBool = True, confirm: StrictBool = False,
                                         confirmation_id: StrictStr | None = None,
                                         binding_mode: Literal["external_pages_only", "local_demo"] = "external_pages_only",
                                         target_device: str | None = None, preview_only: StrictBool = False,
                                         connections: dict[str, ProjectConnection] | None = None) -> dict:
        """跨驱动点表建页。tag_table 填 import_plc_tags 返回的 table_id，connections 按工程设备名提供通信参数。先用 preview_only=true 核对设备、地址及读写权限。默认只新增外部绑定页，缺项仅预览。旧四页演示须显式选 local_demo。"""
        request = TagProjectRequest(tag_table=tag_table, start_window_no=start_window_no,
                                    binding_mode=binding_mode, target_device=target_device,
                                    connections=connections, preview_only=preview_only,
                                    configure_subsystems=configure_subsystems, confirm=confirm, confirmation_id=confirmation_id)
        return await editor_tool(build_from_tags, request)

    @mcp.tool()
    async def configure_data_sampling(groups: SamplingGroups) -> dict:
        """向现有取样表追加分组。每组含 description、address、interval_seconds、channels，每通道含 format 和可选 name。
        仅明确需要保存到 HMI 时指定 hmi_history_folder（以字母开头的 1–16 位英数字或下划线，组间唯一）。
        按日保存，保留 7 天，注意闪存写入寿命。历史表使用返回的实际 indices，仅支持 1 或 2。
        """
        return await editor_tool(weintek.import_data_sampling, groups)

    @mcp.tool()
    async def configure_event_alarms(alarms: EventAlarms) -> dict:
        """向现有报警表追加条目。每条含 address、trigger（ON 或 OFF）、message，可选 category 和 color。"""
        return await editor_tool(weintek.import_event_alarms, alarms)

    @mcp.tool()
    async def read_label_library() -> dict:
        """读取当前工程文字标签库的标签名及各状态的多语言文本。"""
        return await editor_tool(weintek.read_label_library)

    @mcp.tool()
    async def configure_label_library(entries: LabelEntries) -> dict:
        """按 name 新增或更新文字标签并回读。文字可用 text 默认文本、texts 各语言文本、states 各状态的语言文本列表。description 可填写标签说明。"""
        return await editor_tool(weintek.configure_label_library, [entry.model_dump(exclude_unset=True) for entry in entries])

    @mcp.tool()
    async def upsert_ebpro_macro(name: MacroName, code: MacroCode, macro_id: MacroId | None = None,
                                periodic_seconds: MacroPeriod | None = None, run_on_startup: StrictBool = False) -> dict:
        """编写并编译当前工程的宏指令，可设开机执行及周期（秒，每 0.1 秒一档）。"""
        return await editor_tool(weintek.upsert_ebpro_macro, name=name, code=code, macro_id=macro_id,
                                 periodic_seconds=periodic_seconds, run_on_startup=run_on_startup)

    @mcp.tool()
    async def switch_project_window(window_no: int) -> dict:
        "按编号切换已有窗口。"
        return await editor_tool(weintek.switch_project_window, window_no)

    @mcp.tool()
    async def create_project_window(
        window_no: _StrictInteger, name: str | None = None,
        width: _StrictInteger | None = None, height: _StrictInteger | None = None,
        background_color: str | None = None, start_x: _StrictInteger | None = None,
        start_y: _StrictInteger | None = None, underlay_windows: list[_StrictInteger] | None = None,
    ) -> dict:
        "新建并激活未占用窗口；省略属性时使用默认值。"
        extra = {"background_color": background_color, "start_x": start_x, "start_y": start_y,
                 "underlay_windows": underlay_windows}
        return await editor_tool(weintek.create_project_window, window_no,
                                 name=name, width=width, height=height,
                                 **{field: value for field, value in extra.items() if value is not None})

    @mcp.tool()
    async def get_window_properties(window_no: _StrictInteger | None = None) -> dict:
        "读取页面名称、尺寸、底色、起点与母版窗口。"
        return await editor_tool(weintek.get_window_properties, window_no)

    @mcp.tool()
    async def update_window_properties(
        window_no: _StrictInteger | None = None, name: str | None = None,
        background_color: str | None = None, width: _StrictInteger | None = None,
        height: _StrictInteger | None = None, start_x: _StrictInteger | None = None,
        start_y: _StrictInteger | None = None, underlay_windows: list[_StrictInteger] | None = None,
        include_timings: bool = False,
    ) -> dict:
        "修改传入的页面属性并回读确认；underlay_windows=[] 清空母版。"
        changes = WindowPropertyChanges(name=name, background_color=background_color, width=width, height=height,
                                        start_x=start_x, start_y=start_y, underlay_windows=underlay_windows)
        return await editor_tool(timed_stage, weintek.update_window_properties, "window_properties", include_timings,
                                 window_no, **changes.model_dump(exclude_none=True))

    @mcp.tool()
    async def import_bit_lamp_asset(off_png: str, on_png: str, project_file: str | None = None) -> dict:
        """导入两态图片；可指定已保存的工程以生成副本。"""
        return await editor_tool(executor.import_bit_lamp_asset, off_png, on_png, project_file=project_file)

    def import_batch(pairs):
        assets = weintek.import_picture_assets_batch([item.model_dump() for item in pairs], progress_callback=log)
        return {"ok": True, "count": len(assets), "assets": assets}

    @mcp.tool()
    async def import_picture_assets_batch(pairs: list[dict], include_timings: bool = False) -> dict:
        "批量导入 {off_png,on_png} 两态素材，返回 image_asset_id。"
        request = BatchImportAssetsRequest(pairs=pairs)
        return await editor_tool(timed_stage, import_batch, "asset_preparation", include_timings, request.pairs)

    @mcp.tool()
    async def detect_reference_elements(
        source_image: str,
        canvas_width: Annotated[int, Field(strict=True)] = 1024,
        canvas_height: Annotated[int, Field(strict=True)] = 600,
        fit_mode: str = "contain", output_name: str | None = None,
        max_elements: Annotated[int, Field(strict=True)] = 120,
    ) -> dict:
        "识别参考图的编号、文字、业务角色和目标画布坐标，生成标注图。"
        request = DetectElementsRequest(source_image=source_image, canvas_width=canvas_width,
                                        canvas_height=canvas_height, fit_mode=fit_mode,
                                        output_name=output_name, max_elements=max_elements)
        return await anyio.to_thread.run_sync(detect_assets, request, abandon_on_cancel=False)

    @mcp.tool()
    async def split_reference_image(
        source_image: str, output_dir: str, components: list[dict], erase_regions: list[dict] | None = None,
        canvas_width: int = 1024, canvas_height: int = 600, fit_mode: str = "contain",
        coord_space: str = "canvas", snap_edges: bool = True, erase_mode: str = "auto",
        strip_text: Annotated[bool, Field(strict=True)] = True,
        include_background: Annotated[bool, Field(strict=True)] = False,
    ) -> dict:
        "裁切局部素材，默认不生成全屏底图；按钮去字保留图标，picture 默认保留文字。返回 import_pairs 与字色。"
        request = SplitReferenceImageRequest(
            source_image=source_image, output_dir=output_dir, components=components,
            erase_regions=erase_regions, canvas_width=canvas_width, canvas_height=canvas_height,
            fit_mode=fit_mode, coord_space=coord_space, snap_edges=snap_edges, erase_mode=erase_mode,
            strip_text=strip_text, include_background=include_background,
        )
        return await anyio.to_thread.run_sync(split_assets, request, abandon_on_cancel=False)

    @mcp.tool()
    async def validate_hmi_layout(
        widgets: list[dict] | None = None,
        canvas_width: Annotated[int, Field(strict=True)] = 1024,
        canvas_height: Annotated[int, Field(strict=True)] = 600,
        detected_elements: list[dict] | None = None,
        blocks: list[dict] | None = None,
        theme: str = DEFAULT_BLOCK_THEME,
        tag_table: str | None = None, auto_bind_tags: bool = False,
        window_no: Annotated[int, Field(strict=True, ge=0, le=65535)] | None = None,
        reset_cascade: StrictBool = False,
        checkpoint_id: StrictStr | None = None, resume: StrictBool = False,
        auto_style: StrictBool = False, prepare: StrictBool = False, layout_id: StrictStr | None = None,
        check: Literal["preflight", "progress", "audit", "task", "coverage"] = "preflight",
        task_id: StrictStr | None = None,
        audit_ids: list[StrictStr] | None = None,
    ) -> dict:
        """整页预检布局和预计高速率。S7 点表可选 auto_style。用 prepare=true、window_no、
        checkpoint_id 返回 layout_id。实时查询用 check=task 加 task_id 或 layout_id，不读编辑器。
        停止或异常后用 check=progress 复核断点，完成用 check=audit 验收，后两者传 layout_id 或完整原布局。
        多页外部点表用 check=coverage 加各页 audit.audit_id 组成的 audit_ids 汇总验收快照。"""
        request = ValidateLayoutRequest(widgets=widgets or [], canvas_width=canvas_width, canvas_height=canvas_height,
                                        window_no=window_no, reset_cascade=reset_cascade,
                                        detected_elements=detected_elements, blocks=blocks, theme=theme,
                                        tag_table=tag_table, auto_bind_tags=auto_bind_tags,
                                        checkpoint_id=checkpoint_id, resume=resume, auto_style=auto_style,
                                        prepare=prepare, layout_id=layout_id, check=check, task_id=task_id,
                                        audit_ids=audit_ids)
        return await anyio.to_thread.run_sync(validate_layout_request, request, abandon_on_cancel=False)

    @mcp.tool()
    @mcp.tool(name="generate_hmi_layout")
    async def generate_hmi_widgets(
        widgets: list[dict] | None = None,
        reset_cascade: bool = False,
        window_no: int | None = None,
        canvas_width: _StrictInteger = 1024,
        canvas_height: _StrictInteger = 600,
        detected_elements: list[dict] | None = None,
        blocks: list[dict] | None = None,
        theme: str = DEFAULT_BLOCK_THEME,
        tag_table: str | None = None, auto_bind_tags: bool = False,
        checkpoint_id: StrictStr | None = None, resume: StrictBool = False,
        auto_style: StrictBool = False, layout_id: StrictStr | None = None,
        background: StrictBool = False, stop_task_id: StrictStr | None = None,
    ) -> dict:
        """每页一次生成。传 layout_id 和 background=true 后用 validate_hmi_layout(check="task",task_id=…) 查询。
        只传 stop_task_id 请求安全停止。复核断点后仅 next_action=resume 时加 resume=true。
        同步生成也可传完整布局。pending 先核对画布。断点从已打开的空白页开始，不会自动保存。"""
        try:
            request = GenerateLayoutRequest(widgets=widgets or [], reset_cascade=reset_cascade, window_no=window_no,
                                            canvas_width=canvas_width, canvas_height=canvas_height,
                                            detected_elements=detected_elements, blocks=blocks, theme=theme,
                                            tag_table=tag_table, auto_bind_tags=auto_bind_tags,
                                            checkpoint_id=checkpoint_id, resume=resume, auto_style=auto_style,
                                            layout_id=layout_id, background=background, stop_task_id=stop_task_id)
        except ValidationError as exc:
            raise LayoutInputError(layout_model_issues(exc, request_body={"widgets": widgets})) from None
        # Do not abandon the clipboard operation if a client disconnects.
        with anyio.CancelScope(shield=True):
            return await anyio.to_thread.run_sync(partial(generate, request), abandon_on_cancel=False)

    @app.get("/mcp", include_in_schema=False)
    async def mcp_entry():
        return RedirectResponse("/mcp/", status_code=307)

    app.mount("/mcp", mcp.sse_app())
    app.state.mcp = mcp
    return app


class ServerThread(QThread):
    log = Signal(str)
    state_changed = Signal(bool, str)
    restart_requested = Signal()

    def __init__(self, executor, api_key, port=PORT, parent=None, *, tool_profile=None):
        super().__init__(parent)
        self.executor, self.api_key, self.port = executor, api_key, port
        self.server = None
        self.app = create_app(executor, api_key, self.log.emit, self.restart_requested.emit,
                              tool_profile=tool_profile)
        self._stop_requested = threading.Event()
        self.is_listening = False

    def start_service(self):
        if not self.isRunning():
            self._stop_requested.clear()
            self.app.state.accepting_requests = True
            self.start()

    def stop_service(self):
        self.app.state.accepting_requests = False
        self.app.state.layout_jobs.close()
        self._stop_requested.set()
        if self.server is not None:
            self.server.should_exit = True

    def run(self):
        owner = self

        class NotifyingServer(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets=sockets)
                if self.started:
                    owner.is_listening = True
                    owner.state_changed.emit(True, f"http://{HOST}:{owner.port}")
                    owner.log.emit(f"本地 API / MCP 服务已启动：127.0.0.1:{owner.port}")

        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind((HOST, self.port))
            self.port = sock.getsockname()[1]
            config = uvicorn.Config(self.app, host=HOST, port=self.port, log_level="warning",
                                    log_config=None, access_log=False, timeout_graceful_shutdown=2)
            self.server = NotifyingServer(config)
            if self._stop_requested.is_set():
                return
            asyncio.run(self.server.serve(sockets=[sock]))
        except (Exception, SystemExit) as exc:
            self.log.emit(f"服务启动或运行失败：{public_text(exc)}")
            self.state_changed.emit(False, public_text(exc))
        finally:
            self.is_listening = False
            self.server = None
            if sock is not None:
                sock.close()
            self.state_changed.emit(False, "服务已停止")


def mcp_client_config(api_key: str, port=PORT) -> dict:
    """Standard stdio configuration for clients, with no Node.js dependency."""
    frozen = _runtime_is_frozen()
    return {"mcpServers": {SERVICE: {
        "command": str(_runtime_app_dir() / "MaiiStudioMCP.exe") if frozen else sys.executable,
        "args": ["--stdio-bridge"] if frozen else [str(Path(__file__).resolve()), "--stdio-bridge"],
        "env": {"MAII_API_KEY": api_key, "MAII_MCP_URL": f"http://{HOST}:{port}/mcp/"},
    }}}


if __name__ == "__main__":
    if "--stdio-bridge" not in sys.argv:
        raise SystemExit("请从 main.py 启动桌面服务。通过标准输入输出连接 MCP 时使用 --stdio-bridge。")
    asyncio.run(run_stdio_bridge())
