"""Offscreen Qt unit tests for the frameless floating UI and FloatingOrb."""
from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QContextMenuEvent, QImage
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QListView, QMenu

from server.api_mcp_server import ServerThread
from ui.floating_orb import FloatingOrb, build_app_icon
from ui.library_panel import LibraryPanel
from ui.main_window import MainWindow


class _FakeExecutor:
    base_x = base_y = 20
    paste_index = 0
    is_busy = False

    def check_ebpro_running(self):
        return True

    def list_available_templates(self):
        return ["bit_switch", "function_key", "bar_graph"]

    def try_clipboard_action(self, action):
        action()
        return True

    def reset_paste_index(self):
        self.paste_index = 0

    def place_widgets(self, widgets, progress_callback=None, reset_first=False):
        return {"paste_index": len(widgets)}


class TestFloatingUI(unittest.TestCase):
    def test_tag_picker_accepts_spreadsheets_text_and_twincat_files(self):
        panel = LibraryPanel(Path("."))
        self.addCleanup(panel.close)
        picked = QSignalSpy(panel.import_tags_requested)
        with patch("ui.library_panel.QFileDialog.getOpenFileName", return_value=("离线示例.tpy", "")) as dialog:
            panel.import_tags_action.trigger()
        for pattern in ("*.xlsx", "*.csv", "*.tsv", "*.tpy"):
            self.assertIn(pattern, dialog.call_args.args[3])
        self.assertEqual(picked.at(0), ["离线示例.tpy"])

    def test_prompt_menu_copies_public_prompts_from_all_surfaces(self):
        from core.prompt_templates import PROMPT_TEMPLATES
        from core.public_messages import public_text
        with TemporaryDirectory() as folder:
            executor = _FakeExecutor()
            executor.asset_inbox = Path(folder)
            with patch("ui.main_window.QSystemTrayIcon.isSystemTrayAvailable", return_value=True):
                win = MainWindow(executor, ServerThread(executor, "prompt-test"), "prompt-test")
            self.addCleanup(win.close)
            self.assertIs(win.prompt_button.menu(), win.prompt_menu)
            self.assertIs(win.orb.prompt_menu, win.prompt_menu)
            self.assertIn(win.prompt_menu.menuAction(), win.tray.contextMenu().actions())
            actions = win.prompt_menu.actions()
            self.assertEqual(len(actions), len(PROMPT_TEMPLATES))
            self.assertIn("配置多语言文字标签", [action.text() for action in actions])
            for action, (name, body) in zip(actions, PROMPT_TEMPLATES):
                self.assertEqual(action.text(), name)
                self.assertEqual(public_text(body), body)
                self.assertEqual(public_text(name), name)
                action.trigger()
                self.assertEqual(QApplication.clipboard().text(), body)
                self.assertIn(f"已复制话术：「{name}」", win.log_view.toPlainText())
            with patch.object(executor, "try_clipboard_action", return_value=False):
                actions[0].trigger()
                self.assertIn("剪贴板忙碌", win.log_view.toPlainText())

    def test_install_mcp_clients_runs_in_worker_and_copies_only_when_none_detected(self):
        with TemporaryDirectory() as folder:
            executor=_FakeExecutor();executor.asset_inbox=Path(folder)
            win=MainWindow(executor,ServerThread(executor,'install-test'),'install-test')
            self.addCleanup(win.close)
            with patch.object(win,'_launch') as launch:
                win.install_mcp_button.click()
                self.assertFalse(win.install_mcp_button.isEnabled())
                complete=launch.call_args.args[1]
                with patch.object(win,'copy_mcp_config') as copy:
                    complete(dict(installed=['Cursor','Claude Desktop'],detected=['Cursor','Claude Desktop'],warnings=[]))
                    copy.assert_not_called()
                self.assertTrue(win.install_mcp_button.isEnabled())
                self.assertIn('Cursor、Claude Desktop',win.log_view.toPlainText())
                win.install_mcp_clients()
                with patch.object(win,'copy_mcp_config',return_value=True) as copy:
                    launch.call_args.args[1](dict(installed=[],detected=[],warnings=[]))
                    copy.assert_called_once()
                self.assertIn('从剪贴板导入',win.log_view.toPlainText())

    def test_ghost_throttles_moves_and_favorites_show_copy_hint(self):
        panel=LibraryPanel(Path('.'))
        self.addCleanup(panel.close)
        panel.filters.button(6).click()
        self.assertIn('Ctrl+C',panel._empty.text())
        self.assertFalse(hasattr(panel,'theme_box'))
        from ui.library_panel import DragGhost
        from PySide6.QtGui import QPixmap
        ghost=DragGhost(QPixmap(),'预览',panel)
        self.addCleanup(ghost.close)
        with patch.object(ghost,'move',wraps=ghost.move) as move:
            # Keep the burst inside one frame regardless of host scheduling.
            flushed = QSignalSpy(ghost._follow_timer.timeout)
            with patch("ui.library_panel.monotonic", return_value=1.0):
                for index in range(1000):
                    ghost.follow(QPoint(index,index))
            self.assertEqual(move.call_count,1)
            self.assertEqual(ghost._follow_timer.interval(), 16)
            self.assertTrue(flushed.wait(500))
            self.assertEqual(move.call_count,2)
        self.assertEqual(ghost.pos(),QPoint(1013,1015))
        warm=QSignalSpy(panel.drag_started)
        panel.begin_drag({'id':'start','name':'启动','preview_png':'none'},QPoint(10,10))
        self.assertEqual(warm.count(),1)
        panel.cancel_drag()
        self.assertIsNone(panel.ghost)

    def test_custom_item_context_menu_emits_management_action(self):
        panel=LibraryPanel(Path('.'))
        self.addCleanup(panel.close)
        item=dict(id='saved-'+'a'*32,name='收藏',category='我的收藏',width=20,height=20,
                  preview_png='none',badge='原生收藏',tags=[])
        panel.set_items([item])
        panel.show()
        self.qt.processEvents()
        spy=QSignalSpy(panel.manage_requested)
        menu=panel._management_menu(item)
        self.assertEqual([a.text() for a in menu.actions()],['重命名','移至分类','删除'])
        menu.actions()[0].trigger()
        popup=Mock()
        with patch.object(panel,'_management_menu',return_value=popup):
            panel._context_menu(panel.view.visualRect(panel.model.index(0)).center())
        popup.exec.assert_called_once()
        self.assertEqual(spy.at(0),[item['id'],'rename'])

    def test_editor_status_drives_orb_and_tray(self):
        with TemporaryDirectory() as folder:
            fake=_FakeExecutor()
            fake.asset_inbox=Path(folder)
            window=MainWindow(fake,ServerThread(fake,"dual-ui"),"dual-ui")
            self.addCleanup(window.close)
            window.timer.stop()
            for running, busy in ((False, False), (True, False), (True, True)):
                window.apply_environment(dict(template_count=30, backends={
                    "weintek": dict(running=running, busy=busy)}))
                self.assertEqual(window.orb._online, running)
                self.assertEqual(window.orb._busy, busy)
                status = "执行中" if busy else "在线" if running else "未连接"
                self.assertEqual(window.eb_meta.text(), f"{status} · 30")
                self.assertEqual(window.status_dot.toolTip(), status)
                if window.tray:
                    expected = build_app_icon(running, busy).pixmap(64, 64).toImage()
                    self.assertEqual(window.tray.icon().pixmap(64, 64).toImage(), expected)

    def test_editor_diagnostic_refreshes_without_online_state_change(self):
        fake = _FakeExecutor()
        win = MainWindow(fake, ServerThread(fake, "demo"), "demo")
        self.addCleanup(win.close)
        win.timer.stop()
        for version, available, reason in (("V6.10.02.421s", True, "组件已核实"),
                                           ("V6.10.02.300s", False, "版本不匹配")):
            win.apply_environment(dict(ebpro_running=True, busy=False, template_count=30,
                                       editor_version=version, fast_path_available=available,
                                       fast_path_reason=reason))
            self.assertIn(version, win.eb_status.text())
            self.assertIn("高速可用" if available else "高速不可用", win.eb_status.text())
            self.assertEqual(win.eb_status.toolTip(), reason)
        win.apply_environment(dict(ebpro_running=None, busy=False, template_count=30,
                                   environment_error=dict(message="缺少 win32timezone")))
        self.assertIn("环境异常", win.eb_meta.text())
        self.assertIn("win32timezone", win.status_dot.toolTip())
        self.assertNotIn("300s", win.eb_status.text())

    def test_library_action_restores_clipboard_action_and_reports_warnings(self):
        with TemporaryDirectory() as folder:
            executor = _FakeExecutor()
            executor.asset_inbox = Path(folder)
            window = MainWindow(executor, ServerThread(executor, "ui-test"), "ui-test")
            self.addCleanup(window.close)
            panel = window.library_panel
            actions = (panel.add_button, panel.save_button, panel.save_clipboard_action, panel.import_button,
                       panel.import_tags_action, panel.s7_action)
            for success in (True, False):
                with patch.object(window, "_launch") as launch:
                    completed = Mock()
                    window._run_library_action(lambda: None, completed)
                    self.assertTrue(all(not action.isEnabled() for action in actions))
                    callback = launch.call_args.args[1 if success else 2]
                    callback({} if success else "测试失败")
                    self.assertTrue(all(action.isEnabled() for action in actions))
                    self.assertFalse(window._library_operation)
                    self.assertEqual(completed.call_count, int(success))
                    if not success:
                        self.assertEqual(panel.status.text(), "测试失败")
                        self.assertEqual(panel.status.toolTip(), "测试失败")
            with patch.object(window, "_launch") as launch, patch.object(window.asset_library, "get", return_value={}), \
                    patch.object(window.backend_manager, "detect_active_backend", return_value=None):
                window._quick_place_library_item("start")
                self.assertEqual(panel.status.text(), "正在放置素材…")
                run, _, fail = launch.call_args.args
                with self.assertRaisesRegex(ValueError, "打开目标工程") as error:
                    run()
                fail(str(error.exception))
                self.assertEqual(panel.status.text(), "请先在组态软件中打开目标工程和画布。")
            with patch.object(window, "append_log") as log, patch.object(window, "_refresh_library_recent"):
                window._report_placement(dict(name="收藏",x=10,y=20,warnings=["按原位置放置", "请核对布局"]))
                self.assertEqual([c.args[0] for c in log.call_args_list],
                                 ["已放置「收藏」至 (10, 20)", "按原位置放置", "请核对布局"])
                log.reset_mock()
                window._report_placement(dict(ok=False, state="pending", name="收藏", message="画布结果待确认。"))
                self.assertEqual(panel.status.text(), "画布结果待确认。")
                log.assert_called_once_with("画布结果待确认。")

    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        cls.qt.setQuitOnLastWindowClosed(False)
        cls.qt.setStyle("Fusion")

    def test_orb_and_icon_share_the_m_badge(self):
        orb = FloatingOrb()
        self.addCleanup(orb.close)
        self.assertEqual((orb.width(), orb.height()), (60, 60))
        self.assertFalse(hasattr(orb, "_idle_timer"))
        for online, busy, border in (
            (False, False, "#6b7280"), (True, False, "#34d399"), (True, True, "#60a5fa"),
        ):
            with self.subTest(online=online, busy=busy):
                orb.set_status(online=online, busy=busy)
                icon = build_app_icon(online, busy).pixmap(64, 64).toImage()
                badge = orb.grab().toImage()
                self.assertEqual(badge.pixelColor(0, 0).alpha(), 0)
                self.assertEqual(icon.pixelColor(32, 6).name(), border)
                self.assertEqual(badge.pixelColor(20, 22).name(), "#f8fafc")
                self.assertEqual(icon.pixelColor(21, 23).name(), "#f8fafc")
                if not busy:
                    self.assertEqual(badge.pixelColor(30, 6).name(), border)
        first = orb.grab().toImage().pixelColor(30, 6)
        for _ in range(20):
            orb._advance_frame()
        self.assertNotEqual(first, orb.grab().toImage().pixelColor(30, 6))
        orb.set_status(online=True, busy=False)
        self.assertFalse(orb._pulse_timer.isActive())

    def test_orb_menu_opens_inward_and_clamps_both_corners(self):
        orb = FloatingOrb()
        self.addCleanup(orb.close)
        area = self.qt.primaryScreen().availableGeometry()
        orb.show()
        for right in (False, True):
            for bottom in (False, True):
                with self.subTest(right=right, bottom=bottom):
                    x = area.right() - orb.width() + 1 if right else area.left()
                    y = area.bottom() - orb.height() + 1 if bottom else area.top()
                    orb.move(x, y)
                    self.qt.processEvents()
                    QTest.mouseClick(orb, Qt.MouseButton.LeftButton)
                    self.qt.processEvents()
                    library, status = orb._sub_orbs
                    for child in (library, status):
                        self.assertTrue(child.isVisible())
                        self.assertEqual((child.width(), child.height()), (44, 44))
                        self.assertTrue(area.contains(child.frameGeometry()))
                        self.assertEqual(child.x() < orb.x(), right)
                        image = child.grab().toImage()
                        self.assertEqual(image.pixelColor(0, 0).alpha(), 0)
                        self.assertGreater(image.pixelColor(image.width() // 2, image.height() // 2).alpha(), 0)
                    self.assertLess(library.frameGeometry().bottom(), status.y())
                    QTest.mouseClick(orb, Qt.MouseButton.LeftButton)
                    self.assertTrue(all(child.isHidden() for child in orb._sub_orbs))

    def test_orb_menu_is_dismissed_by_drag_context_menu_hide_and_close(self):
        orb = FloatingOrb()
        self.addCleanup(orb.close)
        orb.place_default()
        orb.show()
        self.qt.processEvents()

        def open_menu():
            QTest.mouseClick(orb, Qt.MouseButton.LeftButton)
            self.assertTrue(all(child.isVisible() for child in orb._sub_orbs))

        def menu_is_closed():
            self.assertTrue(all(child.isHidden() for child in orb._sub_orbs))

        open_menu()
        QTest.mousePress(orb, Qt.MouseButton.LeftButton, pos=QPoint(30, 30))
        QTest.mouseMove(orb, QPoint(22, 48))
        menu_is_closed()
        QTest.mouseRelease(orb, Qt.MouseButton.LeftButton, pos=QPoint(22, 48))
        menu_is_closed()

        open_menu()
        open_main = QSignalSpy(orb.clicked)

        class MenuDouble(QMenu):
            def exec(menu, _pos):
                menu_is_closed()
                menu.actions()[0].trigger()

        with patch("ui.floating_orb.QMenu", MenuDouble):
            pos = QPoint(30, 30)
            orb.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Reason.Mouse, pos, orb.mapToGlobal(pos)))
        self.assertEqual(open_main.count(), 1)

        open_menu()
        orb.hide()
        menu_is_closed()
        orb.show()
        open_menu()
        orb.close()
        menu_is_closed()

    def test_orb_children_and_double_click_open_requested_main_window_pages(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        fake = _FakeExecutor()
        fake.asset_inbox = Path(folder.name)
        win = MainWindow(fake, ServerThread(fake, "floating-test-key"), "floating-test-key")

        def finish_close():
            win.close()
            deadline = time.monotonic() + 3
            while (win._workers or win.isVisible()) and time.monotonic() < deadline:
                self.qt.processEvents()
                time.sleep(.01)
            self.assertFalse(win._workers)

        self.addCleanup(finish_close)
        win.show()
        orb = win.orb
        library, status = orb._sub_orbs
        library_requests = QSignalSpy(orb.library_requested)
        status_requests = QSignalSpy(orb.status_requested)

        def collapse_and_open_menu():
            win.collapse_to_orb()
            self.qt.processEvents()
            QTest.mouseClick(orb, Qt.MouseButton.LeftButton)
            self.assertFalse(win.isVisible())
            self.assertTrue(library.isVisible() and status.isVisible())

        def assert_page(section):
            self.assertTrue(win.isVisible())
            self.assertTrue(orb.isHidden() and library.isHidden() and status.isHidden())
            self.assertEqual(win.pages.currentIndex(), section)
            self.assertEqual(win.sections.checkedId(), section)

        collapse_and_open_menu()
        QTest.mouseClick(library, Qt.MouseButton.LeftButton)
        assert_page(1)
        collapse_and_open_menu()
        QTest.mouseClick(status, Qt.MouseButton.LeftButton)
        assert_page(0)
        self.assertEqual((library_requests.count(), status_requests.count()), (1, 1))

        # Deliver the first click and trailing release as in a real double click.
        collapse_and_open_menu()
        QTest.mouseDClick(orb, Qt.MouseButton.LeftButton)
        QTest.mouseRelease(orb, Qt.MouseButton.LeftButton)
        assert_page(1)
        self.assertEqual(library_requests.count(), 2)
        collapse_and_open_menu()
        win.close()
        self.assertTrue(orb.isHidden() and library.isHidden() and status.isHidden())

    def test_asset_tab_search_and_drag_can_be_cancelled(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        fake = _FakeExecutor()
        fake.asset_inbox = Path(folder.name)
        thread = ServerThread(fake, "floating-test-key")
        win = MainWindow(fake, thread, "floating-test-key")
        self.addCleanup(win.close)
        win.show()
        win.resize(296, 440)
        self.assertIs(win.sections.button(1).parentWidget(), win.title_bar)
        self.assertEqual(win.pages.currentIndex(), 0)
        win.sections.button(1).click()
        self.assertEqual(win.pages.currentIndex(), 1)
        deadline = time.monotonic() + 2
        while not win.library_panel.model.rowCount() and time.monotonic() < deadline:
            self.qt.processEvents()
            time.sleep(.01)
        panel = win.library_panel
        self.assertEqual(panel.model.rowCount(), 30)
        self.assertEqual(win.width(), 296)
        self.assertTrue(panel.status.isHidden())
        filter_buttons = [panel.filters.button(i) for i in range(7)]
        self.assertEqual([b.text() for b in filter_buttons], ["全部","导航","按钮","输入","指示","组合","收藏"])
        row = [*filter_buttons, panel.pack_box]
        self.assertTrue(all(a.geometry().right() < b.x() for a, b in zip(row, row[1:])),
                        [b.geometry().getRect() for b in row])
        self.assertEqual({button.y() for button in (*filter_buttons, panel.pack_box)},
                         {panel.pack_box.y()})
        self.assertLess(panel.pack_box.geometry().right(), panel.width())
        self.assertEqual(panel.view.viewMode(), QListView.ViewMode.IconMode)
        pressure = next(item for item in panel.model.items if item["id"] == "pressure")
        panel.filters.button(5).click()
        self.assertEqual(panel.model.rowCount(), 9)
        panel.search.setText("yl")
        self.assertEqual(panel.model.rowCount(), 9)
        QTest.qWait(145)
        self.assertEqual([item["id"] for item in panel.model.items], ["pressure"])
        self.assertIs(panel.model.items[0], pressure)
        deadline = time.monotonic() + 2
        while panel.thumbnail(pressure).isNull() and time.monotonic() < deadline:
            self.qt.processEvents()
            time.sleep(.01)
        preview_key = panel.thumbnail(pressure).cacheKey()
        drops = []
        panel.place_requested.connect(lambda *args: drops.append(args))
        viewport = panel.view.viewport()
        point = panel.view.visualRect(panel.model.index(0)).center()
        QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=point)
        QTest.mouseMove(viewport, point + QPoint(3, 0))
        self.assertIsNone(panel.ghost)
        QTest.mouseMove(viewport, point + QPoint(20, 10))
        self.assertIsNotNone(panel.ghost)
        self.assertTrue(panel.ghost.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        ghost_key = panel.ghost._cached_pixmap.cacheKey()
        panel.ghost.repaint()
        self.assertEqual(panel.ghost._cached_pixmap.cacheKey(), ghost_key)
        self.assertEqual(panel.ghost.windowOpacity(), 1.0)
        QTest.keyClick(panel.view, Qt.Key.Key_Escape)
        self.assertIsNone(panel.ghost)
        QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=point)
        self.assertFalse(drops)
        win.sections.button(0).click()
        self.assertEqual(win.pages.currentIndex(), 0)
        with patch.object(win.asset_library, "list_page", wraps=win.asset_library.list_page) as reload:
            win.sections.button(1).click()
            self.qt.processEvents()
            reload.assert_not_called()
        self.assertIs(panel.model.items[0], pressure)
        self.assertEqual(panel.thumbnail(pressure).cacheKey(), preview_key)

        self.assertFalse(hasattr(panel, "theme_box"))
        backend = win.backend_manager.backends["weintek"]
        point = panel.view.visualRect(panel.model.index(0)).center()
        with patch.object(backend, "place_library_item", return_value=None) as place:
            QTest.mouseDClick(viewport, Qt.MouseButton.LeftButton, pos=point)
            deadline = time.monotonic() + 2
            while win._library_operation and time.monotonic() < deadline:
                self.qt.processEvents()
                time.sleep(.01)
            self.assertEqual(place.call_args.args[1:], ("pressure", 40, 60))
            self.assertEqual(place.call_args.kwargs["theme"], "dark_hmi")

    def test_asset_drag_releases_outside_the_list_and_allows_a_second_placement(self):
        panel = LibraryPanel(Path("."))
        self.addCleanup(panel.close)
        item = dict(id="start", name="启动", category="按钮", width=80, height=40,
                    preview_png="none", badge="bit_switch", tags=[])
        panel.set_items([item])
        panel.resize(296, 440)
        panel.show()
        self.qt.processEvents()
        view = panel.view
        viewport = view.viewport()
        start = view.visualRect(panel.model.index(0)).center()
        outside = QPoint(viewport.width() + 64, start.y())
        screen_point = viewport.mapToGlobal(outside)
        drops = QSignalSpy(panel.place_requested)
        clicks = QSignalSpy(panel.quick_place)

        QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(viewport, start + QPoint(3, 0))
        QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=start + QPoint(3, 0))
        self.assertIsNone(panel.ghost)
        self.assertEqual((drops.count(), clicks.count()), (0, 0))

        QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(viewport, start + QPoint(20, 0))
        self.assertIsNotNone(panel.ghost)
        QTest.mouseMove(viewport, outside)
        QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=outside)
        self.assertEqual(drops.count(), 1)
        self.assertEqual(drops.at(0), ["start", screen_point.x(), screen_point.y()])
        self.assertIsNone(panel.ghost)
        self.assertIsNone(view.pressed_item)

        QTest.mouseDClick(viewport, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=start)
        self.assertEqual(clicks.count(), 1)
        self.assertEqual(clicks.at(0), ["start"])
        self.assertEqual(drops.count(), 1)
        self.assertIsNone(panel.ghost)

    def test_asset_add_menu_preserves_save_and_import_actions(self):
        with TemporaryDirectory() as folder:
            panel = LibraryPanel(Path(folder))
            self.addCleanup(panel.close)
            saved = QSignalSpy(panel.save_requested)
            clipboard_saved = QSignalSpy(panel.save_clipboard_requested)
            imported = QSignalSpy(panel.import_requested)
            tags = QSignalSpy(panel.import_tags_requested)
            actions = panel.add_button.menu().actions()
            self.assertEqual([action.text() for action in actions],
                             ["保存剪贴板", "收藏当前页", "导入目录", "导入点表", "西门子变量关联"])
            s7 = QSignalSpy(panel.s7_requested)
            actions[4].trigger()
            self.assertEqual(s7.count(), 1)
            actions[0].trigger()
            actions[1].trigger()
            with patch("ui.library_panel.QFileDialog.getExistingDirectory", return_value=folder):
                actions[2].trigger()
            with patch("ui.library_panel.QFileDialog.getOpenFileName", return_value=(folder+"/tags.csv","")):
                actions[3].trigger()
            self.assertEqual(tags.at(0), [folder+"/tags.csv"])
            self.assertEqual(clipboard_saved.count(), 1)
            self.assertEqual(saved.count(), 1)
            self.assertEqual(imported.at(0), [folder])
            panel.show()
            panel.view.setFocus()
            self.qt.processEvents()
            QTest.keyClick(panel.view, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
            self.assertEqual(clipboard_saved.count(), 2)
            panel.search.setFocus()
            self.qt.processEvents()
            QTest.keyClick(panel.search, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
            self.assertEqual(clipboard_saved.count(), 2)

    def test_asset_view_virtualizes_large_packs_and_limits_thumbnail_cache(self):
        with TemporaryDirectory() as folder:
            panel = LibraryPanel(Path(folder))
            self.addCleanup(panel.close)
            panel.resize(304, 500)
            entries = [dict(id=f"asset-{n}", name=f"Item {n}", category="工业设备", tags=["泵"],
                            badge="picture", width=64, height=64, pack_id="sample",
                            preview_png=f"asset-{n}.png") for n in range(3000)]
            panel.set_items(entries, packs=[dict(pack_id="sample", name="设备目录")], recent=["asset-18", "asset-7"])
            with patch.object(panel, "_start_thumbnail"):
                panel.show()
                self.qt.processEvents()
                self.assertEqual(panel.model.rowCount(), 3000)
                self.assertGreater(len(panel._pending), 0)
                self.assertLess(len(panel._pending), 25)
                self.assertLess(len(panel.view.findChildren(QListView)), 2)
                panel.pack_box.setCurrentIndex(panel.pack_box.findData("recent"))
                self.assertEqual([entry["id"] for entry in panel.model.items], ["asset-18", "asset-7"])
                panel.pack_box.setCurrentIndex(panel.pack_box.findData("sample"))
                self.assertEqual(panel.model.rowCount(), 3000)
                for entry in entries[:230]:
                    panel._store_thumbnail((entry["preview_png"], ()), QImage(32, 32, QImage.Format.Format_RGB32))
                self.assertEqual(len(panel._pixmaps), 200)
                self.assertNotIn(("asset-0.png", ()), panel._pixmaps)

    def test_environment_reuses_template_count_and_unchanged_appearance(self):
        fake = _FakeExecutor()
        fake.list_available_templates = Mock(wraps=fake.list_available_templates)
        thread = ServerThread(fake, "floating-test-key")
        win = MainWindow(fake, thread, "floating-test-key")
        self.addCleanup(win.close)
        win.timer.stop()

        def wait_for_probe():
            deadline = time.monotonic() + 1
            while (win._template_count is None or win._status_worker is not None) and time.monotonic() < deadline:
                self.qt.processEvents()
                time.sleep(.005)
            self.assertIsNone(win._status_worker)

        wait_for_probe()
        self.assertEqual(win._last_env_state, (True, False, 3))
        with patch.object(win.status_dot, "setStyleSheet") as restyle:
            win.poll_environment()
            wait_for_probe()
            restyle.assert_not_called()
        fake.list_available_templates.assert_called_once_with()
        win.library_panel.ghost = object()
        win.poll_environment()
        self.assertIsNone(win._status_worker)
        win.library_panel.ghost = None
        win.refresh_template_status()
        wait_for_probe()
        self.assertEqual(fake.list_available_templates.call_count, 2)

    def test_frameless_collapse_expand_and_opacity(self):
        fake = _FakeExecutor()
        thread = ServerThread(fake, "floating-test-key")
        win = MainWindow(fake, thread, "floating-test-key")
        win.show()
        self.qt.processEvents()

        self.assertTrue(bool(win.windowFlags() & Qt.WindowType.FramelessWindowHint))
        self.assertTrue(bool(win.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
        self.assertEqual(win.width(), 320)
        self.assertFalse(hasattr(win, "json_editor"))
        self.assertFalse(hasattr(win, "generate_button"))
        self.assertTrue(hasattr(win, "copy_button"))
        self.assertTrue(hasattr(win, "restart_button"))
        self.assertTrue(win.isVisible())
        self.assertFalse(win.orb.isVisible())

        # Opacity slider clamping
        win.set_opacity_percent(75)
        self.assertAlmostEqual(win.windowOpacity(), 0.75, places=2)
        win.set_opacity_percent(10)
        self.assertAlmostEqual(win.windowOpacity(), 0.55, places=2)

        # Collapse to floating orb
        win.collapse_to_orb()
        self.qt.processEvents()
        self.assertFalse(win.isVisible())
        self.assertTrue(win.orb.isVisible())

        # Status sync to orb
        win.orb.set_status(online=True, busy=True)
        self.assertTrue(win.orb._pulse_timer.isActive())
        win.orb.set_status(online=True, busy=False)
        self.assertFalse(win.orb._pulse_timer.isActive())

        # Expand back from orb
        win.expand_from_orb()
        self.qt.processEvents()
        self.assertTrue(win.isVisible())
        self.assertFalse(win.orb.isVisible())

        # Snapshot preview
        with TemporaryDirectory() as directory:
            out = Path(directory) / "floating_ui.png"
            self.assertTrue(win.grab().save(str(out)))

        win.close()
        deadline = time.monotonic() + 3
        while win.isVisible() and time.monotonic() < deadline:
            self.qt.processEvents()
            time.sleep(0.01)
        self.assertFalse(win.isVisible())
        self.assertFalse(win.orb.isVisible())


if __name__ == "__main__":
    unittest.main()
