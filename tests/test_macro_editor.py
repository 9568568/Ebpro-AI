from contextlib import ExitStack, nullcontext
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from core import ebpro_macro_editor as editor


class MacroEditorTests(TestCase):
    def test_ownerless_manager_is_selected_when_requested_with_zero(self):
        with (patch.object(editor, "_dialogs", return_value=[10, 20]),
              patch.object(editor.gui, "GetWindowText", return_value="宏指令"),
              patch.object(editor, "get_related_window", side_effect=[None, 30])):
            self.assertEqual(editor._find_dialog(1, "宏指令", 0), 10)

    def test_slot_selection_includes_uncompiled_entries(self):
        entries = {0: ("reserved", set(), None, True), 1: ("old", set(), None, True),
                   3: ("unfinished", set(), None, False)}
        request = {"name": "new", "macro_id": None}
        self.assertEqual(editor._destination(entries, request), 2)
        self.assertEqual(editor._destination(entries, {"name": "old", "macro_id": 1}), 1)
        for ident in [None, 2]:
            with self.assertRaisesRegex(ValueError, "同名"):
                editor._destination(entries, {"name": "Unfinished", "macro_id": ident})
        with self.assertRaisesRegex(ValueError, "可用"):
            editor._destination(dict.fromkeys(range(1, 256), ("slot", set(), None, True)), request)

    def test_summary_requires_the_editor_footer(self):
        self.assertIsNone(editor._summary(["compiler idle"]))
        self.assertIsNone(editor._summary(["error C1 : 语法错误"]))
        self.assertEqual(editor._summary([" -3 error(s) 2 warning(s)"]), (3, 2))
        self.assertEqual(editor._summary(["0 error(s) 0 warning(s)"]), (0, 0))

    def test_compiler_warnings_preserve_real_localized_details(self):
        lines = ["注意 W2 : 变数未初始化 : temperature", "注意 W2 : 变数未初始化 : level",
                 "注意 W2 : 变数未初始化 : high", "0 error(s) 3 warning(s)"]
        self.assertEqual(editor._warnings(lines), lines[:-1])
        self.assertEqual(editor._warnings(["warning W2 : level", "0 error(s) 1 warning(s)"]),
                         ["warning W2 : level"])
        self.assertEqual(editor._warnings(["0 error(s) 1 warning(s)"]), ["0 error(s) 1 warning(s)"])
        self.assertEqual(editor._warnings(["0 error(s) 0 warning(s)"]), [])

    def test_source_line_requires_a_unique_exact_match(self):
        text = "start\n  set(x)\n  set(x)\nend"
        self.assertEqual(editor._line_number(text, "end\r\n"), 4)
        for selected in ["  set(x)", "set(x)", "", "start\n  set(x)"]:
            self.assertIsNone(editor._line_number(text, selected))

    def test_disabled_editor_cannot_reuse_an_earlier_success(self):
        with (patch.object(editor, "_control", return_value=SimpleNamespace(IsEnabled=False)),
              patch.object(editor, "get_related_window", return_value=20),
              patch.object(editor.gui, "IsWindowEnabled", return_value=True),
              patch.object(editor, "_dialogs", return_value=[10, 20]),
              patch.object(editor, "_send") as send):
            with self.assertRaisesRegex(RuntimeError, "不可编译"):
                editor._compile(10, "code")
            send.assert_not_called()

    def test_unexpected_dialog_blocks_results(self):
        with (patch.object(editor, "_control", return_value=MagicMock()),
              patch.object(editor, "get_related_window", return_value=20),
              patch.object(editor.gui, "IsWindowEnabled", return_value=True),
              patch.object(editor, "_dialogs", side_effect=[[10, 20], [10, 20, 30]]),
              patch.object(editor, "_send") as send):
            with self.assertRaisesRegex(RuntimeError, "待处理"):
                editor._compile(10, "code")
            send.assert_called_once()

    def test_line_location_never_masks_native_error_messages(self):
        output = MagicMock()
        lines = ["error C37 : 未声明的标识符 : myVar", "error C1 : 语法错误", "-2 error(s) 0 warning(s)"]
        output.GetChildren.return_value = [SimpleNamespace(Name=line, ControlTypeName="ListItemControl")
                                           for line in lines]
        with (patch.object(editor, "_control", side_effect=[MagicMock(), output]),
              patch.object(editor, "get_related_window", return_value=20),
              patch.object(editor.gui, "IsWindowEnabled", return_value=True),
              patch.object(editor, "_dialogs", return_value=[10, 20]),
              patch.object(editor, "_send"),
              patch.object(editor, "_error_line", side_effect=[3, Exception("unavailable")])):
            with self.assertRaises(ValueError) as error:
                editor._compile(10, "source")
        self.assertIn("源码第 3 行", str(error.exception))
        for line in lines:
            self.assertIn(line, str(error.exception))

    def test_a_pending_compile_cannot_be_updated_through_another_project(self):
        state = SimpleNamespace(editor_window=SimpleNamespace(NativeWindowHandle=99))
        from core.ebpro_executor import EBProExecutor
        executor = EBProExecutor()
        executor._pending_macros[10] = (10, "a.emtp", 20, 30, 1, "name")
        executor._main_window = MagicMock(return_value=state.editor_window)
        with patch.object(executor, "_require_no_modal") as check, editor._target_editor(executor) as window:
            self.assertEqual(window.NativeWindowHandle,99)
            check.assert_called_once_with(window)
            self.assertIn(10,executor._pending_macros)

    def test_conflicting_name_closes_only_the_manager_opened_by_this_call(self):
        executor = SimpleNamespace()
        with ExitStack() as stack:
            stack.enter_context(patch.object(editor, "_target_editor",
                                return_value=nullcontext(SimpleNamespace(NativeWindowHandle=1))))
            stack.enter_context(patch.object(editor.reader, "_editor_title", return_value="EasyBuilder Pro : test"))
            stack.enter_context(patch.object(editor, "_open_manager", return_value=2))
            stack.enter_context(patch.object(editor, "_rows", return_value={1: ("old", set(), None, True)}))
            leave = stack.enter_context(patch.object(editor, "_leave"))
            edit = stack.enter_context(patch.object(editor, "_show_editor"))
            with self.assertRaisesRegex(ValueError, "同名"):
                editor.write_macro(executor, {"macro_id": None, "name": "old"})
            leave.assert_called_once_with(2, 2, "离开")
            edit.assert_not_called()
