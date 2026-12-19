# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec building MaiiStudioUI.exe and MaiiStudioMCP.exe sharing one _internal/ directory."""

from pathlib import Path
from importlib.metadata import distribution, packages_distributions
import re
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).resolve().parent

datas = []
# 1. Calibrated control resources
vault = ROOT / "build" / "templates.vault"
if not vault.is_file():
    raise SystemExit("缺少控件资源，请使用便携包构建脚本。")
datas.append((str(vault), "."))

# 2. Editor support
for name in ("ebpro_bridge_v3.dll", "ebpro_attach.exe"):
    p = ROOT / "native" / name
    if p.is_file():
        datas.append((str(p), "native"))

rules = ROOT / "knowledge" / "plc_drivers.json"
if not rules.is_file():
    raise SystemExit("缺少 PLC 驱动规则。")
datas.append((str(rules), "knowledge"))
profiles = ROOT / "knowledge" / "plc_profiles"
for profile in sorted(profiles.rglob("*.json")):
    datas.append((str(profile), profile.parent.relative_to(ROOT).as_posix()))

# 3. Offline EasyBuilder Pro V6.10.02 knowledge base (with LICENSE)
kb_root = ROOT / "knowledge" / "easybuilder-pro-agent"
for p in sorted(kb_root.rglob("*")):
    if p.is_file():
        rel_dir = (Path("knowledge") / "easybuilder-pro-agent" / p.relative_to(kb_root).parent).as_posix()
        datas.append((str(p), rel_dir))

# 4. Default executor config
datas.append((str(ROOT / "executor_config.json"), "."))

# 5. RapidOCR models, YAML config, dictionary & package metadata
datas += collect_data_files("rapidocr_onnxruntime")
for pkg in ("mcp", "fastapi", "uvicorn", "starlette", "pydantic", "rapidocr_onnxruntime"):
    try:
        datas += copy_metadata(pkg)
    except Exception:
        pass

hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "sse_starlette",
    "sse_starlette.sse",
    "anyio._backends._asyncio",
    "win32gui",
    "win32con",
    "win32api",
    "win32process",
    "win32timezone",  # pywintypes imports this while converting GetProcessTimes.
    "win32clipboard",
    "win32event",
    "win32file",
    "win32pipe",
    "win32crypt",
    "uiautomation",
    "comtypes",
    "cv2",
    "onnxruntime",
    "rapidocr_onnxruntime",
    "shapely",
    "pyclipper",
]
hiddenimports += collect_submodules("rapidocr_onnxruntime")
hiddenimports += collect_submodules("mcp", filter=lambda name: not name.startswith("mcp.cli"))
hiddenimports += collect_submodules("core")
hiddenimports += collect_submodules("server")
hiddenimports += collect_submodules("ui")

excludes = [
    "tkinter",
    "matplotlib",
    "scipy",
    "pytest",
    "unittest",
    "capstone",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.Qt3DCore",
    "PySide6.QtMultimedia",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtSql",
    "PySide6.QtTest",
]

# Store shared third-party modules in the portable runtime.
shared_modules = dict.fromkeys((
    "numpy", "PIL", "pydantic", "pydantic_settings", "mcp", "anyio",
    "fastapi", "starlette", "httpx", "httpcore", "uvicorn", "click",
    "jsonschema", "packaging", "shapely",
), "pyc")

a_ui = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    module_collection_mode=shared_modules.copy(),
)

a_mcp = Analysis(
    [str(ROOT / "mcp_cli.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[],
    hiddenimports=["anyio._backends._asyncio"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    module_collection_mode=shared_modules.copy(),
)

# Qt uses the system ICU entry points on Windows. A same-named
# library found on the build machine's PATH can override them.
for analysis in (a_ui, a_mcp):
    analysis.binaries = [
        entry for entry in analysis.binaries
        if not re.fullmatch(r"icu(?:uc|in|dt)\d*\.dll", Path(entry[0]).name, re.IGNORECASE)
    ]
    # The wheel-repair receipt records upstream build paths and has no runtime role.
    analysis.datas = [entry for entry in analysis.datas if Path(entry[0]).name != "DELVEWHEEL"]

MERGE(
    (a_ui, "MaiiStudioUI", "MaiiStudioUI"),
    (a_mcp, "MaiiStudioMCP", "MaiiStudioMCP"),
)

# Keep license texts alongside the runtime, including modules frozen into PYZ.
owners = packages_distributions()
packages = {"PySide6", "PySide6_Essentials", "shiboken6", "pywin32"}
for analysis in (a_ui, a_mcp):
    for module, _, _ in analysis.pure + analysis.binaries:
        packages.update(owners.get(re.split(r"[./\\]", module, 1)[0], ()))
notices = [("licenses/Python/LICENSE.txt", str(Path(sys.base_prefix) / "LICENSE.txt"), "DATA")]
for path in (ROOT / "packaging" / "qt-licenses").glob("*.txt"):
    notices.append(("licenses/Qt/" + path.name, str(path), "DATA"))
for package in sorted(packages):
    dist = distribution(package)
    for entry in dist.files or ():
        if ".." in entry.parts or not entry.parts[0].endswith(".dist-info"):
            continue
        if "licenses" in entry.parts or entry.name.upper().startswith(("LICENSE", "COPYING", "NOTICE")):
            notices.append(("licenses/" + str(entry), str(dist.locate_file(entry)), "DATA"))

pyz_ui = PYZ(a_ui.pure)
exe_ui = EXE(
    pyz_ui,
    a_ui.scripts,
    [],
    exclude_binaries=True,
    name="MaiiStudioUI",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)

pyz_mcp = PYZ(a_mcp.pure)
exe_mcp = EXE(
    pyz_mcp,
    a_mcp.scripts,
    [],
    exclude_binaries=True,
    name="MaiiStudioMCP",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe_ui,
    notices,
    a_ui.binaries,
    a_ui.datas,
    exe_mcp,
    a_mcp.binaries,
    a_mcp.datas,
    strip=False,
    upx=False,
    name="App",
)
