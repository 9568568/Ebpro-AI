"""Frameless floating badge and shared taskbar icon."""
from __future__ import annotations

import math

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication, QMenu, QWidget

from ui.palette import BACKGROUND, FOCUS, LINE, MENU_STYLE, MUTED, SELECTED, SURFACE, TEXT


def _paint_badge(p: QPainter, size: int, *, online: bool, busy: bool, hovered=False, pulse=1.0):
    p.scale(size / 64, size / 64)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    ring = QColor("#60A5FA" if busy else "#34D399" if online else "#6B7280")
    if busy:
        halo = QColor(ring)
        halo.setAlpha(round(24 + 84 * pulse))
        glow = QRadialGradient(32, 32, 32)
        glow.setColorAt(0.82, halo)
        glow.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(glow)
        p.drawEllipse(QRectF(0, 0, 64, 64))
        ring.setAlpha(round(175 + 80 * pulse))

    fill = QLinearGradient(6, 6, 58, 58)
    fill.setColorAt(0.0, QColor(SELECTED if hovered else SURFACE))
    fill.setColorAt(1.0, QColor(SURFACE if hovered else BACKGROUND))
    p.setBrush(fill)
    p.setPen(QPen(ring, 3.5))
    p.drawEllipse(QRectF(6, 6, 52, 52))

    letter = QPainterPath()
    letter.moveTo(19, 19)
    for x, y in ((24, 19), (32, 31), (40, 19), (45, 19), (45, 45), (40, 45),
                 (40, 28), (32, 39), (24, 28), (24, 45), (19, 45)):
        letter.lineTo(x, y)
    letter.closeSubpath()
    p.fillPath(letter, QColor("#F8FAFC"))


def build_app_icon(online: bool = True, busy: bool = False) -> QIcon:
    """Render the M badge for the tray and taskbar."""
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    with QPainter(pix) as painter:
        _paint_badge(painter, pix.width(), online=online, busy=busy)
    return QIcon(pix)


class _SubOrb(QWidget):
    """An owned tool window with a cached vector face."""

    activated = Signal()
    SIZE = 44

    def __init__(self, parent, *, library: bool):
        super().__init__(parent, Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("素材库" if library else "状态")
        self.setToolTip(self.accessibleName())
        self._library = library
        self._pressed = False
        self._hovered = False
        self._faces = {}
        self._pixel_ratio = None

    def _render_face(self, ratio, hovered):
        side = round(self.SIZE * ratio)
        face = QPixmap(side, side)
        face.setDevicePixelRatio(ratio)
        face.fill(Qt.GlobalColor.transparent)
        with QPainter(face) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            gradient = QLinearGradient(3, 3, 41, 41)
            gradient.setColorAt(0, QColor(SELECTED if hovered else SURFACE))
            gradient.setColorAt(1, QColor(SURFACE if hovered else BACKGROUND))
            painter.setBrush(gradient)
            painter.setPen(QPen(QColor(FOCUS if hovered else LINE), 1))
            painter.drawEllipse(QRectF(2, 2, 40, 40))
            ink = QColor(TEXT)
            if self._library:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(ink)
                for x in (14, 23):
                    for y in (14, 23):
                        painter.drawRoundedRect(QRectF(x, y, 7, 7), 1.4, 1.4)
            else:
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor(MUTED), 1.35))
                painter.drawEllipse(QRectF(12, 12, 20, 20))
                pen = QPen(ink, 1.6)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                pulse = QPainterPath()
                pulse.moveTo(15, 22)
                for x, y in ((18, 22), (20, 19), (23, 26), (25, 22), (29, 22)):
                    pulse.lineTo(x, y)
                painter.drawPath(pulse)
        return face

    def paintEvent(self, event):
        ratio = self.devicePixelRatioF()
        if ratio != self._pixel_ratio:
            self._faces = {hovered: self._render_face(ratio, hovered) for hovered in (False, True)}
            self._pixel_ratio = ratio
        with QPainter(self) as painter:
            painter.drawPixmap(0, 0, self._faces[self._hovered])

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            pressed, self._pressed = self._pressed, False
            if pressed and self.rect().contains(event.position().toPoint()):
                self.activated.emit()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def hideEvent(self, event):
        self._pressed = self._hovered = False
        super().hideEvent(event)


class FloatingOrb(QWidget):
    """Draggable M badge with edge snap and connection status."""

    clicked = Signal()
    library_requested = Signal()
    status_requested = Signal()
    copy_mcp_requested = Signal()
    toggle_service_requested = Signal()
    quit_requested = Signal()

    SIZE = 60
    EDGE_MARGIN = 10

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._set_hint("Maii AI")
        self.prompt_menu = None

        self._online = False
        self._busy = False
        self._hovered = False
        self._drag_origin: QPoint | None = None
        self._press_global: QPoint | None = None
        self._moved = False
        self._tick = 0
        self._sub_orbs = (_SubOrb(self, library=True), _SubOrb(self, library=False))
        self._sub_orbs[0].activated.connect(self._request_library)
        self._sub_orbs[1].activated.connect(self._request_status)

        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(45)
        self._pulse_timer.timeout.connect(self._advance_frame)

    def set_status(self, *, online: bool, busy: bool):
        changed = (online != self._online) or (busy != self._busy)
        self._online = online
        self._busy = busy
        if busy and not self._pulse_timer.isActive():
            self._tick = 0
            self._pulse_timer.start()
        elif not busy and self._pulse_timer.isActive():
            self._pulse_timer.stop()
        state_text = "执行中…" if busy else ("EBPro 在线" if online else "未连接")
        self._set_hint(f"Maii AI ({state_text})")
        if changed:
            self.update()

    def _set_hint(self, title):
        self.setToolTip(title)

    def hide_sub_orbs(self):
        for orb in self._sub_orbs:
            orb.hide()

    def _toggle_sub_orbs(self):
        if any(orb.isVisible() for orb in self._sub_orbs):
            self.hide_sub_orbs()
            return
        center = self.frameGeometry().center()
        screen = QApplication.screenAt(center) or self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        side, half = _SubOrb.SIZE, _SubOrb.SIZE // 2
        offset = -58 if center.x() >= area.center().x() else 58
        x = max(area.left(), min(center.x() + offset - half, area.right() - side + 1))
        # Clamp the pair together so the two buttons remain separate at corners.
        gap = min(64, max(0, area.height() - side))
        top = max(area.top(), min(center.y() - gap // 2 - half, area.bottom() - side - gap + 1))
        for orb, y in zip(self._sub_orbs, (top, top + gap)):
            orb.move(x, y)
            orb.show()
            orb.raise_()

    def _request_library(self):
        self.hide_sub_orbs()
        self.library_requested.emit()

    def _request_status(self):
        self.hide_sub_orbs()
        self.status_requested.emit()

    def _advance_frame(self):
        self._tick = (self._tick + 1) % 40
        if self.isVisible():
            self.update()

    def snap_to_edge(self, prefer_side: str | None = None):
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        center_x = self.x() + self.width() // 2
        if prefer_side == "left":
            target_x = area.left() + self.EDGE_MARGIN
        elif prefer_side == "right":
            target_x = area.right() - self.width() - self.EDGE_MARGIN
        else:
            dist_left = abs(center_x - area.left())
            dist_right = abs(area.right() - center_x)
            target_x = (
                area.left() + self.EDGE_MARGIN
                if dist_left < dist_right
                else area.right() - self.width() - self.EDGE_MARGIN
            )
        min_y = area.top() + self.EDGE_MARGIN
        max_y = max(min_y, area.bottom() - self.height() - self.EDGE_MARGIN)
        target_y = max(min_y, min(self.y(), max_y))
        self.move(target_x, target_y)

    def place_default(self):
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        x = area.right() - self.width() - self.EDGE_MARGIN
        y = area.top() + int(area.height() * 0.28)
        self.move(x, y)

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_global = event.globalPosition().toPoint()
            self._drag_origin = self._press_global - self.frameGeometry().topLeft()
            self._moved = False
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_origin is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            now = event.globalPosition().toPoint()
            if not self._moved and (now - self._press_global).manhattanLength() > 5:
                self._moved = True
                self.hide_sub_orbs()
            if self._moved:
                self.move(now - self._drag_origin)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._drag_origin is not None:
            moved = self._moved
            self._drag_origin = None
            self._press_global = None
            self._moved = False
            if moved:
                self.snap_to_edge()
            else:
                self._toggle_sub_orbs()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = self._press_global = None
            self._moved = False
            self._request_library()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def moveEvent(self, event):
        self.hide_sub_orbs()
        super().moveEvent(event)

    def hideEvent(self, event):
        self.hide_sub_orbs()
        self._drag_origin = self._press_global = None
        self._moved = False
        super().hideEvent(event)

    def closeEvent(self, event):
        for orb in self._sub_orbs:
            orb.close()
        super().closeEvent(event)

    def contextMenuEvent(self, event):
        self.hide_sub_orbs()
        menu = QMenu(self)
        menu.setStyleSheet(MENU_STYLE)
        act_open = QAction("展开 Maii AI", menu)
        act_open.triggered.connect(self.clicked.emit)
        act_mcp = QAction("复制 MCP 配置", menu)
        act_mcp.triggered.connect(self.copy_mcp_requested.emit)
        act_srv = QAction("启动 / 停止服务", menu)
        act_srv.triggered.connect(self.toggle_service_requested.emit)
        act_quit = QAction("退出", menu)
        act_quit.triggered.connect(self.quit_requested.emit)
        menu.addAction(act_open)
        menu.addAction(act_mcp)
        if self.prompt_menu is not None:
            menu.addMenu(self.prompt_menu)
        menu.addAction(act_srv)
        menu.addSeparator()
        menu.addAction(act_quit)
        menu.exec(event.globalPos())

    def paintEvent(self, event):
        pulse = (1 - math.cos(math.tau * self._tick / 40)) / 2
        with QPainter(self) as painter:
            _paint_badge(painter, self.width(), online=self._online, busy=self._busy,
                         hovered=self._hovered, pulse=pulse)
