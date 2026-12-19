"""Embed two PNG frames in a new, version-checked EBPro project copy."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import struct
from tempfile import NamedTemporaryFile
from uuid import uuid4

if __package__:
    from .ebpro_assets import LampPng, NativePicture, pair_id
else:
    from ebpro_assets import LampPng, NativePicture, pair_id


# EasyBuilder Pro V6.10.02.421s. The editor ships the codec for the
# ordinary project envelope. Accept its exact build before reading codec data.
_EDITOR_SHA256 = "59fb29d8a4aa96a3f2dad7e59301e6ee7197c6d43ab1bf79c0f135bc1eaf8f86"
_CODEC_OFFSET = 0x227386C
_ENVELOPE = bytes.fromhex("ec010000fffeff0b") + "6.10.02.421".encode("utf-16le") + struct.pack("<I", 493)
_MAX_PROJECT_BYTES = 128 * 1024 * 1024
_FRAME_COUNT_OFFSET = 0x146
_IMAGE_TABLE_PREFIX = bytes.fromhex("030208000100010101000000000001006400d00701000000")
_GROUP_TABLE_PREFIX = bytes.fromhex("040000000000")
_GROUP_CLASS = b"\x01\0\x01\0\x23\0class PicGroup<class BitmapPicture>"
_BITMAP_CLASS = b"\x01\0\x01\0\x13\0class BitmapPicture"
_FRAME_PREFIX = b"\x02\x04\x01\0\x01\0"
_GROUP_PREFIX = b"\x01\x04\x01\0"
_PNG_OPTIONS = struct.pack("<III", 0, 0, 0xFFFFFF)
_CLIP_HEADER = bytes.fromhex("ffff7d76cc020100ffff440107000a00ed01000062000800")
_CLIP_PICTURE_SECTION = bytes.fromhex("04000000000001000000")
_FOOTER = b"$FORWARD_MAPPING_COMPILED$" + bytes.fromhex("00000000000000001e000000000054")


@dataclass(frozen=True)
class _Tables:
    image_end: int
    group_count_offset: int
    group_end: int
    images: dict[bytes, bytes]
    groups: dict[bytes, tuple[bytes, ...]]


@dataclass(frozen=True)
class EmbeddedLampAsset:
    asset_id: str
    project: Path
    picture: NativePicture
    width: int
    height: int

    def public(self) -> dict:
        return {"asset_id": self.asset_id, "project_file": str(self.project),
                "width": self.width, "height": self.height, "states": 2}


def _codec_key(editor: Path) -> bytes:
    data = editor.read_bytes()
    if hashlib.sha256(data).hexdigest() != _EDITOR_SHA256:
        raise ValueError("离线写入目前仅验证 EasyBuilder Pro V6.10.02.421s 的指定构建。")
    return data[_CODEC_OFFSET:_CODEC_OFFSET + 16]


def _cipher(data: bytes, key: bytes, *, encrypt: bool) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    cipher = Cipher(algorithms.AES(key), modes.ECB())
    context = cipher.encryptor() if encrypt else cipher.decryptor()
    return context.update(data) + context.finalize()


def _unpack_project(project: bytes, key: bytes) -> bytes:
    end = len(_ENVELOPE)
    if not project.startswith(_ENVELOPE) or len(project) < end + 20:
        raise ValueError("不支持此 .emtp 文件版本或封装。")
    size, = struct.unpack_from("<I", project, end)
    if size != len(project) - end - 4 or size % 16:
        raise ValueError(".emtp 封装长度无效。")
    data = _cipher(project[end + 4:], key, encrypt=False)
    footer = data.rfind(_FOOTER)
    logical_end = footer + len(_FOOTER)
    if footer < 0 or len(data) - logical_end > 15 or any(data[logical_end:]):
        raise ValueError(".emtp 末尾结构未通过校验。")
    return data[:logical_end]


def _pack_project(data: bytes, key: bytes) -> bytes:
    payload = _cipher(data + bytes(-len(data) % 16), key, encrypt=True)
    return _ENVELOPE + struct.pack("<I", len(payload)) + payload


def _tables(data: bytes) -> _Tables:
    def expect(offset: int, prefix: bytes) -> int:
        if not data.startswith(prefix, offset):
            raise ValueError(f"不支持的 .emtp 图片记录，偏移 0x{offset:X}。")
        return offset + len(prefix)

    count_pos = _FRAME_COUNT_OFFSET
    expect(count_pos - len(_IMAGE_TABLE_PREFIX), _IMAGE_TABLE_PREFIX)
    frame_count, = struct.unpack_from("<I", data, count_pos)
    if not 0 <= frame_count <= 100_000:
        raise ValueError(".emtp 图像表记录数无效。")
    cursor = count_pos + 4
    images = {}
    for _ in range(frame_count):
        cursor = expect(cursor, b"\xff")
        reference = data[cursor:cursor + 16]
        length, = struct.unpack_from("<I", data, cursor + 16)
        start = cursor + 20
        cursor = start + length
        if (cursor > len(data) or length == 0 or reference in images
                or not data.startswith((b"BM", b"\x89PNG\r\n\x1a\n", b"\xff\xd8", b"GIF8"), start)):
            raise ValueError(".emtp 图像表中的长度、引用或图片类型无效。")
        images[reference] = data[start:cursor]

    image_end = cursor
    count_pos = expect(cursor, _GROUP_TABLE_PREFIX)
    group_count, = struct.unpack_from("<I", data, count_pos)
    if not 1 <= group_count <= 1000:
        raise ValueError(".emtp 图片组记录数无效。")
    cursor = expect(count_pos + 4, _GROUP_CLASS)
    groups = {}
    first_frame = True
    for index in range(group_count):
        cursor = expect(cursor, _GROUP_PREFIX if index else _GROUP_PREFIX[:2])
        name_length, = struct.unpack_from("<H", data, cursor)
        cursor += 2 + name_length
        frame_count, = struct.unpack_from("<I", data, cursor)
        cursor += 4
        if frame_count > 256:
            raise ValueError(".emtp 图片组状态数无效。")
        frames = []
        for _ in range(frame_count):
            prefix = _BITMAP_CLASS + _FRAME_PREFIX[:4] if first_frame else _FRAME_PREFIX
            cursor = expect(cursor, prefix)
            frames.append(data[cursor:cursor + 16])
            cursor += 28
            first_frame = False
        reference = data[cursor:cursor + 16]
        if not any(reference) or reference in groups:
            raise ValueError(".emtp 图片组引用无效或重复。")
        groups[reference] = tuple(frames)
        cursor += 16

    expect(cursor, b"\x00\x00\x03\x00")
    if first_frame:
        raise ValueError(".emtp 图片组缺少已验证的位图类声明。")
    return _Tables(image_end, count_pos, cursor, images, groups)


def _native_picture(group_id: bytes, frame_ids: tuple[bytes, bytes]) -> NativePicture:
    # Clipboard and project store the same identifiers, with independent
    # class declarations at the start of each archive.
    prefix = _CLIP_PICTURE_SECTION + _GROUP_CLASS + struct.pack("<HHI", 0x401, 0, 2)
    block = (prefix + _BITMAP_CLASS + _FRAME_PREFIX[:4] + frame_ids[0] + _PNG_OPTIONS
             + _FRAME_PREFIX + frame_ids[1] + _PNG_OPTIONS + group_id)
    return NativePicture(group_id, _CLIP_HEADER, block)


def embed_lamp_asset(source: Path, output: Path, editor: Path,
                     off: LampPng, on: LampPng, asset_id: str) -> EmbeddedLampAsset:
    """Create a new .emtp from a saved project and verify both frames by readback."""
    if source.suffix.casefold() != ".emtp" or output.suffix.casefold() != ".emtp":
        raise ValueError("离线写入只支持 .emtp 工程副本。")
    if output.exists():
        raise FileExistsError(f"输出工程已存在：{output.name}")
    pair_id(off, on)
    key = _codec_key(editor)
    with source.open("rb") as stream:
        raw = stream.read(_MAX_PROJECT_BYTES + 1)
    if len(raw) > _MAX_PROJECT_BYTES:
        raise ValueError(".emtp 源文件超过 128 MiB。")
    original = _unpack_project(raw, key)
    tables = _tables(original)
    if len(tables.groups) == 1000:
        raise ValueError(".emtp 图片组已达 1000 个。")
    if list(tables.images) != sorted(tables.images):
        raise ValueError(".emtp 图像表的排序与已验证的工程版本不符。")

    group_id = uuid4().bytes
    frame_ids = (uuid4().bytes, uuid4().bytes)
    images = {**tables.images, frame_ids[0]: off.data, frame_ids[1]: on.data}
    new_images = b"".join(b"\xff" + ident + struct.pack("<I", len(content)) + content
                          for ident, content in sorted(images.items()))
    name = asset_id.encode("ascii")
    new_group = (_GROUP_PREFIX + struct.pack("<H", len(name)) + name + struct.pack("<I", 2)
                 + b"".join(_FRAME_PREFIX + ident + _PNG_OPTIONS for ident in frame_ids) + group_id)
    patched = bytearray(original)
    struct.pack_into("<I", patched, _FRAME_COUNT_OFFSET, len(tables.images) + 2)
    struct.pack_into("<I", patched, tables.group_count_offset, len(tables.groups) + 1)
    patched[tables.group_end:tables.group_end] = new_group
    patched[_FRAME_COUNT_OFFSET + 4:tables.image_end] = new_images

    package = _pack_project(patched, key)
    recovered = _tables(_unpack_project(package, key))
    if (recovered.groups != {**tables.groups, group_id: frame_ids}
            or recovered.images != images):
        raise ValueError("重新读取工程时，两态素材或原来的图片未能通过校验。")

    # Publish a complete new file. A second caller cannot overwrite it.
    staging = None
    try:
        with NamedTemporaryFile(dir=output.parent, prefix=".emtp-", delete=False) as file:
            staging = Path(file.name)
            file.write(package)
        if os.name == "nt":
            staging.rename(output)
        else:
            os.link(staging, output)
    finally:
        if staging is not None:
            staging.unlink(missing_ok=True)
    return EmbeddedLampAsset(asset_id, output.resolve(), _native_picture(group_id, frame_ids), off.width, off.height)
