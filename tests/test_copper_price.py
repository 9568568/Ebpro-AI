"""Public quote parsing, offline fallback, and desktop controls without external network calls."""
from __future__ import annotations

from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
from threading import Event, get_ident
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from core import copper_price
from server.api_mcp_server import ServerThread
from tests.test_floating_ui import _FakeExecutor
from ui.main_window import MainWindow


def packet(latest="92290.000", previous="91820.000"):
    return (f'var hq_str_nf_CU0="铜连续,113000,92550.000,93370.000,91590.000,0.000,'
            f'92280.000,92290.000,{latest},0.000,{previous},2,1,196942,208546,沪,铜,2026-11-30,1";\n')


class CopperPriceTests(unittest.TestCase):
    def test_public_quote_and_closed_market_prices(self):
        quote = copper_price.parse_copper_quote(packet())
        self.assertEqual(quote["name"], "铜连续")
        self.assertEqual(copper_price.parse_copper_quote(packet("92295"))["price_kg"], round(92.295, 2))
        self.assertEqual((quote["price"], quote["price_kg"], quote["change"]), (92290, 92.29, 470))
        self.assertAlmostEqual(quote["change_pct"], 470 / 91820 * 100)
        self.assertEqual((quote["open"], quote["high"], quote["low"]), (92550, 93370, 91590))
        self.assertEqual(quote["updated_at"], "2026-11-30 11:30:00")
        fallback = copper_price.parse_copper_quote(packet("0"))
        self.assertEqual((fallback["price"], fallback["change_pct"]), (91820, 0))
        for invalid in ("", packet("inf"), packet("0", "0"), packet().replace("nf_CU0", "nf_AL0")):
            with self.assertRaises(ValueError):
                copper_price.parse_copper_quote(invalid)

    def test_success_persists_atomically_and_failures_use_the_last_quote(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(copper_price, "runtime_dir", return_value=Path(temp)):
            cache = Path(temp) / "copper_quote.json"
            with patch.object(copper_price, "urlopen", side_effect=OSError):
                self.assertIsNone(copper_price.fetch_copper_quote())
                for unreadable in (b"{invalid", b"\xff\xfe\x90"):
                    cache.write_bytes(unreadable)
                    self.assertIsNone(copper_price.fetch_copper_quote())
                    self.assertEqual(cache.read_bytes(), unreadable)
            responses = [BytesIO(packet().encode("gb18030")), BytesIO(b'invalid'), OSError()]
            with patch.object(copper_price, "urlopen", side_effect=responses) as fetch:
                live = copper_price.fetch_copper_quote()
                request = fetch.call_args.args[0]
                self.assertEqual(request.full_url, copper_price.QUOTE_URL)
                self.assertEqual(request.get_header("Referer"), "https://finance.sina.com.cn/")
                self.assertEqual(request.get_header("User-agent"), "Mozilla/5.0")
                self.assertEqual(fetch.call_args.kwargs["timeout"], 4)
                self.assertEqual(json.loads(cache.read_text(encoding="utf-8")), live)
                for _ in range(2):
                    self.assertEqual(copper_price.fetch_copper_quote(), {**live, "cached": True})
            with patch.object(copper_price, "urlopen", return_value=BytesIO(packet("90000").encode("gb18030"))), \
                 patch.object(Path, "replace", side_effect=PermissionError):
                self.assertEqual(copper_price.fetch_copper_quote()["price"], 90000)
            self.assertEqual(json.loads(cache.read_bytes()), live)
            self.assertEqual(list(Path(temp).iterdir()), [cache])


class DesktopCopperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        cls.qt.setQuitOnLastWindowClosed(False)

    def until(self, check):
        deadline = time.monotonic() + 5
        while not check() and time.monotonic() < deadline:
            self.qt.processEvents()
            time.sleep(.005)
        self.assertTrue(check())

    def window(self, fetch=None):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        executor = _FakeExecutor()
        executor.asset_inbox = Path(folder.name)
        win = MainWindow(executor, ServerThread(executor, "test"), "test", copper_fetcher=fetch)
        win.timer.stop()
        win.resize(296, 440)
        win.show()

        def close():
            win.close()
            self.until(lambda: not win._workers and not win.isVisible())
        self.addCleanup(close)
        self.qt.processEvents()
        self.until(lambda: not win._workers)
        return win

    def test_silent_startup_and_clickable_refresh(self):
        live = copper_price.parse_copper_quote(packet())
        cached = {**copper_price.parse_copper_quote(packet("90000")), "cached": True}
        worker_threads = []
        quotes = iter([live, cached, None])
        def fetch():
            worker_threads.append(get_ident())
            return next(quotes)

        win = self.window(fetch)
        self.assertEqual(win.copper_meta.text(), "¥92,290/吨 +0.51%")
        self.assertIn("#F87171", win.copper_meta.styleSheet())
        self.assertNotIn(copper_price.copper_easter_egg(live), win.log_view.toPlainText())
        self.assertEqual(win.copper_button.cursor().shape(), Qt.CursorShape.PointingHandCursor)
        for detail in ("沪铜连续", "¥92.29/kg", "今开", "最高", "最低", "昨结", "+470", "2026-11-30 11:30:00", "点击刷新今日铜价"):
            self.assertIn(detail, win.copper_button.toolTip())
        self.assertGreater(win.copper_button.y(), win.eb_meta.y())
        self.assertEqual(win.width(), 296)
        QTest.mouseClick(win.copper_button, Qt.MouseButton.LeftButton)
        self.assertFalse(win.copper_button.isEnabled())
        win.refresh_copper(manual=True)
        self.until(lambda: win.copper_button.isEnabled())
        self.assertEqual(len(worker_threads), 2)
        self.assertIn("#34D399", win.copper_meta.styleSheet())
        self.assertIn("缓存", win.copper_meta.text())
        self.assertIn(copper_price.copper_easter_egg(cached), win.log_view.toPlainText())
        win.copper_button.click()
        self.until(lambda: win.copper_button.isEnabled())
        self.assertEqual(win.copper_meta.text(), "暂不可用")
        self.assertTrue(all(t != get_ident() for t in worker_threads))
