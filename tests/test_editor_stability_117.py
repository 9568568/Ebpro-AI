"""Regression tests for explicit editor targets, page activation, and modal ownership."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from core import ebpro_canvas_reader as reader
from core.ebpro_executor import EBProExecutor, _choose_instance, editor_instances
from core.library_tree_selection import _object_id
from server.api_mcp_server import create_app


def instance(hwnd, project):
    return dict(hwnd=hwnd, pid=hwnd+100, project=project, title="EasyBuilder Pro : "+project)


class StabilityTests(TestCase):
    def setUp(self):
        self.ex = EBProExecutor()
        self.rows = [instance(10, "Alpha.emtp"), instance(20, "Beta.emtp")]

    def test_enumeration_continues_after_excluded_or_destroyed_windows(self):
        import win32gui

        def enumerate_windows(callback, context):
            for hwnd in (10, 20, 30, 40):
                self.assertIs(callback(hwnd, context), True)
            raise win32gui.error(2, "EnumWindows", "Window disappeared")

        with (patch("win32gui.EnumWindows", side_effect=enumerate_windows),
              patch("win32gui.GetClassName", side_effect=["Other", "EasyBuilderPro",
                    win32gui.error(2, "GetClassName", "Window disappeared"), "EasyBuilderPro"]),
              patch("win32gui.IsWindowVisible", side_effect=[False, True]),
              patch("win32gui.GetWindowText", return_value="EasyBuilder Pro : Bench.emtp - [10 - Home ]"),
              patch("win32process.GetWindowThreadProcessId", return_value=(5, 1234))):
            self.assertEqual([(row["hwnd"], row["pid"]) for row in editor_instances()], [(40, 1234)])

    def test_enumeration_failure_without_windows_reports_editor_unavailable(self):
        import win32gui

        with patch("win32gui.EnumWindows", side_effect=win32gui.error(2, "EnumWindows", "Desktop changed")):
            self.assertEqual(editor_instances(), [])
            self.assertFalse(self.ex.check_ebpro_running())

    def test_duplicate_names_require_handle_and_auto_never_chooses_foreground(self):
        self.assertEqual(_choose_instance(self.rows[:1]), self.rows[0])
        with self.assertRaisesRegex(ValueError, "Alpha.*Beta"):
            _choose_instance(self.rows)
        with self.assertRaisesRegex(ValueError, "唯一"):
            _choose_instance([self.rows[0], instance(20,"Alpha.emtp")], project="Alpha.emtp")

    def test_handle_survives_list_reordering_and_concurrent_default_selection(self):
        auto = MagicMock()
        auto.ControlFromHandle.side_effect = lambda h: SimpleNamespace(NativeWindowHandle=h)
        with (patch("core.ebpro_executor.editor_instances", return_value=self.rows),
              patch("core.ebpro_executor._probe_window"), patch.object(self.ex, "_editor_pid", side_effect=lambda h,*_:h+100)):
            with self.ex.editor_request(hwnd=10):
                self.assertEqual(self.ex._main_window(auto).NativeWindowHandle,10)
                self.rows.reverse()
                self.ex.select_instance(project="Beta.emtp")
                self.assertEqual(self.ex._main_window(auto).NativeWindowHandle,10)
            self.assertEqual(self.ex._main_window(auto).NativeWindowHandle,20)
            with patch.object(self.ex, "_editor_pid", return_value=None), self.assertRaises(RuntimeError):
                self.ex._main_window(auto)

    def test_rest_target_selection_and_request_override(self):
        client=TestClient(create_app(self.ex, "test"),headers={"X-API-Key":"test"})
        with (patch("core.ebpro_executor.editor_instances", return_value=self.rows),
              patch("core.ebpro_canvas_reader.list_project_windows",
                    side_effect=lambda ex: {"target":ex._request_instance.get()[0][0]})):
            self.assertEqual(client.post("/api/editor/select",json={"project":"Beta.emtp"}).json()["selected_instance"]["hwnd"],20)
            self.assertEqual(client.get("/api/windows",headers={"X-Maii-Editor-Hwnd":"10"}).json()["target"],10)
            self.assertEqual(client.get("/api/windows").json()["target"],20)
            self.assertEqual(client.get("/api/windows",headers={"X-Maii-Editor-Hwnd":"99"}).status_code,422)
            self.assertIsNone(client.post("/api/editor/select",json={}).json()["selected_instance"])

    def test_new_window_waits_for_requested_number_and_name(self):
        titles = [f"EasyBuilder Pro : Bench.emtp - [{n} - {name} ]" for n,name in
                  [(10,"Home"),(25,"Earlier"),(25,"New")]]
        with patch.object(reader,"_editor_title",side_effect=titles) as fetch:
            current=reader._same_project(None,"Bench.emtp",target_page=25,target_name="New",settle_timeout=2)
            self.assertEqual((current["window_no"], current["window_name"],fetch.call_count),(25,"New",3))

    def test_created_page_and_unconfirmed_activation(self):
        ex=SimpleNamespace(timeout=0)
        with (patch.object(reader,"_editor_title",return_value="EasyBuilder Pro : Bench.emtp - [10 - Home ]"),
              patch.object(reader,"_native_or_unavailable",return_value={"windows":[{"window_no":25,"name":"New"}]})):
            result=reader._created_window(ex,None,None,"Bench.emtp",25,"New","native")
            self.assertEqual((result["state"],result["created"],result["active_confirmed"]),("created_pending_activation",True,False))
            with self.assertRaisesRegex(RuntimeError,"未能核实"):
                reader._created_window(ex,None,None,"Bench.emtp",26,"New","native")

    def test_modal_candidates_exclude_foreign_process_and_other_main_in_same_process(self):
        main=SimpleNamespace(NativeWindowHandle=10,ProcessId=42)
        with (patch("win32gui.EnumWindows", side_effect=lambda f,p:[f(h,p) for h in (71,72,73,74)]),
              patch("win32gui.FindWindowEx", side_effect=[75, 0]), patch("win32gui.IsWindowVisible",return_value=True),
              patch("win32gui.GetClassName",return_value="#32770"),
              patch("win32gui.GetParent",side_effect=lambda h:10 if h==75 else 77),
              patch("win32gui.IsChild",side_effect=lambda _,h:h==74),
              patch("win32gui.GetAncestor",side_effect=lambda h,_:20 if h==73 else 10),
              patch("win32process.GetWindowThreadProcessId",side_effect=lambda h:(1,99 if h==72 else 42)),
              patch("win32gui.GetWindowText",return_value="属性")):
            self.assertEqual(self.ex._property_candidates(main),{71:"属性",75:"属性"})

    def test_old_modal_is_excluded_even_when_title_matches(self):
        with (patch.object(self.ex,"_property_candidates",side_effect=[{8:"旧属性"},{8:"旧属性",11:"新属性"}]),
              patch.object(self.ex,"_blob_paste_target"),patch("uiautomation.ControlFromHandle") as resolve):
            self.assertIs(self.ex._open_widget_dialog(MagicMock()), resolve.return_value)
            resolve.assert_called_once_with(11)

    def test_expired_image_id_explains_session_and_saved_images(self):
        with self.assertRaisesRegex(ValueError, "当前服务运行会话.*重新导入.*不影响工程中已保存的图片"):
            self.ex._native_picture({"blob_properties":{"image_asset_id":"missing"}})

    def test_directory_ids_allow_subfamilies_and_adjacent_descriptions(self):
        self.assertEqual(_object_id("SW_32_4（普通控件）"), "SW_32_4")
        self.assertIsNone(_object_id("第一层"))
