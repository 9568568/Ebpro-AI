"""CLI for Maii Studio, supporting EasyBuilder Pro.

Supports two seamless workflows for DeepSeek Harness, Codex, and direct folder invocation:
  1. Native stdio MCP (default / --stdio-bridge):
     Auto-launches MaiiStudioUI.exe if 127.0.0.1:18888 is not yet listening, then connects
     MCP JSON-RPC over stdin/stdout to the local authenticated SSE endpoint.
  2. Direct CLI invocation (zero MCP registration needed — ideal for opening folder in DeepSeek):
     - --ensure-running             : ensure local Maii AI service is running and return JSON status
     - --list-tools                 : list tools and REST endpoints in the chosen discovery profile
     - --tool-profile core|full     : override MAII_MCP_PROFILE for this invocation
     - --stage-image <image_path>   : copy an image into Workspace/inputs/ and return relative path
     - --call <tool> [--editor-target <target> | --editor-hwnd <hwnd>] [--args-file <json> | --args-json <json>] [--out <json>]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from core.runtime_paths import api_key_path, app_dir, asset_inbox, is_frozen, package_root, runtime_dir
from core.public_messages import editor_next_action, public_error_details, public_text
from core.service_startup import service_mutex
from core.mcp_installer import refresh_portable_configs, write_portable_configs
from core.tool_catalog import (
    TOOL_PROFILES, TOOL_ROUTES, check_change_arguments, query_string, resolve_tool_profile, visible_tool_names,
)

_DIRECT_OPTIONS = {"--call", "--ensure-running", "--refresh-config", "--stage-image", "--list-tools"}


def _uses_direct_output(argv) -> bool:
    return any(arg.partition("=")[0] in _DIRECT_OPTIONS for arg in argv)


def _write_failure(receipt: dict, *, direct: bool) -> None:
    payload = json.dumps(receipt, ensure_ascii=False)
    # Keep stderr consumers working while making a stdout-only capture useful.
    # In stdio mode stdout is reserved for MCP JSON-RPC.
    if direct:
        print(payload)
    print(payload, file=sys.stderr)


try:
    from server.stdio_client import HOST, PORT, client_env, load_or_create_api_key, run_stdio_bridge
except ImportError:
    if __name__ != "__main__":
        raise
    _write_failure({"ok": False, "error": "便携工具启动失败，请检查运行依赖。"},
                   direct=_uses_direct_output(sys.argv[1:]))
    raise SystemExit(1) from None

def _configure_stdio_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _base_url(port: int = PORT) -> str:
    env_url = client_env("MCP_URL")
    if env_url:
        parsed = urllib.parse.urlparse(env_url)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}"
    return f"http://{HOST}:{port}"


def _configured_api_key() -> str:
    env_key = client_env("API_KEY")
    if env_key:
        return env_key
    try:
        return api_key_path().read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def _resolve_api_key() -> str:
    return _configured_api_key() or load_or_create_api_key()


class ServiceHTTPError(RuntimeError):
    def __init__(self, status_code, route, body):
        self.status_code = status_code
        self.detail = body.get("detail", body) if isinstance(body, dict) else body
        self.next_action = body.get("next_action") if isinstance(body, dict) else None
        if not self.next_action and status_code in (409, 422, 503):
            self.next_action = editor_next_action(self.detail, error=True)
        super().__init__(f"HTTP {status_code} {route}: {json.dumps(body, ensure_ascii=False)}")


def _http_json(method: str, url: str, api_key: str, body: dict | None = None, timeout: float = 120.0,
               *, editor_headers: dict[str, str] | None = None) -> dict:
    data = None
    headers = {"X-API-Key": api_key}
    if editor_headers:
        headers.update(editor_headers)
    if method != "GET":
        payload = {} if body is None else body
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {"ok": True}
    except urllib.error.HTTPError as exc:
        with exc:
            raw = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(raw)
        except ValueError:
            detail = raw
        safe_detail = public_error_details(detail, api_key=api_key)
        route = public_text(urllib.parse.urlsplit(url).path or "/", api_key=api_key)
        raise ServiceHTTPError(exc.code, route, safe_detail) from None


def _service_alive(base_url: str) -> bool:
    try:
        key = _resolve_api_key()
        _http_json("GET", f"{base_url}/", key, timeout=5.0)
        return True
    except ServiceHTTPError as exc:
        if exc.status_code in (401, 403):
            raise RuntimeError("Maii 本地服务已响应，但身份校验失败，请核对当前客户端配置。") from None
        raise
    except (urllib.error.URLError, TimeoutError):
        return False


def _launch_ui_service(port: int, *, tool_profile=None) -> subprocess.Popen:
    env = os.environ.copy()
    env.setdefault("MAII_PACKAGE_ROOT", str(package_root()))
    env.setdefault("MAII_WORKSPACE_DIR", str(asset_inbox()))
    env.setdefault("MAII_RUNTIME_DIR", str(runtime_dir()))
    env["MAII_PORT"] = str(port)
    if tool_profile:
        env["MAII_MCP_PROFILE"] = tool_profile
    if is_frozen():
        ui_exe = app_dir() / "MaiiStudioUI.exe"
        if not ui_exe.is_file():
            ui_exe = app_dir() / "MaiiWeintekUI.exe"
        if not ui_exe.is_file():
            raise RuntimeError(f"找不到桌面服务程序：{ui_exe}")
        cmd = [str(ui_exe)]
        cwd = str(package_root())
    else:
        main_py = package_root() / "main.py"
        cmd = [sys.executable, str(main_py)]
        cwd = str(package_root())
    cmd.append("--service-autostart")
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_BREAKAWAY_FROM_JOB
    try:
        return subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, creationflags=flags, close_fds=True)
    except OSError:
        # Fallback if CREATE_BREAKAWAY_FROM_JOB is disallowed by parent job object
        flags_safe = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP) if sys.platform == "win32" else 0
        return subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, creationflags=flags_safe, close_fds=True)


def _ensure_service_endpoint(base_url: str, timeout: float, *, tool_profile=None) -> bool:
    deadline = time.monotonic() + timeout
    endpoint = urllib.parse.urlsplit(base_url)
    if endpoint.scheme != "http" or endpoint.hostname not in ("127.0.0.1", "localhost") or endpoint.username:
        if _service_alive(base_url):
            return False
        raise RuntimeError("无法连接已配置的 Maii MCP 地址。")
    port = endpoint.port or 80
    timeout_error = f"等待 Maii AI 本地服务启动超时（{timeout:.0f}s，端口 {port}）。"
    with service_mutex(port, "startup", timeout) as owns:
        if not owns:
            raise RuntimeError(timeout_error)
        if _service_alive(base_url):
            return False
        with service_mutex(port, "desktop") as desktop_free:
            pass
        launch_options = {"tool_profile": tool_profile} if tool_profile else {}
        child = _launch_ui_service(port, **launch_options) if desktop_free else None
        ready = False
        try:
            while time.monotonic() < deadline:
                if _service_alive(base_url):
                    ready = True
                    return child is not None
                if child is not None and (code := child.poll()) not in (None, 0):
                    raise RuntimeError(f"MaiiStudioUI 启动失败（退出码 {code}）。")
                time.sleep(0.25)
            raise RuntimeError(timeout_error)
        finally:
            if not ready and child is not None and child.poll() is None:
                # Only retire our own abandoned launch, before a desktop has
                # claimed the instance. Leave a running UI available to recover.
                with service_mutex(port, "desktop") as unclaimed:
                    if unclaimed and child.poll() is None:
                        child.terminate()


def ensure_service_running(*, timeout: float = 20.0, tool_profile=None) -> dict:
    base_url = _base_url()
    started_new = _ensure_service_endpoint(base_url, timeout, tool_profile=tool_profile)
    key = _resolve_api_key()
    status = _http_json("GET", f"{base_url}/api/status", key, timeout=30.0)
    win_info: dict = {}
    problem = status.get("environment_error")
    action = editor_next_action(status)
    if status.get("ebpro_running") and not problem and not action:
        try:
            win_info = _http_json("GET", f"{base_url}/api/windows", key, timeout=15.0)
        except Exception as exc:
            win_info = {"windows_error": str(exc)}
            if isinstance(exc, ServiceHTTPError):
                action = exc.next_action
    return {
        "status": "degraded" if problem else "ready",
        **({"next_action": action} if action else {}),
        "started_new_instance": started_new,
        "service_pid": status.get("service_pid"),
        "api_url": base_url,
        "mcp_sse_url": f"{base_url}/mcp/",
        "package_root": str(package_root()),
        "workspace_dir": str(asset_inbox()),
        "ebpro_running": status.get("ebpro_running", False),
        "editor_version": status.get("editor_version"),
        "editor_build_verified": status.get("editor_build_verified", False),
        "native_bridge_available": status.get("native_bridge_available", False),
        "fast_path_available": status.get("fast_path_available", False),
        "fast_path_reason": status.get("fast_path_reason"),
        "environment_error": problem,
        "templates_count": len(status.get("templates") or []),
        "project": win_info.get("project"),
        "active_window": win_info.get("window_no"),
        "active_window_name": win_info.get("window_name"),
        "windows_count": len(win_info.get("windows") or []) if "windows" in win_info else None,
        "windows_error": win_info.get("windows_error"),
        "modal_check_error": status.get("modal_check_error"),
        "window_access_warning": status.get("window_access_warning"),
    }


def stage_image(image_path: str) -> dict:
    src = Path(image_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"找不到图片文件：{src}")
    inbox = asset_inbox().resolve()
    inbox.mkdir(parents=True, exist_ok=True)
    if src.is_relative_to(inbox):
        rel = src.relative_to(inbox).as_posix()
        return {"ok": True, "source_image": rel, "absolute_path": str(src), "copied": False}
    dest_dir = inbox / "inputs"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    if not dest.exists() or dest.stat().st_size != src.stat().st_size:
        shutil.copy2(src, dest)
    rel = dest.relative_to(inbox).as_posix()
    return {"ok": True, "source_image": rel, "absolute_path": str(dest), "copied": True}


def _auto_stage_source_image(tool: str, args: dict) -> dict:
    """If caller passed an absolute path (or package-root-relative path) for source_image, stage it into Workspace."""
    if tool not in ("detect_reference_elements", "split_reference_image"):
        return args
    raw_src = args.get("source_image")
    if not isinstance(raw_src, str) or not raw_src.strip():
        return args
    inbox = asset_inbox().resolve()
    direct = (inbox / raw_src).resolve()
    if direct.is_relative_to(inbox) and direct.is_file():
        return args
    # Check absolute path or package_root relative path
    candidates = [Path(raw_src).expanduser(), package_root() / raw_src]
    for cand in candidates:
        if cand.is_file():
            staged = stage_image(str(cand))
            patched = dict(args)
            patched["source_image"] = staged["source_image"]
            return patched
    return args


def invoke_tool(tool: str, args: dict, *, out_path: str | None = None, timeout: float | None = None,
                editor_hwnd: int | None = None, editor_target: str | None = None) -> dict:
    if tool not in TOOL_ROUTES:
        raise ValueError(f"未知工具 {tool!r}。请用 --list-tools 核对工具名。")
    check_change_arguments(tool, args)
    options = {}
    if editor_hwnd is not None:
        if editor_target is not None:
            raise ValueError("--editor-hwnd 和 --editor-target 不能同时使用。")
        if type(editor_hwnd) is not int or editor_hwnd <= 0:
            raise ValueError("--editor-hwnd 必须是正整数。")
        options["editor_headers"] = {"X-Maii-Editor-Hwnd": str(editor_hwnd)}
    elif editor_target is not None:
        if (not isinstance(editor_target, str) or not 1 <= len(editor_target) <= 4096
                or not editor_target.isascii() or not editor_target.isprintable() or " " in editor_target):
            raise ValueError("--editor-target 须为 select_ebpro_instance 返回的有效标识。")
        options["editor_headers"] = {"X-Maii-Editor-Target": editor_target}
    base_url = _base_url()
    _ensure_service_endpoint(base_url, timeout=20.0)
    method, route, is_query = TOOL_ROUTES[tool]
    args = _auto_stage_source_image(tool, args)
    key = _resolve_api_key()
    url = f"{base_url}{route}"
    body = None
    if is_query:
        query = query_string(tool, args)
        if query:
            url = f"{url}?{query}"
    elif method != "GET":
        body = args
    if timeout is None:
        # A batch can wait for each object's property sheet and readback.
        timeout = {"capture_simulation_preview": 300.0, "apply_batch_update": 1800.0}.get(tool, 180.0)
    result = _http_json(method, url, key, body=body, timeout=timeout, **options)
    if out_path:
        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    _configure_stdio_utf8()
    argv = sys.argv[1:] if argv is None else argv
    direct = _uses_direct_output(argv)
    parser = argparse.ArgumentParser(
        prog="MaiiStudioMCP",
        description="Maii Studio 命令行，支持 EasyBuilder Pro。",
        epilog="素材列表支持 pack、theme、limit、offset。save_project 可传 output_path 与 overwrite。",
    )
    parser.add_argument("--stdio-bridge", action="store_true", help="通过标准输入输出连接 MCP（默认模式）")
    parser.add_argument("--ensure-running", action="store_true", help="确保本地 Maii AI 服务运行并输出 JSON 状态")
    parser.add_argument("--refresh-config", action="store_true", help="按当前便携包目录刷新本机 MCP 配置")
    parser.add_argument("--list-tools", action="store_true", help="列出常用工具名与路由")
    parser.add_argument("--tool-profile", choices=TOOL_PROFILES,
                        help="工具列举档位，优先于 MAII_MCP_PROFILE。默认 full，core 仅列常用工具。")
    parser.add_argument("--stage-image", metavar="PATH", help="将外部参考图导入 Workspace/inputs 并返回相对路径")
    parser.add_argument("--call", metavar="TOOL", help="直接调用指定工具（如 detect_reference_elements）")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--editor-hwnd", type=int, help="本次 --call 使用的编辑器窗口句柄")
    target.add_argument("--editor-target", help="本次 --call 使用的工程标识，取自 select_ebpro_instance 的 editor_target")
    parser.add_argument("--args-file", metavar="JSON_FILE", help="工具参数 JSON 文件路径")
    parser.add_argument("--args-json", metavar="JSON_STR", help="工具参数 JSON 字符串")
    parser.add_argument("--out", metavar="JSON_FILE", help="将工具返回 JSON 另存到指定文件")
    parser.add_argument("--timeout", type=float, help="调用超时秒数（默认 180，离线预览 300，批量修改执行 1800）")
    if direct:
        # Argument parsing can fail before the command handler runs.
        parser.exit_on_error = False

    try:
        args, unknown = parser.parse_known_args(argv)
        if unknown:
            raise argparse.ArgumentError(None, "命令参数无法识别，请运行 --help 核对用法。")
        if (args.editor_hwnd is not None or args.editor_target is not None) and not args.call:
            raise argparse.ArgumentError(None, "指定编辑器目标时必须使用 --call。")
        profile = resolve_tool_profile(args.tool_profile, default=None)
        if args.list_tools:
            visible = visible_tool_names(profile)
            payload = {
                "tools": [
                    {"name": name, "method": method, "path": path}
                    for name, (method, path, _) in TOOL_ROUTES.items() if name in visible
                ]
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0

        if args.stage_image:
            print(json.dumps(stage_image(args.stage_image), ensure_ascii=False, indent=2))
            return 0

        if args.ensure_running:
            warning = refresh_portable_configs()
            status = ensure_service_running(timeout=30.0 if args.timeout is None else min(args.timeout, 30.0),
                                            tool_profile=profile)
            if warning:
                status['config_warning'] = warning
            print(json.dumps(status, ensure_ascii=False, indent=2))
            return 0

        if args.refresh_config:
            output = write_portable_configs(app_dir().parent)
            print(json.dumps({'ok': True, 'config_dir': str(output)}, ensure_ascii=False))
            return 0

        if args.call:
            tool_args: dict = {}
            if args.args_file:
                raw = Path(args.args_file).read_text(encoding="utf-8-sig")
                tool_args = json.loads(raw) if raw.strip() else {}
            elif args.args_json:
                tool_args = json.loads(args.args_json)
            if not isinstance(tool_args, dict):
                raise ValueError("工具参数必须是 JSON 对象。")
            res = invoke_tool(args.call, tool_args, out_path=args.out, timeout=args.timeout,
                              editor_hwnd=args.editor_hwnd, editor_target=args.editor_target)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        ensure_service_running(timeout=20.0, tool_profile=profile)
        asyncio.run(run_stdio_bridge(tool_profile=profile))
        return 0
    except Exception as exc:
        try:
            api_key = _configured_api_key()
        except (OSError, ValueError):
            api_key = ""
        err = {"ok": False, "error": public_text(exc, api_key=api_key) or "Maii 操作失败。"}
        if isinstance(exc, ServiceHTTPError):
            err.update(status_code=exc.status_code, detail=exc.detail)
            if exc.next_action:
                err["next_action"] = exc.next_action
        _write_failure(err, direct=direct)
        return 2 if isinstance(exc, argparse.ArgumentError) else 1


if __name__ == "__main__":
    raise SystemExit(main())
