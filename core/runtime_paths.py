"""Unified resource and writable runtime path resolution for source and frozen builds.

Source mode (normal development):
  - bundle_root()  -> repository root
  - runtime_dir()  -> <repo>/.local
  - asset_inbox()  -> $MAII_WORKSPACE_DIR if set, else <repo>/.local/bit_lamp_assets

Frozen PyInstaller portable folder mode (<PackageRoot>/App/MaiiStudio*.exe):
  - bundle_root()  -> sys._MEIPASS (templates.vault, native/, knowledge/, executor_config.json)
  - package_root() -> <PackageRoot> (parent of App/ if sibling Workspace/ exists, else App/)
  - runtime_dir()  -> $MAII_RUNTIME_DIR if set, else <PackageRoot>/Workspace/.maii-runtime
  - asset_inbox()  -> $MAII_WORKSPACE_DIR if set, else <PackageRoot>/Workspace
"""
from __future__ import annotations

import os
from pathlib import Path
import sys

_SOURCE_ROOT = Path(__file__).resolve().parents[1]


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return _SOURCE_ROOT


def bundle_root() -> Path:
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
        return Path(sys.executable).resolve().parent
    return _SOURCE_ROOT


def package_root() -> Path:
    env_root = os.environ.get("MAII_PACKAGE_ROOT")
    if env_root:
        return Path(env_root).resolve()
    if is_frozen():
        exe_dir = Path(sys.executable).resolve().parent
        if exe_dir.name.casefold() == "app" and (exe_dir.parent / "Workspace").is_dir():
            return exe_dir.parent
        return exe_dir
    return _SOURCE_ROOT


def runtime_dir() -> Path:
    env_dir = os.environ.get("MAII_RUNTIME_DIR")
    if env_dir:
        return Path(env_dir).resolve()
    if is_frozen():
        pkg = package_root()
        ws = pkg / "Workspace"
        if ws.is_dir():
            return ws / ".maii-runtime"
        return pkg / ".local"
    return _SOURCE_ROOT / ".local"


def asset_inbox() -> Path:
    env_ws = os.environ.get("MAII_WORKSPACE_DIR")
    if env_ws:
        return Path(env_ws).resolve()
    if is_frozen():
        pkg = package_root()
        ws = pkg / "Workspace"
        if ws.is_dir():
            return ws
        return pkg / ".local" / "bit_lamp_assets"
    return _SOURCE_ROOT / ".local" / "bit_lamp_assets"


def project_inbox() -> Path:
    if is_frozen():
        return asset_inbox() / "projects"
    return runtime_dir() / "ebpro_projects"


def api_key_path() -> Path:
    return runtime_dir() / "api_key.txt"


def templates_dir() -> Path:
    return bundle_root() / "templates"


def native_dir() -> Path:
    return bundle_root() / "native"


def knowledge_dir() -> Path:
    return bundle_root() / "knowledge" / "easybuilder-pro-agent"


def config_path() -> Path:
    pkg_cfg = package_root() / "executor_config.json"
    if pkg_cfg.is_file():
        return pkg_cfg
    return bundle_root() / "executor_config.json"


def ui_asset_path(name: str) -> Path:
    return bundle_root() / "ui" / "assets" / name
