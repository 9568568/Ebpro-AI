"""First-paste resource creation using an isolated Windows temporary directory."""
from contextlib import ExitStack, nullcontext
import hashlib
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core import clipboard_sniffer, ebpro_native_bridge


class EditorPasteCacheTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = stack.enter_context(tempfile.TemporaryDirectory())
        self.target = Path(directory) / "EB_copy_buff"
        stack.enter_context(patch("win32api.GetTempPath", return_value=directory))
        self.editor = stack.enter_context(patch.object(ebpro_native_bridge, "running_editor_path",
                                                      return_value=Path("EasyBuilder Pro.exe")))
        self.verify = stack.enter_context(patch.object(ebpro_native_bridge, "_verify_editor_build"))

    def test_first_write_installs_original_421s_resource(self):
        clipboard_sniffer.ensure_editor_paste_cache(42)
        self.editor.assert_called_once_with(42)
        self.verify.assert_called_once_with(self.editor.return_value)
        self.assertEqual(hashlib.sha256(self.target.read_bytes()).hexdigest(),
                         "7c9fa136d4413fa6173637e883b6998d32e1d675f88cddff9dcbcf331820f4b8")

    def test_first_text_submission_prepares_resources_before_editor_write(self):
        from core.ebpro_executor import EBProExecutor
        runner = EBProExecutor()
        window = SimpleNamespace(ProcessId=42)
        widget = dict(type="text", x=24, y=18, width=180, height=36, label="设备运行",
                      blob_properties=dict(font="黑体", font_size=20, color="#24324A"))

        def submit(pid, editor, payloads, *, window_no):
            self.assertTrue(self.target.is_file())
            self.assertEqual((pid, len(payloads), window_no), (42, 1, 10))
            return {"pasted": 1, "active_window": window_no}

        with (patch.object(runner, "_ui_context", return_value=nullcontext()),
              patch.object(runner, "_main_window", return_value=window),
              patch.object(runner, "_checked_editor_hwnd"), patch.object(runner, "_require_no_modal"),
              patch.object(runner, "_register_addresses"), patch.object(runner, "_prepare_payloads"),
              patch.object(runner, "_extract_native_clipboard_blob", return_value=b"object"),
              patch.object(runner, "_standard_paste_selected", return_value=False),
              patch.object(ebpro_native_bridge, "paste_blobs_native", side_effect=submit) as send):
            result = runner.place_widgets([widget], lambda message: None, window_no=10)
        send.assert_called_once()
        self.assertEqual(result["count"], 1)

    def test_existing_editor_resource_is_preserved(self):
        self.target.write_bytes(b"current editor selection")
        clipboard_sniffer.ensure_editor_paste_cache(42)
        self.assertEqual(self.target.read_bytes(), b"current editor selection")
        self.editor.assert_not_called()

    def test_directory_is_not_accepted_as_editor_resource(self):
        self.target.mkdir()
        with self.assertRaisesRegex(RuntimeError, "无法准备本次粘贴"):
            clipboard_sniffer.ensure_editor_paste_cache(42)
        self.assertTrue(self.target.is_dir())

    def test_unsupported_editor_keeps_its_own_paste_workflow(self):
        self.verify.side_effect = ebpro_native_bridge.NativeOperationUnavailable("other build")
        clipboard_sniffer.ensure_editor_paste_cache(42)
        self.assertFalse(self.target.exists())

    def test_damaged_resource_is_not_published(self):
        with patch.object(clipboard_sniffer, "read_template_bytes", return_value=b"incomplete"):
            with self.assertRaisesRegex(RuntimeError, "粘贴所需资源校验失败"):
                clipboard_sniffer.ensure_editor_paste_cache(42)
        self.assertFalse(self.target.exists())

    def test_concurrent_editor_copy_wins(self):
        rename = Path.rename
        def publish(staged, target):
            target.write_bytes(b"new editor selection")
            return rename(staged, target)
        with patch.object(Path, "rename", publish):
            clipboard_sniffer.ensure_editor_paste_cache(42)
        self.assertEqual(self.target.read_bytes(), b"new editor selection")
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    def test_interrupted_preparation_leaves_no_incomplete_file_and_can_be_retried(self):
        with patch.object(Path, "write_bytes", side_effect=PermissionError):
            with self.assertRaisesRegex(RuntimeError, "无法准备本次粘贴"):
                clipboard_sniffer.ensure_editor_paste_cache(42)
        self.assertEqual(list(self.target.parent.iterdir()), [])
        clipboard_sniffer.ensure_editor_paste_cache(42)
        self.assertTrue(self.target.is_file())
