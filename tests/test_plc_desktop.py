from contextlib import nullcontext
from unittest import TestCase
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication, QWidget

from ui.plc_dialog import PLCDialog


class DesktopPLC(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        owner = QWidget()
        self.addCleanup(owner.close)
        owner._library_operation = owner._closing = False
        owner._run_library_action = lambda action, done, **kwargs: done(action())
        self.owner = owner
        self.backend = Mock()
        self.backend.executor.editor_request.return_value = nullcontext()
        self.store = Mock()
        self.store.list.return_value = dict(active_table="demo",tables=[dict(table_id="demo",name="Demo",total=1)])
        self.dialog = PLCDialog(owner, self.store, self.backend)
        self.addCleanup(self.dialog.close)
        with patch("ui.plc_dialog.editor_instances",return_value=[dict(project="Demo.emtp",hwnd=1)]):
            self.dialog.refresh()

    def result(self):
        return dict(blockers=[], ok=False, paths=dict(drivers={"s7":1},fast_candidates=0,dialog_minimum=1,
                   dialog_maximum=1), planned_windows=[11], review_id="review", tag_bindings=[])

    def test_preview_restarts_after_device_change(self):
        with patch("ui.plc_dialog.generate_project_from_tags",return_value=self.result()) as run:
            self.dialog.preview.click()
            self.assertTrue(run.call_args.kwargs["preview_only"])
            self.assertTrue(self.dialog.write.isEnabled())
            self.dialog.device.setText("BenchS7")
            self.assertFalse(self.dialog.write.isEnabled())
            self.assertIsNone(self.dialog.review)

    def test_blocked_previews_never_offer_write(self):
        result = dict(self.result(),blockers=["设备未核实"])
        with patch("ui.plc_dialog.generate_project_from_tags",return_value=result):
            self.dialog.preview.click()
        self.assertIn("设备未核实", self.dialog.output.toPlainText())
        self.assertFalse(self.dialog.write.isEnabled())

    def test_existing_screen_read_only(self):
        self.backend.executor.inspect_plc_bindings.return_value = dict(coverage={},gaps=["unverified"],objects=[])
        self.dialog.tabs.setCurrentIndex(1)
        self.dialog.inspect()
        self.backend.executor.inspect_plc_bindings.assert_called_once_with(dict(project="Demo.emtp",window_no=10))
        self.assertIn("unverified", self.dialog.output.toPlainText())
        self.assertFalse(self.dialog.write.isEnabled())
