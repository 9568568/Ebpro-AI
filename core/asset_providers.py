"""Built-in and local asset packs with persistent indexes."""
from __future__ import annotations

from collections import defaultdict
from abc import ABC, abstractmethod
from bisect import bisect_right
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
import hashlib
import json
from os import scandir
from pathlib import Path
import re
from stat import FILE_ATTRIBUTE_REPARSE_POINT
import struct
from tempfile import TemporaryDirectory
from uuid import uuid4

from .ebpro_assets import pixel_digest


PACK_ID = re.compile(r"[a-z][a-z0-9_-]{0,79}")
_RESERVED = {"builtin", "favorites", "recent"}
_HASH = re.compile(r"[0-9a-f]{64}")
_PNG_LIMIT = 16 * 1024 * 1024
_INITIAL_BOUNDARIES = (-20319, -20284, -19776, -19219, -18711, -18527, -18240, -17923,
                       -17418, -16475, -16213, -15641, -15166, -14923, -14915, -14631,
                       -14150, -14091, -13319, -12839, -12557, -11848, -11056)
_INITIALS = "abcdefghjklmnopqrstwxyz"


@lru_cache(maxsize=8192)
def _pinyin_initials(value):
    # GB2312 level-one simplified characters are ordered by pronunciation.
    result = []
    for ch in value:
        if ch.isascii() and ch.isalnum():
            result.append(ch.lower())
        elif "\u4e00" <= ch <= "\u9fff":
            code = ch.encode("gb2312", errors="ignore")
            if len(code) == 2 and code[0] < 0xD8:
                number = int.from_bytes(code, "big") - 65536
                index = bisect_right(_INITIAL_BOUNDARIES, number) - 1
                if index >= 0:
                    result.append(_INITIALS[index])
    return "".join(result)


def search_text(item):
    words = (item["id"], item["name"], item["badge"], *item["tags"])
    return " ".join((*words, *map(_pinyin_initials, words))).casefold()


def read_json(path):
    try:
        if path.stat().st_size <= 32 * 1024 * 1024:
            return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        pass
    return None


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_name(f".{path.name}-{uuid4().hex}.tmp")
    try:
        draft.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        draft.replace(path)
    finally:
        draft.unlink(missing_ok=True)


def _under(root, path):
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError):
        return False


def _name(value):
    if not isinstance(value, str) or not value.strip().isprintable() or len(value.strip()) > 100:
        raise ValueError("素材包名称须为 1–100 个可显示字符。")
    return value.strip()


def _png_fields(data):
    if not 33 <= len(data) <= _PNG_LIMIT or data[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
        raise ValueError("素材 PNG 文件格式无效或体积过大。")
    width, height = struct.unpack_from(">2I", data, 16)
    if not (1 <= width <= 4096 and 1 <= height <= 4096):
        raise ValueError("素材 PNG 宽高须为 1–4096 像素。")
    from PySide6.QtGui import QImage
    image = QImage.fromData(data, "PNG")
    return {"width": width, "height": height, "sha256": hashlib.sha256(data).hexdigest(),
            "content_sha256": pixel_digest(image)}


def _legacy_picture_id(path, file_hash):
    return "png-" + hashlib.sha256(f"{path}|{file_hash}".encode("utf-8")).hexdigest()[:24]


def _png_index(path):
    with path.open("rb") as stream:
        return _png_fields(stream.read(_PNG_LIMIT + 1))


@dataclass(frozen=True)
class Pack:
    pack_id: str
    name: str
    version: str = "1"
    source: str = "local"
    sha256: str | None = None
    preview_png: str | None = None

    def public(self):
        return asdict(self)


def _pack(document):
    if not isinstance(document, dict):
        raise ValueError("素材包信息无效。")
    ident = document.get("pack_id")
    if not isinstance(ident, str) or not PACK_ID.fullmatch(ident) or ident in _RESERVED:
        raise ValueError("素材包编号无效。")
    digest = document.get("sha256")
    if isinstance(digest, str):
        digest = digest.lower()
    if digest is not None and (not isinstance(digest, str) or not _HASH.fullmatch(digest)):
        raise ValueError("素材包校验信息无效。")
    preview = document.get("preview_png")
    if preview is not None and (not isinstance(preview, str) or len(preview) > 2048):
        raise ValueError("素材包资源地址无效。")
    version = document.get("version", "1")
    if not isinstance(version, str) or not version or len(version) > 100 or not version.isprintable():
        raise ValueError("素材包版本无效。")
    return Pack(ident, _name(document.get("name")), version, sha256=digest, preview_png=preview)


class AssetProvider(ABC):
    @abstractmethod
    def catalog(self, theme):
        """Return (items, packs) for a theme."""


class BuiltinProvider(AssetProvider):
    def __init__(self, presets):
        self._presets = presets

    def catalog(self, theme):
        items = self._presets(theme)
        for item in items:
            item["pack_id"] = "builtin"
        return items, [Pack("builtin", "内置精选", source="builtin")]


class LocalPackProvider(AssetProvider):
    def __init__(self, inbox):
        self.inbox = Path(inbox).resolve()
        self.root = self.inbox / "_library"
        self.packs_root = self.root / "packs"
        self.index = self.root / ".index_cache.json"
        self.identity_path = self.index.with_name(".picture_ids.json")

    def identity_records(self):
        if not _under(self.inbox, self.identity_path):
            raise ValueError("素材索引路径无效。")
        state = read_json(self.identity_path)
        if not isinstance(state, dict):
            return {}
        files = state.get("files", {})
        aliases = state.get("aliases", {})
        if not isinstance(files, dict) or not isinstance(aliases, dict):
            return {}
        return {"files": {p: row for p, row in files.items() if isinstance(row, dict)
                          and isinstance(row.get("id"), str) and isinstance(row.get("sha256"), str)},
                "aliases": {a: i for a, i in aliases.items() if isinstance(i, str)}}

    def _identify_pictures(self, items, previous):
        state = self.identity_records()
        files = dict(state.get("files", {}))
        aliases = dict(state.get("aliases", {}))
        pictures = {item["preview_png"]: item for item in items
                    if "preview_revision" in item}
        # Upgrade old indexes using the original path AND exact file hash.
        for path, cache in previous.items():
            old = cache.get("value") if isinstance(cache, dict) else None
            if path not in files and path.lower().endswith(".png") and isinstance(old, dict) and isinstance(old.get("sha256"), str):
                files[path] = {"id": _legacy_picture_id(path, old["sha256"]), "sha256": old["sha256"]}
        removed = defaultdict(list)
        added = defaultdict(list)
        for path in files.keys() - pictures.keys():
            row = files[path]
            key = ("pixels", row["content_sha256"]) if row.get("content_sha256") else ("file", row["sha256"])
            removed[key].append(path)
        for path in pictures.keys() - files.keys():
            added["pixels", pictures[path]["content_sha256"]].append(path)
            added["file", pictures[path]["file_sha256"]].append(path)
        updated = {}
        for path, item in pictures.items():
            file_hash = item.pop("file_sha256")
            prior = files.get(path)
            if prior is None:
                # Raw file evidence supports pre-upgrade indexes; prefer the pixel identity
                # once available, including losslessly re-encoded pictures.
                keys = (("pixels", item["content_sha256"]), ("file", file_hash))
                candidates = [old for key in keys for old in removed.get(key, ())]
                if len(candidates) == 1 and all(len(added[key]) == 1 for key in keys if removed.get(key)):
                    prior = files[candidates[0]]
            old_id = prior["id"] if prior else None
            # IDs of pre-upgrade entries are kept as aliases for stored links.
            ident = old_id if old_id and old_id.startswith("image-") else "image-" + uuid4().hex
            if old_id and old_id != ident:
                aliases[old_id] = ident
            aliases[_legacy_picture_id(path, file_hash)] = ident
            updated[path] = {"id": ident, "sha256": file_hash, "content_sha256": item["content_sha256"]}
            item["id"] = ident
        active = {item["id"] for item in updated.values()}
        updated_state = {"files": updated, "aliases": {a: i for a, i in aliases.items() if i in active}}
        if (state or pictures) and updated_state != state:
            write_json(self.identity_path, updated_state)

    def _files(self, directory, suffix, *, recursive=False, external=False):
        if not external and not _under(self.inbox, directory):
            return
        pending = [directory]
        while pending:
            try:
                with scandir(pending.pop()) as stream:
                    entries = sorted(stream, key=lambda entry: entry.name)
            except OSError:
                continue
            for entry in entries:
                path = Path(entry.path)
                is_dir = recursive and entry.is_dir(follow_symlinks=False)
                if not is_dir and path.suffix.casefold() != suffix:
                    continue
                try:
                    metadata = entry.stat(follow_symlinks=False)
                    is_reparse = getattr(metadata, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT
                    if is_reparse or entry.is_symlink():
                        continue
                    if is_dir:
                        pending.append(path)
                    elif entry.is_file(follow_symlinks=False):
                        yield path, metadata
                except OSError:
                    continue

    def catalog(self, theme):
        if not _under(self.inbox, self.index):
            return [], []
        previous = read_json(self.index)
        if not isinstance(previous, dict):
            previous = {}
        current = {}

        def indexed(path, reader, metadata=None):
            metadata = metadata or path.stat()
            relative = path.relative_to(self.inbox).as_posix()
            stamp = [metadata.st_mtime_ns, metadata.st_size]
            hit = previous.get(relative)
            entry = hit if isinstance(hit, dict) and hit.get("stamp") == stamp else None
            if (entry and reader is _png_index and isinstance(entry.get("value"), dict)
                    and "content_sha256" not in entry["value"]):
                entry = None
            if entry is None:
                try:
                    value = reader(path)
                except (OSError, ValueError):
                    value = None
                entry = {"stamp": stamp, "value": value}
            current[relative] = entry
            return relative, entry.get("value"), stamp

        def pictures(directory, pack_id, recursive=False):
            for path, metadata in self._files(directory, ".png", recursive=recursive):
                if path.name.startswith("."):
                    continue
                try:
                    relative, png, stamp = indexed(path, _png_index, metadata)
                    if not isinstance(png, dict):
                        continue
                    ident = _legacy_picture_id(relative, png["sha256"])
                    tags = list(path.relative_to(directory).parts[:-1])
                    widget = dict(type="picture", x=0, y=0, width=png["width"], height=png["height"],
                                  blob_properties={}, skins={"off_png": relative, "on_png": relative})
                    yield dict(id=ident, name=path.stem, category="我的收藏" if not recursive else "工业设备",
                               tags=["PNG", "图片", *tags], widgets=[widget], width=png["width"],
                               height=png["height"], badge="picture", pack_id=pack_id, preview_png=relative,
                               content_sha256=png["content_sha256"], file_sha256=png["sha256"], preview_revision=stamp)
                except (OSError, ValueError, TypeError, KeyError):
                    continue

        def saved(directory, pack_id, recursive=False):
            for path, metadata in self._files(directory, ".json", recursive=recursive):
                if path.stem in {"pack", *_RESERVED} or not PACK_ID.fullmatch(path.stem):
                    continue
                try:
                    relative, item, stamp = indexed(path, read_json, metadata)
                    if isinstance(item, dict) and item.get("id") == path.stem:
                        ident = item["id"] if pack_id == "favorites" else (
                            "saved-" + hashlib.sha256(relative.encode("utf-8")).hexdigest()[:24])
                        token = hashlib.sha256(f"{relative}|{stamp}".encode()).hexdigest()[:16]
                        yield {**item, "id": ident, "pack_id": pack_id, "_saved": token}
                except OSError:
                    continue

        items, packs = [], []
        items.extend(pictures(self.root, "favorites"))
        items.extend(saved(self.root, "favorites"))
        packs.append(Pack("favorites", "我的收藏"))
        if _under(self.inbox, self.packs_root):
            for directory in sorted(self.packs_root.iterdir()) if self.packs_root.is_dir() else ():
                manifest = directory / "pack.json"
                if (directory.is_symlink() or not manifest.is_file()
                        or not _under(self.packs_root, manifest)):
                    continue
                try:
                    _, data, _ = indexed(manifest, read_json)
                    pack = _pack(data)
                    if pack.pack_id != directory.name:
                        continue
                except (OSError, ValueError):
                    continue
                pack_items = list(pictures(directory, pack.pack_id, recursive=True))
                pack_items.extend(saved(directory, pack.pack_id, recursive=True))
                preview = next((item["preview_png"] for item in pack_items if "preview_png" in item), None)
                packs.append(replace(pack, preview_png=preview))
                items.extend(pack_items)
        self._identify_pictures(items, previous)
        if current != previous:
            write_json(self.index, current)
        return items, packs

    def import_local_folder(self, folder_path, pack_name=None):
        source = Path(folder_path).resolve()
        if not source.is_dir():
            raise ValueError("所选素材目录不存在。")
        if not _under(self.inbox, self.packs_root):
            raise ValueError("素材包目录无效。")
        name = _name(source.name if pack_name is None else pack_name)
        paths = list(self._files(source, ".png", recursive=True, external=True))
        self.packs_root.mkdir(parents=True, exist_ok=True)
        ident = f"local-{uuid4().hex}"
        digest = hashlib.sha256()
        indexed_files = {}
        with TemporaryDirectory(dir=self.packs_root) as scratch:
            assets = Path(scratch) / ident
            for path, _ in paths:
                try:
                    with path.open("rb") as stream:
                        data = stream.read(_PNG_LIMIT + 1)
                    fields = _png_fields(data)
                except (OSError, ValueError):
                    continue
                relative = path.relative_to(source)
                target = assets / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                stamp = target.stat()
                indexed_files[relative] = {"stamp": [stamp.st_mtime_ns, stamp.st_size], "value": fields}
                digest.update(relative.as_posix().encode("utf-8") + b"\x00" + bytes.fromhex(fields["sha256"]))
            if not indexed_files:
                raise ValueError("所选目录没有可导入的 PNG 素材。")
            pack = Pack(ident, name, sha256=digest.hexdigest())
            write_json(assets / "pack.json", pack.public())
            assets.rename(self.packs_root / ident)
        if _under(self.inbox, self.index):
            previous = read_json(self.index)
            if not isinstance(previous, dict):
                previous = {}
            prefix = (self.packs_root / ident).relative_to(self.inbox).as_posix()
            previous.update({f"{prefix}/{relative.as_posix()}": fields
                             for relative, fields in indexed_files.items()})
            try:
                write_json(self.index, previous)
            except OSError:
                pass  # The imported pack remains usable with a fresh index.
        return {**pack.public(), "item_count": len(indexed_files)}
