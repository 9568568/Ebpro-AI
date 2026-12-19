"""Editor selections remain local to a client and tied to the same project."""
from contextlib import ExitStack, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from core import ebpro_preview as preview
from core.ebpro_executor import EBProExecutor, editor_instances


class EditorTargetScopeTests(TestCase):
    def setUp(self):
        self.ex = EBProExecutor()
        self.auto = Mock()
        self.auto.ControlFromHandle.side_effect = lambda hwnd: SimpleNamespace(
            NativeWindowHandle=hwnd, ProcessId=self.pids[hwnd])
        self.projects = {10: "Alpha.emtp", 20: "Beta.emtp"}
        self.pids = {10: 110, 20: 120}
        self.page = 10
        self.started = "first"
        self.title = lambda hwnd: f"EasyBuilder Pro : {self.projects[hwnd]} - [{self.page} - View]"
        stack = ExitStack()
        self.addCleanup(stack.close)
        for name, options in [
            ("win32gui.EnumWindows", dict(side_effect=lambda visitor, arg: [visitor(h, arg) for h in self.projects])),
            ("win32gui.GetWindowText", dict(side_effect=lambda hwnd: self.title(hwnd))),
            ("win32gui.GetClassName", dict(return_value="EasyBuilderPro")),
            ("win32gui.IsWindowVisible", dict(return_value=True)),
            ("win32gui.IsWindow", dict(side_effect=self.projects.__contains__)),
            ("win32process.GetWindowThreadProcessId", dict(side_effect=lambda hwnd: (1, self.pids[hwnd]))),
            ("win32api.OpenProcess", dict(return_value=Mock())),
            ("win32process.GetProcessTimes", dict(side_effect=lambda handle: {"CreationTime": self.started})),
            ("core.ebpro_executor._probe_window", {}),
        ]:
            stack.enter_context(patch(name, **options))

    def select(self, hwnd=10):
        return self.ex.resolve_instance(hwnd=hwnd)["selected_instance"]

    def test_local_selection_and_per_request_override_do_not_mutate_default(self):
        self.ex.select_instance(hwnd=20)
        a = self.select()
        self.assertEqual(self.ex.requested_instance, (20, 120))
        with self.ex.editor_request(selection=a):
            with self.ex.editor_request():
                self.assertEqual(self.ex._main_window(self.auto).NativeWindowHandle, 10)
            with self.ex.editor_request(hwnd=20, selection=a):
                self.assertEqual(self.ex._main_window(self.auto).NativeWindowHandle, 20)
            self.assertEqual(self.ex.requested_instance, (10, 110))
        with self.ex.editor_request(selection=None):
            self.assertIsNone(self.ex.requested_instance)
            with self.assertRaisesRegex(ValueError, "唯一"):
                self.ex._main_window(self.auto)
        self.assertEqual(self.ex.requested_instance, (20, 120))

    @patch("core.ebpro_executor.public_text", return_value="Masked")
    def test_page_navigation_allowed_but_changed_project_rejected_before_writing(self, _):
        a = self.select()
        self.assertNotIn("Alpha", str(a))
        with self.ex.editor_request(selection=a):
            window = self.ex._main_window(self.auto)
            self.page += 1
            self.assertTrue(self.ex.matches_requested_instance(editor_instances()[0]))
            self.assertEqual(self.ex._checked_editor_hwnd(window), 10)
            self.projects[10] = "Second.emtp"
            current = editor_instances()[0]
            self.assertEqual(current["project"], a["project"])
            self.assertFalse(self.ex.matches_requested_instance(current))
            with self.assertRaisesRegex(RuntimeError, "重新选择"):
                self.ex._checked_editor_hwnd(window)
            with self.assertRaisesRegex(RuntimeError, "重新选择"):
                self.ex._main_window(self.auto)
        self.auto.ControlFromHandle.assert_called_once_with(10)

    def test_changed_process_or_unrecognizable_title_cannot_reuse_selection(self):
        with self.ex.editor_request(selection=self.select()):
            window = self.ex._main_window(self.auto)
            self.pids[10] += 1
            with self.assertRaises(RuntimeError):
                self.ex._checked_editor_hwnd(window)
            self.pids[10] -= 1
            self.started = "recycled"
            with self.assertRaisesRegex(RuntimeError, "重新选择"):
                self.ex._main_window(self.auto)
            self.started = "first"
            self.title = lambda _: "EasyBuilder Pro"
            with self.assertRaisesRegex(RuntimeError, "重新选择"):
                self.ex._main_window(self.auto)

    def test_inaccessible_process_time_still_checks_project_and_handle(self):
        with patch("win32api.OpenProcess", side_effect=PermissionError), \
             self.ex.editor_request(selection=self.select()):
            window = self.ex._main_window(self.auto)
            self.assertEqual(self.ex._checked_editor_hwnd(window), 10)
            self.projects[10] = "Other.emtp"
            with self.assertRaisesRegex(RuntimeError, "重新选择"):
                self.ex._checked_editor_hwnd(window)

    def test_cached_window_cannot_cross_targets(self):
        a, b = self.select(), self.select(20)
        with self.ex.editor_request(selection=a):
            self.ex._thread_state.editor_window = self.ex._main_window(self.auto)
            with self.ex.editor_request(selection=b), self.assertRaisesRegex(RuntimeError, "重新选择"):
                self.ex._main_window(self.auto)

    def test_save_as_updates_only_the_initiating_client_and_allows_the_next_save(self):
        self.ex.select_instance(hwnd=10)
        original = self.select()
        updates = []

        def save_as(_hwnd, _title, target):
            target.write_bytes(b"fixture")
            self.projects[10] = target.name

        with (TemporaryDirectory() as folder,
              self.ex.editor_request(selection=original, on_saved_selection=updates.append),
              patch.object(self.ex, "_require_no_modal"),
              patch("win32gui.PostMessage") as post,
              patch("win32gui.IsWindowEnabled", return_value=True),
              patch("core.ebpro_table_import._dialog", return_value=104),
              patch("core.ebpro_table_import._file_dialog", side_effect=save_as),
              patch.object(preview, "_send") as send):
            self.ex.asset_inbox = Path(folder)
            window = self.ex._main_window(self.auto)
            with patch.object(preview.reader, "_editor", return_value=nullcontext((None, window))):
                preview.save_project(self.ex, "Renamed.emtp")
            post.assert_called_once_with(10, preview.win32con.WM_COMMAND, preview._SAVE_AS_COMMAND, 0)
            self.assertEqual(updates, [self.select()])
            self.assertEqual(preview._save(self.ex, window)["project"], "Renamed.emtp")
            self.assertEqual(len(updates), 1)
            send.assert_called_once()
        self.assertEqual(original["project"], "Alpha.emtp")
        with self.assertRaisesRegex(RuntimeError, "重新选择"):
            self.ex._main_window(self.auto)  # The desktop did not initiate this save.
        with self.ex.editor_request(selection=updates[0]):
            self.assertEqual(self.ex._main_window(self.auto).NativeWindowHandle, 10)

    def test_follow_save_rejects_another_process_or_unverified_destination(self):
        updates = []
        with self.ex.editor_request(selection=self.select(), on_saved_selection=updates.append):
            self.projects[10] = "New.emtp"
            with self.assertRaisesRegex(RuntimeError, "重新选择"):
                self.ex._accept_saved_project(10, "Alpha.emtp", "Wrong.emtp")
            self.started = "recycled"
            with self.assertRaisesRegex(RuntimeError, "重新选择"):
                self.ex._accept_saved_project(10, "Alpha.emtp", "New.emtp")
            self.assertEqual(updates, [])

    def test_desktop_and_temporary_override_follow_their_own_saves_only(self):
        self.ex.select_instance(hwnd=10)
        updates = []
        with self.ex.editor_request():
            self.projects[10] = "Updated.emtp"
            self.ex._accept_saved_project(10, "Alpha.emtp", "Updated.emtp")
        with self.ex.editor_request(hwnd=20, selection=self.select(), on_saved_selection=updates.append):
            self.projects[20] = "Other.emtp"
            self.ex._accept_saved_project(20, "Beta.emtp", "Other.emtp")
            self.assertTrue(self.ex.matches_requested_instance(self.select(20)))
        self.assertEqual(updates, [])
        self.assertTrue(self.ex.matches_requested_instance(self.select()))

    def test_preview_does_not_resave_after_manual_project_switch_during_simulation(self):
        del self.projects[20]

        def editor(executor, **kwargs):
            return nullcontext((self.auto, executor._main_window(self.auto)))

        with (TemporaryDirectory() as folder,
              patch("core.ebpro_native_bridge.running_editor_path", return_value=True),
              patch.object(preview.reader, "_editor", side_effect=editor),
              patch.object(self.ex, "_require_no_modal"),
              patch.object(preview, "_simulator_children", return_value=set()),
              patch.object(preview, "_project_canvas_size"),
              patch.object(preview, "_send") as send,
              patch.object(preview, "_start_simulation"),
              patch.object(preview, "_wait_for_simulation", return_value=True),
              patch.object(preview.time, "sleep"),
              patch.object(preview, "_simulator_client", return_value=(99, 32, 32)),
              patch.object(preview, "_stable_frame", return_value=SimpleNamespace(shape=(32, 32, 3))),
              patch.object(preview, "_finish_simulation", side_effect=lambda _: self.projects.update({10: "Other.emtp"}))):
            self.ex.asset_inbox = Path(folder)
            with self.assertRaisesRegex(RuntimeError, "重新选择"):
                preview.capture_simulation_preview(self.ex)
            send.assert_called_once_with(10, preview.win32con.WM_COMMAND, preview._SAVE_COMMAND, 0, 20000)

    def test_single_editor_is_pinned_only_until_end_of_request(self):
        del self.projects[20]
        with patch("core.ebpro_native_bridge.running_editor_path", return_value=True), \
             patch("core.ebpro_executor.editor_instances", wraps=editor_instances) as scan:
            with self.ex.editor_request(selection=None):
                window = self.ex._main_window(self.auto)
                self.projects[10] = "Second.emtp"
                with self.assertRaisesRegex(RuntimeError, "重新选择"):
                    self.ex._checked_editor_hwnd(window)
                with self.assertRaisesRegex(RuntimeError, "重新选择"):
                    self.ex._main_window(self.auto)
            scan.assert_called_once()
            self.assertIsNone(self.ex.requested_instance)
            with self.ex.editor_request(selection=None):
                self.assertEqual(self.ex._main_window(self.auto).NativeWindowHandle, 10)
            self.assertEqual(scan.call_count, 2)
