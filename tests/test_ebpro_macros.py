import unittest
from unittest.mock import patch

from core.ebpro_executor import EBProExecutor
from core.ebpro_macros import upsert_ebpro_macro, validate_macro
from core.public_messages import public_text


PROGRAM = (
    "macro_command main()\n"
    "short value\n"
    'GetData(value, "Local HMI", LW, 200, 1)\n'
    "value = value + 1\n"
    'SetData(value, "Local HMI", LW, 200, 1)\n'
    "end macro_command"
)


class MacroValidationTests(unittest.TestCase):
    def test_code_is_preserved_with_lf_and_exact_period_bounds(self):
        for index, period in ((1, 0.1), (255, 86400), (None, 0.3), (None, None)):
            with self.subTest(index=index, period=period):
                result = validate_macro("调温 " + "a" * 61, PROGRAM.replace("\n", "\r\n"), index, period, True)
                self.assertEqual(result, dict(name="调温 " + "a" * 61, code=PROGRAM, macro_id=index,
                                             periodic_seconds=period, run_on_startup=True))

    def test_invalid_settings_leave_the_editor_untouched(self):
        args = dict(name="温度", code=PROGRAM)
        invalid = {
            "name": [None, "", " ", "x" * 65, "a\nb", "a\tb", "a/b", "a\\b", "<", ">", ":", "?",
                     '"', "|", "*", "\ud800"],
            "macro_id": [True, 0, 256, "4", 1.5],
            "periodic_seconds": [False, -1, 0, 0.05, 1.25, 86400.1, 0.30000000000000004,
                                 float("nan"), float("inf"), "1"],
            "run_on_startup": [0, 1, "true", None],
            "code": [None, " ", "macro_command main()", "end macro_command",
                     "// macro_command main()\n// end macro_command",
                     "/*\nmacro_command main()\nend macro_command\n*/",
                     'TRACE("macro_command main()")\nTRACE("end macro_command")',
                     "end macro_command\nmacro_command main()", PROGRAM + "\n" + PROGRAM,
                     PROGRAM.replace("end macro_command", "end_macro_command"), PROGRAM + "\0",
                     PROGRAM.replace("main()", "main(short x)")],
        }
        # A plain object intentionally has no editor methods. Validation must finish first.
        for key, values in invalid.items():
            for v in values:
                with self.subTest(key=key, value=repr(v)), self.assertRaises(ValueError):
                    upsert_ebpro_macro(object(), **(args | {key: v}))

    def test_globals_subroutines_and_comments_are_left_for_the_compiler(self):
        code = (
            "short offset = 2\n"
            "sub short next_value(short n)\nreturn n + offset\nend sub\n"
            "// macro_command main()\n"
            "macro_command main ( ) // entry\n"
            'TRACE("end macro_command // text")\n'
            "end macro_command // done\n// end macro_command\n"
        )
        self.assertEqual(validate_macro("仿真", code)["code"], code)


class MacroCallTests(unittest.TestCase):
    @patch("core.ebpro_macro_editor.write_macro")
    def test_executor_returns_the_compiler_receipt_and_holds_the_batch_lock(self, write):
        result = dict(ok=True, macro_id=3, name="温度仿真", compiler_output="编译成功", warnings=[])
        executor = EBProExecutor()

        def confirmed(target, request):
            self.assertIs(target, executor)
            self.assertTrue(target._lock.locked())
            self.assertEqual(request, dict(name="温度仿真", code=PROGRAM, macro_id=3, periodic_seconds=0.5,
                                           run_on_startup=False))
            return result

        write.side_effect = confirmed
        self.assertEqual(executor.upsert_ebpro_macro("温度仿真", PROGRAM, 3, .5), result)
        write.assert_called_once()
        self.assertFalse(executor._lock.locked())

    @patch("core.ebpro_macro_editor.write_macro")
    def test_compiler_error_keeps_its_line_number_and_is_public(self, write):
        write.side_effect = ValueError("第 3 行 C31：DLL 参数类型无效")
        with self.assertRaisesRegex(ValueError, "第 3 行 C31") as failure:
            upsert_ebpro_macro(object(), "测试", PROGRAM)
        self.assertEqual(str(failure.exception), public_text(str(failure.exception)))
        self.assertIn('SetData(v, "Local HMI", LW, 120, 1)', str(failure.exception))
        write.assert_called_once()
