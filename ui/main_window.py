"""Minimalist frameless floating bridge for EasyBuilder Pro (Linear / Apple Notes inspired)."""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QAction, QFont, QFontDatabase
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QInputDialog,
    QDialog,
    QDialogButtonBox,
    QLineEdit,
    QComboBox,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QStackedWidget,
    QPushButton,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from server.api_mcp_server import mcp_client_config
from core.asset_library import save_canvas_as_template, save_clipboard_to_library, CATEGORIES
from core.copper_price import copper_easter_egg, fetch_copper_quote
from core.plc_tags import PLCTagStore
from core.prompt_templates import PROMPT_TEMPLATES
from core.asset_providers import search_text
from core.public_messages import public_text
from ui.floating_orb import FloatingOrb, build_app_icon
from ui.library_panel import LibraryPanel
from ui.palette import MENU_STYLE, MUTED, style

RESTART_EXIT_CODE = 42

STYLE = style("""
QMainWindow {
    background: transparent;
}
QFrame#shell {
    background: $background;
    border: 1px solid $line;
    border-radius: 12px;
}
QWidget#header, QWidget#body, QLabel {
    background: transparent;
    color: $text;
    font-family: "Segoe UI", "Microsoft YaHei UI", sans-serif;
    font-size: 13px;
}
QFrame#hairline {
    background: $line;
    max-height: 1px;
    min-height: 1px;
}
QLabel#brand {
    color: $text;
    font-size: 13.5px;
    font-weight: 600;
}
QLabel#meta {
    color: $muted;
    font-size: 12px;
}
QLabel#mono {
    color: $muted;
    font-family: "Cascadia Code", "Consolas", monospace;
    font-size: 11.5px;
}
QPushButton#primary {
    background: $text;
    border: none;
    border-radius: 8px;
    color: $background;
    font-size: 12.5px;
    font-weight: 600;
    padding: 0 12px;
}
QPushButton#primary:hover { background: #FFFFFF; }
QPushButton#primary:pressed { background: #D4D4D8; }
QPushButton#ghost, QPushButton#sectionTab {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    color: $muted;
    font-size: 12px;
    font-weight: 500;
    padding: 3px 7px;
}
QPushButton#sectionTab { padding: 3px 8px; }
QPushButton#ghost:hover, QPushButton#sectionTab:hover { background: $surface; color: $text; }
QPushButton#sectionTab:checked { background: $selected; color: $text; }
QPushButton#ghost:disabled { color: $focus; }
QPushButton#copperQuote {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 0;
}
QPushButton#copperQuote:hover { background: $surface; }
QPushButton#copperQuote:focus { border-color: $focus; }
QPushButton#icon_btn, QPushButton#close_btn {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    color: $muted;
    font-size: 13px;
    padding: 0;
}
QPushButton#icon_btn:hover, QPushButton#icon_btn:checked, QPushButton#close_btn:hover {
    color: $text; background: $selected;
}
QPushButton#sectionTab:focus, QPushButton#ghost:focus, QPushButton#icon_btn:focus, QPushButton#close_btn:focus {
    border-color: $focus;
}
QPushButton#primary:focus { border: 2px solid $focus; }
QPlainTextEdit#log {
    background: transparent;
    border: none;
    color: $muted;
    padding: 0;
    selection-background-color: $selected;
}
QScrollBar:vertical {
    background: transparent;
    width: 5px;
    margin: 0;
}
QScrollBar::handle:vertical {
    background: $selected;
    border-radius: 2px;
    min-height: 20px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
""") + MENU_STYLE


class FunctionWorker(QThread):
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, function, parent=None):
        super().__init__(parent)
        self.function = function

    def run(self):
        try:
            self.succeeded.emit(self.function())
        except Exception as exc:
            self.failed.emit(public_text(exc))


class DraggableHeader(QWidget):
    double_clicked = Signal()

    def __init__(self, window: QMainWindow):
        super().__init__(window)
        self._window = window
        self._drag_offset: QPoint | None = None
        self.setObjectName("header")
        self.setCursor(Qt.CursorShape.SizeAllCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self._window.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self._window.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._drag_offset is not None:
            self._drag_offset = None
            if hasattr(self._window, "snap_if_near_edge"):
                self._window.snap_if_near_edge()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class MainWindow(QMainWindow):
    EDGE_SNAP_PX = 28
    library_progress = Signal(str)

    def __init__(self, executor, server_thread, api_key, vision_parser=None, *, copper_fetcher=None):
        super().__init__()
        if not QFontDatabase.families():
            fonts = Path(os.environ.get("WINDIR") or os.environ.get("SystemRoot", "")) / "Fonts"
            for name in ("segoeui.ttf", "msyh.ttc", "consola.ttf", "seguisym.ttf", "seguiemj.ttf"):
                path = fonts / name
                if path.is_file():
                    QFontDatabase.addApplicationFont(str(path))

        self.executor, self.server_thread, self.api_key = executor, server_thread, api_key
        self.vision_parser = vision_parser
        self._workers = set()
        self._status_worker = None
        self._closing = False
        self._restart_requested = False
        self._collapsed = False
        self._last_online = False
        self._last_env_state = None
        self._template_count = None
        self._refresh_templates_pending = False
        self.asset_library = server_thread.app.state.asset_library
        self.backend_manager = server_thread.app.state.backend_manager
        self._copper_fetcher = copper_fetcher
        self._library_loading = False
        self._library_cache = {}
        self._library_revision = 0
        self._library_operation = False

        self.setWindowTitle("Maii AI")
        self.setWindowIcon(build_app_icon(online=False, busy=False))
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Window
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.resize(320, 440)
        self.setMinimumSize(296, 360)
        self.setStyleSheet(STYLE)

        shell = QFrame()
        shell.setObjectName("shell")
        root = QVBoxLayout(shell)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.setCentralWidget(shell)

        self.title_bar = DraggableHeader(self)
        self.title_bar.setFixedHeight(42)
        self.title_bar.double_clicked.connect(self.collapse_to_orb)
        hb = QHBoxLayout(self.title_bar)
        hb.setContentsMargins(12, 0, 8, 0)
        hb.setSpacing(5)

        self.status_dot = QLabel("●")
        self.status_dot.setStyleSheet(f"color: {MUTED}; font-size: 9px;")
        self.status_dot.setAccessibleName("连接状态")
        hb.addWidget(self.status_dot)

        brand = QLabel("Maii AI")
        brand.setObjectName("brand")
        hb.addWidget(brand)
        hb.addStretch()

        self.pages = QStackedWidget()
        self.sections = QButtonGroup(self)
        sections = QHBoxLayout()
        sections.setSpacing(2)
        for index, label in enumerate(("状态", "素材库")):
            button = QPushButton(label)
            button.setObjectName("sectionTab")
            button.setCheckable(True)
            button.setChecked(index == 0)
            self.sections.addButton(button, index)
            sections.addWidget(button)
        self.sections.idClicked.connect(self.pages.setCurrentIndex)
        hb.addLayout(sections)
        hb.addStretch()

        self.pin_button = QPushButton("◈")
        self.pin_button.setObjectName("icon_btn")
        self.pin_button.setCheckable(True)
        self.pin_button.setChecked(True)
        self.pin_button.setFixedSize(26, 26)
        self.pin_button.setToolTip("置顶")
        self.pin_button.setAccessibleName("置顶")
        self.pin_button.toggled.connect(self.set_topmost)
        hb.addWidget(self.pin_button)

        self.collapse_button = QPushButton("—")
        self.collapse_button.setObjectName("icon_btn")
        self.collapse_button.setFixedSize(26, 26)
        self.collapse_button.setToolTip("收起")
        self.collapse_button.setAccessibleName("收起")
        self.collapse_button.clicked.connect(self.collapse_to_orb)
        hb.addWidget(self.collapse_button)

        self.close_button = QPushButton("×")
        self.close_button.setObjectName("close_btn")
        self.close_button.setFixedSize(26, 26)
        self.close_button.setToolTip("关闭")
        self.close_button.setAccessibleName("关闭")
        self.close_button.clicked.connect(self.close)
        hb.addWidget(self.close_button)
        root.addWidget(self.title_bar)
        root.addWidget(self._hairline())
        root.addWidget(self.pages, 1)

        # Body: flat, breathable, zero nested boxes
        body = QWidget()
        body.setObjectName("body")
        vb = QVBoxLayout(body)
        vb.setContentsMargins(14, 12, 14, 12)
        vb.setSpacing(10)
        self.pages.addWidget(body)
        self.library_panel = LibraryPanel(self.asset_library.inbox)
        self.pages.addWidget(self.library_panel)
        self.pages.currentChanged.connect(self._library_tab_changed)
        self.library_panel.save_requested.connect(self._save_library_page)
        self.library_panel.save_clipboard_requested.connect(self._save_library_clipboard)
        self.library_panel.manage_requested.connect(self._manage_library_item)
        self.library_panel.drag_started.connect(self._warm_library_drop)
        self.library_panel.place_requested.connect(self._drop_library_item)
        self.library_panel.quick_place.connect(self._quick_place_library_item)
        self.library_panel.theme_changed.connect(self._load_library)
        self.library_panel.import_requested.connect(self._import_library_folder)
        self.library_panel.import_tags_requested.connect(self._import_tags)
        self.library_panel.s7_requested.connect(self._open_s7)
        self.library_panel.plc_button.clicked.connect(self._open_plc)
        self._plc_dialog = None
        self._s7_dialog = None
        self.library_panel.recent_requested.connect(self._refresh_library_recent)
        self.library_progress.connect(self.append_log, Qt.ConnectionType.QueuedConnection)

        # Row 1: EBPro status + template count
        eb_row = QHBoxLayout()
        eb_row.setSpacing(8)
        self.eb_status = QLabel("EasyBuilder Pro")
        eb_row.addWidget(self.eb_status)
        eb_row.addStretch()
        self.eb_meta = QLabel("检测中")
        self.eb_meta.setObjectName("meta")
        eb_row.addWidget(self.eb_meta)
        vb.addLayout(eb_row)

        self.copper_button = QPushButton()
        self.copper_button.setObjectName("copperQuote")
        self.copper_button.setAccessibleName("刷新今日铜价")
        self.copper_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copper_button.setToolTip("点击刷新今日铜价")
        copper_row = QHBoxLayout(self.copper_button)
        copper_row.setContentsMargins(0, 1, 0, 1)
        copper_row.addWidget(QLabel("今日铜价"))
        copper_row.addStretch()
        self.copper_meta = QLabel("点击刷新")
        self.copper_meta.setObjectName("meta")
        copper_row.addWidget(self.copper_meta)
        for label in self.copper_button.findChildren(QLabel):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.copper_button.clicked.connect(lambda: self.refresh_copper(manual=True))
        vb.addWidget(self.copper_button)

        # Row 2: MCP endpoint + inline actions (toggle / restart)
        mcp_row = QHBoxLayout()
        mcp_row.setSpacing(4)
        self.endpoint = QLabel(f"127.0.0.1:{server_thread.port}/mcp")
        self.endpoint.setObjectName("mono")
        self.endpoint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        mcp_row.addWidget(self.endpoint, 1)
        self.service_button = QPushButton("停止")
        self.service_button.setObjectName("ghost")
        self.service_button.clicked.connect(self.toggle_service)
        mcp_row.addWidget(self.service_button)
        self.restart_button = QPushButton("↻")
        self.restart_button.setObjectName("ghost")
        self.restart_button.setToolTip("重启")
        self.restart_button.setAccessibleName("重启服务")
        self.restart_button.clicked.connect(self.request_restart)
        mcp_row.addWidget(self.restart_button)
        vb.addLayout(mcp_row)

        actions = QHBoxLayout()
        actions.setSpacing(4)
        self.copy_button = QPushButton("复制 MCP 配置")
        self.copy_button.setObjectName("primary")
        self.copy_button.setFixedHeight(34)
        self.copy_button.clicked.connect(self.copy_mcp_config)
        actions.addWidget(self.copy_button, 1)
        self.install_mcp_button = QPushButton('一键接入')
        self.install_mcp_button.setObjectName('ghost')
        self.install_mcp_button.setFixedHeight(34)
        self.install_mcp_button.clicked.connect(self.install_mcp_clients)
        actions.addWidget(self.install_mcp_button)
        self.prompt_menu = QMenu("话术", self)
        self.prompt_menu.setStyleSheet(MENU_STYLE)
        for title, prompt in PROMPT_TEMPLATES:
            action = self.prompt_menu.addAction(title)
            action.triggered.connect(lambda checked=False, t=title, p=prompt: self.copy_prompt(t, p))
        self.prompt_button = QPushButton("话术")
        self.prompt_button.setObjectName("ghost")
        self.prompt_button.setAccessibleName("复制常用 AI 话术")
        self.prompt_button.setMenu(self.prompt_menu)
        actions.addWidget(self.prompt_button)
        self.clear_log_button = QPushButton("清空")
        self.clear_log_button.setObjectName("ghost")
        self.clear_log_button.setAccessibleName("清空日志")
        self.clear_log_button.setToolTip("清空日志")
        self.clear_log_button.clicked.connect(lambda: self.log_view.clear())
        actions.addWidget(self.clear_log_button)
        vb.addLayout(actions)
        vb.addWidget(self._hairline())

        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("log")
        self.log_view.setReadOnly(True)
        self.log_view.setFont(QFont("Cascadia Code", 9))
        self.log_view.setMaximumBlockCount(1000)
        self.log_view.setAccessibleName("活动日志")
        vb.addWidget(self.log_view, 1)

        # Floating orb & system tray
        self.orb = FloatingOrb()
        self.orb.prompt_menu = self.prompt_menu
        self.orb.place_default()
        self.orb.clicked.connect(self.expand_from_orb)
        self.orb.status_requested.connect(lambda: self.expand_from_orb(0))
        self.orb.library_requested.connect(lambda: self.expand_from_orb(1))
        self.orb.copy_mcp_requested.connect(self.copy_mcp_config)
        self.orb.toggle_service_requested.connect(self.toggle_service)
        self.orb.quit_requested.connect(self.close)

        self.tray = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(build_app_icon(online=False, busy=False), self)
            self.tray.setToolTip("Maii AI")
            menu = QMenu()
            menu.setStyleSheet(MENU_STYLE)
            for label, handler in (
                ("展开 / 收起", self.toggle_floating_mode),
                ("复制 MCP 配置", self.copy_mcp_config),
                ('一键配置 AI 客户端', self.install_mcp_clients),
                ("靠右贴边", self.dock_right),
                ("刷新模板", self.refresh_template_status),
                ("重启", self.request_restart),
            ):
                act = QAction(label, menu)
                act.triggered.connect(handler)
                menu.addAction(act)
            menu.addMenu(self.prompt_menu)
            menu.addSeparator()
            act_quit = QAction("退出", menu)
            act_quit.triggered.connect(self.close)
            menu.addAction(act_quit)
            self.tray.setContextMenu(menu)
            self.tray.activated.connect(self._on_tray_activated)
            self.tray.show()

        self.set_opacity_percent(96)
        self.dock_right()

        self.server_thread.log.connect(self.append_log)
        self.server_thread.state_changed.connect(self.on_service_state)
        self.server_thread.finished.connect(self.on_server_finished)
        if hasattr(self.server_thread, "restart_requested"):
            self.server_thread.restart_requested.connect(self.request_restart)

        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.poll_environment)
        self.timer.start()
        QTimer.singleShot(0, self.poll_environment)
        if self._copper_fetcher is not None:
            QTimer.singleShot(0, self.refresh_copper)

    def refresh_copper(self, *, manual=False):
        if self._closing or not self.copper_button.isEnabled():
            return
        self.copper_button.setEnabled(False)
        self.copper_meta.setText("刷新中…")
        self.copper_meta.setStyleSheet("")

        def completed(quote):
            if self._closing:
                return
            self.copper_button.setEnabled(True)
            tip = "点击刷新今日铜价"
            if quote is None:
                self.copper_meta.setText("暂不可用")
                tip = "行情与本地缓存暂不可用。点击重新获取铜价。"
            else:
                price = f"¥{quote['price']:,.0f}/吨"
                percent = quote["change_pct"]
                percent_text = f"{percent:+.2f}%" if percent else "0.00%"
                suffix = " · 缓存" if quote["cached"] else ""
                self.copper_meta.setText(f"{price} {percent_text}{suffix}")
                color = "#F87171" if percent > 0 else "#34D399" if percent < 0 else MUTED
                self.copper_meta.setStyleSheet(f"color: {color};")
                name = "沪铜连续" if quote["name"] == "铜连续" else quote["name"]
                tip = (f"{name} · {price}（约 ¥{quote['price_kg']:.2f}/kg）\n"
                       f"今开 {quote['open']:,.0f}　最高 {quote['high']:,.0f}\n"
                       f"最低 {quote['low']:,.0f}　昨结 {quote['previous']:,.0f}\n"
                       f"涨跌额 {quote['change']:+,.0f} 元/吨（{percent_text}）\n"
                       f"更新时间 {quote['updated_at']}{suffix}\n{tip}")
            self.copper_button.setToolTip(tip)
            self.copper_button.setAccessibleDescription(tip)
            if manual:
                self.append_log(copper_easter_egg(quote))

        self._launch(self._copper_fetcher or fetch_copper_quote, completed, lambda _: completed(None))

    @staticmethod
    def _hairline():
        line = QFrame()
        line.setObjectName("hairline")
        return line

    @property
    def restart_requested(self) -> bool:
        return self._restart_requested

    def request_restart(self):
        if self._closing:
            return
        self._restart_requested = True
        self.append_log("正在重启…")
        self.close()

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.toggle_floating_mode()

    def set_opacity_percent(self, percent: int):
        clamped = max(55, min(100, int(percent)))
        self.setWindowOpacity(clamped / 100.0)

    def snap_if_near_edge(self):
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        x, y = self.x(), self.y()
        if abs(x - area.left()) <= self.EDGE_SNAP_PX:
            x = area.left() + 8
        elif abs((x + self.width()) - area.right()) <= self.EDGE_SNAP_PX:
            x = area.right() - self.width() - 8
        y = max(area.top() + 8, min(y, max(area.top() + 8, area.bottom() - self.height() - 8)))
        self.move(x, y)

    def collapse_to_orb(self):
        self.orb.hide_sub_orbs()
        if self._closing or self._collapsed:
            return
        self._collapsed = True
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            on_left = (self.x() + self.width() // 2) < area.center().x()
            orb_y = max(area.top() + 12, min(self.y() + 24, area.bottom() - self.orb.height() - 12))
            self.orb.move(self.x(), orb_y)
            self.orb.snap_to_edge("left" if on_left else "right")
        self.hide()
        self.orb.show()
        self.orb.raise_()

    def expand_from_orb(self, section: int | None = None):
        if self._closing:
            return
        self._collapsed = False
        screen = self.orb.screen() or self.screen() or QApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            on_left = (self.orb.x() + self.orb.width() // 2) < area.center().x()
            target_x = area.left() + 8 if on_left else area.right() - self.width() - 8
            target_y = max(area.top() + 8, min(self.orb.y() - 24, max(area.top() + 8, area.bottom() - self.height() - 8)))
            self.move(target_x, target_y)
        self.orb.hide()
        if section in (0, 1):
            self.sections.button(section).setChecked(True)
            self.pages.setCurrentIndex(section)
        self.show()
        self.raise_()
        self.activateWindow()

    def toggle_floating_mode(self):
        if self._collapsed or not self.isVisible():
            self.expand_from_orb()
        else:
            self.collapse_to_orb()

    def append_log(self, message):
        self.log_view.appendPlainText(f"{datetime.now():%H:%M:%S}  {public_text(message)}")
        bar = self.log_view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _library_tab_changed(self, index):
        if index == 1:
            self._load_library()

    def _load_library(self, theme=None):
        if self._closing:
            return
        panel = self.library_panel
        theme = theme or panel.theme
        if result := self._library_cache.get(theme):
            if panel.items is not result["items"] or not panel.view.isEnabled():
                panel.set_items(result["items"], packs=result["packs"], search_keys=result["search_keys"])
            return
        if self._library_loading:
            return
        revision = self._library_revision
        self._library_loading = True
        panel.set_feedback("正在读取素材…")

        def loaded(result):
            self._library_loading = False
            if self._closing:
                return
            if revision == self._library_revision:
                self._library_cache[theme] = result
                panel.set_recent(result["recent_ids"])
                if panel.theme == theme:
                    panel.set_items(result["items"], packs=result["packs"], search_keys=result["search_keys"])
                    if panel.status.text() == "正在读取素材…":
                        panel.set_feedback()
                    return
            self._load_library()

        def failed(message):
            self._library_loading = False
            if not self._closing and (panel.theme != theme or revision != self._library_revision):
                self._load_library()
                return
            panel.set_feedback("素材读取失败")
            self.append_log(f"素材读取失败：{message}")

        def load():
            result = self.asset_library.list_page(theme=theme, limit=None)
            result["search_keys"] = {item["id"]: search_text(item) for item in result["items"]}
            return result

        self._launch(load, loaded, failed)

    def _refresh_library(self):
        self._library_revision += 1
        self._library_cache.clear()
        self._load_library()

    def _refresh_library_recent(self):
        if not self._closing:
            self._launch(self.asset_library.recent_ids, self.library_panel.set_recent)

    def _run_library_action(self, action, on_result, *, pending_message="", on_error=None):
        if self._closing or self._library_operation:
            return
        panel = self.library_panel

        def busy(value):
            self._library_operation = value
            for item in (panel.plc_button, panel.add_button, panel.save_button, panel.save_clipboard_action,
                         panel.import_button, panel.import_tags_action, panel.s7_action):
                item.setEnabled(not value)

        busy(True)
        if pending_message:
            panel.set_feedback(pending_message)

        def completed(result):
            busy(False)
            if pending_message and panel.status.text() == pending_message:
                panel.set_feedback()
            on_result(result)

        def failed(message):
            busy(False)
            panel.set_feedback(message)
            self.append_log(f"素材操作失败：{message}")
            if on_error:
                on_error(message)

        self._launch(action, completed, failed)

    def _report_placement(self, result):
        if result:
            if result.get("ok") is False:
                message = result["message"]
            elif result.get("clipboard_only"):
                message = f"已复制「{result['name']}」"
            else:
                message = f"已放置「{result['name']}」至 ({result['x']}, {result['y']})"
            self.library_panel.set_feedback(message)
            self._refresh_library_recent()
            self.append_log(message)
            for warning in result.get("warnings", []):
                self.append_log(warning)

    def _drop_library_item(self, item_id, x, y):
        theme = self.library_panel.theme

        def place():
            backend = self.backend_manager.backend_for_screen_point(x, y)
            if backend:
                return backend.drop_library_item(self.asset_library, item_id, x, y, theme=theme,
                                                 progress_callback=self.library_progress.emit)

        self._run_library_action(place, self._report_placement)

    def _quick_place_library_item(self, item_id):
        theme = self.library_panel.theme

        def place():
            item = self.asset_library.get(item_id,theme=theme)
            brand = item.get("clipboard_brand")
            backend = (self.backend_manager.backends.get(brand) if brand else None) or self.backend_manager.detect_active_backend()
            if backend is None:
                raise ValueError("请先在组态软件中打开目标工程和画布。")
            return backend.place_library_item(self.asset_library, item_id, 40, 60, theme=theme,
                                              progress_callback=self.library_progress.emit)

        self._run_library_action(place, self._report_placement, pending_message="正在放置素材…")

    def _open_plc(self):
        if self._closing or self._library_operation:
            return
        if self._plc_dialog is None:
            from ui.plc_dialog import PLCDialog
            self._plc_dialog = PLCDialog(self, PLCTagStore(self.asset_library.inbox),
                                         self.backend_manager.backends["weintek"])
        self._plc_dialog.open()
        self._plc_dialog.refresh()

    def _open_s7(self):
        if self._closing or self._library_operation:
            return
        if self._s7_dialog is None:
            from ui.s7_dialog import S7Dialog
            self._s7_dialog = S7Dialog(self, PLCTagStore(self.asset_library.inbox),
                                       self.backend_manager.backends["weintek"])
        self._s7_dialog.open()
        self._s7_dialog.refresh()

    def _import_tags(self, filename):
        def imported(table):
            message = f"已导入点表「{table['name']}」：共 {table['total']} 点（位 {table['bit_count']} / 字 {table['word_count']}）"
            feedback = " ".join([message, *table.get("warnings", [])])
            self.append_log(" ".join(filter(None, (feedback, table.get("weintek_csv_note")))))
            self.library_panel.set_feedback(feedback)
        self._run_library_action(
            lambda: PLCTagStore(self.asset_library.inbox).import_local_file(filename), imported)

    def _import_library_folder(self, folder):
        def imported(pack):
            self.append_log(f"已导入「{pack['name']}」的 {pack['item_count']} 项素材")
            self._refresh_library()

        self._run_library_action(lambda: self.asset_library.import_local_folder(folder), imported)

    def _save_library_page(self):
        if self._library_operation:
            return
        name, accepted = QInputDialog.getText(self, "收藏当前页", "素材名称")
        if not accepted:
            return

        def saved(item):
            self.library_panel.set_feedback(f"已收藏「{item['name']}」")
            for warning in item["warnings"]:
                self.append_log(warning)
            self._refresh_library()

        self._run_library_action(lambda: save_canvas_as_template(self.executor, name), saved)

    def _warm_library_drop(self):
        from core.canvas_drop import warm_canvas_drop
        self._launch(lambda: warm_canvas_drop(self.executor), on_failure=lambda _: None)

    def _manage_library_item(self, item_id, action):
        if self._library_operation:
            return
        item = next((i for i in self.library_panel.items if i['id'] == item_id), None)
        if item is None:
            return
        if action == 'rename':
            value, accepted = QInputDialog.getText(self, '重命名', '素材名称', text=item['name'])
            operation = lambda: self.asset_library.rename_item(item_id, value)
        elif action == 'move':
            value, accepted = QInputDialog.getItem(self, '移至分类', '分类', list(CATEGORIES),
                                                 CATEGORIES.index(item['category']), False)
            operation = lambda: self.asset_library.move_item(item_id, value)
        elif action == 'delete':
            accepted = QMessageBox.question(self, '删除素材', f'删除「{item["name"]}」？') == QMessageBox.StandardButton.Yes
            operation = lambda: self.asset_library.delete_item(item_id)
        else:
            return
        if accepted:
            self._run_library_action(operation, lambda _: self._refresh_library())

    def _save_library_clipboard(self):
        if self._library_operation:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("保存剪贴板")
        dialog.setFixedWidth(280)
        layout = QVBoxLayout(dialog)
        name = QLineEdit()
        name.setPlaceholderText("素材名称（留空自动命名）")
        name.setMaxLength(64)
        name.setAccessibleName("素材名称")
        category = QComboBox()
        category.addItems(CATEGORIES)
        current = self.library_panel.category
        category.setCurrentText(current if current in CATEGORIES else "我的收藏")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        for widget in (name, category, buttons):
            layout.addWidget(widget)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        title, group = name.text(), category.currentText()

        def saved(item):
            self.library_panel.set_feedback(f"已保存「{item['name']}」至素材库")
            self._refresh_library()

        self._run_library_action(
            lambda: save_clipboard_to_library(self.executor, self.asset_library, title, group), saved)

    def _launch(self, function, on_result=None, on_failure=None):
        worker = FunctionWorker(function, self)
        self._workers.add(worker)
        if on_result:
            worker.succeeded.connect(on_result, Qt.ConnectionType.QueuedConnection)
        worker.failed.connect(on_failure or (lambda message: self.append_log(f"失败：{message}")),
                              Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(lambda: self._workers.discard(worker))
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return worker

    def refresh_template_status(self):
        self._refresh_templates_pending = True
        self.poll_environment()

    def poll_environment(self):
        if self._closing or self._status_worker is not None or self.library_panel.ghost is not None:
            return
        template_count = None if self._refresh_templates_pending else self._template_count
        self._refresh_templates_pending = False

        def probe():
            count = template_count
            if count is None:
                count = len(self.executor.list_available_templates())
            return dict(self.server_thread.app.state.editor_environment(), template_count=count)

        self._status_worker = self._launch(probe, self.apply_environment)
        self._status_worker.finished.connect(lambda: setattr(self, "_status_worker", None))

    def apply_environment(self, status):
        backends = status.get("backends", {"weintek":dict(running=status.get("running",False),busy=status.get("busy",False))})
        weintek = backends["weintek"]
        online = bool(status.get("ebpro_running", weintek["running"]))
        busy = weintek["busy"]
        count = status["template_count"] if "template_count" in status else len(status["templates"])
        self._template_count = count
        state = (online, busy, count)
        problem = status.get("environment_error")
        version = status.get("editor_version")
        text = "环境异常" if problem else "执行中" if busy else "在线" if online else "未连接"
        hint = (problem or {}).get("message") or status.get("fast_path_reason") or ""
        label = "EasyBuilder Pro"
        if version:
            channel = "高速可用" if status.get("fast_path_available") else "高速不可用"
            label = f"{version} · {channel}"
        self.eb_status.setText(label)
        self.eb_status.setToolTip(hint)
        self.eb_status.setAccessibleDescription(hint)
        self.eb_meta.setText(f"{text} · {count}")
        self.eb_meta.setToolTip(f"{count} 个可用模板")
        state_text = f"{text} · {hint}" if hint else text
        self.status_dot.setToolTip(state_text)
        self.status_dot.setAccessibleDescription(state_text)
        if state == self._last_env_state:
            return
        self._last_env_state = state
        self._last_online = online
        dot_color = "#60A5FA" if busy else ("#34D399" if online else MUTED)
        self.status_dot.setStyleSheet(f"color: {dot_color}; font-size: 9px;")
        self.orb.set_status(online=online, busy=busy)
        if self.tray is not None:
            self.tray.setIcon(build_app_icon(online=online, busy=busy))

    def copy_prompt(self, title, prompt):
        if self.executor.try_clipboard_action(lambda: QApplication.clipboard().setText(prompt)):
            self.append_log(f"已复制话术：「{title}」，可直接粘贴发送给 AI")
        else:
            self.append_log("剪贴板忙碌，请稍后再试。")

    def copy_mcp_config(self):
        config = mcp_client_config(self.api_key, self.server_thread.port)
        copied = self.executor.try_clipboard_action(
            lambda: QApplication.clipboard().setText(json.dumps(config, ensure_ascii=False, indent=2))
        )
        if copied:
            self.copy_button.setText("已复制 ✓")
            QTimer.singleShot(1400, lambda: self.copy_button.setText("复制 MCP 配置"))
        else:
            self.append_log("剪贴板忙碌，请稍后再试。")
        return copied

    def install_mcp_clients(self):
        from core.mcp_installer import install_mcp_to_detected_clients
        if not self.install_mcp_button.isEnabled():
            return
        self.install_mcp_button.setEnabled(False)
        config = mcp_client_config(self.api_key,self.server_thread.port)
        def completed(result):
            self.install_mcp_button.setEnabled(True)
            if result['installed']:
                clients = '、'.join(result['installed'])
                self.append_log(f'已自动配置 AI 客户端：{clients}（重启客户端即可连接）')
            for warning in result['warnings']:
                self.append_log(warning)
            if not result['detected'] and self.copy_mcp_config():
                self.append_log('配置已复制。1. 打开客户端的 MCP 设置；2. 从剪贴板导入配置。')
        def failed(message):
            self.install_mcp_button.setEnabled(True)
            self.append_log(message)
        self._launch(lambda:install_mcp_to_detected_clients(config),completed,failed)

    def dock_right(self):
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        self.move(area.right() - self.width() - 8, area.top() + 12)

    def set_topmost(self, enabled):
        position = self.pos()
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
        if was_visible:
            self.show()
            self.move(position)

    def toggle_service(self):
        self.service_button.setEnabled(False)
        if self.server_thread.isRunning():
            self.server_thread.stop_service()
        else:
            self.server_thread.start_service()

    def on_service_state(self, running, detail):
        self.service_button.setText("停止" if running else "启动")
        self.service_button.setEnabled(not self._closing)
        if running:
            self.endpoint.setText(f"127.0.0.1:{self.server_thread.port}/mcp")
        elif detail:
            self.append_log(detail)

    def on_server_finished(self):
        self.service_button.setText("启动")
        self.service_button.setEnabled(not self._closing)

    def changeEvent(self, event):
        if event.type() == event.Type.WindowStateChange and self.isMinimized():
            QTimer.singleShot(0, self.collapse_to_orb)
        super().changeEvent(event)

    def closeEvent(self, event):
        self.orb.hide()
        if self._s7_dialog is not None:
            self._s7_dialog.request_stop()
        if self.server_thread.isRunning() or self._workers:
            event.ignore()
            if not self._closing:
                self._closing = True
                self.timer.stop()
                self.server_thread.stop_service()
                QTimer.singleShot(100, self._finish_close)
        else:
            self._closing = True
            self.timer.stop()
            if self.tray is not None:
                self.tray.hide()
            self.orb.close()
            event.accept()
            if self._restart_requested:
                QApplication.instance().exit(RESTART_EXIT_CODE)

    def _finish_close(self):
        if self.server_thread.isRunning() or self._workers:
            QTimer.singleShot(100, self._finish_close)
        else:
            self.close()
