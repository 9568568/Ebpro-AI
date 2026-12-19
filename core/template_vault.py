"""Authenticated, read-only bundle of the calibrated control resources."""
from __future__ import annotations

import argparse
from functools import lru_cache
from io import BytesIO
import os
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

if __package__:
    from .runtime_paths import bundle_root, templates_dir
else:
    from runtime_paths import bundle_root, templates_dir


_MAGIC = b"MaiiTV\x01"
_KEY = bytes.fromhex("a36491358e0ce70947d8b590bb9e70148261d3abe277bd12a4ff3d4d24ccf1d1")
_EXTENSIONS = {".bin", ".json"}


def _name(value: str | Path) -> str:
    raw = str(value).replace("\\", "/")
    parts = raw.split("/")
    if (PureWindowsPath(raw).drive or any(p in ("", ".", "..") or ":" in p for p in parts)
            or len(parts) > 2 or (len(parts) == 2 and parts[0] != "variants")
            or Path(parts[-1]).suffix.lower() not in _EXTENSIONS):
        raise ValueError("模板资源名称无效。")
    return raw


def _disk_files(root: Path) -> list[str]:
    entries = []
    for folder in (root, root / "variants"):
        if not folder.is_dir():
            continue
        if not folder.resolve().is_relative_to(root):
            raise ValueError("模板目录超出允许范围。")
        for path in folder.iterdir():
            if path.suffix.lower() in _EXTENSIONS and path.is_file():
                if not path.resolve().is_relative_to(root):
                    raise ValueError("模板文件超出允许范围。")
                entries.append(_name(path.relative_to(root)))
    return sorted(entries)


def pack_templates_vault(source_dir: Path, output_path: Path) -> dict:
    root = Path(source_dir).resolve()
    names = _disk_files(root)
    if not names:
        raise ValueError("未找到可打包的模板。")
    output = Path(output_path)
    destination = output.resolve()
    if destination.is_relative_to(root) and destination.relative_to(root).as_posix() in names:
        raise ValueError("归档目标不能覆盖源模板。")
    contents = BytesIO()
    with ZipFile(contents, "w", compression=ZIP_DEFLATED) as archive:
        for name in names:
            archive.writestr(name, (root / name).read_bytes())
    nonce = os.urandom(12)
    ciphertext = AESGCM(_KEY).encrypt(nonce, contents.getvalue(), _MAGIC)
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, delete=False) as temp:
        path = Path(temp.name)
    try:
        path.write_bytes(_MAGIC + nonce + ciphertext)
        path.replace(output)
    finally:
        path.unlink(missing_ok=True)
    return {"file_count": len(names), "output_path": str(output)}


def _source(root: Path | None) -> tuple[Path | None, Path, str]:
    default = templates_dir().resolve()
    source = Path(root).resolve() if root is not None else default
    if source in (default, default / "variants"):
        path = bundle_root() / "templates.vault"
        if path.is_file():
            return path, source, "" if source == default else "variants/"
    return None, source, ""


def vault_available(root: Path | None = None) -> bool:
    return _source(root)[0] is not None


@lru_cache(maxsize=2)
def _unpack(path: Path, size: int, mtime_ns: int, ctime_ns: int) -> dict[str, bytes]:
    encoded = path.read_bytes()
    start = len(_MAGIC)
    try:
        if not encoded.startswith(_MAGIC) or len(encoded) < start + 12 + 16:
            raise ValueError()
        plain = AESGCM(_KEY).decrypt(encoded[start:start+12], encoded[start+12:], _MAGIC)
        with ZipFile(BytesIO(plain)) as archive:
            files: dict[str, bytes] = {}
            for member in archive.infolist():
                name = _name(member.filename)
                if name in files:
                    raise ValueError()
                files[name] = archive.read(member)
            return files
    except (InvalidTag, BadZipFile, ValueError) as exc:
        raise ValueError("模板资源校验失败，请重新获取安装包。") from exc


def _files(path: Path) -> dict[str, bytes]:
    info = path.stat()
    return _unpack(path, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def read_template_bytes(rel_path: str | Path, root: Path | None = None) -> bytes:
    name = _name(rel_path)
    vault, source, prefix = _source(root)
    if vault is not None:
        try:
            return _files(vault)[prefix + name]
        except KeyError:
            raise FileNotFoundError(name) from None
    path = (source / name).resolve()
    if not path.is_relative_to(source):
        raise ValueError("模板文件超出允许范围。")
    return path.read_bytes()


def read_template_text(rel_path: str | Path, root: Path | None = None) -> str:
    return read_template_bytes(rel_path, root).decode("utf-8-sig")


def list_template_files(suffix: str | None = None, root: Path | None = None) -> list[str]:
    vault, source, prefix = _source(root)
    names = ([name[len(prefix):] for name in _files(vault) if name.startswith(prefix)]
             if vault is not None else _disk_files(source))
    return sorted(name for name in names if suffix is None or name.endswith(suffix))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="打包控件模板。")
    parser.add_argument("source_dir", type=Path)
    parser.add_argument("output_path", type=Path)
    args = parser.parse_args()
    print(pack_templates_vault(args.source_dir, args.output_path)["file_count"])
