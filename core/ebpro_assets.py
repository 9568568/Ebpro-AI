"""Validated PNG inputs and session-scoped EBPro picture references."""
from __future__ import annotations
from dataclasses import dataclass
import hashlib
from pathlib import Path
import struct


def pixel_digest(image):
    """Canonical straight RGBA8, dimensions included; independent of PNG encoding."""
    from PySide6.QtGui import QImage

    if image.isNull():
        raise ValueError("图片无法完整解码。")
    rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
    digest = hashlib.sha256(b"RGBA8\0" + struct.pack(">II", rgba.width(), rgba.height()))
    pixels = rgba.constBits()
    stride, row_bytes = rgba.bytesPerLine(), rgba.width() * 4
    if stride == row_bytes:
        digest.update(pixels)
    else:
        for y in range(rgba.height()):
            digest.update(pixels[y * stride:y * stride + row_bytes])
    return digest.hexdigest()


def clipboard_digest(formats):
    digest = hashlib.sha256(b"formats-v1\0")
    for name, data in sorted(formats, key=lambda row: row[0]):
        encoded = name.encode("utf-8")
        digest.update(struct.pack(">IQ", len(encoded), len(data)))
        digest.update(encoded)
        digest.update(data)
    return digest.hexdigest()


@dataclass(frozen=True)
class LampPng:
    data: bytes
    width: int
    height: int
    sha256: str
    content_sha256: str


def read_png(inbox: Path, name: str) -> LampPng:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("图片路径必须是非空字符串。")
    root = inbox.resolve()
    try:
        path = (root / name).resolve(strict=True)
    except OSError as exc:
        raise ValueError(f"找不到 PNG：{name}。") from exc
    if not path.is_relative_to(root) or path.suffix.casefold() != ".png" or not path.is_file():
        raise ValueError("只能读取素材目录内的 PNG 文件。")
    with path.open("rb") as source:
        data = source.read(16 * 1024 * 1024 + 1)
    if len(data) > 16 * 1024 * 1024 or len(data) < 33 or data[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
        raise ValueError("PNG 文件头无效或文件超过 16 MiB。")
    width, height = struct.unpack_from(">2I", data, 16)
    if not (1 <= width <= 4096 and 1 <= height <= 4096):
        raise ValueError("PNG 宽高必须在 1–4096 像素内。")
    from PySide6.QtGui import QImage

    image = QImage.fromData(data, "PNG")
    if image.isNull() or (image.width(), image.height()) != (width, height):
        raise ValueError("PNG 无法完整解码。")
    return LampPng(data, width, height, hashlib.sha256(data).hexdigest(), pixel_digest(image))


@dataclass(frozen=True)
class PictureAsset:
    asset_id: str
    scope: tuple
    picture: NativePicture
    width: int
    height: int
    states: int = 2

    def public(self):
        return {"asset_id": self.asset_id, "width": self.width,
                "height": self.height, "states": self.states}


def pair_id(off: LampPng, on: LampPng):
    if (off.width, off.height) != (on.width, on.height):
        raise ValueError("灭灯和亮灯 PNG 必须同宽同高。")
    return "bitlamp_" + hashlib.sha256(bytes.fromhex(off.content_sha256 + on.content_sha256)).hexdigest()[:24]


@dataclass(frozen=True)
class NativePicture:
    reference: bytes
    header: bytes
    picture_block: bytes

    @classmethod
    def capture(cls, baseline: bytes, observed: bytes):
        """Validate the measured two-state embedded project-picture layout."""
        group_start, old_group_end, new_group_end = 0x28, 0x32, 0xCE
        shift = new_group_end - old_group_end
        offset = 0x224
        if len(baseline) != 981 or len(observed) != len(baseline) + shift:
            raise ValueError(f"两态工程图片格式不符合实测布局（{len(baseline)} → {len(observed)} 字节）。")
        block = observed[group_start:new_group_end]
        reference = observed[offset + shift:offset + shift + 16]
        if (b"class PicGroup<class BitmapPicture>" not in block or
                b"class BitmapPicture" not in block or
                not any(reference) or block.count(reference) != 1 or
                reference == baseline[offset:offset + 16]):
            raise ValueError("未能将新的位图引用与原厂图片组记录对应。")
        if (observed[0x18:group_start] != baseline[0x18:group_start] or
                observed[new_group_end:offset + shift] != baseline[old_group_end:offset] or
                observed[offset + shift + 16:] != baseline[offset + 16:]):
            raise ValueError("导入素材后控件校验失败。")
        return cls(reference, observed[:0x18], block)

    def attach(self, patched: bytes):
        # Geometry is patched in the original schema before inserting the
        # native group. The first rectangle stays at 0x18.
        return self.header + patched[0x18:0x28] + self.picture_block + patched[0x32:]
