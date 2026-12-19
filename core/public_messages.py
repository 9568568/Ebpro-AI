"""Remove implementation vocabulary from user-facing diagnostics."""

import math
import re


_INTERNAL_TERMS = re.compile(
    r"ebpro_bridge[\w.-]*|ebpro_attach(?:\.exe)?|PasteFromMemory|CEBDoc|"
    r"named[ -]pipe|native[ -](?:bridge|injector)|内存|直注|注入|桥接|挂载|命名管道|dll",
    re.IGNORECASE,
)


def public_text(message: object, *, api_key: str = "") -> str:
    text = str(message)
    if api_key:
        text = text.replace(api_key, "[redacted]")
    if re.search(r"\(\s*-\d{8,10}\s*,", text):
        return "编辑器未能完成操作，请检查当前状态后重试。"
    return _INTERNAL_TERMS.sub("高速通道", text)


def public_error_details(value, *, api_key: str = ""):
    """Keep the error response structure and redact its textual values."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, str):
        return public_text(value, api_key=api_key)
    if isinstance(value, dict):
        return {public_text(key, api_key=api_key) if isinstance(key, str) else key:
                public_error_details(item, api_key=api_key)
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [public_error_details(item, api_key=api_key) for item in value]
    return value


_SELECT_EDITOR = ("立即停止重试。用 get_ebpro_environment 列出实例，请用户确认目标工程后"
                  "调用 select_ebpro_instance 指定 hwnd，后续沿用该会话或 editor_target。")
_CLOSE_MODAL = ("立即停止重试。请用户检查并处理 EasyBuilder Pro 前台弹窗，"
                "关闭后先核对画布，勿重复写入。")
_WAIT_EDITOR = ("立即停止重试。等待 EasyBuilder Pro 当前操作结束，如有前台弹窗请用户处理并关闭。"
                "编辑器空闲后先核对执行结果。")
_REVIEW_TARGET = ("立即停止重试。请用户核对重名、重叠或被遮挡的控件。"
                  "消除歧义后用 read_active_canvas 重读画布，按唯一 object_ref 重新制定计划。")
_REVIEW = "立即停止重试，保留现场。请用户核对当前工程、画布及已执行项，勿重复写入。"


def editor_next_action(receipt, *, error=False):
    """Only classify editor diagnostics, never nested user data or successful payload text."""
    if isinstance(receipt, str) and error:
        receipt = {"message": receipt}
    if not isinstance(receipt, dict):
        return None
    if isinstance(receipt.get("next_action"), str):
        return receipt["next_action"]
    state = receipt.get("state")
    if state == "confirmation_required":
        field = "confirmation_token" if "confirmation_token" in receipt else "confirmation_id"
        return (f"停止重试，向用户展示覆盖范围。仅在用户明确同意后，在原会话用原参数、"
                f"confirm=true 和本次 {field} 确认一次。")
    if state == "confirmation_invalid":
        return "停止重试，原确认已失效。重新预览并征得用户明确同意，勿复用旧确认。"
    if "ebpro_running" in receipt and not receipt.get("environment_error"):
        instances = receipt.get("instances")
        if receipt.get("selection_stale") or (isinstance(instances, list) and len(instances) > 1
                                             and not receipt.get("selected_instance")):
            return _SELECT_EDITOR
        if receipt.get("has_modal_dialog") is True:
            return _CLOSE_MODAL
        if receipt.get("busy") is True:
            return _WAIT_EDITOR
    if receipt.get("ok") is False:
        for key in ("checkpoint", "audit", "coverage"):
            section = receipt.get(key)
            if isinstance(section, dict) and section.get("state") == "needs_review":
                return _CLOSE_MODAL if section.get("reason_code") == "modal_dialog" else _REVIEW
    # A single blocked property probe can still return an HTTP 200 inventory.
    issue = receipt.get("panel_issue")
    if receipt.get("read_only") is True and isinstance(issue, dict) and isinstance(issue.get("reason"), str):
        return editor_next_action(issue["reason"], error=True)
    if not error and state not in ("needs_review", "stopped"):
        return None

    reason = receipt.get("reason") or receipt.get("reason_code")
    message = receipt.get("message")
    message = message if isinstance(message, str) else ""
    if reason == "modal_dialog" or message.startswith((
            "请先关闭现有属性弹窗", "EasyBuilder Pro 有待处理的对话框", "文字标签已核对，属性窗口尚未关闭",
            "属性窗口未关闭", "属性窗口尚未关闭", "点击确定后属性窗口未关闭", "确定后属性窗口未关闭",
            "属性弹窗未关闭")) or re.match(r"EasyBuilder Pro 有「.*?」，请先关闭后再继续", message):
        return _CLOSE_MODAL
    if reason in ("editor_busy", "editor_unresponsive") or message.startswith((
            "编辑器正忙", "编辑器忙", "编辑器正在执行其他操作", "工程正在编译")):
        return _WAIT_EDITOR
    if message.startswith(("无法唯一确定目标工程，请按窗口句柄选择", "所选编辑器实例或工程已变化",
                           "有多个编辑器实例，请先选择目标工程", "必须选择编辑器实例",
                           "编辑器选择已失效", "编辑器实例已变化，请核对并选择原工程实例")):
        return _SELECT_EDITOR
    if message.startswith(("无法唯一识别目标控件", "无法唯一核对文字标签控件", "目标位置存在相同类型和尺寸的控件",
                           "同页有控件的位置无法核对，无法唯一识别目标", "目标中心被遮挡或重叠",
                           "目标控件重名", "目标控件同名", "目标控件重叠")) or re.match(
            r"(?:画布第 \d+ 件)?目标(?:中心|上边框)与其他控件重叠", message):
        return _REVIEW_TARGET
    if state == "needs_review" or message.startswith(("needs_review，", "批量外观已停止，请检查窗口")):
        return _REVIEW
    return None


def editor_receipt(result):
    """Annotate a response copy without changing plan records or task action codes."""
    if isinstance(result, dict) and "next_action" not in result and (action := editor_next_action(result)):
        return dict(result, next_action=action)
    return result
