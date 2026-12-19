"""Windows desktop entry point: DPI -> one executor -> server + floating bridge.

Run with `--watch` to auto-reload whenever code in core/, server/, ui/, main.py,
or executor_config.json changes (or when POST /api/restart / UI '热重启' is triggered).
"""
from __future__ import annotations

import ctypes
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

from pathlib import Path
import subprocess
import sys
import time
import urllib.request

from core.runtime_paths import api_key_path as _runtime_api_key_path, package_root as _runtime_package_root, runtime_dir as _runtime_dir

ROOT = _runtime_package_root()
RESTART_EXIT_CODE = 42


def _ensure_stdio_streams() -> None:
    """In PyInstaller windowed mode (console=False), sys.stdout/stderr are None."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        log_dir = _runtime_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = (log_dir / "maii_ui.log").open("a", encoding="utf-8", buffering=1)
    except OSError:
        import io
        log_file = io.StringIO()
    if sys.stdout is None:
        sys.stdout = log_file
    if sys.stderr is None:
        sys.stderr = log_file


def _watch_snapshot() -> dict[str, int]:
    snap: dict[str, int] = {}
    for rel in ("main.py", "executor_config.json"):
        p = ROOT / rel
        if p.is_file():
            snap[str(p)] = p.stat().st_mtime_ns
    for folder in ("core", "server", "ui"):
        d = ROOT / folder
        if d.is_dir():
            for p in d.glob("*.py"):
                snap[str(p)] = p.stat().st_mtime_ns
    return snap


def _trigger_graceful_restart() -> bool:
    key_file = _runtime_api_key_path()
    if not key_file.is_file():
        return False
    key = key_file.read_text(encoding="utf-8").strip()
    if not key:
        return False
    req = urllib.request.Request(
        "http://127.0.0.1:18888/api/restart",
        data=b"{}",
        headers={"X-API-Key": key, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=2):
            return True
    except Exception:
        return False


def _run_watcher() -> int:
    print("[watch] 自动热重载已开启（监控 core/、server/、ui/、main.py、executor_config.json）", flush=True)
    cmd = [sys.executable, str(Path(__file__).resolve()), "--child"]
    while True:
        snap = _watch_snapshot()
        proc = subprocess.Popen(cmd, cwd=str(ROOT))
        reloading = False
        try:
            while proc.poll() is None:
                time.sleep(1.0)
                new_snap = _watch_snapshot()
                if new_snap != snap:
                    changed = sorted(set(new_snap) ^ set(snap) | {k for k in new_snap if snap.get(k) != new_snap[k]})
                    names = ", ".join(Path(c).name for c in changed[:5])
                    print(f"[watch] 检测到文件变更 ({names})，正在热重启…", flush=True)
                    reloading = True
                    if _trigger_graceful_restart():
                        try:
                            proc.wait(timeout=4.0)
                        except subprocess.TimeoutExpired:
                            proc.terminate()
                    else:
                        proc.terminate()
                    break
        except KeyboardInterrupt:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
            return 0
        code = proc.wait()
        if reloading or code == RESTART_EXIT_CODE:
            print("[watch] 正在重新启动 Maii Studio…", flush=True)
            time.sleep(0.35)
            continue
        return code


def main():
    if sys.argv[1:] == ["--verify-editor-transport"]:
        try:
            from core.editor_transport_check import verify_editor_runtime
            verify_editor_runtime()
        except Exception:
            return 1
        return 0
    _ensure_stdio_streams()
    if "--watch" in sys.argv and "--child" not in sys.argv:
        return _run_watcher()

    from core.service_startup import desktop_instance
    from server.stdio_client import PORT

    with desktop_instance(PORT, launched_by_cli="--service-autostart" in sys.argv) as owns:
        if not owns:
            return 0
        return _run_desktop()


def _run_desktop():
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        from core.copper_price import fetch_copper_quote
        from core.ebpro_executor import EBProExecutor
        from core.mcp_installer import refresh_portable_configs
        from core.public_messages import public_text
        from server.api_mcp_server import ServerThread, load_or_create_api_key
        from ui.main_window import MainWindow
    except ImportError:
        print("桌面程序启动失败，请检查运行依赖。", file=sys.stderr)
        return 1

    app = QApplication([arg for arg in sys.argv if arg != "--service-autostart"])
    app.setApplicationName("Maii Studio")
    app.setOrganizationName("Maii AI")
    app.setStyle("Fusion")
    try:
        executor = EBProExecutor.from_config()
        api_key = load_or_create_api_key()
        server = ServerThread(executor, api_key)
        window = MainWindow(executor, server, api_key, copper_fetcher=fetch_copper_quote)
        if executor.config_warning:
            window.append_log(executor.config_warning)
        config_warning = refresh_portable_configs()
        if config_warning:
            window.append_log(config_warning)
    except Exception as exc:
        QMessageBox.critical(None, "启动失败", public_text(exc))
        return 1
    window.show()
    server.start_service()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
