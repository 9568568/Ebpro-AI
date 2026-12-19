"""Searchable native HMI assets and cross-window drag feedback."""
from __future__ import annotations

import ctypes
from collections import OrderedDict
from ctypes import wintypes
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QAbstractListModel, QModelIndex, QPoint, QRect, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter, QPixmap, QShortcut, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QListView,
    QMenu, QPushButton, QSizePolicy, QStyledItemDelegate, QStyle, QStyleOptionComboBox, QStylePainter,
    QVBoxLayout, QWidget,
)

from core.asset_library import CATEGORIES
from core.asset_providers import search_text
from core.asset_themes import DEFAULT_THEME
from ui.palette import FOCUS, LINE, SELECTED, SURFACE, TEXT, style


_STYLE = style("""
QWidget#library { background: transparent; }
QLineEdit#assetSearch, QPushButton#assetAdd { background: $surface; color: $text;
    border: 1px solid $line; border-radius: 7px; }
QLineEdit#assetSearch { padding: 4px 9px; selection-background-color: $selected; }
QPushButton#assetAdd { font-size: 17px; }
QPushButton#assetAdd::menu-indicator, QComboBox#assetChoice::down-arrow { image: none; width: 0px; }
QPushButton#assetFilter, QComboBox#assetChoice { color: $muted; background: transparent;
    border: 1px solid transparent; border-radius: 6px; padding: 0px 2px; font-size: 11px; }
QPushButton#assetFilter:checked, QComboBox#assetChoice[filtered="true"] { background: $selected; color: $text; }
QPushButton#assetFilter:hover, QComboBox#assetChoice:hover, QPushButton#assetAdd:hover { background: $selected; color: $text; }
QLineEdit#assetSearch:focus, QPushButton#assetAdd:focus, QPushButton#assetFilter:focus,
QComboBox#assetChoice:focus, QListView#assetList:focus { border: 1px solid $focus; }
QPushButton#assetAdd:disabled { color: $muted; }
QPushButton#stopRebind { color: $text; background: $surface;
    border: 1px solid $line; border-radius: 6px; padding: 5px 8px; }
QPushButton#stopRebind:hover { background: $selected; }
QPushButton#stopRebind:disabled { color: $muted; }
QLabel#rebindCount { color: $text; }
QLabel#assetMessage { color: $muted; }
QListView#assetList { background: transparent; border: 0; outline: 0; }
QComboBox#assetChoice::drop-down { width: 0px; border: 0; }
QComboBox QAbstractItemView { color: $text; background: $surface; border: 1px solid $line;
    selection-color: $text; selection-background-color: $selected; }
""")


class _AssetChoice(QComboBox):
    """Keep the filter name compact while the popup shows the full options."""

    def __init__(self, label, width):
        super().__init__()
        self.setObjectName("assetChoice")
        self.setAccessibleName(label)
        self.setFixedSize(width, 26)
        self.currentTextChanged.connect(self.refresh_caption)

    def refresh_caption(self):
        self.setToolTip(f"{self.accessibleName()} · {self.currentText()}")
        self.setAccessibleDescription(self.currentText())
        filtered = self.currentIndex() > 0
        if self.property("filtered") != filtered:
            self.setProperty("filtered", filtered)
            self.style().unpolish(self)
            self.style().polish(self)
        self.update()

    def paintEvent(self, event):
        painter = QStylePainter(self)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        painter.setPen(option.palette.buttonText().color())
        painter.drawText(self.rect().adjusted(0, 0, -9, 0), Qt.AlignmentFlag.AlignCenter, self.accessibleName())
        x, y = self.width() - 8, self.height() // 2
        painter.drawLine(x - 2, y - 1, x, y + 1)
        painter.drawLine(x, y + 1, x + 2, y - 1)

    def showPopup(self):
        popup_width = max((self.fontMetrics().horizontalAdvance(self.itemText(i)) for i in range(self.count())),
                          default=0) + 28
        self.view().setMinimumWidth(max(126, min(280, popup_width)))
        super().showPopup()


class DragGhost(QWidget):
    def __init__(self, picture, name, parent=None):
        super().__init__(parent, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus
                         | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedSize(126, 88)
        ratio = self.devicePixelRatioF()
        self._cached_pixmap = QPixmap(round(self.width() * ratio), round(self.height() * ratio))
        self._cached_pixmap.setDevicePixelRatio(ratio)
        self._cached_pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(self._cached_pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(FOCUS))
        background = QColor(SURFACE)
        background.setAlpha(230)
        painter.setBrush(background)
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -2, -2), 8, 8)
        if not picture.isNull():
            picture = picture.scaled(106, 55, Qt.AspectRatioMode.KeepAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation)
            painter.drawPixmap((self.width() - picture.width()) // 2, 7, picture)
        painter.setPen(QColor(TEXT))
        label = self.rect().adjusted(4, 58, -4, -4)
        painter.drawText(label, Qt.AlignmentFlag.AlignCenter,
                         painter.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, label.width()))
        painter.end()
        self._last_follow = 0.0
        self._pending_point = None
        self._follow_timer = QTimer(self)
        self._follow_timer.setSingleShot(True)
        self._follow_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._follow_timer.timeout.connect(self._flush_follow)

    def follow(self, point):
        self._pending_point = QPoint(point)
        remaining = .016 - (monotonic() - self._last_follow)
        if remaining <= 0:
            self._follow_timer.stop()
            self._flush_follow()
        elif not self._follow_timer.isActive():
            self._follow_timer.start(max(1, round(remaining * 1000)))

    def _flush_follow(self):
        if self._pending_point is not None:
            self.move(self._pending_point + QPoint(14, 16))
            self._pending_point = None
            self._last_follow = monotonic()

    def paintEvent(self, event):
        QPainter(self).drawPixmap(0, 0, self._cached_pixmap)


class _AssetModel(QAbstractListModel):
    item_role = Qt.ItemDataRole.UserRole + 1

    def __init__(self, parent):
        super().__init__(parent)
        self.items = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.items):
            return None
        item = self.items[index.row()]
        if role == self.item_role:
            return item
        if role == Qt.ItemDataRole.DisplayRole:
            return item["name"]
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"{item['name']} · {item['width']} × {item['height']} px"
        return None

    def replace(self, items):
        self.beginResetModel()
        self.items = items
        self.endResetModel()


class _AssetDelegate(QStyledItemDelegate):
    def __init__(self, panel):
        super().__init__(panel.view)
        self.panel = panel

    def sizeHint(self, option, index):
        return QSize(max(100, self.panel.view.gridSize().width() - 6), 86)

    def paint(self, painter, option, index):
        item = self.panel.model.items[index.row()]
        rect = option.rect.adjusted(1, 1, -2, -2)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        highlighted = option.state & (QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_Selected)
        focused = option.state & QStyle.StateFlag.State_HasFocus
        painter.setPen(QColor(FOCUS if focused else LINE))
        painter.setBrush(QColor(SELECTED if highlighted else SURFACE))
        painter.drawRoundedRect(rect, 7, 7)
        preview = self.panel.thumbnail(item)
        if not preview.isNull():
            painter.drawPixmap(rect.center().x() - preview.width() // 2,
                               rect.top() + 6 + (53 - preview.height()) // 2, preview)
        bounds = QRect(rect.left() + 7, rect.top() + 59, rect.width() - 14, 21)
        painter.setPen(QColor(TEXT))
        painter.drawText(bounds, Qt.AlignmentFlag.AlignCenter,
                         option.fontMetrics.elidedText(item["name"], Qt.TextElideMode.ElideRight, bounds.width()))
        painter.restore()


class _AssetView(QListView):
    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.press = self.pressed_item = None
        self.setObjectName("assetList")
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setMovement(QListView.Movement.Static)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setLayoutMode(QListView.LayoutMode.Batched)
        self.setBatchSize(128)
        self.setUniformItemSizes(True)
        self.setGridSize(QSize(136, 92))
        self.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMouseTracking(True)
        self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setGridSize(QSize(max(1, self.viewport().width() // 2), 92))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.panel.cancel_drag()
            self.press = event.globalPosition().toPoint()
            self.pressed_item = self.indexAt(event.position().toPoint()).data(_AssetModel.item_role)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        point = event.globalPosition().toPoint()
        if self.panel.ghost is not None:
            self.panel.ghost.follow(point)
            return
        if self.pressed_item is not None and self.press is not None:
            delta = point - self.press
            if delta.x() ** 2 + delta.y() ** 2 > 36:
                self.panel.begin_drag(self.pressed_item, point)
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            item, self.press, self.pressed_item = self.pressed_item, None, None
            if self.panel.ghost is not None and item is not None:
                self.panel.finish_drag(item, event.globalPosition().toPoint())
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            index = self.indexAt(event.position().toPoint())
            self.panel.cancel_drag()
            if index.isValid():
                self.panel.quick_place.emit(index.data(_AssetModel.item_role)["id"])
                return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.panel.cancel_drag()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space) and self.currentIndex().isValid():
            self.panel.quick_place.emit(self.currentIndex().data(_AssetModel.item_role)["id"])
        else:
            super().keyPressEvent(event)


class LibraryPanel(QWidget):
    save_requested = Signal()
    save_clipboard_requested = Signal()
    import_tags_requested = Signal(str)
    s7_requested = Signal()
    place_requested = Signal(str, int, int)
    quick_place = Signal(str)
    theme_changed = Signal(str)
    import_requested = Signal(str)
    recent_requested = Signal()
    drag_started = Signal()
    manage_requested = Signal(str, str)
    _decoded = Signal(object, QImage)
    THUMBNAIL_LIMIT = 200

    def __init__(self, inbox):
        super().__init__()
        self.setObjectName("library")
        self.setStyleSheet(_STYLE)
        self.inbox = Path(inbox).resolve()
        self.items = []
        self.ghost = None
        self.category = "全部"
        self.recent = []
        self.packs = {}
        self._search_keys = {}
        self._pixmaps = OrderedDict()
        self._pending = OrderedDict()
        self._decoding = set()
        self._decoded.connect(self._store_thumbnail, Qt.ConnectionType.QueuedConnection)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._render)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 10, 6, 9)
        layout.setSpacing(5)
        tools = QHBoxLayout()
        tools.setSpacing(6)
        self.search = QLineEdit()
        self.search.setObjectName("assetSearch")
        self.search.setPlaceholderText("搜索素材")
        self.search.setAccessibleName("搜索素材")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedHeight(32)
        tools.addWidget(self.search, 1)
        self.plc_button = QPushButton("PLC")
        self.plc_button.setToolTip("外部 PLC 变量关联中心")
        self.plc_button.setFixedSize(40, 32)
        tools.addWidget(self.plc_button)
        self.add_button = QPushButton("+")
        self.add_button.setObjectName("assetAdd")
        self.add_button.setFixedSize(32, 32)
        self.add_button.setAccessibleName("添加素材")
        self.add_button.setToolTip("添加素材")
        menu = QMenu(self.add_button)
        self.save_clipboard_action = menu.addAction("保存剪贴板")
        self.save_clipboard_action.triggered.connect(self.save_clipboard_requested)
        self.save_button = menu.addAction("收藏当前页")
        self.save_button.triggered.connect(self.save_requested)
        self.import_button = menu.addAction("导入目录")
        self.import_button.triggered.connect(self._choose_folder)
        self.import_tags_action = menu.addAction("导入点表")
        self.import_tags_action.triggered.connect(self._choose_tags)
        self.s7_action = menu.addAction("西门子变量关联")
        self.s7_action.triggered.connect(self.s7_requested)
        self.add_button.setMenu(menu)
        tools.addWidget(self.add_button)
        layout.addLayout(tools)
        pack_tools = QHBoxLayout()
        pack_tools.setSpacing(1)
        self.pack_box = _AssetChoice("素材包", 48)
        self.filters = QButtonGroup(self)
        for index, (category, label) in enumerate(zip(("全部", *CATEGORIES), ("全部", "导航", "按钮", "输入", "指示", "组合", "收藏"))):
            button = QPushButton(label)
            button.setObjectName("assetFilter")
            button.setAccessibleName(category)
            if label != category:
                button.setToolTip(category)
            button.setFixedSize(26, 26)
            button.setCheckable(True)
            button.setChecked(index == 0)
            self.filters.addButton(button, index)
            pack_tools.addWidget(button)
        self.filters.buttonClicked.connect(self._filter)
        pack_tools.addStretch(1)
        pack_tools.addWidget(self.pack_box)
        layout.addLayout(pack_tools)
        self.search.textChanged.connect(lambda: self._search_timer.start())
        self.view = _AssetView(self)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._context_menu)
        self._paste_shortcut = QShortcut(QKeySequence("Ctrl+V"), self.view)
        self._paste_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._paste_shortcut.activated.connect(self.save_clipboard_requested)
        self._save_clipboard_shortcut = QShortcut(QKeySequence("Ctrl+Shift+V"), self)
        self._save_clipboard_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._save_clipboard_shortcut.activated.connect(self.save_clipboard_requested)
        self.model = _AssetModel(self.view)
        self.view.setModel(self.model)
        self.view.setItemDelegate(_AssetDelegate(self))
        self.pack_box.currentIndexChanged.connect(self._render)
        self.pack_box.activated.connect(self._activate_pack)
        self._empty = QLabel()
        self._empty.setObjectName("assetMessage")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setWordWrap(True)
        layout.addWidget(self._empty)
        self._empty.hide()
        layout.addWidget(self.view, 1)
        self.rebind_progress = QWidget()
        progress = QHBoxLayout(self.rebind_progress)
        progress.setContentsMargins(0, 0, 0, 0)
        self.rebind_count = QLabel()
        self.rebind_count.setObjectName("rebindCount")
        self.rebind_count.setWordWrap(True)
        self.rebind_count.setTextFormat(Qt.TextFormat.PlainText)
        self.stop_rebind = QPushButton("停止后续换绑")
        self.stop_rebind.setObjectName("stopRebind")
        self.stop_rebind.setToolTip("若当前控件已开始修改，将等待该件回读，再停止后续操作。")
        progress.addWidget(self.rebind_count, 1)
        progress.addWidget(self.stop_rebind)
        layout.addWidget(self.rebind_progress)
        self.rebind_progress.hide()
        self.status = QLabel()
        self.status.setObjectName("assetMessage")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.status)
        self.status.hide()
        self.set_packs([])

    @property
    def theme(self):
        return DEFAULT_THEME

    def _context_menu(self, point):
        item = self.view.indexAt(point).data(_AssetModel.item_role)
        if not item or not item['id'].startswith(('saved-', 'clip-')):
            return
        menu = self._management_menu(item)
        try:
            menu.exec(self.view.viewport().mapToGlobal(point))
        finally:
            menu.deleteLater()

    def _management_menu(self, item):
        menu = QMenu(self.view)
        for title, action in [('重命名', 'rename'), ('移至分类', 'move'), ('删除', 'delete')]:
            menu.addAction(title).triggered.connect(
                lambda checked=False, action=action: self.manage_requested.emit(item['id'], action))
        return menu

    def _change_theme(self):
        self.cancel_drag()
        self.view.setEnabled(False)
        self.theme_changed.emit(self.theme)

    def _choose_folder(self):
        if folder := QFileDialog.getExistingDirectory(self, "导入素材目录"):
            self.import_requested.emit(folder)

    def set_feedback(self, text=""):
        self.status.setText(text)
        self.status.setToolTip(text)
        self.status.setVisible(bool(text))

    def set_packs(self, packs):
        self.packs = {pack["pack_id"]: pack for pack in packs}
        current = self.pack_box.currentData()
        self.pack_box.blockSignals(True)
        self.pack_box.clear()
        options = [("全部素材", ""), ("最近用过", "recent"), ("内置精选", "builtin"), ("我的收藏", "favorites")]
        options += [(pack["name"], ident) for ident, pack in self.packs.items()
                    if ident not in ("builtin", "favorites", "recent")]
        for label, ident in options:
            self.pack_box.addItem(label, ident)
        self.pack_box.setCurrentIndex(max(0, self.pack_box.findData(current)))
        self.pack_box.blockSignals(False)
        self.pack_box.refresh_caption()

    def _activate_pack(self):
        if self.pack_box.currentData() == "recent":
            self.recent_requested.emit()

    def set_recent(self, ids):
        self.recent = ids
        if self.pack_box.currentData() == "recent":
            self._render()

    def set_items(self, items, *, packs=None, recent=None, search_keys=None):
        self.cancel_drag()
        self.items = items
        self._search_keys = search_keys if search_keys is not None else {
            item["id"]: search_text(item) for item in items
        }
        if packs is not None:
            self.set_packs(packs)
        if recent is not None:
            self.recent = recent
        self.view.setEnabled(True)
        self._search_timer.stop()
        self._render()

    def _filter(self, button):
        self.category = ("全部", *CATEGORIES)[self.filters.id(button)]
        self._search_timer.stop()
        self._render()

    def _render(self):
        terms = self.search.text().casefold().split()
        pack = self.pack_box.currentData()
        entries = self.items
        if pack == "recent":
            by_id = {item["id"]: item for item in entries}
            entries = [by_id[ident] for ident in self.recent if ident in by_id]
        elif pack:
            entries = [item for item in entries if item.get("pack_id") == pack]
        visible = [item for item in entries if self.category in ("全部", item["category"])
                   and all(term in self._search_keys[item["id"]] for term in terms)]
        favorites = self.category == '我的收藏' or pack == 'favorites'
        self._empty.setText('在组态软件中 Ctrl+C 复制控件，切回此处按 Ctrl+V 即可原样保存'
                            if favorites and not terms else '没有匹配的素材')
        self._empty.setVisible(not visible)
        if visible != self.model.items:
            self.cancel_drag()
            self._pending.clear()
            self.model.replace(visible)

    def thumbnail(self, item):
        key = item["preview_png"], tuple(item.get("preview_revision", ()))
        if key in self._pixmaps:
            self._pixmaps.move_to_end(key)
            return self._pixmaps[key]
        if key not in self._decoding and key not in self._pending:
            self._pending[key] = None
            if len(self._pending) > 24:
                self._pending.popitem(last=False)
            self._start_thumbnail()
        return QPixmap()

    def _start_thumbnail(self):
        if not self._pending or len(self._decoding) >= 2:
            return
        key, _ = self._pending.popitem(last=True)
        self._decoding.add(key)
        inbox, decoded = self.inbox, self._decoded

        def decode():
            image = QImage()
            try:
                path = (inbox / key[0]).resolve()
                if path.is_relative_to(inbox):
                    reader = QImageReader(str(path), b"PNG")
                    size = reader.size()
                    if size.isValid():
                        reader.setScaledSize(size.scaled(QSize(116, 53), Qt.AspectRatioMode.KeepAspectRatio))
                        image = reader.read()
            except (OSError, RuntimeError):
                pass
            try:
                decoded.emit(key, image)
            except RuntimeError:
                pass  # The material panel may have closed during thumbnail loading.

        QThreadPool.globalInstance().start(QRunnable.create(decode))

    def _store_thumbnail(self, key, image):
        self._decoding.discard(key)
        self._pixmaps[key] = QPixmap.fromImage(image)
        while len(self._pixmaps) > self.THUMBNAIL_LIMIT:
            self._pixmaps.popitem(last=False)
        self._start_thumbnail()
        self.view.viewport().update()

    def begin_drag(self, item, point):
        self.ghost = DragGhost(self.thumbnail(item), item["name"], self)
        self.ghost.follow(point)
        self.ghost.show()
        self.view.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
        self.drag_started.emit()

    def cancel_drag(self):
        if self.ghost is not None:
            self.ghost.hide()
            self.ghost.deleteLater()
            self.ghost = None
        self.view.press = self.view.pressed_item = None
        self.view.viewport().setCursor(Qt.CursorShape.OpenHandCursor)

    def finish_drag(self, item, point):
        self.cancel_drag()
        if QApplication.platformName() == "windows":
            physical = wintypes.POINT()
            if ctypes.windll.user32.GetPhysicalCursorPos(ctypes.byref(physical)):
                point = QPoint(physical.x, physical.y)
        self.place_requested.emit(item["id"], point.x(), point.y())

    def _choose_tags(self):
        filename, _ = QFileDialog.getOpenFileName(self, "导入点表", "", "点表 (*.xlsx *.csv *.tsv *.sdf *.tpy *.xml *.txt)")
        if filename:
            self.import_tags_requested.emit(filename)

    def hideEvent(self, event):
        self.cancel_drag()
        self._pending.clear()
        super().hideEvent(event)
