"""Validate macro settings before opening the EasyBuilder Pro editor."""
from __future__ import annotations

from decimal import Decimal
import re

from .public_messages import public_error_details, public_text


_MAIN = re.compile(r"^[ \t]*macro_command[ \t]+main[ \t]*\([ \t]*\)[ \t]*$", re.MULTILINE)
_END = re.compile(r"^[ \t]*end[ \t]+macro_command[ \t]*$", re.MULTILINE)
_COMMENTS_AND_STRINGS = re.compile(
    r"""//[^\n]* | /\*[\s\S]*?(?:\*/|\Z) | "(?:\\[^\n]|[^"\\\n])*" | '(?:\\[^\n]|[^'\\\n])*' """,
    re.VERBOSE,
)


def validate_macro(name: str, code: str, macro_id: int | None = None,
                   periodic_seconds: float | None = None, run_on_startup: bool = False) -> dict:
    """校验名称、主程序与执行方式，保留源代码的内容和行号。"""
    if (not isinstance(name, str) or not name.strip() or len(name) > 64 or not name.isprintable()
            or name in {".", ".."} or any(c in '<>:"/\\|?*' for c in name)):
        raise ValueError("宏名称须为 1–64 个可显示字符，请去掉换行和文件名禁用符号。")
    if macro_id is not None and (type(macro_id) is not int or not 1 <= macro_id <= 255):
        raise ValueError("宏编号须为 1–255 的整数。")
    if type(run_on_startup) is not bool:
        raise ValueError("启动时执行须为布尔值。")
    if periodic_seconds is not None:
        if (type(periodic_seconds) not in (int, float) or not 0.1 <= periodic_seconds <= 86400
                or Decimal(str(periodic_seconds)) % Decimal("0.1") != 0):
            raise ValueError("执行周期须为 0.1–86400 秒，以 0.1 秒为一档。")
    if not isinstance(code, str) or not code.strip():
        raise ValueError("请填写宏源代码。")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]", code):
        raise ValueError("宏源代码含有无法输入编辑器的字符。")
    code = code.replace("\r\n", "\n").replace("\r", "\n")

    # A commented-out program or a quoted keyword is not an entry point.
    def mask(match):
        part = match[0]
        return " " + "\n" * part.count("\n") if part.startswith("/") else '""'

    statements = _COMMENTS_AND_STRINGS.sub(mask, code)
    starts = list(_MAIN.finditer(statements))
    ends = list(_END.finditer(statements))
    if len(starts) != 1 or len(ends) != 1 or starts[0].end() >= ends[0].start():
        raise ValueError("宏须包含唯一的 macro_command main() 主程序，并以 end macro_command 结束。")
    return {"name": name, "code": code, "macro_id": macro_id, "periodic_seconds": periodic_seconds,
            "run_on_startup": run_on_startup}


def upsert_ebpro_macro(executor, name: str, code: str, macro_id: int | None = None,
                       periodic_seconds: float | None = None, run_on_startup: bool = False) -> dict:
    """将宏写入当前工程并返回编辑器的编译结果。"""
    request = validate_macro(name, code, macro_id, periodic_seconds, run_on_startup)
    from .ebpro_macro_editor import write_macro

    try:
        result = write_macro(executor, request)
    except ValueError as exc:
        message = public_text(exc)
        if re.search(r"\bC(?:31|37)\b", message, re.I):
            message += '\n请先声明变量再传给 SetData，例如先写 short v = 100，下一行写 SetData(v, "Local HMI", LW, 120, 1)。'
        raise ValueError(message) from None
    except RuntimeError as exc:
        raise RuntimeError(public_text(exc)) from None
    except OSError:
        raise RuntimeError("无法完成宏指令操作，请检查编辑器和当前工程。") from None
    return public_error_details(result)
