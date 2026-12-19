"""Capture/replay EasyBuilder Pro custom clipboard formats on Windows.

Run: python -m core.clipboard_sniffer dump button
     python -m core.clipboard_sniffer test_paste button
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time


if __package__:
    from .runtime_paths import templates_dir as _templates_dir
    from .template_vault import read_template_bytes, read_template_text
else:
    from runtime_paths import templates_dir as _templates_dir
    from template_vault import read_template_bytes, read_template_text

TEMPLATE_DIR = _templates_dir()
CUSTOM_FORMAT_MIN = 0xC000
_PASTE_CACHE_421S_SHA256 = "7c9fa136d4413fa6173637e883b6998d32e1d675f88cddff9dcbcf331820f4b8"


def template_name(value: str) -> str:
    """Keep template output inside templates and respect Windows filenames."""
    reserved = {"CON", "PRN", "AUX", "NUL"}
    reserved.update(f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10))
    if (
        not value
        or value in {".", ".."}
        or any(c in '<>:"/\\|?*' or ord(c) < 32 for c in value)
        or value.endswith((".", " "))
        or value.split(".")[0].upper() in reserved
    ):
        raise argparse.ArgumentTypeError("模板名称必须是有效的 Windows 文件名，不能包含路径。")
    return value


def windows_clipboard():
    if sys.platform != "win32":
        raise RuntimeError("此工具仅支持 Windows 10/11。")
    import win32clipboard

    return win32clipboard


@contextmanager
def opened_clipboard(clipboard):
    """Allow short contention with another application copying data."""
    for attempt in range(10):
        try:
            clipboard.OpenClipboard()
            break
        except Exception:
            if attempt == 9:
                raise
            time.sleep(0.05)
    try:
        yield
    finally:
        clipboard.CloseClipboard()


def find_ebpro(auto):
    for control in auto.GetRootControl().GetChildren():
        if "easybuilder pro" in (control.Name or "").lower():
            return control
    raise RuntimeError("未找到标题包含 EasyBuilder Pro 的主窗口，请先打开编辑器。")


def capture_custom_formats() -> list[tuple[int, str, bytes]]:
    """Take one consistent clipboard snapshot without writing template files."""
    clipboard = windows_clipboard()
    captured = []
    with opened_clipboard(clipboard):
        format_id = 0
        while True:
            format_id = clipboard.EnumClipboardFormats(format_id)
            if not format_id:
                break
            if format_id < CUSTOM_FORMAT_MIN:
                continue
            # Fail explicitly if a format cannot be read, rather than silently
            # writing an incomplete template that looks valid.
            data = clipboard.GetClipboardData(format_id)
            if not isinstance(data, (bytes, bytearray, memoryview)):
                raise RuntimeError(f"格式 {format_id} 返回非二进制数据，无法保存。")
            captured.append((format_id, clipboard.GetClipboardFormatName(format_id), bytes(data)))

    if not captured:
        raise RuntimeError("剪贴板没有自定义格式，请先在 EasyBuilder Pro 中复制控件。")
    return captured


def dump(name: str) -> None:
    captured = capture_custom_formats()
    TEMPLATE_DIR.mkdir(parents=True, exist_ok=True)
    formats = []
    for format_id, format_name, data in captured:
        filename = f"{name}_{format_id}.bin"
        (TEMPLATE_DIR / filename).write_bytes(data)
        formats.append({"id": format_id, "name": format_name, "file": filename})
        print(f"已保存 {format_name!r} ({format_id}): {filename}, {len(data)} 字节")
    metadata = {"version": 1, "template": name, "formats": formats}
    metadata_path = TEMPLATE_DIR / f"{name}_meta.json"
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"格式映射：{metadata_path}")


def load_template_payloads(name: str) -> list[tuple[int, bytes]]:
    """Validate and load all formats without replacing the clipboard."""
    template_name(name)
    clipboard = windows_clipboard()
    metadata = json.loads(read_template_text(f"{name}_meta.json", TEMPLATE_DIR))
    if metadata.get("version") != 1 or not metadata.get("formats"):
        raise ValueError("模板元数据版本不支持，或格式列表为空。")
    payloads = []
    seen = set()
    # Read and validate every file before replacing the clipboard.
    for entry in metadata["formats"]:
        original_id = int(entry["id"])
        if not CUSTOM_FORMAT_MIN <= original_id <= 0xFFFF:
            raise ValueError(f"非法自定义格式 ID：{original_id}")
        format_name = entry["name"]
        if not isinstance(format_name, str) or not format_name:
            raise ValueError("模板缺少格式名，无法跨会话恢复剪贴板格式。")
        filename = f"{name}_{original_id}.bin"
        if entry["file"] != filename:
            raise ValueError(f"模板二进制文件名不匹配：{entry['file']!r}")
        format_id = clipboard.RegisterClipboardFormat(format_name)
        if format_id in seen:
            raise ValueError(f"模板中存在重复格式：{format_name}")
        seen.add(format_id)
        payloads.append((format_id, read_template_bytes(filename, TEMPLATE_DIR)))
    return payloads


def write_clipboard_payloads(payloads: list[tuple[int, bytes]]) -> None:
    if not payloads:
        raise ValueError("剪贴板模板格式列表不能为空。")
    clipboard = windows_clipboard()
    with opened_clipboard(clipboard):
        clipboard.EmptyClipboard()
        for format_id, data in payloads:
            clipboard.SetClipboardData(format_id, data)


def ensure_editor_paste_cache(pid: int) -> None:
    """Install the editor's sampled empty resource list on its first paste."""
    import win32api
    if __package__:
        from .ebpro_native_bridge import _verify_editor_build, running_editor_path
    else:
        from ebpro_native_bridge import _verify_editor_build, running_editor_path

    cache = Path(win32api.GetTempPath()) / "EB_copy_buff"
    if cache.is_file():
        return
    try:
        editor_path = running_editor_path(pid)
        if editor_path is None:
            return
        _verify_editor_build(editor_path)
    except (OSError, RuntimeError):
        # Other installations continue through their existing paste workflow.
        return

    try:
        # Captured from a 421s page containing plain text and a rectangle.
        # Windows rename publishes a complete file and never replaces a copy
        # created by the editor or another Maii request in the meantime.
        data = read_template_bytes("editor_paste_421s.bin", TEMPLATE_DIR)
        if sha256(data).hexdigest() != _PASTE_CACHE_421S_SHA256:
            raise RuntimeError("粘贴所需资源校验失败，请重新获取安装包。")
        with TemporaryDirectory(prefix="maii-paste-", dir=cache.parent) as directory:
            staged = Path(directory) / "paste.bin"
            staged.write_bytes(data)
            try:
                staged.rename(cache)
            except FileExistsError:
                if not cache.is_file():
                    raise
    except (OSError, ValueError) as exc:
        raise RuntimeError("无法准备本次粘贴，请检查临时目录是否可写，或先在编辑器中复制一个普通控件。") from exc


def test_paste(name: str) -> None:
    import uiautomation as auto

    payloads = load_template_payloads(name)

    with auto.UIAutomationInitializerInThread():
        window = find_ebpro(auto)
        window.SetActive()
        time.sleep(0.2)
        write_clipboard_payloads(payloads)
        window.SendKeys("{Ctrl}v", waitTime=0.2)
    print("已恢复自定义剪贴板格式并发送 Ctrl+V；请在 EasyBuilder Pro 中确认粘贴结果。")


def main() -> int:
    parser = argparse.ArgumentParser(description="采集和回放 EasyBuilder Pro 自定义剪贴板二进制模板。")
    commands = parser.add_subparsers(dest="command", required=True)
    for command, description in (("dump", "保存当前自定义剪贴板格式"), ("test_paste", "恢复模板并向 EasyBuilder Pro 粘贴")):
        subparser = commands.add_parser(command, help=description)
        subparser.add_argument("template", type=template_name, help="模板名称，例如 button")
    args = parser.parse_args()
    try:
        (dump if args.command == "dump" else test_paste)(args.template)
    except Exception as exc:
        print(f"操作失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
