import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from core.hmi_backend import BackendManager, HMIBackend, WeintekBackend
from server.api_mcp_server import create_app


class BackendTests(unittest.TestCase):
    def test_manager_selects_running_host_and_routes_actual_screen_point(self):
        executor = Mock()
        executor.check_ebpro_running.return_value = False
        manager = BackendManager(executor)
        self.assertIsNone(manager.detect_active_backend())
        other = Mock(spec=HMIBackend, brand_id="example")
        other.is_running.return_value = True
        other.owns_screen_point.side_effect = lambda x, y: x >= 700
        manager.register(other)
        self.assertIs(manager.detect_active_backend(), other)
        with patch("core.canvas_drop._editor_under_pointer", side_effect=lambda x, y: 42 if x < 500 else None):
            self.assertIs(manager.backend_for_screen_point(120, 50), manager.backends["weintek"])
            self.assertIsNone(manager.backend_for_screen_point(501, 50))
            self.assertIs(manager.backend_for_screen_point(800, 50), other)
        with self.assertRaises(ValueError):
            manager.register(other)

    def test_weintek_delegates_with_original_executor(self):
        executor = Mock()
        backend = WeintekBackend(executor)
        self.assertIs(backend.executor, executor)
        self.assertIs(backend.place_widgets([], window_no=12), executor.place_widgets.return_value)
        executor.place_widgets.assert_called_once_with([], window_no=12)
        backend.import_picture_assets_batch([])
        executor.import_picture_assets_batch.assert_called_once_with([])
        for method, args, kwargs in (
            ("read_active_canvas", (), {}),
            ("clear_active_canvas", (), {}),
            ("list_project_windows", (), {}),
            ("switch_project_window", (11,), {}),
            ("create_project_window", (12,), {"name": "监控"}),
            ("get_window_properties", (12,), {}),
            ("update_window_properties", (12,), {"background_color": "#0B1420", "underlay_windows": []}),
        ):
            with self.subTest(method=method), patch(f"core.ebpro_canvas_reader.{method}") as target:
                self.assertIs(getattr(backend, method)(*args, **kwargs), target.return_value)
                target.assert_called_once_with(executor, *args, **kwargs)
        catalog = object()
        with patch("core.canvas_drop.drop_library_item") as drop, patch("core.canvas_drop.place_library_item") as place:
            backend.drop_library_item(catalog, "start", 800, 50, theme="tech_blue")
            backend.place_library_item(catalog, "start", 30, 60, theme="light_clean")
        drop.assert_called_once_with(executor, catalog, "start", 800, 50, theme="tech_blue")
        place.assert_called_once_with(executor, catalog, "start", 30, 60, theme="light_clean")

    def test_status_keeps_legacy_fields_and_reports_backend(self):
        executor = Mock(base_x=20, base_y=20, paste_index=0, is_busy=False)
        executor.list_available_templates.return_value = []
        app = create_app(executor, "backend-key")
        with TestClient(app, base_url="http://127.0.0.1") as client:
            for running, brand in ((False, None), (True, "weintek")):
                executor.check_ebpro_running.return_value = running
                result = client.get("/api/status", headers={"X-API-Key": "backend-key"}).json()
                self.assertEqual(result["backend"], brand)
                self.assertIs(result["ebpro_running"], running)
                self.assertEqual(result["templates"], [])
