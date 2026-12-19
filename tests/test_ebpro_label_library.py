from contextlib import ExitStack, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

from core import ebpro_label_library as labels


class LabelLibraryTests(TestCase):
    def test_editor_sheet_preserves_actual_state_counts_and_literal_text(self):
        languages = ["Language 1", "Language 2"]
        entries = [{"name": "Start", "description": "备注", "states": [["=1+1", "Start"]]},
                   {"name": "Status", "description": "", "states": [["断开\n中", ""], [" ", "On"]]}]
        with TemporaryDirectory() as temp:
            path = labels._write_labels(Path(temp) / "labels.xlsx", languages, entries)
            rows = labels.workbook_rows(path)
        self.assertEqual(rows[0], ["文字标签名称", "描述", "Language 1, 状态 0", "Language 2, 状态 0",
                                   "Language 1, 状态 1", "Language 2, 状态 1"])
        self.assertEqual([len(row) for row in rows[1:]], [4, 6])
        self.assertEqual(labels._parse_rows(rows), (languages, entries))
        with self.assertRaisesRegex(ValueError, "不完整"):
            labels._parse_rows([rows[0], rows[2][:-1]])
        with self.assertRaisesRegex(ValueError, "不完整"):
            labels._parse_rows([rows[0][:-1]])

    def test_description_update_preserves_every_language_and_state(self):
        existing = [{"name": "Mode", "description": "旧", "states": [["开"], ["关"]]}]
        merged, added, updated = labels._merge_entries(
            existing, labels._entry_patches([{"name": "Mode", "description": "说明"}]), 1)
        self.assertEqual((added, updated), (0, 1))
        self.assertEqual(merged[0], {**existing[0], "description": "说明"})
        with self.assertRaisesRegex(ValueError, "新增文字标签"):
            labels._merge_entries([], labels._entry_patches([{"name": "Mode", "description": "说明"}]), 1)

    def test_empty_library_needs_matching_manager_and_command_states(self):
        states = {1247: False, 1245: False, 7: False, 4: True}
        with (patch.object(labels.gui, "IsWindowEnabled", return_value=True) as enabled,
              patch.object(labels.tables, "_control", side_effect=lambda _, __, ident, **kwargs:
                           Mock(IsEnabled=states[ident]))):
            self.assertEqual(labels._read_manager(1, 2, None), ([], []))
            for ident in (7, 1245, 4):
                states[ident] = not states[ident]
                with self.assertRaisesRegex(RuntimeError, "未能确认现有条目"):
                    labels._read_manager(1, 2, None)
                states[ident] = not states[ident]
            enabled.return_value = False
            with self.assertRaisesRegex(RuntimeError, "未能确认现有条目"):
                labels._read_manager(1, 2, None)

    def test_empty_library_write_must_verify_the_exact_single_temporary_label(self):
        editor_name = Mock()
        editor_name.GetValuePattern.return_value.Value = "New_Label"
        with (patch.object(labels.tables, "_button"), patch.object(labels.tables, "_await", return_value=3),
              patch.object(labels.tables, "_control", return_value=editor_name),
              patch.object(labels, "_read_manager") as read):
            for found in ([], [{"name": "Unrelated"}], [{"name": "New_Label"}, {"name": "Old"}]):
                read.return_value = (["Language 1"], found)
                with self.assertRaisesRegex(RuntimeError, "未能确认"):
                    labels._empty_library_languages(1, 2, Path("."))

    def test_three_request_forms_preserve_unmentioned_labels_states_languages(self):
        existing = [{"name": "Motor", "states": [["停", "Off"], ["开", "On"]]},
                    {"name": "Power", "states": [["电源", "Power"]]}]
        requests = [{"name": "Motor", "text": "停止"},
                    {"name": "Title", "texts": ["标题", "Title"]},
                    {"name": "Status", "states": [["等待"], ["Ready", "Ready"]]}]
        merged, added, updated = labels._merge_entries(existing, labels._entry_patches(requests), 2)
        self.assertEqual((added, updated), (2, 1))
        self.assertEqual(merged[0]["states"], [["停止", "Off"], ["开", "On"]])
        self.assertEqual(merged[1], existing[1])
        self.assertEqual(merged[2]["states"], [["标题", "Title"]])
        self.assertEqual(merged[3]["states"], [["等待", ""], ["Ready", "Ready"]])
        self.assertEqual(existing[0]["states"][0][0], "停")
        self.assertEqual(labels._merge_entries(merged, labels._entry_patches(requests), 2)[1:], (0, 0))

    def test_reject_ambiguous_or_malformed_requests_before_opening_editor(self):
        for entries in ([], [{"name": "A", "text": "1", "texts": ["2"]}],
                        [{"name": "A", "text": 3}], [{"name": "A\nB", "text": "x"}],
                        [{"name": "A", "states": [["0"], []]}],
                        [{"name": "A", "text": "0"}, {"name": "a", "text": "1"}]):
            with self.subTest(entries=entries), patch.object(labels, "_run_library") as edit:
                with self.assertRaises(ValueError):
                    labels.configure_label_library(None, entries)
                edit.assert_not_called()
        with self.assertRaisesRegex(ValueError, "语言数"):
            labels._merge_entries([], labels._entry_patches([{"name": "A", "texts": ["a", "b"]}]), 1)

    def _session(self, reads):
        stack = ExitStack()
        self.addCleanup(stack.close)
        for obj, method, result in ((labels.tables, "_selected_editor", nullcontext(Mock(NativeWindowHandle=8))),
                                    (labels.reader, "_window_context", {"project": "Example"}),
                                    (labels.reader, "_editor_title", "project title"),
                                    (labels.reader, "_same_project", True),
                                    (labels.gui, "IsWindow", True)):
            stack.enter_context(patch.object(obj, method, return_value=result))
        mocks = {m: stack.enter_context(patch.object(labels, m)) for m in
                 ("_open_library", "_read_manager", "_import_manager", "_accept_manager", "_cancel_manager")}
        mocks["_open_library"].side_effect = [10, 20]
        mocks["_read_manager"].side_effect = reads
        return mocks

    def test_commits_after_full_staged_match_and_reopens_project_library_to_confirm(self):
        expected = (["语言1"], [{"name": "A", "description": "", "states": [["甲"]]}])
        mocks = self._session([(["语言1"], []), expected, expected])
        result = labels.configure_label_library(None, [{"name": "A", "text": "甲"}])
        mocks["_accept_manager"].assert_called_once_with(10)
        mocks["_cancel_manager"].assert_called_once_with(8, 20)
        self.assertEqual((result["write_status"], result["added_count"], result["total_count"]),
                         ("verified", 1, 1))

    def test_readback_mismatch_cancels_staged_edit_before_commit(self):
        mocks = self._session([(["语言1"], []), (["语言1"], [])])
        with self.assertRaisesRegex(RuntimeError, "回读.*未提交.*已关闭"):
            labels.configure_label_library(None, [{"name": "A", "text": "甲"}])
        mocks["_accept_manager"].assert_not_called()
        mocks["_cancel_manager"].assert_called_once_with(8, 10)

    def test_reopened_library_mismatch_reports_uncertain_write(self):
        before = (["语言1"], [])
        staged = (["语言1"], [{"name": "A", "description": "", "states": [["甲"]]}])
        mocks = self._session([before, staged, before])
        with self.assertRaisesRegex(RuntimeError, "已请求写入.*尚未确认.*已关闭"):
            labels.configure_label_library(None, [{"name": "A", "text": "甲"}])
        mocks["_accept_manager"].assert_called_once_with(10)
        mocks["_cancel_manager"].assert_called_once_with(8, 20)

    def test_unchanged_request_reads_once_and_preserves_editor_state(self):
        before = (["语言1"], [{"name": "A", "states": [["甲"]]}])
        mocks = self._session([before])
        result = labels.configure_label_library(None, [{"name": "A", "text": "甲"}])
        self.assertEqual(result["write_status"], "unchanged")
        mocks["_import_manager"].assert_not_called()
        mocks["_accept_manager"].assert_not_called()
        mocks["_cancel_manager"].assert_called_once_with(8, 10)

    def test_import_waits_for_old_prompt_to_close_before_looking_for_success(self):
        sequence = []
        active = iter((True, False))
        def poll(check, message):
            result = check()
            return check() if result is None else result
        with (patch.object(labels, "_write_labels"), patch.object(labels, "_all_languages"),
              patch.object(labels.tables, "_file_dialog"), patch.object(labels.tables, "_control"),
              patch.object(labels.tables, "_button") as click,
              patch.object(labels.tables, "_await", side_effect=poll),
              patch.object(labels, "_import_prompt", return_value=4),
              patch.object(labels.gui, "IsWindow", side_effect=lambda _: sequence.append("wait") or next(active)),
              patch.object(labels.tables, "_complete", side_effect=lambda *_: sequence.append("result"))):
            labels._import_manager(1, 2, [], [], None, replace=False)
            self.assertIn(call(4, 7, "否(N)"), click.call_args_list)
        self.assertEqual(sequence, ["wait", "wait", "result"])

    def test_cancel_discards_uncommitted_changes_in_the_editors_save_prompt(self):
        def poll(check, message, timeout):
            self.assertIsNone(check())
            self.assertIsNone(check())
            self.assertTrue(check())
        with (patch.object(labels.tables, "_await", side_effect=poll),
              patch.object(labels.gui, "IsWindow", side_effect=(True, True, False)),
              patch.object(labels.gui, "IsWindowEnabled", side_effect=(True, False)),
              patch.object(labels.tables, "_windows", return_value=[4]),
              patch.object(labels.gui, "GetWindowText", return_value="EasyBuilder Pro"),
              patch.object(labels.gui, "GetDlgItemText", return_value="是否要保存变更 ?"),
              patch.object(labels.tables, "_button") as click):
            labels._cancel_manager(1, 2)
        self.assertEqual(click.call_args_list, [call(2, 2, "取消"), call(4, 7, "否(N)")])

    def test_read_only_never_commits_and_reports_its_close_failure(self):
        mocks = self._session([(["语言1"], [])])
        mocks["_cancel_manager"].side_effect = RuntimeError("close failed")
        with self.assertRaisesRegex(RuntimeError, "未能关闭文字标签库"):
            labels.read_label_library(None)
        mocks["_accept_manager"].assert_not_called()
        mocks["_import_manager"].assert_not_called()
