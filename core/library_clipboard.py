"""Consistent clipboard snapshots and validated workspace image imports."""
import struct

from PySide6.QtCore import QByteArray, QBuffer, QIODevice
from PySide6.QtGui import QImage, QImageReader

from .clipboard_sniffer import windows_clipboard, opened_clipboard


def snapshot():
    cb = windows_clipboard()
    formats = []
    with opened_clipboard(cb):
        ident = 0
        while ident := cb.EnumClipboardFormats(ident):
            if ident >= 0xC000:
                formats.append((ident, cb.GetClipboardFormatName(ident)))
        native = any(name == "EBClipboardObject" for _, name in formats)
        if native:
            records = []
            for ident, name in formats:
                data = cb.GetClipboardData(ident)
                if not isinstance(data, (bytes, bytearray, memoryview)):
                    raise ValueError("部分控件数据无法读取，请重新复制后再试。")
                records.append((name, bytes(data)))
            return {"formats": records, "brand":"weintek"}
        if cb.IsClipboardFormatAvailable(15):
            return {"files": list(cb.GetClipboardData(15))}
        for ident, name in formats:
            if name.lower() in {"png", "image/png"}:
                return {"image": decode(cb.GetClipboardData(ident))}
        for ident in (17, 8):
            if cb.IsClipboardFormatAvailable(ident):
                dib = bytes(cb.GetClipboardData(ident))
                if len(dib) < 40:
                    raise ValueError("剪贴板图片数据不完整。")
                header = struct.unpack_from("<I", dib)[0]
                bits = struct.unpack_from("<H", dib, 14)[0]
                width, height = struct.unpack_from("<ii", dib, 4)
                if not 1 <= width <= 4096 or not 1 <= abs(height) <= 4096:
                    raise ValueError("图片宽高须在 1–4096 像素之间。")
                colors = struct.unpack_from("<I", dib, 32)[0]
                offset = 14 + header + (colors or (1 << bits if bits <= 8 else 0)) * 4
                if header == 40 and struct.unpack_from("<I", dib, 16)[0] == 3:
                    offset += 12
                compression = struct.unpack_from("<I", dib, 16)[0]
                standard_masks = header >= 108 and len(dib) >= header and struct.unpack_from(
                    "<4I", dib, 40) == (0xFF0000, 0xFF00, 0xFF, 0xFF000000)
                if bits == 32 and (compression == 0 or standard_masks):
                    pixels = dib[offset-14:]
                    if len(pixels) < width * abs(height) * 4:
                        raise ValueError("剪贴板图片数据不完整。")
                    image = QImage(pixels, width, abs(height), width*4, QImage.Format.Format_ARGB32).copy()
                    if height > 0:
                        image = image.mirrored(False, True)
                    if compression == 0 and not any(pixels[3::4]):
                        image = image.convertToFormat(QImage.Format.Format_RGB32)
                    return {"image": image}
                bmp = b"BM" + struct.pack("<IHHI", len(dib) + 14, 0, 0, offset) + dib
                return {"image": decode(bmp)}
    return {}


def decode(source):
    buffer = None
    if isinstance(source, (bytes, bytearray)):
        buffer = QBuffer()
        buffer.setData(QByteArray(source))
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        reader = QImageReader(buffer)
    else:
        reader = QImageReader(str(source))
    size = reader.size()
    if not 1 <= size.width() <= 4096 or not 1 <= size.height() <= 4096:
        raise ValueError("图片宽高须在 1–4096 像素之间。")
    image = reader.read()
    if image.isNull():
        raise ValueError("无法读取这张图片，请使用有效的图片文件。")
    return image


def png_bytes(image):
    if image.isNull() or not (1 <= image.width() <= 4096 and 1 <= image.height() <= 4096):
        raise ValueError("图片宽高须在 1–4096 像素之间。")
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "PNG") or buffer.size() > 16 * 1024 * 1024:
        raise ValueError("图片无法保存，或 PNG 大小超过 16 MB。")
    return bytes(buffer.data())
