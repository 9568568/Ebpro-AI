import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from core.ebpro_executor import EBProExecutor
from core.hmi_backend import WeintekBackend


class WorkbookExecutionTests(unittest.TestCase):
    def setUp(self):
        self.executor = EBProExecutor()
        self.backend = WeintekBackend(self.executor)
        self.group = {"description": "温区", "address": "LW-100", "interval_seconds": 1,
                      "channels": [{"name": "测量温度", "format": "32-bit Float"}]}
        self.alarm = {"message": "温度超限", "address": "LB-10", "trigger": "ON"}

    def test_invalid_last_record_never_opens_editor(self):
        with patch("core.ebpro_table_import.import_workbook") as import_workbook:
            for method, valid in ((self.backend.import_data_sampling, self.group),
                                  (self.backend.import_event_alarms, self.alarm)):
                with self.assertRaises(ValueError):
                    method([valid, dict(valid, address="invalid")])
            import_workbook.assert_not_called()

    def test_one_workbook_per_table_under_shared_lock(self):
        files = []

        def confirm(executor, kind, path):
            self.assertIs(executor, self.executor)
            self.assertTrue(executor.is_busy)
            with ZipFile(path) as workbook:
                self.assertIsNone(workbook.testzip())
            files.append((kind, Path(path)))
            return {"ok": True, "project": "验收.emtp"}

        with patch("core.ebpro_table_import.import_workbook", side_effect=confirm) as import_workbook:
            self.assertTrue(self.backend.import_data_sampling([self.group])["ok"])
            self.assertTrue(self.backend.import_event_alarms([self.alarm])["ok"])
            self.assertEqual(import_workbook.call_count, 2)
        self.assertEqual([kind for kind, _ in files], ["sampling", "alarms"])
        self.assertTrue(all(not path.exists() for _, path in files))
        self.assertFalse(self.executor.is_busy)

    def test_editor_failure_releases_workbook_and_lock(self):
        files = []

        def fail(executor, kind, path):
            files.append(path)
            raise RuntimeError("编辑器中止汇入。")

        with patch("core.ebpro_table_import.import_workbook", side_effect=fail):
            with self.assertRaisesRegex(RuntimeError, "中止"):
                self.backend.import_event_alarms([self.alarm])
        self.assertEqual(len(files), 1)
        self.assertFalse(files[0].exists())
        self.assertFalse(self.executor.is_busy)
