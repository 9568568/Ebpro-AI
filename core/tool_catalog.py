"""Shared discovery policy. Every registered name remains callable."""
import os
import re
from typing import Literal
from urllib.parse import urlencode

LABEL_TAG_WIDGET_TYPES = frozenset({"bit_switch", "bit_lamp", "word_lamp", "set_word", "function_key", "text"})

ChangeAction = Literal["update_object", "delete_object", "delete_window"]
BATCH_UPDATE_MAX = 100
BATCH_PLAN_PATTERN = r"^[0-9a-f]{32}$"
BATCH_UPDATE_PARAMETERS = {
    "plan_batch_update": ({"items"}, set()),
    "apply_batch_update": ({"plan_id"}, {"confirm", "cancel", "resume", "restore", "limit"}),
    "get_batch_update_status": ({"plan_id"}, set()),
}
# Required and optional JSON body keys. REST and MCP apply strict value types;
# the command line and executor use the same argument boundary.
CHANGE_PARAMETERS = {
    "plan_hmi_change": ({"action"}, {"object_ref", "window_no", "changes"}),
    "apply_hmi_change": ({"plan_id"}, {"confirm", "cancel"}),
    **BATCH_UPDATE_PARAMETERS,
}


def check_change_arguments(tool, args):
    if tool not in CHANGE_PARAMETERS:
        return
    required, optional = CHANGE_PARAMETERS[tool]
    if not isinstance(args, dict) or not required <= args.keys() or args.keys() - required - optional:
        raise ValueError("变更请求缺少必填参数或包含未知字段。")
    if any(type(args[key]) is not bool for key in ("confirm", "cancel") if key in args):
        raise ValueError("确认与取消参数须为布尔值。")
    if tool not in BATCH_UPDATE_PARAMETERS:
        return
    if "items" in args:
        items = args["items"]
        if not isinstance(items, list) or not 1 <= len(items) <= BATCH_UPDATE_MAX:
            raise ValueError(f"items 须为 1–{BATCH_UPDATE_MAX} 项列表。")
        for index, item in enumerate(items):
            if (not isinstance(item, dict) or item.keys() != {"object_ref", "changes"}
                    or not all(isinstance(value, dict) and value for value in item.values())):
                raise ValueError(f"items[{index}] 仅接受 object_ref、changes 两个非空对象。")
    elif not isinstance(args["plan_id"], str) or not re.fullmatch(BATCH_PLAN_PATTERN, args["plan_id"]):
        raise ValueError("请使用 plan_batch_update 返回的 plan_id。")
    if any(type(args[key]) is not bool for key in ("resume", "restore") if key in args):
        raise ValueError("继续与恢复参数须为布尔值。")
    limit = args.get("limit")
    if limit is not None and (type(limit) is not int or not 1 <= limit <= BATCH_UPDATE_MAX):
        raise ValueError(f"limit 须为 1–{BATCH_UPDATE_MAX} 的整数。")


# Compatibility operations keep their original argument and result contracts.
ALIASES = {
    "list_ebpro_docs": "query_ebpro_docs",
    "search_ebpro_docs": "query_ebpro_docs",
    "read_ebpro_doc": "query_ebpro_docs",
    "generate_hmi_widgets": "generate_hmi_layout",
    "import_bit_lamp_asset": "import_picture_assets_batch",
}
HIDDEN_TOOLS = frozenset(ALIASES)
TOOL_PROFILES = ("core", "full")
TOOL_PROFILE_HEADER = "X-Maii-Tool-Profile"
CORE_TOOLS = frozenset({
    "get_ebpro_environment", "select_ebpro_instance", "list_project_windows", "switch_project_window",
    "read_active_canvas", "import_plc_tags", "inspect_plc_bindings", "generate_project_from_tags",
    "validate_hmi_layout", "generate_hmi_layout", "plan_hmi_change", "apply_hmi_change",
    "plan_batch_update", "apply_batch_update", "get_batch_update_status", "save_project",
})

CORE_INSTRUCTIONS = (
    "先用 get_ebpro_environment 核对工程，多开时用 select_ebpro_instance 选择目标。"
    "各驱动点表先 import_plc_tags，建页用 generate_project_from_tags，先预览并核对设备、地址与权限。"
    "存量页先 read_active_canvas，再用 inspect_plc_bindings 核实绑定，缺项传 canvas_index 单件补读。"
    "换址或单件修改用 plan_hmi_change 和 apply_hmi_change，批量外观用 plan_batch_update 和 apply_batch_update。"
    "自定义布局先 validate_hmi_layout 再 generate_hmi_layout，写后回读。"
    "粘贴或回读可能替换剪贴板。遇 503 或 needs_review 立即停止，说明现场并询问用户。只在获准后保存。"
)
MCP_INSTRUCTIONS = (
    "参考图detect_reference_elements→validate_hmi_layout→generate_hmi_layout。禁止保存时勿用save_project或capture_simulation_preview。"
    "优先blocks，get_ebpro_environment(types=[t])查字段。numeric负数用Signed，integer_digits含符号。"
    "趋势configure_data_sampling，报警configure_event_alarms，宏upsert_ebpro_macro。"
    "各驱动用import_plc_tags，按页传tag。S7可选auto_style。"
    "空页用checkpoint_id和prepare=true预检，凭layout_id生成。"
    "长页用background=true，预检工具传check=task查进度。中断查check=progress，完成用check=audit。多语用label_tag。"
    "粘贴或回读可能换剪贴板。出错停手，勿自动撤销。遇503或needs_review问用户。清页前列明页号并获同意。"
)


def resolve_tool_profile(profile=None, *, default="full"):
    """An unconfigured bridge inherits the active service by passing default=None."""
    if profile is None:
        profile = os.environ.get("MAII_MCP_PROFILE", "").strip().lower() or default
    if profile is not None and profile not in TOOL_PROFILES:
        raise ValueError("MAII_MCP_PROFILE 或 --tool-profile 仅支持 core 和 full。")
    return profile


def visible_tool_names(profile=None):
    """Discovery only. Never use this set for dispatch or authorization."""
    return CORE_TOOLS if resolve_tool_profile(profile) == "core" else TOOL_ROUTES.keys() - HIDDEN_TOOLS


# Map canonical MCP tool names -> (HTTP method, path, query_mode)
TOOL_ROUTES: dict[str, tuple[str, str, bool]] = {
    "query_ebpro_docs": ("GET", "/api/docs", True),
    "generate_hmi_layout": ("POST", "/api/generate", False),
    "select_ebpro_instance": ("POST", "/api/editor/select", False),
    "get_ebpro_environment": ("GET", "/api/status", True),
    "list_project_windows": ("GET", "/api/windows", False),
    "switch_project_window": ("POST", "/api/windows/switch", False),
    "create_project_window": ("POST", "/api/windows/create", False),
    "get_window_properties": ("GET", "/api/windows/properties", True),
    "update_window_properties": ("POST", "/api/windows/properties", False),
    "plan_hmi_change": ("POST", "/api/changes/plan", False),
    "apply_hmi_change": ("POST", "/api/changes/apply", False),
    "plan_batch_update": ("POST", "/api/changes/batch/plan", False),
    "apply_batch_update": ("POST", "/api/changes/batch/apply", False),
    "get_batch_update_status": ("POST", "/api/changes/batch/status", False),
    "read_active_canvas": ("GET", "/api/canvas", True),
    "save_project": ("POST", "/api/project/save", False),
    "capture_simulation_preview": ("POST", "/api/project/simulation-preview", False),
    "clear_active_canvas": ("POST", "/api/canvas/clear", False),
    "list_asset_library": ("GET", "/api/library", True),
    "place_library_item": ("POST", "/api/library/place", False),
    "save_clipboard_to_library": ("POST", "/api/library/save-clipboard", False),
    "import_plc_tags": ("POST", "/api/tags/import", False),
    "inspect_plc_bindings": ("POST", "/api/tags/inspect-plc", False),
    "preview_s7_bindings": ("POST", "/api/tags/preview-s7", False),
    "plan_s7_rebind": ("POST", "/api/tags/plan-s7-rebind", False),
    "generate_project_from_tags": ("POST", "/api/tags/generate-project", False),
    "configure_data_sampling": ("POST", "/api/data-sampling/import", False),
    "configure_event_alarms": ("POST", "/api/alarms/import", False),
    "read_label_library": ("GET", "/api/label-library", False),
    "configure_label_library": ("POST", "/api/label-library", False),
    "upsert_ebpro_macro": ("POST", "/api/macros/upsert", False),
    "detect_reference_elements": ("POST", "/api/assets/detect", False),
    "split_reference_image": ("POST", "/api/assets/split", False),
    "validate_hmi_layout": ("POST", "/api/layout/validate", False),
    "import_picture_assets_batch": ("POST", "/api/assets/import", False),
    "import_bit_lamp_asset": ("POST", "/api/assets/bit_lamp", False),
    "generate_hmi_widgets": ("POST", "/api/generate", False),
    "list_ebpro_docs": ("GET", "/api/docs", False),
    "search_ebpro_docs": ("GET", "/api/docs/search", True),
    "read_ebpro_doc": ("GET", "/api/docs/read", True),
}


def query_string(tool, args):
    params = {key: value for key, value in args.items() if value is not None}
    if tool == "search_ebpro_docs" and "query" in params:
        params.setdefault("q", params.pop("query"))
    if tool == "get_ebpro_environment":
        params.setdefault("include_capabilities", False)
        if params.get("types") == []:
            # An empty selection still requests an empty capability map.
            params["types"] = ""
    return urlencode(params, doseq=True)


def field_guidance(kind, capabilities):
    """Describe omissions separately from the enumerations provided by each control."""
    defaults = {
        "numeric": {"integer_digits": 4, "decimal_places": 0, "font_size": 16,
                    "font_family": "Arial", "input_enabled": True, "data_format": "16-bit Unsigned"},
        "text": {"font": "仿宋", "font_size": 16, "alignment": "置中对齐", "align_in_box": False},
        "date_time": {"font": "Arial", "font_size": 15, "date_format": "MM/DD/YY",
                      "time_format": "HH:MM:SS", "show_date": True, "show_weekday": True, "show_time": True},
        "ascii": {"word_count": 1},
    }
    conditions = {
        "vertical_alignment": "启用 align_in_box 时生效。",
        "input_trigger_address": "使用位控制输入模式时必填。",
        "image_asset_id": "须使用在当前工程导入图片后取得的编号。",
        "interior_color": "内部填充启用时可见。",
        "frame_color": "边框启用时可见。",
        "options": "为自定义选项提供非空单行文字列表。",
    }
    fields = capabilities.get("blob_properties", {})
    result = {"omitted": "未指定字段沿用该控件的默认设置。枚举与取值限制见对应字段。",
              "defaults": {k: v for k, v in defaults.get(kind, {}).items() if k in fields},
              "conditions": {k: v for k, v in conditions.items() if k in fields}}
    if kind in {"bit_switch", "bit_lamp", "numeric", "word_lamp", "set_word"}:
        result["external_binding"] = "外部点位在控件顶层填写 device 和 address。同页控件可一次提交，支持的组合会在核对当前工程后批量写入。"
    if kind in LABEL_TAG_WIDGET_TYPES:
        result["label_tag"] = ("多语言标题在控件顶层填写 label_tag，使用 read_label_library 返回的完整标签名。"
                               "同页同类控件可放在同一请求中。结果中的 label_fast_count 和 label_dialog_count "
                               "分别表示批量写入和通过属性窗口确认的标签控件数。")
    return result


def compact_schema(value):
    if isinstance(value,dict):
        result={}
        for key,item in value.items():
            if key=='title': continue
            if key in {'properties','$defs','definitions','patternProperties'}:
                result[key]={name:compact_schema(schema) for name,schema in item.items()}
            elif key in {'default','examples','enum','const'}:
                result[key]=item
            else: result[key]=compact_schema(item)
        return result
    if isinstance(value,list): return [compact_schema(item) for item in value]
    return value
