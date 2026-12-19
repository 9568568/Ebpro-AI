"""Build and inspect a self-contained portable ZIP."""
from __future__ import annotations

from pathlib import Path
import re
import sys
from zipfile import ZIP_DEFLATED, ZipFile


BUILD_PATHS = (Path(__file__).resolve().parents[1].as_posix(), Path.home().as_posix())
WINDOWS_BUILD_PATHS = [path for path in BUILD_PATHS if re.match(r"^[A-Za-z]:/", path)]
DEVELOPMENT_ROOTS = [rb"[A-Za-z]:[\\\\/]+codex"]
DEVELOPMENT_ROOTS.extend(
    rb"[\\\\/]+".join(re.escape(part.encode("utf-8")) for part in path.rstrip("/").split("/"))
    for path in WINDOWS_BUILD_PATHS
)
DEVELOPMENT_PATH = re.compile(rb"(?:" + b"|".join(DEVELOPMENT_ROOTS) + rb")(?:[\\\\/]|\\b)", re.IGNORECASE)
USER_PROFILE_PATH = re.compile(rb"[A-Za-z]:[\\/]+users[\\/]+", re.IGNORECASE)
# PyInstaller includes the default trust store used by its HTTP client.
CA_BUNDLE = ("app", "_internal", "certifi", "cacert.pem")
KEY_HEADER = re.compile(rb"-----BEGIN (?:[A-Z0-9]+ )*(?:PRIVATE|PUBLIC) KEY-----")
BINARY_SUFFIXES = {".dll", ".exe", ".pyd", ".pyc"}
PATH_OVERLAP = max([16, *(len(path.encode("utf-8")) for path in WINDOWS_BUILD_PATHS)]) * 2 + 64


def check_portable_archive(path: Path) -> None:
    with ZipFile(path) as archive:
        for item in archive.infolist():
            name = item.filename.replace("\\", "/")
            normalized = name.casefold().rstrip("/")
            parts = tuple(normalized.split("/"))
            bundled_trust_store = parts[1:] == CA_BUNDLE or parts == CA_BUNDLE
            key_file = normalized.endswith((".key", ".ppk", ".pub", ".pfx", ".p12")) or (
                normalized.endswith(".pem") and not bundled_trust_store
            )
            if ("/mcp/本机配置/" in f"/{normalized}/"
                    or {".local", "superebpro-mcp-main"}.intersection(normalized.split("/"))
                    or normalized.endswith((".emtp", ".cmtp", ".mtp", ".ecmp", ".cxob", ".exob", ".pdb"))
                    or key_file
                    or Path(normalized).name == "api_key.txt"):
                raise ValueError(f"发行包含有本机配置：{name}")
            encoded_name = name.encode("utf-8")
            if DEVELOPMENT_PATH.search(encoded_name) or USER_PROFILE_PATH.search(encoded_name):
                raise ValueError(f"发行包文件名含有开发路径：{name}")
            if item.is_dir():
                continue
            scan_profile_examples = Path(name).suffix.casefold() not in BINARY_SUFFIXES
            with archive.open(item) as member:
                tail = b""
                while chunk := member.read(1024 * 1024):
                    # NUL removal also covers UTF-16/32 configuration and mixed-case JSON path escapes.
                    data = tail + chunk.replace(b"\x00", b"")
                    if DEVELOPMENT_PATH.search(data) or (scan_profile_examples and USER_PROFILE_PATH.search(data)):
                        raise ValueError(f"发行包文件含有开发路径：{name}")
                    if (scan_profile_examples or bundled_trust_store) and KEY_HEADER.search(data):
                        raise ValueError(f"发行包文件含有密钥：{name}")
                    tail = data[-PATH_OVERLAP:]


def build_archive(release: Path, destination: Path) -> Path:
    bundle = release.name
    target = destination / f"{bundle}.zip"
    with ZipFile(target, "x", ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(release.rglob("*")):
            if path.is_symlink() or getattr(path, 'is_junction', lambda: False)():
                raise ValueError("发行目录含有链接。")
            name = f"{bundle}/{path.relative_to(release).as_posix()}"
            if path.is_dir():
                if not any(path.iterdir()):
                    archive.write(path, name + "/")
            else:
                archive.write(path, name)
    try:
        check_portable_archive(target)
    except (ValueError, OSError):
        target.unlink()
        raise
    return target


if __name__ == "__main__":
    build_archive(Path(sys.argv[1]), Path(sys.argv[2]))
