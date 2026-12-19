"""Prepare a reference image and two-state skins in the EBPro asset inbox."""
from __future__ import annotations

from importlib import import_module
import json
import math
import ntpath
from pathlib import Path, PureWindowsPath
import re
from statistics import median
from typing import Literal, get_args

from PySide6.QtCore import QRect, QRectF
from PySide6.QtGui import QColor, QImage, QImageReader, QLinearGradient, QPainter, QRadialGradient


ComponentKind = Literal["bit_lamp", "word_lamp", "bit_switch", "button", "function_key", "combo_button", "set_word", "picture"]
OnStyle = Literal["brighten", "pressed", "glow", "same"]
FitMode = Literal["contain", "cover", "stretch"]
CoordSpace = Literal["canvas", "source", "normalized"]
EraseMode = Literal["auto", "inpaint"]
if __package__:
    from .runtime_paths import asset_inbox as _runtime_asset_inbox
else:
    from runtime_paths import asset_inbox as _runtime_asset_inbox

_INBOX = _runtime_asset_inbox()
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
_COLOR = re.compile(r"#[A-Fa-f0-9]{6}")
_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
_FORMATS = {b"png", b"jpeg", b"bmp", b"webp"}
_FORMAT = QImage.Format.Format_RGBA8888
MAX_COMPONENTS = 199  # The importer accepts 200 pairs, including the background.
_PNG_LIMIT = 16 * 1024 * 1024  # read_png() rejects larger files.
_SNAP_RADIUS = 10
_TEXT_CORE = 24
_TEXT_FRINGE = 12


def _choice(value, choices, field):
    if value not in choices:
        raise ValueError(f"{field} 必须为 {'、'.join(choices)} 之一。")
    return value


def _name(value, field):
    if (not isinstance(value, str) or not _NAME.fullmatch(value)
            or value.endswith(".") or _reserved_name(value)):
        raise ValueError(f"{field} 必须是合法的文件名片段（1–64 位字母、数字、下划线、点或短横线）。")
    return value


def _reserved_name(value):
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(value)
    return PureWindowsPath(value).is_reserved()


def _load_image(root, name):
    if not isinstance(name, str) or not name or ".." in PureWindowsPath(name).parts:
        raise ValueError("source_image 必须指向素材目录内的图片，禁止路径穿越。")
    try:
        path = (root / name).resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError("找不到可读的 source_image。") from exc
    if not path.is_relative_to(root) or not path.is_file() or path.suffix.casefold() not in _EXTENSIONS:
        raise ValueError("source_image 必须是素材目录内的 PNG、JPEG、BMP 或 WebP 图片。")
    reader = QImageReader(str(path))
    reader.setDecideFormatFromContent(True)
    if bytes(reader.format()) not in _FORMATS:
        raise ValueError("source_image 格式无效或不受支持。")
    image = reader.read()
    if image.isNull():
        raise ValueError("无法解码 source_image。")
    image = image.convertToFormat(_FORMAT)
    if image.isNull():
        raise ValueError("无法将 source_image 转换为 RGBA8888。")
    image.setDevicePixelRatio(1)
    return image


def _transform(sw, sh, width, height, fit_mode):
    sx, sy = width / sw, height / sh
    if fit_mode != "stretch":
        sx = sy = (min if fit_mode == "contain" else max)(sx, sy)
    return {"source_width": sw, "source_height": sh, "scale_x": sx, "scale_y": sy,
            "offset_x": (width - sw * sx) / 2, "offset_y": (height - sh * sy) / 2}


def _map_rect(item, width, height, space, transform, field):
    values = [item.get(key) for key in ("x", "y", "width", "height")]
    limit = max(width, height, transform["source_width"], transform["source_height"], 1000)
    if any(type(value) not in (int, float) or abs(value) > limit or not math.isfinite(value)
           for value in values):
        raise ValueError(f"{field} 的 x、y、width、height 必须是有效的有限数值。")
    x, y, w, h = values
    if x < 0 or y < 0 or w <= 0 or h <= 0:
        raise ValueError(f"{field} 的坐标必须非负，宽高必须大于零。")
    right, bottom = x + w, y + h
    if space != "canvas":
        sw, sh = transform["source_width"], transform["source_height"]
        limit_x, limit_y = (1000, 1000) if space == "normalized" else (sw, sh)
        if right > limit_x + 1e-9 or bottom > limit_y + 1e-9:
            raise ValueError(f"{field} 超出原图坐标范围。")
        sx = transform["scale_x"] * (sw / limit_x)
        sy = transform["scale_y"] * (sh / limit_y)
        ox, oy = transform["offset_x"], transform["offset_y"]
        x, right = x * sx + ox, right * sx + ox
        y, bottom = y * sy + oy, bottom * sy + oy
    if x < -1e-9 or y < -1e-9 or right > width + 1e-9 or bottom > height + 1e-9:
        raise ValueError(f"{field} 映射后超出目标画布（cover 可能裁掉原图边缘）。")
    left, top, right, bottom = (math.floor(v + 0.5) for v in (x, y, right, bottom))
    if left >= right or top >= bottom:
        raise ValueError(f"{field} 映射后宽高必须至少为 1 像素。")
    return QRect(left, top, right - left, bottom - top)


def _median_color(image, points):
    pixels = [image.pixelColor(x, y).getRgb() for x, y in points]
    return QColor(*(round(median(channel)) for channel in zip(*pixels))) if pixels else None


def _horizontal_edge(image, y):
    return _median_color(image, ((x, y) for x in range(image.width())))


def _render_canvas(image, width, height, transform):
    canvas = QImage(width, height, _FORMAT)
    canvas.fill(QColor(0, 0, 0, 0))
    ox, oy = transform["offset_x"], transform["offset_y"]
    scaled_width = image.width() * transform["scale_x"]
    scaled_height = image.height() * transform["scale_y"]
    painter = QPainter(canvas)
    try:
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        if oy > 0:
            painter.fillRect(QRectF(0, 0, width, height / 2), _horizontal_edge(image, 0))
            painter.fillRect(QRectF(0, height / 2, width, height / 2), _horizontal_edge(image, image.height() - 1))
        elif ox > 0:
            for x, source_x in ((0, 0), (width / 2, image.width() - 1)):
                color = _median_color(image, ((source_x, y) for y in range(image.height())))
                painter.fillRect(QRectF(x, 0, width / 2, height), color)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(QRectF(ox, oy, scaled_width, scaled_height), image)
    finally:
        painter.end()
    return canvas


def _load_reference_canvas(root, source_image, width, height, fit_mode):
    if any(type(d) is not int or not 1 <= d <= 4096 for d in (width, height)):
        raise ValueError("canvas_width 和 canvas_height 必须是 1–4096 的整数。")
    _choice(fit_mode, get_args(FitMode), "fit_mode")
    image = _load_image(root, source_image)
    transform = _transform(image.width(), image.height(), width, height, fit_mode)
    return _render_canvas(image, width, height, transform), transform


def _snap_side(image, edge, start, stop, vertical):
    # Compare adjacent pixels along the middle of the edge. Requiring a
    # gradient along most of the run rejects text strokes and small highlights.
    border = image.width() if vertical else image.height()
    inset = (stop - start) // 5
    start, stop = start + inset, stop - inset
    positions = range(start, stop, max(1, (stop - start) // 96))
    best = None
    for candidate in range(max(1, edge - _SNAP_RADIUS), min(border - 1, edge + _SNAP_RADIUS) + 1):
        gradients = []
        for pos in positions:
            if vertical:
                xy1, xy2 = (candidate - 1, pos), (candidate, pos)
            else:
                xy1, xy2 = (pos, candidate - 1), (pos, candidate)
            before = image.pixelColor(*xy1).getRgb()
            after = image.pixelColor(*xy2).getRgb()
            gradients.append(max(abs(a - b) for a, b in zip(before, after)))
        if not gradients or sum(delta >= 18 for delta in gradients) * 5 < len(gradients) * 3:
            continue
        score = median(gradients) - 0.4 * abs(candidate - edge)
        if best is None or (score, -abs(candidate - edge)) > best[:2]:
            best = score, -abs(candidate - edge), candidate
    return best[2] if best is not None else None


def _snap_rect(image, rect):
    l, t, r, b = rect.x(), rect.y(), rect.right() + 1, rect.bottom() + 1
    snapped = (_snap_side(image, l, t, b, True), _snap_side(image, t, l, r, False),
               _snap_side(image, r, t, b, True), _snap_side(image, b, l, r, False))
    if None in snapped:
        return rect
    left, top, right, bottom = snapped
    if (right - left) * 2 < rect.width() or (bottom - top) * 2 < rect.height():
        return rect
    return QRect(left, top, right - left, bottom - top)


def _text_box_rect(box, rect, field):
    if box is None:
        return None
    keys = ("x", "y", "width", "height")
    if not isinstance(box, dict) or box.keys() != set(keys) or any(type(box[key]) is not int for key in keys):
        raise ValueError(f"{field} 必须包含整数 x、y、width、height。")
    x, y, width, height = (box[key] for key in keys)
    if (x < 0 or y < 0 or width <= 0 or height <= 0
            or x + width > rect.width() or y + height > rect.height()):
        raise ValueError(f"{field} 须使用当前组件内的相对坐标 [0..{rect.width()}, 0..{rect.height()}]，请先减去组件自身的 x、y；宽高须大于零。")
    return QRect(x, y, width, height)


def _stable_rgb(image, points):
    pixels = [image.pixelColor(x, y).getRgb() for x, y in points]
    if not pixels or any(pixel[3] == 0 for pixel in pixels):
        return None
    channels = [sorted(channel) for channel in list(zip(*pixels))[:3]]
    trim = len(pixels) // 5
    if any(channel[-1 - trim] - channel[trim] > _TEXT_FRINGE for channel in channels):
        return None
    return bytes(round(median(channel)) for channel in channels)


def _ocr_background_rows(image, roi, interior):
    # Sample just beyond the padded text box to avoid JPEG ringing around glyphs.
    ring = roi.adjusted(-3, -3, 3, 3).intersected(interior)
    sides = (*range(ring.left(), roi.left()), *range(roi.right() + 1, ring.right() + 1))
    top = _stable_rgb(image, ((x, y) for y in range(ring.top(), roi.top())
                              for x in range(roi.left(), roi.right() + 1)))
    bottom = _stable_rgb(image, ((x, y) for y in range(roi.bottom() + 1, ring.bottom() + 1)
                                 for x in range(roi.left(), roi.right() + 1)))
    samples = []
    if top is not None:
        samples.append((roi.top() - 1, top))
    for y in range(roi.top(), roi.bottom() + 1):
        row = _stable_rgb(image, ((x, y) for x in sides))
        if row is not None:
            samples.append((y, row))
    if bottom is not None:
        samples.append((roi.bottom() + 1, bottom))
    if not samples:
        yield from (None,) * roi.height()
        return
    # Interpolate between nearby samples where the sides are noisy or clipped.
    index = 0
    for y in range(roi.top(), roi.bottom() + 1):
        while index + 1 < len(samples) and samples[index + 1][0] <= y:
            index += 1
        above, upper = samples[index]
        if y <= above or index + 1 == len(samples):
            yield upper
        else:
            below, lower = samples[index + 1]
            fraction = (y - above) / (below - above)
            yield bytes(round(a + (b - a) * fraction) for a, b in zip(upper, lower))


def _text_row(rgba, protect_edges, ocr_region, ocr_base):
    red, green, blue, alpha = (rgba[index::4] for index in range(4))
    if ocr_base is not None:
        base = ocr_base
    elif 0 in alpha:
        # Fully transparent pixels have no visible RGB and must never be inpainted.
        visible = [i for i, value in enumerate(alpha) if value]
        if not visible:
            return b"\0\0\0", bytearray(len(alpha)), False
        base = bytes(round(median(channel[i] for i in visible)) for channel in (red, green, blue))
    else:
        base = bytes(round(median(channel)) for channel in (red, green, blue))
    clean_margins = ocr_base is not None
    if not clean_margins and not protect_edges and len(alpha) >= 16 and all(alpha[:3] + alpha[-3:]):
        # A tight text box can have a row whose label is wider than half the
        # box. Use its local margins only when both sides show the same fill.
        margins = [channel[:3] + channel[-3:] for channel in (red, green, blue)]
        spread = max(max(channel) - min(channel) for channel in margins)
        if spread < _TEXT_FRINGE or (ocr_region and spread <= _TEXT_FRINGE):
            edge_color = bytes(round(median(channel)) for channel in margins)
            clean_margins = ocr_region
            if clean_margins or max(abs(a - b) for a, b in zip(base, edge_color)) >= _TEXT_CORE:
                base = edge_color
    mr, mg, mb = base
    distances = bytearray(max(abs(r - mr), abs(g - mg), abs(b - mb)) if a else 0
                          for r, g, b, a in zip(red, green, blue, alpha))
    if protect_edges:
        # Inset protects the border. Rounded corners can reach past that
        # inset, so preserve contrasting runs entering from the crop sides.
        for indices in (range(len(distances)), range(len(distances) - 1, -1, -1)):
            for i in indices:
                if distances[i] < _TEXT_FRINGE:
                    break
                distances[i] = 0
    return base, distances, clean_margins


def _strip_button_text(
    off_image: QImage, *, text_box: QRect | None = None, inset: int = 5,
    changed_bounds: list[QRect] | None = None, ocr_region: bool = False,
) -> tuple[QImage, bool, str | None]:
    """Restore the local horizontal base color where text interrupts it."""
    interior = off_image.rect().adjusted(inset, inset, -inset, -inset)
    roi = text_box if text_box is not None else interior
    width, height = roi.width(), roi.height()
    if width < 4 or height < 4:
        return off_image, False, None

    source = off_image if off_image.format() == _FORMAT else off_image.convertToFormat(_FORMAT)
    source_bits = source.constBits()
    stride = source.bytesPerLine()
    offsets = range(roi.y() * stride + roi.x() * 4,
                    (roi.y() + height) * stride + roi.x() * 4, stride)
    bases = _ocr_background_rows(source, roi, interior) if ocr_region else (None,) * height
    profiles = [_text_row(bytes(source_bits[start:start + width * 4]), text_box is None, ocr_region, base)
                for start, base in zip(offsets, bases)]
    empty = bytearray(width)
    colors = [bytearray() for _ in range(256)]
    core_count = 0
    clean = None
    clean_bits = None
    for row, (start, (base, distances, clean_margins)) in enumerate(zip(offsets, profiles)):
        above = profiles[row - 1][1] if row else empty
        below = profiles[row + 1][1] if row + 1 < height else empty
        if clean_margins:
            # Matching margins in an OCR box also cover dense rows and faint edges.
            marked = [i for i, distance in enumerate(distances) if distance >= 3]
        else:
            marked = [i for i, distance in enumerate(distances)
                      if distance >= _TEXT_CORE or (distance >= _TEXT_FRINGE and (
                          above[i] >= _TEXT_CORE or below[i] >= _TEXT_CORE
                          or (i > 0 and distances[i - 1] >= _TEXT_CORE)
                          or (i + 1 < width and distances[i + 1] >= _TEXT_CORE)))]
        if not marked or (not ocr_region and len(marked) * 10 > width * 7):
            continue
        if clean is None:
            clean = source.copy()
            clean_bits = clean.bits()
        target_start = (roi.y() + row) * clean.bytesPerLine() + roi.x() * 4
        if changed_bounds is not None:
            marked_row = QRect(roi.x() + marked[0], roi.y() + row, marked[-1] - marked[0] + 1, 1)
            changed_bounds[:] = [changed_bounds[0].united(marked_row) if changed_bounds else marked_row]
        for i in marked:
            pos = start + i * 4
            distance = distances[i]
            if distance >= _TEXT_CORE:
                colors[distance].extend(source_bits[pos:pos + 3])
                core_count += 1
            target = target_start + i * 4
            clean_bits[target:target + 3] = base  # Preserve original alpha.

    if clean is None:
        return off_image, False, None
    color = None
    if core_count >= 6:
        remaining = math.ceil(core_count * 0.4) * 3
        strongest = bytearray()
        for bucket in reversed(colors):
            strongest.extend(bucket[:remaining])
            remaining -= min(remaining, len(bucket))
            if remaining == 0:
                break
        color = "#" + bytes(round(median(strongest[index::3])) for index in range(3)).hex().upper()
    return clean, True, color


def _ocr_text_regions(image: QImage, inset: int) -> list[QRect]:
    interior = image.rect().adjusted(inset, inset, -inset, -inset)
    if interior.width() < 4 or interior.height() < 4:
        return []
    try:
        # Import locally because the detector shares this module's canvas loader.
        import cv2
        import numpy as np
        from .image_detector import _ocr_blocks

        rgba = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(image.height(), image.width(), 4)
        blocks = _ocr_blocks(cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGR))
    except (ImportError, RuntimeError):
        return []
    regions = []
    for box, label, _ in blocks:
        # Preserve symbols and any separate icon that OCR does not identify as text.
        if re.search(r"[A-Za-z0-9\u3400-\u9fff\uf900-\ufaff]", label):
            rect = QRect(box.x, box.y, box.width, box.height)
            padded = rect.adjusted(-3, -3, 3, 3).intersected(interior)
            if padded.width() >= 4 and padded.height() >= 4:
                regions.append(padded)
    return regions


def _strip_component_text(image, text_box, inset):
    regions = [text_box] if text_box is not None else _ocr_text_regions(image, inset)
    boxes = []
    text_color = None
    color_area = 0
    for region in regions or [None]:
        changed = []
        image, stripped, color = _strip_button_text(image, text_box=region, inset=inset,
                                                   changed_bounds=changed,
                                                   ocr_region=region is not None)
        if not stripped:
            continue
        bounds = changed[0]
        boxes.append(dict(x=bounds.x(), y=bounds.y(), width=bounds.width(), height=bounds.height()))
        area = bounds.width() * bounds.height()
        if color and area > color_area:
            text_color, color_area = color, area
    return image, boxes, text_color


def _on_image(off, style):
    on = off.copy()
    if style == "same":
        return on
    painter = QPainter(on)
    try:
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
        if style == "glow":
            glow = QRadialGradient(on.width() / 2, on.height() / 2, max(on.width(), on.height()) * 0.67)
            glow.setColorAt(0, QColor(255, 233, 160, 115))
            glow.setColorAt(1, QColor(255, 224, 130, 15))
            painter.fillRect(on.rect(), glow)
        else:
            tint = QColor(255, 255, 255, 52) if style == "brighten" else QColor(8, 15, 27, 62)
            painter.fillRect(on.rect(), tint)
            if style == "pressed":
                band_height = min(6, on.height())
                shadow = QLinearGradient(0, 0, 0, band_height)
                shadow.setColorAt(0, QColor(0, 0, 0, 100))
                shadow.setColorAt(1, QColor(0, 0, 0, 0))
                painter.fillRect(QRect(0, 0, on.width(), band_height), shadow)
    finally:
        painter.end()
    # Uniform white or a skin already matching the tint still needs a visible second state.
    if on == off:
        painter = QPainter(on)
        try:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
            painter.fillRect(on.rect(), QColor(25, 50, 90, 80))
        finally:
            painter.end()
    return on


def _background_color(image, rect, removed):
    band = rect.adjusted(-2, -2, 2, 2).intersected(image.rect())
    nearby = [other for other in removed if other is not rect and other.intersects(band)]
    points = ((x, y) for y in range(band.top(), band.bottom() + 1)
              for x in (range(band.left(), band.right() + 1) if not rect.top() <= y <= rect.bottom()
                        else (*range(band.left(), rect.left()), *range(rect.right() + 1, band.right() + 1)))
              if not any(other.contains(x, y) for other in nearby))
    return _median_color(image, points) or _horizontal_edge(image, 0)


def _inpaint(image, regions):
    """Optional backend contract: inpaint(QImage, list[QRect]) -> QImage."""
    try:
        plugin = import_module("weintek_image_inpaint")
    except ImportError as exc:
        raise ValueError("erase_mode='inpaint' 需要可选的 weintek_image_inpaint 插件。") from exc
    inpaint = getattr(plugin, "inpaint", None)
    if not callable(inpaint):
        raise ValueError("weintek_image_inpaint 插件缺少 inpaint(QImage, list[QRect])。")
    result = inpaint(image, regions)
    if not isinstance(result, QImage) or result.isNull() or result.size() != image.size():
        raise ValueError("inpaint 插件须返回与输入尺寸相同的 QImage。")
    return result.convertToFormat(_FORMAT)


def _clean_background(canvas, regions, erase_mode):
    if erase_mode == "inpaint":
        clean = _inpaint(canvas.copy(), [rect for rect, fill in regions if fill == "auto"])
    else:
        clean = canvas.copy()
    removed = [rect for rect, _ in regions]
    painter = QPainter(clean)
    try:
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        for rect, fill in regions:
            if fill != "auto":
                painter.fillRect(rect, QColor(fill))
            elif erase_mode == "auto":
                painter.fillRect(rect, _background_color(canvas, rect, removed))
    finally:
        painter.end()
    return clean


def split_reference_image(
    source_image: str,
    output_dir: str,
    *,
    canvas_width: int = 1024,
    canvas_height: int = 600,
    components: list[dict],
    erase_regions: list[dict] | None = None,
    fit_mode: str = "contain",
    coord_space: str = "canvas",
    snap_edges: bool = True,
    erase_mode: str = "auto",
    strip_text: bool = True,
    include_background: bool = False,
    asset_inbox: Path | None = None,
) -> dict:
    """Split a reference image into importable PNG pairs in a new output directory."""
    root = (asset_inbox if asset_inbox is not None else _INBOX).resolve()
    _name(output_dir, "output_dir")
    target = root / output_dir
    if target.exists() or target.is_symlink():
        raise ValueError("output_dir 已存在，请使用新的目录名。")
    width, height = canvas_width, canvas_height
    _choice(coord_space, get_args(CoordSpace), "coord_space")
    _choice(erase_mode, get_args(EraseMode), "erase_mode")
    if type(snap_edges) is not bool:
        raise ValueError("snap_edges 必须是布尔值。")
    if type(strip_text) is not bool:
        raise ValueError("strip_text 必须是布尔值。")
    if type(include_background) is not bool:
        raise ValueError("include_background 必须是布尔值。")
    if not isinstance(components, list) or not 1 <= len(components) <= MAX_COMPONENTS:
        raise ValueError(f"components 必须包含 1–{MAX_COMPONENTS} 个元件。")
    if erase_regions is not None and not isinstance(erase_regions, list):
        raise ValueError("erase_regions 必须是列表。")

    canvas, transform = _load_reference_canvas(root, source_image, width, height, fit_mode)
    parts, names, regions = [], set(), []
    for index, item in enumerate(components):
        field = f"components[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{field} 必须是对象。")
        name = _name(item.get("name"), f"{field}.name")
        if name.casefold() in names:
            raise ValueError(f"元件名称重复：{name}。")
        names.add(name.casefold())
        kind = _choice(item.get("kind"), get_args(ComponentKind), f"{field}.kind")
        default_style = {"picture": "same", "bit_lamp": "brighten"}.get(kind, "pressed")
        style = item.get("on_style")
        style = default_style if style is None else _choice(style, get_args(OnStyle), f"{field}.on_style")
        snap = item.get("snap", True)
        if type(snap) is not bool:
            raise ValueError(f"{field}.snap 必须是布尔值。")
        rect = _map_rect(item, width, height, coord_space, transform, field)
        if snap_edges and snap:
            rect = _snap_rect(canvas, rect)
        remove_text = item.get("strip_text")
        if remove_text is None:
            remove_text = kind != "picture" and strip_text
        if type(remove_text) is not bool:
            raise ValueError(f"{field}.strip_text 必须是布尔值。")
        inset = item.get("text_inset")
        if inset is None:
            inset = 5
        if type(inset) is not int or not 0 <= inset <= 64:
            raise ValueError(f"{field}.text_inset 必须是 0–64 的整数。")
        text_box = _text_box_rect(item.get("text_box"), rect, f"{field}.text_box")
        parts.append((name, kind, style, rect, remove_text, text_box, inset))
        regions.append((rect, "auto"))
    for index, item in enumerate(erase_regions or ()):
        field = f"erase_regions[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{field} 必须是对象。")
        fill = item.get("fill", "auto")
        if not isinstance(fill, str) or (fill != "auto" and not _COLOR.fullmatch(fill)):
            raise ValueError(f"{field}.fill 必须是 auto 或 #RRGGBB。")
        regions.append((_map_rect(item, width, height, coord_space, transform, field), fill))
    clean = _clean_background(canvas, regions, erase_mode) if include_background else None

    try:
        target.mkdir()
    except FileExistsError as exc:
        raise ValueError("output_dir 已存在，请使用新的目录名。") from exc
    written = []

    def write_png(name, picture):
        path = target / name
        written.append(path)
        if not picture.save(str(path), "PNG"):
            raise OSError(f"无法保存 PNG：{name}。")
        if path.stat().st_size > _PNG_LIMIT:
            raise ValueError(f"{name} 超过素材导入允许的 16 MiB。")
        return f"{output_dir}/{name}"

    try:
        result = {"output_dir": output_dir, "canvas_width": width, "canvas_height": height,
                  "fit_mode": fit_mode, "coord_space": coord_space, "transform": transform,
                  "background": None, "components": [], "import_pairs": []}
        if clean is not None:
            bg_path = write_png("bg_clean.png", clean)
            result["background"] = {"off_png": bg_path, "on_png": bg_path, "width": width, "height": height}
            result["import_pairs"].append({"off_png": bg_path, "on_png": bg_path})
        for name, kind, style, rect, remove_text, text_box, inset in parts:
            off = canvas.copy(rect)
            stripped_boxes, text_color = [], None
            if remove_text:
                off, stripped_boxes, text_color = _strip_component_text(off, text_box, inset)
            off_path = write_png(f"{name}_off.png", off)
            on_path = off_path if kind == "picture" else write_png(f"{name}_on.png", _on_image(off, style))
            pair = {"off_png": off_path, "on_png": on_path}
            result["components"].append({"name": name, "kind": kind, "x": rect.x(), "y": rect.y(),
                                         "width": rect.width(), "height": rect.height(), **pair,
                                         "text_stripped": bool(stripped_boxes), "detected_text_color": text_color,
                                         "stripped_text_boxes": stripped_boxes})
            result["import_pairs"].append(pair)
        manifest = target / "manifest.json"
        written.append(manifest)
        manifest.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception:
        for path in written:
            path.unlink(missing_ok=True)
        target.rmdir()
        raise
    return result
