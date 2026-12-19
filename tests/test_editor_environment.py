"""Offline preflight checks against synthetic editor identities and executable bytes."""
import asyncio
import hashlib
import json
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from core import ebpro_native_bridge as bridge
from core.ebpro_executor import EBProExecutor, EditorDependencyError, _project_id
from server.api_mcp_server import create_app


def instance(pid=123, version="421s"):
    return dict(hwnd=pid + 1, pid=pid, project="Demo.cmtp", project_id=str(pid),
                title=f"EasyBuilder Pro V6.10.02.{version} : Demo.cmtp - [10 - Main]")


class EditorEnvironmentTests(TestCase):
    def setUp(self):
        self.executor = EBProExecutor()
        self.executor.list_available_templates = lambda: []
        key = token_urlsafe(24)
        self.app = create_app(self.executor, key)
        self.client = self.enterContext(TestClient(self.app, headers={"X-API-Key": key}))
        self.enterContext(patch("core.ebpro_preview.editor_status", return_value=dict(has_modal_dialog=False)))
        self.permissions = dict(elevation_mismatch=False)
        self.enterContext(patch("server.api_mcp_server.window_permissions", return_value=self.permissions))
        self.enterContext(patch("core.hmi_backend.BackendManager._remember_foreground"))
        self.components = self.enterContext(patch.object(bridge, "is_native_bridge_available", return_value=True))
        self.attach = self.enterContext(patch.object(bridge, "ensure_attached"))
        self.enterContext(patch.dict("os.environ", {"WEINTEK_EBPRO_EXE": ""}))
        self.enterContext(patch.object(bridge, "_VERIFIED_EDITORS", {}))
        binary = Path(self.enterContext(TemporaryDirectory())) / "fixture.bin"
        binary.write_bytes(b"simulated editor")
        self.path = self.enterContext(patch.object(bridge, "running_editor_path", return_value=binary))
        self.enterContext(patch.object(bridge, "_EDITOR_SHA256", hashlib.sha256(binary.read_bytes()).hexdigest()))

    def tearDown(self):
        self.attach.assert_not_called()

    def status(self, **headers):
        response = self.client.get("/api/status?include_capabilities=false", headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def mcp_status(self):
        result = asyncio.run(self.app.state.mcp.call_tool("get_ebpro_environment", {}))
        return json.loads(result[0].text)

    def test_missing_timezone_preserves_diagnostics_and_blocks_selection(self):
        row = instance()
        handle = Mock()
        with (patch("win32gui.EnumWindows", side_effect=lambda visit, arg: visit(row["hwnd"], arg)),
              patch("win32gui.GetClassName", return_value="EasyBuilderPro"),
              patch("win32gui.IsWindowVisible", return_value=True),
              patch("win32gui.GetWindowText", return_value=row["title"]),
              patch("win32process.GetWindowThreadProcessId", return_value=(1, row["pid"])),
              patch("win32api.OpenProcess", return_value=handle),
              patch("win32process.GetProcessTimes", side_effect=ModuleNotFoundError(
                  "untrusted error details", name="win32timezone")) as times):
            for result in (self.status(), self.status(**{"X-Maii-Editor-Hwnd": str(row["hwnd"])}),
                           self.mcp_status()):
                self.assertIsNone(result["ebpro_running"])
                self.assertEqual(result["environment_error"]["code"], "missing_win32timezone")
                self.assertIn("win32timezone", result["environment_error"]["message"])
                self.assertNotIn("untrusted", str(result))
                self.assertFalse(result["fast_path_available"])
                self.assertIsNone(result["selected_instance"])
            self.path.assert_not_called()
            with self.assertRaises(EditorDependencyError):
                self.executor.select_instance(hwnd=row["hwnd"])
            self.assertIsNone(self.executor.requested_instance)
            self.assertEqual(self.client.post("/api/editor/select", json={"hwnd": row["hwnd"]}).status_code, 503)
            times.side_effect = ModuleNotFoundError(name="unrelated")
            with self.assertRaises(ModuleNotFoundError):
                _project_id(row["pid"], row["project"])
            self.assertEqual(handle.Close.call_count, times.call_count)

    def test_lightweight_status_checks_hash_and_detects_conflicting_title(self):
        rows = [instance()]
        with patch("core.ebpro_executor.editor_instances", return_value=rows):
            result = self.status()
            self.assertEqual(result, self.mcp_status())
            self.assertIsNone(result["environment_error"])
            self.assertEqual(result["editor_version"], "V6.10.02.421s")
            self.assertTrue(result["editor_build_verified"])
            self.assertTrue(result["native_bridge_available"])
            self.assertTrue(result["fast_path_available"])
            rows[0] = instance(version="300s")
            result = self.status()
            self.assertEqual(result["editor_version"], "V6.10.02.300s")
            self.assertFalse(result["fast_path_available"])
            self.assertIn("不一致", result["fast_path_reason"])
            self.path.return_value.write_bytes(b"different simulated executable")
            for version in ("300s", "421s"):
                rows[0] = instance(version=version)
                result = self.status()
                self.assertFalse(result["editor_build_verified"])
                self.assertFalse(result["fast_path_available"])
                self.assertIn("不匹配", result["fast_path_reason"])

    def test_status_binds_to_selected_process_and_never_guesses_after_change(self):
        rows = []
        with patch("core.ebpro_executor.editor_instances", return_value=rows):
            self.assertFalse(self.status()["fast_path_available"])
            rows.extend([instance(), instance(321)])
            self.assertIn("多个", self.status()["fast_path_reason"])
            self.path.assert_not_called()
            self.client.post("/api/editor/select", json={"hwnd": rows[1]["hwnd"]}).raise_for_status()
            self.assertTrue(self.status()["fast_path_available"])
            self.path.assert_called_once_with(321)
            rows[1] = dict(rows[1], project_id="changed")
            result = self.status()
            self.assertTrue(result["selection_stale"])
            self.assertIsNone(result["editor_version"])
            self.assertFalse(result["fast_path_available"])
            self.path.assert_called_once_with(321)

    def test_status_respects_permissions_missing_components_and_session_state(self):
        row = instance()
        with patch("core.ebpro_executor.editor_instances", return_value=[row]):
            self.path.side_effect = PermissionError("private path")
            result = self.status()
            self.assertFalse(result["fast_path_available"])
            self.assertNotIn("private path", str(result))
            self.path.side_effect = None
            self.components.return_value = False
            result = self.status()
            self.assertTrue(result["editor_build_verified"])
            self.assertFalse(result["native_bridge_available"])
            self.assertFalse(result["fast_path_available"])
            self.components.return_value = True
            self.permissions["elevation_mismatch"] = True
            self.assertFalse(self.status()["fast_path_available"])
            self.permissions["elevation_mismatch"] = False
            self.executor.paste_mode = "clipboard"
            self.assertFalse(self.status()["fast_path_available"])
            self.executor.paste_mode = "auto"
            self.executor._native_paste_faults.add(row["pid"])
            self.assertFalse(self.status()["fast_path_available"])
