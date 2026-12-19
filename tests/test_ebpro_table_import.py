from contextlib import nullcontext
from pathlib import Path
import unittest
from unittest.mock import MagicMock, call, patch

from core import ebpro_table_import as importer


class TableImportSafetyTests(unittest.TestCase):
    def test_file_confirmation_accepts_verified_split_button(self):
        button = MagicMock(ControlTypeName="SplitButtonControl", NativeWindowHandle=77)
        with (patch.object(importer, "_control", return_value=button) as find,
              patch.object(importer.gui, "GetAncestor", return_value=14),
              patch.object(importer.gui, "IsWindowEnabled", return_value=True),
              patch.object(importer.gui, "GetClientRect", return_value=(0, 0, 70, 25)),
              patch.object(importer.gui, "PostMessage") as click):
            importer._button(14, 1, "打开(O)")
            find.assert_called_once_with(14, "Control", 1, name="打开(O)")
            self.assertEqual(click.call_count, 2)
            button.ControlTypeName = "TextControl"
            with self.assertRaisesRegex(RuntimeError, "确认按钮"):
                importer._button(14, 1, "打开(O)")
            self.assertEqual(click.call_count, 2)

    def test_ownerless_alarm_notice_must_belong_to_the_active_manager(self):
        main, manager, notice = 10, 11, 12
        titles = {manager: "事件登录", notice: "注意"}
        owners = {manager: main, notice: notice}
        threads = {main: (2, 50), manager: (2, 50), notice: (2, 50)}
        with (patch.object(importer, "_windows", side_effect=lambda select: [
                  hwnd for hwnd in (manager, notice) if select(hwnd)]),
              patch.object(importer.gui, "GetClassName", return_value="#32770"),
              patch.object(importer.gui, "IsWindowEnabled", return_value=True),
              patch.object(importer.win32process, "GetWindowThreadProcessId", side_effect=threads.get),
              patch.object(importer.gui, "GetAncestor", side_effect=lambda hwnd, _: owners[hwnd]),
              patch.object(importer, "get_related_window", return_value=None),
              patch.object(importer.gui, "GetWindowText", side_effect=titles.get),
              patch.object(importer.gui, "GetDlgItemText", return_value="删除现有的事件登录 ?") as body):
            self.assertEqual(importer._dialog(main, {"注意"}), notice)
            threads[notice] = (3, 60)
            self.assertIsNone(importer._dialog(main, {"注意"}))
            threads[notice] = threads[main]
            owners[manager] = 22
            self.assertIsNone(importer._dialog(main, {"注意"}))
            owners[manager] = main
            body.return_value = "是否保存当前工程 ?"
            self.assertIsNone(importer._dialog(main, {"注意"}))

    def test_sampling_refuses_deletion_before_file_is_selected(self):
        path = Path("sampling.xlsx").resolve()
        prompt = importer._TABLES["sampling"][-1]
        edit = MagicMock()
        edit.GetValuePattern.return_value.Value = str(path)
        with (patch.object(importer, "_dialog", side_effect=[11, 12]),
              patch.object(importer.gui, "GetWindowText", return_value="EasyBuilder Pro"),
              patch.object(importer, "_control", side_effect=[MagicMock(), edit]) as find,
              patch.object(importer, "_button") as button):
            importer._file_dialog(10, "打开", path, prompt)
        find.assert_any_call(11, "TextControl", 65535, name=prompt)
        self.assertEqual(button.call_args_list, [call(11, 7, "否(N)"), call(12, 1, "打开(O)")])
        edit.GetValuePattern.return_value.SetValue.assert_called_once_with(str(path))

    def test_unknown_editor_message_is_left_visible(self):
        with (patch.object(importer, "_dialog", return_value=12),
              patch.object(importer, "_control", return_value=MagicMock(Name="无法读取记录")),
              patch.object(importer, "_button") as button):
            with self.assertRaisesRegex(RuntimeError, "未确认"):
                importer._complete(10, 11, importer._TABLES["alarms"][-1])
            button.assert_not_called()

    def test_project_capacity_is_checked_before_import(self):
        editor = MagicMock()
        path = Path(__file__)
        with (patch.object(importer, "workbook_rows", return_value=[["Version: 1"], ["Data Sampling"]]),
              patch.object(importer, "_selected_editor", return_value=nullcontext(editor)),
              patch.object(importer.reader, "_editor_title", return_value="EasyBuilder Pro : demo.emtp"),
              patch.object(importer, "_open_manager", return_value=11),
              patch.object(importer, "_count", return_value=(256, 256)),
              patch.object(importer, "_close_manager") as close,
              patch.object(importer, "_button") as button):
            with self.assertRaisesRegex(ValueError, "上限.*未提交写入.*已关闭"):
                importer.import_workbook(MagicMock(), "sampling", path)
            button.assert_not_called()
            close.assert_called_once()

    def test_verification_failure_still_closes_manager_and_reports_confirmed_write(self):
        path = Path(__file__)
        rows = [["VERSION"], ["内容"], ["demo"]]
        confirmed = dict(previous_count=0, imported_count=1, indices=[1], total_count=1)
        for readback_error, close_error in ((None, None),
                                             (RuntimeError("配置表表头不一致。"), None),
                                             (RuntimeError("配置表表头不一致。"), RuntimeError("关闭超时")),
                                             (None, RuntimeError("关闭超时"))):
            with (self.subTest(readback_error=readback_error, close_error=close_error),
                  patch.object(importer, "workbook_rows", return_value=rows),
                  patch.object(importer, "_selected_editor", return_value=nullcontext(MagicMock(NativeWindowHandle=10))),
                  patch.object(importer.reader, "_editor_title", return_value="EasyBuilder Pro : demo.emtp"),
                  patch.object(importer.reader, "_same_project"),
                  patch.object(importer, "_open_manager", return_value=11),
                  patch.object(importer, "_count", side_effect=[(0, 100), (1, 100)]),
                  patch.object(importer, "_button"), patch.object(importer, "_file_dialog"),
                  patch.object(importer, "_complete"), patch.object(importer, "_export"),
                  patch.object(importer, "verify_workbook_append", return_value=confirmed, side_effect=readback_error),
                  patch.object(importer, "_close_manager", side_effect=close_error) as close):
                if readback_error or close_error:
                    write = "编辑器已确认写入，回读核对未通过" if readback_error else "通过回读核对"
                    dialog = "未能关闭" if close_error else "已关闭"
                    with self.assertRaisesRegex(RuntimeError, f"{write}.*{dialog}"):
                        importer.import_workbook(MagicMock(), "alarms", path)
                else:
                    result = importer.import_workbook(MagicMock(), "alarms", path)
                    self.assertEqual(result["write_status"], "verified")
                    self.assertTrue(result["manager_closed"])
                close.assert_called_once_with(10, 11, importer._TABLES["alarms"][-1])

    def test_close_manager_cancels_import_prompt_and_file_dialog_before_manager(self):
        prompt = importer._TABLES["alarms"][-1]
        with (patch.object(importer.gui, "IsWindow", side_effect=[True, True, True, False]),
              patch.object(importer.gui, "IsWindowEnabled", return_value=True),
              patch.object(importer, "_dialog", side_effect=[12, 13, None]),
              patch.object(importer.gui, "GetWindowText", side_effect=["注意", "打开"]),
              patch.object(importer.gui, "GetDlgItemText", return_value=prompt),
              patch.object(importer, "_button") as button,
              patch.object(importer.gui, "PostMessage") as close,
              patch.object(importer.reader.time, "sleep")):
            importer._close_manager(10, 11, prompt)
        button.assert_called_once_with(12, 7, "否(N)")
        self.assertEqual(close.call_args_list, [call(hwnd, importer.win32con.WM_CLOSE, 0, 0) for hwnd in (13, 11)])

    def test_table_import_cannot_override_ambiguous_editor_with_foreground(self):
        from core.ebpro_executor import EBProExecutor
        rows = [dict(hwnd=i, pid=i, title=str(i), project=str(i)) for i in (11, 12)]
        with patch("core.ebpro_executor.editor_instances",return_value=rows):
            with self.assertRaisesRegex(ValueError,"唯一"), importer._selected_editor(EBProExecutor()):
                self.fail("不能自动选择其他工程")
