"""Render transparent, text-free HMI button skins."""
from pathlib import Path
import re

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen


PRESETS = {
    "green": "#2BAF7F", "red": "#F87171", "blue": "#238CBD",
    "amber": "#FBBF24", "slate": "#5C6D81",
}
LOOKS = {"machined", "glass", "flat"}


def white_contrast(color: QColor) -> float:
    def linear(channel):
        return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4

    r, g, b, _ = color.getRgbF()
    return 1.05 / (0.05 + 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b))


def _label_safe(color):
    while white_contrast(color) < 4.6:
        color = color.darker(104)
    return color


def _gradient(top, bottom, stops):
    gradient = QLinearGradient(0, top, 0, bottom)
    for position, color in stops:
        gradient.setColorAt(position, color)
    return gradient


def _button_image(width, height, color, look, pressed):
    image = QImage(width * 2, height * 2, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(2, 2)
    bounds = QRectF(0.5, 0.5, width - 1, height - 1)
    radius = min(10 if look == "glass" else 6, height / 4)
    face = QPainterPath()
    face.addRoundedRect(bounds, radius, radius)
    base = _label_safe(color)
    if look == "flat":
        fill = base
    else:
        top = _label_safe(color.lighter(116))
        fill = _gradient(0, height, [(0, top), (.08, _label_safe(color.lighter(108))),
                                    (.48, base), (.52, base.darker(104)), (1, base.darker(137))])
    painter.fillPath(face, fill)
    painter.strokePath(face, QPen(base.darker(190), 1))
    if look == "machined":
        inset = bounds.adjusted(1.5, 1.5, -1.5, -1.5)
        bevel = QPainterPath()
        bevel.addRoundedRect(inset, radius - 1, radius - 1)
        rim = _gradient(1, height - 1, [(0, QColor(255, 255, 255, 100)),
                                       (.12, QColor(255, 255, 255, 23)),
                                       (.65, QColor(255, 255, 255, 7)), (1, QColor(0, 0, 0, 105))])
        painter.strokePath(bevel, QPen(rim, 1))
        # A restrained raised seam and a recessed lower lip define the face.
        painter.setPen(QPen(QColor(255, 255, 255, 25), .5))
        painter.drawLine(6, 3, width - 6, 3)
        painter.setPen(QPen(QColor(0, 0, 0, 65), .7))
        painter.drawLine(6, height - 3, width - 6, height - 3)
    if look == "glass":
        painter.save()
        painter.setClipPath(face)
        band = _gradient(1, height * 0.33, [(0, QColor(255, 255, 255, 58)),
                                            (1, QColor(255, 255, 255, 0))])
        painter.fillRect(QRectF(1, 1, width - 2, height * 0.33), band)
        painter.restore()
    if pressed:
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
        painter.fillRect(QRectF(0, 0, width, height), QColor(0, 0, 0, 52))
        shadow = _gradient(1, 7, [(0, QColor(0, 0, 0, 148)), (1, QColor(0, 0, 0, 0))])
        painter.fillRect(QRectF(0, 1, width, 6), shadow)
    painter.end()
    return image.scaled(width, height, Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.SmoothTransformation)


def render_button_pair(width, height, *, color_preset, look="machined", out_dir, name, shade=100):
    """Write and return paths to the normal and pressed PNGs."""
    if any(type(n) is not int or not 12 <= n <= 1024 for n in (width, height)):
        raise ValueError("按钮宽高须为 12–1024 像素的整数。")
    if color_preset not in PRESETS or look not in LOOKS or type(shade) is not int or not 100 <= shade <= 200:
        raise ValueError("按钮颜色或外观无效。")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", name):
        raise ValueError("按钮文件名只支持字母、数字、短横线和下划线。")
    folder = Path(out_dir)
    folder.mkdir(parents=True, exist_ok=True)
    paths = {}
    for state, suffix in enumerate(("off", "on")):
        path = folder / f"{name}_{suffix}.png"
        image = _button_image(width, height, QColor(PRESETS[color_preset]).darker(shade), look, bool(state))
        if not image.save(str(path), "PNG"):
            raise RuntimeError("无法保存按钮皮肤。")
        paths[f"{suffix}_png"] = path
    return paths
