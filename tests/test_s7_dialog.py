"""Run the desktop Siemens flow offscreen with simulated editor metadata."""
import os
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from core.ebpro_executor import EBProExecutor
from core import ebpro_canvas_reader as reader
from core.plc_tags import PLCTagStore
from core.s7_bindings import s7_point_options
from server.api_mcp_server import ServerThread
from tests.test_s7_canvas import page
from ui.main_window import MainWindow
from ui.s7_dialog import S7Dialog
from ui.s7_comparison import S7Comparison
from ui.s7_picker import PointPicker
from ui.s7_review import RebindReview


EDITOR = dict(project="Practice.emtp", hwnd=101, pid=201, project_id="practice-a",
              title="EasyBuilder Pro : Practice.emtp - [30 - Test]")
SECOND = dict(EDITOR, hwnd=102, pid=202, project_id="practice-b")


def example_canvas():
    canvas = page(dict(device="DemoA", address="I-35", description="状态"),
                  dict(device="DemoA", address="M-42", description="灯"),
                  dict(device="DemoA", address="Q-20"))
    canvas["s7_absolute_devices"] = ["DemoA"]
    for widget in canvas["widgets"]:
        widget["object_ref"]["s7_other_fields"] = "test-only"
    return canvas


class S7DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "signals.csv"
        self.path.write_text("Name,Device,Address,Type,Comment,Access\n"
                             "Ready,DemoA,I3.5,BOOL,准备完成,RO\n"
                             "Active,DemoA,M4.2,BOOL,状态,RO\n"
                             "LampA,DemoA,Q2.0,BOOL,灯,RO\n"
                             "LampB,DemoA,Q3.0,BOOL,灯,RO\n", encoding="utf8")
        self.executor = EBProExecutor()
        self.executor.asset_inbox = Path(folder.name)
        self.store = PLCTagStore(folder.name)
        self.instances = self._patch(patch("ui.s7_dialog.editor_instances", return_value=[EDITOR]))
        self._patch(patch.object(MainWindow, "poll_environment"))
        self.window = MainWindow(self.executor, ServerThread(self.executor, "test-ui"), "test-ui")
        self.addCleanup(self.window.close)
        self.backend = self.window.backend_manager.backends["weintek"]
        self.read = self._patch(patch.object(self.backend, "read_active_canvas", return_value=example_canvas()))
        self.writes = self._patch(patch.object(self.executor, "place_widgets"))
        self.apply = self._patch(patch.object(self.executor, "apply_hmi_change"))
        self.launch = self._patch(patch.object(self.window, "_launch", side_effect=self.inline))

    def _patch(self, p):
        self.addCleanup(p.stop)
        return p.start()

    @staticmethod
    def inline(action, done, failed):
        try:
            result = action()
        except Exception as exc:
            failed(str(exc))
        else:
            done(result)

    def open_dialog(self):
        self.window.library_panel.s7_action.trigger()
        dialog = self.window._s7_dialog
        self.assertIsInstance(dialog, S7Dialog)
        self.addCleanup(dialog.close)
        return dialog

    def import_file(self, dialog, selected="DemoA", accept=True):
        with (patch("ui.s7_dialog.QFileDialog.getOpenFileName", return_value=(str(self.path), "")) as picker,
              patch("ui.s7_dialog.QInputDialog.getText", return_value=(selected, accept))):
            dialog.import_button.click()
            return picker.call_args.args[3]

    def test_versions_stage_only_explicit_choices_in_fresh_preview(self):
        for name in ("s7_before.csv", "s7_after.csv"):
            self.store.import_local_file(Path(__file__).parent / "fixtures" / name, address_mode="s7_absolute")
        canvas = page(*(dict(device="BenchS7", address=a) for a in ("I-7", "Q-7", "M-7", "I-10")))
        canvas["s7_absolute_devices"] = ["BenchS7"]
        for widget in canvas["widgets"]:
            widget["object_ref"]["s7_other_fields"] = "fixture"
        self.read.return_value = canvas
        dialog = self.open_dialog()
        dialog.device.setText("BenchS7")
        dialog.compare.click()
        self.assertTrue(dialog.versions.isEnabled())
        with patch("ui.s7_dialog.QInputDialog.getItem", side_effect=lambda *args: (args[3][0], True)):
            dialog.versions.click()
        view = dialog.findChild(S7Comparison)
        self.assertIsNotNone(view)
        self.assertEqual(set(view.options), {0, 1, 2})
        self.assertFalse(view.preview.isEnabled())
        view.query.setText("工件到位")
        self.assertEqual(view.grid.currentRow(), 3)
        self.assertIn("工件在位", view.detail.toPlainText())
        self.assertFalse(view.select_visible.isEnabled())
        view.eligible.setChecked(True)
        self.assertEqual(view.detail.toPlainText(), "")
        view.query.clear()
        view.select_visible.click()
        self.assertEqual(set(view.selected), {0, 1, 2})
        view.query.setText("Q2.3 ready")
        self.assertFalse(view.preview.isEnabled())
        self.assertIn("2 件被隐藏", view.summary.text())
        view.clear.click()
        view.select_visible.click()
        self.assertEqual(set(view.selected), {0})
        view.query.clear()
        for i in (0, 2):
            view.grid.item(i, 0).setCheckState(Qt.CheckState.Checked)
        view.preview.click()
        self.assertEqual(self.read.call_count, 3)
        self.assertEqual(dialog.grid.item(0, 6).text(), "Q-23")
        self.assertEqual(dialog.grid.item(2, 6).text(), "DBnBit-300012")
        self.assertEqual(set(dialog._overrides), {0, 2})
        self.assertFalse(dialog.review.isEnabled())
        self.assertTrue(dialog.check_batch.isVisible())
        dialog.search.setText("Ready")
        self.assertFalse(dialog.check_batch.isEnabled())
        dialog.search.clear()
        dialog.check_batch.click()
        self.assertEqual(dialog._checked(), [0, 2])
        self.assertTrue(dialog.review.isEnabled())
        dialog.check_batch.click()
        self.assertFalse(dialog.review.isEnabled())
        dialog.compare.click()
        self.assertFalse(dialog.check_batch.isVisible())
        self.apply.assert_not_called()
        self.writes.assert_not_called()

    def test_fresh_comparison_after_stop_shows_current_tag_and_offers_remaining_lamp(self):
        for name in ("s7_before.csv", "s7_after.csv"):
            self.store.import_local_file(Path(__file__).parent / "fixtures" / name, address_mode="s7_absolute")
        canvas = page(dict(device="BenchS7", address="Q-23"), dict(device="BenchS7", address="M-7"))
        canvas["s7_absolute_devices"] = ["BenchS7"]
        for widget in canvas["widgets"]:
            widget["object_ref"]["s7_other_fields"] = "fixture"
        self.read.return_value = canvas
        dialog = self.open_dialog()
        dialog.device.setText("BenchS7")
        dialog.compare.click()
        with patch("ui.s7_dialog.QInputDialog.getItem", side_effect=lambda *args: (args[3][0], True)):
            dialog.versions.click()
        view = dialog.findChild(S7Comparison)
        view.query.setText("Ready")
        self.assertEqual(view.grid.currentRow(), 0)
        self.assertIn("按画布地址查新表  Ready", view.detail.toPlainText())
        self.assertFalse(view.select_visible.isEnabled())
        view.query.clear()
        view.select_visible.click()
        self.assertEqual(set(view.selected), {1})
        self.apply.assert_not_called()

    def test_bulk_review_excludes_previous_picks_caption_matches_and_skipped_objects(self):
        for name in ("s7_before.csv", "s7_after.csv"):
            self.store.import_local_file(Path(__file__).parent / "fixtures" / name, address_mode="s7_absolute")
        canvas = page(dict(type="rectangle"),
                      dict(device="BenchS7", address="I-7"),
                      dict(device="BenchS7", address="Q-7", description="工序完成"),
                      dict(device="BenchS7", address="M-7"))
        canvas["s7_absolute_devices"] = ["BenchS7"]
        for widget in canvas["widgets"][1:]:
            widget["object_ref"]["s7_other_fields"] = "fixture"
        self.read.return_value = canvas
        dialog = self.open_dialog()
        dialog.device.setText("BenchS7")
        dialog.compare.click()
        dialog._override(0, "Ready")
        with patch("ui.s7_dialog.QInputDialog.getItem", side_effect=lambda *args: (args[3][0], True)):
            dialog.versions.click()
        view = dialog.findChild(S7Comparison)
        self.assertEqual(set(view.options), {2})
        self.assertEqual(view.grid.item(2, 0).text(), "4")
        view.select_visible.click()
        view.preview.click()
        self.assertEqual(set(dialog._overrides), {0, 2})
        self.assertEqual(dialog._checked(), [])
        dialog.check_batch.click()
        self.assertEqual(dialog._checked(), [2])
        self.assertEqual(dialog.report["rows"][2]["canvas_index"], 4)
        self.apply.assert_not_called()

    def test_unverified_reverse_switch_shows_mode_and_move_but_cannot_be_staged(self):
        from tests.test_s7_switches import canvas
        with ZipFile(Path(__file__).parent / "fixtures" / "421s_s7_switches.zip") as samples:
            self.read.return_value = canvas(samples.read("Q-7.bin"))
        self.instances.return_value = [dict(EDITOR, project="Training.emtp",
                                            title="EasyBuilder Pro : Training.emtp - [204 - Test]")]
        for addr in ("Q0.7", "M2.0"):
            self.path.write_text(f"Name,Device,Address,Type,Access\nCmd,BenchS7,{addr},BOOL,RW\n",
                                 encoding="utf8")
            self.store.import_local_file(self.path, address_mode="s7_absolute")
        dialog = self.open_dialog()
        dialog.device.setText("BenchS7")
        dialog.compare.click()
        self.assertIn("设为 ON", dialog.detail.toPlainText())
        with patch("ui.s7_dialog.QInputDialog.getItem", side_effect=lambda *args: (args[3][0], True)):
            dialog.versions.click()
        view = dialog.findChild(S7Comparison)
        self.assertEqual(view.grid.item(0, 3).text(), "M-20")
        self.assertIn("位开关", view.grid.item(0, 5).text())
        self.assertFalse(view.options)
        self.assertFalse(view.preview.isEnabled())
        self.apply.assert_not_called()

    def test_switch_and_numeric_review_offers_only_verified_write_combinations(self):
        from tests.test_s7_switches import canvas
        with ZipFile(Path(__file__).parent / "fixtures" / "421s_s7_switch_m.zip") as samples:
            page = canvas(samples.read("sm1-before.bin"), native_count=7)
        self.read.return_value = page
        self.instances.return_value = [dict(EDITOR, project="Training.emtp",
                                            title="EasyBuilder Pro : Training.emtp - [195 - Test]")]
        self.path.write_text("Name,Device,Address,Type,Comment,Access\n"
                             "StartCmd,BenchS7,M0.7,BOOL,启动命令,RW\n"
                             "Alternate,BenchS7,Q2.0,BOOL,备用,RW\n"
                             "ActualSpeed,BenchS7,MW20,INT,实际速度,RO\n", encoding="utf8")
        dialog = self.open_dialog()
        self.import_file(dialog, "BenchS7")
        dialog.compare.click()
        dialog.grid.selectRow(1)
        self.assertIn("复归型", dialog.detail.toPlainText())
        dialog.browse.click()
        picker = dialog.findChild(PointPicker)
        picker.query.setText("Alternate")
        picker.table.selectRow(0)
        self.assertIn("仅可选用预检", picker.detail.toPlainText())
        picker.reject()
        dialog.grid.selectRow(2)
        self.assertIn("禁用输入", dialog.detail.toPlainText())
        for i in (1, 2):
            dialog.grid.item(i, 0).setCheckState(Qt.CheckState.Checked)
        port = Mock()
        port.canvas.return_value = page
        self._patch(patch("core.ebpro_change_editor.ChangeEditor", return_value=port))
        dialog.review.click()
        view = dialog.findChild(RebindReview)
        self.assertEqual(view.grid.rowCount(), 2)
        self.assertIn("复归型", view.grid.item(0, 0).toolTip())
        self.assertIn("16-bit Signed", view.grid.item(1, 0).toolTip())
        self.assertFalse(view.commit.isEnabled())
        self.apply.assert_not_called()

    def test_writable_numeric_comparison_stages_verified_same_area_only(self):
        from tests.test_s7_switches import canvas
        with ZipFile(Path(__file__).parent / "fixtures" / "421s_s7_inputs.zip") as samples:
            self.read.return_value = canvas(samples.read("rw1-reopen.bin"), native_count=7)
        self.instances.return_value = [dict(EDITOR, project="Training.emtp",
                                            title="EasyBuilder Pro : Training.emtp - [195 - Test]")]
        for addr in ("MW20", "MW124"):
            self.path.write_text(f"Name,Device,Address,Type,Access\nSetSpeed,BenchS7,{addr},INT,RW\n",
                                 encoding="utf8")
            self.store.import_local_file(self.path, address_mode="s7_absolute")
        dialog = self.open_dialog()
        dialog.device.setText("BenchS7")
        dialog.compare.click()
        with patch("ui.s7_dialog.QInputDialog.getItem", side_effect=lambda *args: (args[3][0], True)):
            dialog.versions.click()
        view = dialog.findChild(S7Comparison)
        self.assertEqual(len(view.options), 1)
        view.select_visible.click()
        view.preview.click()
        dialog.grid.selectRow(3)
        self.assertIn("启用输入", dialog.detail.toPlainText())
        dialog.check_batch.click()
        self.assertEqual(dialog._checked(), [3])
        self.assertEqual(dialog.report["rows"][3]["address"], "MW-124")
        self.apply.assert_not_called()

    def test_versions_overlapping_words_cannot_be_bulk_selected(self):
        for addr in ("I3.5", "M2.1"):
            self.path.write_text("Name,Device,Address,Type,Access\n"
                                 f"Ready,DemoA,{addr},BOOL,RO\n"
                                 "Whole,DemoA,MW2,WORD,RW\n", encoding="utf8")
            self.store.import_local_file(self.path, address_mode="s7_absolute")
        dialog = self.open_dialog()
        dialog.device.setText("DemoA")
        dialog.compare.click()
        with patch("ui.s7_dialog.QInputDialog.getItem", side_effect=lambda *args: (args[3][0], True)):
            dialog.versions.click()
        view = dialog.findChild(S7Comparison)
        self.assertIn("Whole", view.grid.item(0, 5).text())
        self.assertFalse(view.select_visible.isEnabled())
        self.assertFalse(view.preview.isEnabled())
        self.apply.assert_not_called()

    def test_versions_reused_address_and_stale_page_are_never_staged(self):
        self.store.import_local_file(self.path, address_mode="s7_absolute")
        self.path.write_text("Name,Device,Address,Type,Comment,Access\n"
                             "Ready,DemoA,I3.6,BOOL,准备完成,RO\n"
                             "Other,DemoA,I3.5,BOOL,新点,RO\n", encoding="utf8")
        self.store.import_local_file(self.path, address_mode="s7_absolute")
        dialog = self.open_dialog()
        dialog.device.setText("DemoA")
        dialog.compare.click()
        with patch("ui.s7_dialog.QInputDialog.getItem", side_effect=lambda *args: (args[3][0], True)):
            dialog.versions.click()
            view = dialog.findChild(S7Comparison)
            self.assertIsNotNone(view)
            self.assertFalse(view.options)
            self.assertIn("Other", view.grid.item(0, 5).text())
            view.reject()
            self.read.return_value = page(dict(device="DemoA", address="I-36"))
            dialog.versions.click()
        self.assertIsNone(dialog.report)
        self.assertFalse(dialog.versions.isEnabled())
        self.assertFalse(dialog.review.isEnabled())
        self.apply.assert_not_called()

    def test_import_and_read_only_comparison_filter_and_invalidation(self):
        dialog = self.open_dialog()
        self.assertEqual(dialog.page.text(), "30")
        self.assertFalse(dialog.compare.isEnabled())
        self.assertIn("*.sdf", self.import_file(dialog))
        self.assertEqual(dialog.device.text(), "DemoA")
        for invalid in ("", "2000", "-1", "1,000"):
            dialog.page.setText(invalid)
            self.assertFalse(dialog.compare.isEnabled())
        dialog.page.setText("30")
        self.assertTrue(dialog.compare.isEnabled())
        self.read.assert_not_called()
        pinned = dialog.tables.currentData()
        self.assertEqual(pinned, self.store.load()["table_id"])
        self.store.import_file("signals.csv", "Later")
        dialog.compare.click()
        self.assertEqual(dialog.report["table_id"], pinned)
        self.read.assert_called_once_with(expected_page=("Practice.emtp", 30), expected_scope=None, s7_evidence=True)
        self.assertEqual(dialog.grid.rowCount(), 3)
        self.assertEqual([dialog.grid.item(0, i).text() for i in (3, 4, 5, 6, 7)],
                         ["I-35", "Ready", "Active", "M-42", "文字不符"])
        self.assertIn("Ready", dialog.detail.toPlainText())
        self.assertIn("Active", dialog.detail.toPlainText())
        self.assertIn("准备完成", dialog.detail.toPlainText())
        self.assertEqual(dialog.grid.item(1, 7).text(), "有歧义")
        dialog.search.setText("有歧义")
        self.assertTrue(dialog.grid.isRowHidden(0))
        self.assertFalse(dialog.grid.isRowHidden(1))
        self.assertIn("LampB", dialog.detail.toPlainText())
        dialog.search.setText("absent")
        self.assertEqual(dialog.detail.toPlainText(), "")
        dialog.search.clear()
        dialog.device.setText("Other")
        self.assertIsNone(dialog.report)
        self.assertEqual(dialog.grid.rowCount(), 0)
        self.assertEqual(dialog.detail.toPlainText(), "")
        self.writes.assert_not_called()
        self.apply.assert_not_called()

    def test_explicit_instance_scope_restored_on_error_and_never_substituted(self):
        self.instances.return_value = [EDITOR, SECOND]
        dialog = self.open_dialog()
        self.import_file(dialog)
        self.assertEqual(dialog.editors.currentIndex(), -1)
        self.assertFalse(dialog.compare.isEnabled())
        dialog.editors.setCurrentIndex(1)
        selected = []
        def stale(**_):
            selected.append((self.executor.requested_instance, self.executor.matches_requested_instance(SECOND)))
            raise RuntimeError("页面已变化")
        self.read.side_effect = stale
        dialog.compare.click()
        self.assertEqual(selected, [((102, 202), True)])
        self.assertIsNone(self.executor.requested_instance)
        self.assertIn("页面已变化", dialog.status.text())
        self.assertTrue(dialog.compare.isEnabled())
        self.assertTrue(self.window.library_panel.s7_action.isEnabled())
        self.instances.return_value = [EDITOR]
        dialog.refresh_button.click()
        self.assertEqual(dialog.editors.currentIndex(), -1)
        self.assertFalse(dialog.compare.isEnabled())
        self.apply.assert_not_called()

    def test_import_without_editor_cancel_and_error_keep_active_table(self):
        self.instances.return_value = []
        dialog = self.open_dialog()
        self.import_file(dialog, accept=False)
        self.assertIsNone(self.store.list()["active_table"])
        self.import_file(dialog)
        table = dialog.tables.currentData()
        self.assertFalse(dialog.compare.isEnabled())
        self.import_file(dialog, "Missing")
        self.assertIn("device_filter", dialog.status.text())
        self.assertEqual(dialog.tables.currentData(), table)
        self.assertEqual(self.store.load()["table_id"], table)
        self.assertTrue(dialog.import_button.isEnabled())
        self.read.assert_not_called()

    def test_symbolic_preview_uses_generic_import_and_never_proposes_a_write(self):
        self.path.write_text("Name,Device,Address,Type,Access\n状态,DemoA,Line[2].Run,BOOL,RO\n", encoding="utf8")
        dialog = self.open_dialog()
        dialog.mode.setCurrentIndex(1)
        self.assertNotIn("*.sdf", self.import_file(dialog))
        dialog.compare.click()
        self.assertEqual(dialog.grid.item(0, 6).text(), "Line[2].Run")
        self.assertIn("符号路径", dialog.detail.toPlainText())
        self.assertFalse(dialog.report["rows"][0]["can_plan_rebind"])
        dialog.mode.setCurrentIndex(0)
        self.assertIsNone(dialog.report)
        self.apply.assert_not_called()

    def test_manual_choices_recheck_one_snapshot_and_stop_on_changes(self):
        dialog = self.open_dialog()
        self.import_file(dialog)
        dialog.compare.click()
        dialog.grid.setCurrentCell(1, 0)
        self.assertTrue(dialog.assign.isEnabled())
        with patch("ui.s7_dialog.QInputDialog.getText", return_value=("LampA", True)):
            dialog.assign.click()
        self.assertEqual(self.read.call_args.kwargs["expected_scope"], "DemoInstance")
        self.assertEqual(dialog.grid.currentRow(), 1)
        self.assertEqual(dialog.grid.item(1, 6).text(), "Q-20")
        self.assertIn("手工指定", dialog.detail.toPlainText())
        dialog.grid.setCurrentCell(2, 0)
        with patch("ui.s7_dialog.QInputDialog.getText", return_value=("Missing", True)):
            dialog.assign.click()
        self.assertEqual(dialog.grid.item(1, 6).text(), "Q-20")
        self.assertEqual(dialog.grid.item(2, 7).text(), "无候选")
        self.assertIn("Missing", dialog.detail.toPlainText())
        dialog.grid.setCurrentCell(1, 0)
        with patch("ui.s7_dialog.QInputDialog.getText", return_value=("", True)) as prompt:
            dialog.assign.click()
        self.assertEqual(prompt.call_args.kwargs["text"], "LampA")
        self.assertEqual(dialog.grid.item(1, 7).text(), "有歧义")
        self.assertEqual(len(dialog._overrides), 1)
        self.read.return_value = dict(example_canvas(), snapshot="new")
        dialog.compare.click()
        self.assertIsNone(dialog.report)
        self.assertFalse(dialog.assign.isEnabled())
        self.assertIn("变化", dialog.status.text())
        self.assertEqual(dialog.grid.rowCount(), 0)
        self.assertEqual(dialog._overrides, {})
        self.apply.assert_not_called()

    def test_unverified_page_and_empty_filter_never_offer_override(self):
        dialog = self.open_dialog()
        self.import_file(dialog)
        dialog.compare.click()
        dialog.search.setText("not found")
        self.assertFalse(dialog.assign.isEnabled())
        self.assertFalse(dialog.browse.isEnabled())
        self.read.return_value = dict(example_canvas(), verified_objects=False)
        dialog.compare.click()
        self.assertIn("未核实", dialog.status.text())
        self.assertFalse(dialog.assign.isEnabled())
        self.assertEqual(dialog.grid.item(0, 7).text(), "待核实")

    def test_picker_filters_by_device_and_refuses_unsafe_or_implicit_selection(self):
        self.path.write_text("Name,Device,Address,Type,Comment,Access\n"
                             "M0.0,DemoA,M0.1,BOOL,轴反馈,RO\n"
                             "Other,,M0.0,BOOL,轴反馈,RO\n"
                             "Command,DemoA,Q4.2,BOOL,指令,WO\n"
                             "Speed,DemoA,MW20,INT,速度,RO\n"
                             "Another,DemoB,M1.1,BOOL,速度,RO\n", encoding="utf8")
        dialog = self.open_dialog()
        self.import_file(dialog, "")
        dialog.device.setText("DemoA")
        dialog.compare.click()
        self.store.import_file("signals.csv", "later")
        dialog.browse.click()
        picker = dialog.findChild(PointPicker)
        self.assertTrue(picker.isVisible())
        self.assertEqual(picker.model.rowCount(), 4)
        self.assertFalse(picker.choose.isEnabled())
        picker.query.setText("指令")
        picker.table.selectRow(0)
        self.assertIn("只写", picker.detail.toPlainText())
        self.assertFalse(picker.choose.isEnabled())
        picker.accept()
        self.assertTrue(picker.isVisible())
        picker.query.clear()
        picker.eligible.setChecked(True)
        self.assertEqual(picker.model.rowCount(), 2)
        picker.table.selectRow(1)
        self.assertIn("未填写设备", picker.detail.toPlainText())
        picker.query.setText("轴反馈 M0.1")
        self.assertEqual(picker.model.rowCount(), 1)
        self.assertFalse(picker.choose.isEnabled())
        self.assertIsNone(picker.selector)
        self.read.assert_called_once()
        picker.table.selectRow(0)
        self.assertEqual(picker.selector, "M0.1")
        picker.choose.click()
        self.assertEqual(self.read.call_count, 2)
        self.assertEqual(dialog.grid.item(0, 5).text(), "M0.0")
        self.assertEqual(dialog.grid.item(0, 6).text(), "M-1")
        self.assertEqual(dialog.report["table_id"], dialog.tables.currentData())
        self.apply.assert_not_called()

    def test_symbol_picker_does_not_guess_path_or_allow_wrong_type(self):
        self.path.write_text("Name,Device,Address,Type,Access\n"
                             "Feedback,DemoA,Line[1].Running,BOOL,RO\n"
                             "Second,DemoA,LINE[01].Running,BOOL,RO\n"
                             "Command,DemoA,Line[3].Running,BOOL,RW\n"
                             "Speed,DemoA,Line[4].Speed,INT,RO\n", encoding="utf8")
        ident = self.store.import_file(self.path.name)["table_id"]
        options = s7_point_options(self.store, table_id=ident, device="DemoA", addressing="symbolic",
                                   control={"type": "bit_lamp"})
        self.assertEqual([p["selector"] for p in options], [None, None, "Command", None])
        self.assertIn("下标", options[0]["reason"])
        self.assertIn("不匹配", options[3]["reason"])

    def test_picker_421s_page_rechecks_exact_snapshot_and_keeps_cancel_read_only(self):
        title = "EasyBuilder Pro : Practice.emtp - [198 - Bench 198]"
        self.instances.return_value = [dict(EDITOR, title=title)]
        main = SimpleNamespace(Name=title, NativeWindowHandle=0, ProcessId=42)
        boxes = [(23, x, y, x+59, y+43) for y in (38, 136) for x in (570, 648, 726, 804)]
        with (ZipFile(Path(__file__).parent / "fixtures" / "421s_s7_audit.zip") as archive,
              patch.object(reader, "_editor", return_value=nullcontext((None, main))),
              patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "enumerate_canvas_native", return_value=boxes),
              patch.object(reader, "read_canvas_native", return_value=archive.read("before.bin")) as raw):
            self.read.side_effect = lambda **opts: reader.read_active_canvas(self.executor, **opts)
            self.path.write_bytes(archive.read("audit.csv"))
            dialog = self.open_dialog()
            self.import_file(dialog, "BenchS7")
            dialog.compare.click()
            self.assertEqual(dialog.grid.rowCount(), 8, dialog.status.text())
            self.assertEqual(dialog.grid.item(0, 4).text(), "Bench0")
            dialog.browse.click()
            picker = dialog.findChild(PointPicker)
            picker.query.setText("Bench8")
            picker.table.selectRow(0)
            picker.choose.click()
            self.assertEqual(dialog.grid.item(0, 5).text(), "Bench8")
            self.assertEqual(dialog.grid.item(0, 6).text(), "Q-23")
            self.assertTrue(dialog.report["rows"][0]["can_plan_rebind"])
            dialog.browse.click()
            current = next(p for p in dialog.findChildren(PointPicker) if p.isVisible())
            current.reject()
            self.assertEqual(raw.call_count, 2)
            self.assertEqual(dialog.grid.item(0, 6).text(), "Q-23")
            raw.return_value = archive.read("after.bin")
            dialog.compare.click()
            self.assertIsNone(dialog.report)
            self.assertIn("变化", dialog.status.text())
            self.apply.assert_not_called()

    def test_writing_conflict_uses_visible_canvas_numbers_and_cannot_truncate_device(self):
        self.path.write_text("Name,Device,Address,Type,Comment,Access\n"
                             "Command,DemoA,Q1.0,BOOL,启用,RW\n", encoding="utf8")
        self.read.return_value = page(dict(type="text"), dict(type="bit_switch", description="启用"),
                                      dict(type="text"), dict(type="bit_switch", description="启用"))
        dialog = self.open_dialog()
        self.import_file(dialog)
        dialog.device.setText("A" * 129)
        dialog.compare.click()
        self.read.assert_not_called()
        dialog.device.setText("DemoA")
        dialog.compare.click()
        self.assertEqual(dialog.grid.item(0, 0).text(), "2")
        self.assertEqual(dialog.grid.item(0, 7).text(), "写入冲突")
        self.assertIn("画布序号  4", dialog.detail.toPlainText())
        self.assertEqual(dialog.grid.item(0, 6).text(), "—")

    def prepare_lamp_changes(self):
        title = "EasyBuilder Pro : Practice.emtp - [195 - S7 Preview]"
        self.instances.return_value = [dict(EDITOR, title=title)]
        main = SimpleNamespace(Name=title, NativeWindowHandle=0, ProcessId=42)
        boxes = [(kind, 240, y, 383, y+41) for kind, y in zip(
            (23, 25, 30, 29, 23, 25), (30, 102, 174, 246, 318, 390))]
        boxes.append((21, 126, 326, 215, 348))
        pages = []
        with (ZipFile(Path(__file__).parent / "fixtures" / "421s_s7_lb_iq.zip") as archive,
              patch.object(reader, "_editor", return_value=nullcontext((None, main))),
              patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "enumerate_canvas_native", return_value=boxes),
              patch.object(reader, "read_canvas_native") as raw):
            for label in ("before", "first", "second"):
                raw.return_value = archive.read(label+".bin")
                pages.append(reader.read_active_canvas(self.executor, s7_evidence=True))
        self.path.write_text("Name,Device,Address,Type,Access\n"
                             "Feedback,BenchS7,I3.5,BOOL,RO\n"
                             "Sensor,BenchS7,Q4.2,BOOL,RO\n", encoding="utf8")
        self.read.return_value = pages[0]
        dialog = self.open_dialog()
        self.import_file(dialog, "BenchS7")
        dialog.compare.click()
        dialog._override(0, "Feedback")
        dialog._override(4, "Sensor")
        self.assertFalse(dialog.review.isEnabled())
        for i in (0, 4):
            self.assertTrue(dialog.report["rows"][i]["can_plan_rebind"])
            dialog.grid.item(i, 0).setCheckState(Qt.CheckState.Checked)
        self.assertTrue(dialog.review.isEnabled())
        port = Mock()
        port.canvas.return_value = pages[0]
        port.session.return_value = nullcontext()
        self._patch(patch("core.ebpro_change_editor.ChangeEditor", return_value=port))
        self.apply.side_effect = EBProExecutor.apply_hmi_change.__get__(self.executor)
        return dialog, port, pages

    def test_421s_manual_checks_review_and_cancel_without_writes(self):
        dialog, port, _ = self.prepare_lamp_changes()
        dialog.search.setText("I-35")
        self.assertFalse(dialog.review.isEnabled())
        self.assertIn("隐藏", dialog.selection.text())
        dialog.search.clear()
        dialog.review.click()
        review = dialog.findChild(RebindReview)
        self.assertEqual(review.grid.rowCount(), 2)
        self.assertEqual(review.grid.item(1, 3).text(), "LB-345")
        self.assertEqual(review.grid.item(1, 7).text(), "Q-42")
        self.assertFalse(review.commit.isEnabled())
        review.commit.click()
        self.apply.assert_not_called()
        review.checked.setChecked(True)
        review.reject()
        self.assertEqual(self.apply.call_args.kwargs, {"cancel": True})
        self.assertIn("取消", dialog.status.text())
        self.assertFalse(dialog.review.isEnabled())
        self.assertEqual(len(dialog._overrides), 2)
        port.select.assert_not_called()
        port.edit_selected.assert_not_called()

    def test_421s_explicit_confirmation_replays_and_checks_both_property_edits(self):
        dialog, port, pages = self.prepare_lamp_changes()
        dialog.review.click()
        review = dialog.findChild(RebindReview)
        port.canvas.side_effect = pages
        instances = []
        port.edit_selected.side_effect = lambda *a: instances.append(self.executor.requested_instance)
        review.checked.click()
        self.apply.assert_not_called()
        review.commit.click()
        self.assertEqual(instances, [(101, 201), (101, 201)])
        self.assertEqual(self.apply.call_args.kwargs, {"confirm": True})
        self.assertEqual(port.select.call_count, 2)
        self.assertIn("已换绑并回读 2 件", dialog.status.text())
        self.assertEqual([dialog.grid.item(i, 1).text() for i in range(2)], ["已回读", "已回读"])
        self.assertIsNone(dialog.report)
        self.assertTrue(dialog.isVisible())
        self.assertFalse(dialog.review.isEnabled())
        self.assertIsNone(self.executor.requested_instance)

    def test_second_edit_failure_does_not_reuse_stale_plan(self):
        dialog, port, pages = self.prepare_lamp_changes()
        dialog.review.click()
        review = dialog.findChild(RebindReview)
        port.canvas.side_effect = pages
        port.edit_selected.side_effect = [None, RuntimeError("弹窗仍打开")]
        review.checked.click()
        review.commit.click()
        self.assertIn("needs_review", dialog.status.text())
        self.assertEqual([dialog.grid.item(i, 1).text() for i in range(2)], ["已回读", "待核实"])
        self.assertIn("1/2", dialog.status.text())
        self.assertIsNone(dialog.report)
        self.assertEqual(port.edit_selected.call_count, 2)
        self.assertFalse(dialog.review.isEnabled())
        self.assertEqual(self.apply.call_count, 1)

    def test_replaced_page_before_review_stops_without_issuing_plan(self):
        dialog, port, pages = self.prepare_lamp_changes()
        port.canvas.return_value = pages[-1]
        dialog.review.click()
        self.assertFalse(dialog.review.isEnabled())
        self.assertIsNone(dialog.report)
        self.assertIn("变化", dialog.status.text())
        self.assertIsNone(dialog.findChild(RebindReview))
        self.apply.assert_not_called()
        port.edit_selected.assert_not_called()

    def test_review_dismissed_before_read_returns_cancels_the_pending_plan(self):
        dialog, port, _ = self.prepare_lamp_changes()
        def delayed(action, done, failed):
            result = action()
            dialog.reject()
            self.launch.side_effect = self.inline
            done(result)
        self.launch.side_effect = delayed
        dialog.review.click()
        self.assertFalse(dialog.isVisible())
        self.assertFalse(dialog.review.isEnabled())
        self.assertEqual(self.apply.call_args.kwargs, {"cancel": True})
        port.edit_selected.assert_not_called()

    def test_confirm_requires_approval_button_even_if_review_is_accepted(self):
        dialog, port, _ = self.prepare_lamp_changes()
        dialog.review.click()
        review = dialog.findChild(RebindReview)
        review.checked.click()
        review.accept()
        self.assertEqual(self.apply.call_args.kwargs, {"cancel": True})
        port.edit_selected.assert_not_called()

    def wait_for_workers(self):
        deadline = time.monotonic() + 5
        while (self.window._library_operation or self.window._workers) and time.monotonic() < deadline:
            # Let the Python worker reacquire the GIL between file reads on Windows.
            QApplication.processEvents()
            time.sleep(0.01)
        self.assertFalse(self.window._library_operation)
        self.assertFalse(self.window._workers)

    def test_real_qt_workers_replay_verified_lamp_edits_in_the_selected_request(self):
        dialog, port, pages = self.prepare_lamp_changes()
        self.launch.side_effect = MainWindow._launch.__get__(self.window)
        seen = []
        def capture():
            seen.append((threading.get_ident(), self.executor.requested_instance))
        def planned(**_):
            capture()
            return pages[0]
        port.canvas.side_effect = planned
        dialog.review.click()
        self.wait_for_workers()
        review = dialog.findChild(RebindReview)
        self.assertTrue(review.isVisible())
        self.apply.assert_not_called()
        port.canvas.side_effect = pages
        port.edit_selected.side_effect = lambda *args: capture()
        review.checked.click()
        review.commit.click()
        self.assertFalse(dialog.isVisible())
        self.wait_for_workers()
        self.assertTrue(dialog.isVisible())
        self.assertIn("已换绑并回读 2 件", dialog.status.text())
        self.assertEqual(len(seen), 3)
        self.assertTrue(all(ident != threading.get_ident() and target == (101, 201) for ident, target in seen))
        self.assertIsNone(self.executor.requested_instance)

    def test_worker_progress_and_stop_wait_for_current_edit_and_readback(self):
        dialog, port, pages = self.prepare_lamp_changes()
        dialog.review.click()
        review = dialog.findChild(RebindReview)
        self.launch.side_effect = MainWindow._launch.__get__(self.window)
        entered, release = threading.Event(), threading.Event()
        def hold_edit(*args):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("timeout")
        port.edit_selected.side_effect = hold_edit
        port.canvas.side_effect = pages
        panel = self.window.library_panel
        review.checked.click()
        review.commit.click()
        try:
            self.assertTrue(entered.wait(3))
            self.qt.processEvents()
            self.assertTrue(self.executor.is_busy)
            self.assertFalse(panel.rebind_progress.isHidden())
            self.assertIn("0/2", panel.rebind_count.text())
            self.assertIn("序号 1", panel.rebind_count.text())
            plan_id = dialog._monitor.plan_id
            panel.stop_rebind.click()
            self.assertFalse(panel.stop_rebind.isEnabled())
            self.assertTrue(dialog._monitor.stop.is_set())
            self.assertFalse(dialog.isVisible())
        finally:
            release.set()
            self.wait_for_workers()
        self.assertFalse(self.executor.is_busy)
        self.assertIsNone(dialog._monitor)
        self.assertTrue(panel.rebind_progress.isHidden())
        self.assertIn("已按要求停止", dialog.status.text())
        self.assertIn("1/2", dialog.status.text())
        self.assertIn("剩余 1 件未修改", dialog.status.text())
        self.assertEqual([dialog.grid.item(i, 1).text() for i in range(2)], ["已回读", "未执行"])
        dialog.search.setText("未执行")
        self.assertEqual(dialog.grid.currentRow(), 1)
        self.assertIn("Sensor", dialog.detail.toPlainText())
        self.assertFalse(dialog.assign.isEnabled())
        self.assertFalse(dialog.browse.isEnabled())
        self.assertIsNone(dialog.report)
        self.assertFalse(dialog.review.isEnabled())
        self.assertEqual(port.edit_selected.call_count, 1)
        self.assertEqual(port.canvas.call_count, 3)
        dialog._progress.emit(plan_id, 1, 2, 5)
        self.qt.processEvents()
        self.assertNotIn("序号 5", panel.rebind_count.text())

    def test_worker_completion_after_dismissal_runs_on_gui_thread(self):
        dialog = self.open_dialog()
        self.import_file(dialog)
        self.launch.side_effect = MainWindow._launch.__get__(self.window)
        worker_thread, gui_thread = [], []
        def read(**_):
            worker_thread.append(threading.get_ident())
            return example_canvas()
        self.read.side_effect = read
        def done(report):
            gui_thread.append(threading.get_ident())
        with patch.object(dialog, "_render", side_effect=done):
            dialog.compare.click()
            self.assertFalse(self.window.library_panel.s7_action.isEnabled())
            dialog.reject()
            self.wait_for_workers()
        self.assertEqual(gui_thread, [threading.get_ident()])
        self.assertEqual(len(worker_thread), 1)
        self.assertNotEqual(worker_thread, gui_thread)
        self.assertTrue(self.window.library_panel.s7_action.isEnabled())
        self.assertFalse(dialog.isVisible())
