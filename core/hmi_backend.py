"""Host interface shared by the desktop, REST service, and MCP tools."""
from abc import ABC, abstractmethod

from . import canvas_drop, ebpro_canvas_reader


class HMIBackend(ABC):
    brand_id: str
    display_name: str

    @property
    def is_busy(self):
        return False

    @abstractmethod
    def is_running(self): ...

    @abstractmethod
    def owns_screen_point(self, screen_x, screen_y): ...

    @abstractmethod
    def list_available_templates(self): ...

    @abstractmethod
    def place_widgets(self, widgets, **options): ...

    @abstractmethod
    def read_active_canvas(self, **options): ...
    def overwrite_stamps(self, project, numbers): ...

    @abstractmethod
    def clear_active_canvas(self, **options): ...

    @abstractmethod
    def list_project_windows(self): ...

    @abstractmethod
    def switch_project_window(self, window_no): ...

    @abstractmethod
    def create_project_window(self, window_no, **options): ...

    @abstractmethod
    def get_window_properties(self, window_no=None): ...

    @abstractmethod
    def update_window_properties(self, window_no=None, **changes): ...

    @abstractmethod
    def import_picture_assets_batch(self, pairs, **options): ...

    @abstractmethod
    def drop_library_item(self, library, item_id, screen_x, screen_y, **options): ...

    @abstractmethod
    def place_library_item(self, library, item_id, x, y, **options): ...


class WeintekBackend(HMIBackend):
    brand_id = "weintek"
    display_name = "EasyBuilder Pro"

    def __init__(self, executor):
        self.executor = executor

    def is_running(self):
        return self.executor.check_ebpro_running()

    @property
    def is_busy(self):
        return bool(self.executor.is_busy)

    def owns_screen_point(self, screen_x, screen_y):
        return bool(canvas_drop._editor_under_pointer(screen_x, screen_y))

    def list_available_templates(self):
        return self.executor.list_available_templates()

    def place_widgets(self, widgets, **options):
        return self.executor.place_widgets(widgets, **options)

    def read_active_canvas(self, **options):
        return ebpro_canvas_reader.read_active_canvas(self.executor, **options)

    def overwrite_stamps(self, project, numbers):
        return ebpro_canvas_reader.overwrite_stamps(self.executor, project, numbers)

    def clear_active_canvas(self, **options):
        return ebpro_canvas_reader.clear_active_canvas(self.executor, **options)

    def list_project_windows(self):
        return ebpro_canvas_reader.list_project_windows(self.executor)

    def switch_project_window(self, window_no):
        return ebpro_canvas_reader.switch_project_window(self.executor, window_no)

    def create_project_window(self, *args, **options):
        return ebpro_canvas_reader.create_project_window(self.executor, *args, **options)

    def get_window_properties(self, window_no=None):
        return ebpro_canvas_reader.get_window_properties(self.executor, window_no)

    def update_window_properties(self, window_no=None, **changes):
        return ebpro_canvas_reader.update_window_properties(self.executor, window_no, **changes)

    def import_picture_assets_batch(self, pairs, **options):
        return self.executor.import_picture_assets_batch(pairs, **options)

    def import_data_sampling(self, groups, **options):
        return self.executor.import_data_sampling(groups, **options)

    def import_event_alarms(self, alarms, **options):
        return self.executor.import_event_alarms(alarms, **options)

    def read_label_library(self):
        return self.executor.read_label_library()

    def configure_label_library(self, entries):
        return self.executor.configure_label_library(entries)

    def upsert_ebpro_macro(self, name: str, code: str, macro_id: int | None = None,
                           periodic_seconds: float | None = None, run_on_startup: bool = False) -> dict:
        return self.executor.upsert_ebpro_macro(name, code, macro_id=macro_id,
                                               periodic_seconds=periodic_seconds, run_on_startup=run_on_startup)

    def drop_library_item(self, library, item_id, screen_x, screen_y, **options):
        return canvas_drop.drop_library_item(self.executor, library, item_id, screen_x, screen_y, **options)

    def place_library_item(self, library, item_id, x, y, **options):
        return canvas_drop.place_library_item(self.executor, library, item_id, x, y, **options)


class BackendManager:
    def __init__(self, executor=None):
        self.backends: dict[str, HMIBackend] = {}
        self._last_active = None
        if executor is not None:
            self.register(WeintekBackend(executor))

    def register(self, backend: HMIBackend):
        if backend.brand_id in self.backends:
            raise ValueError("组态软件已注册。")
        self.backends[backend.brand_id] = backend

    def detect_active_backend(self) -> HMIBackend | None:
        states = self.status()
        running = [self.backends[name] for name,state in states.items() if state["running"]]
        return self._last_active if self._last_active in running else next(iter(running),None)

    def _remember_foreground(self, running):
        try:
            import win32gui
            foreground = win32gui.GetForegroundWindow()
            if not foreground:
                return
            left,top,right,bottom = win32gui.GetWindowRect(foreground)
            for backend in running:
                if backend.owns_screen_point((left+right)//2,(top+bottom)//2):
                    self._last_active = backend
                    return
        except (OSError,RuntimeError,win32gui.error):
            pass

    def status(self):
        states = {name: dict(running=bool(backend.is_running()), busy=bool(backend.is_busy))
                  for name, backend in self.backends.items()}
        self._remember_foreground([self.backends[name] for name,state in states.items() if state["running"]])
        return states

    def backend_for_screen_point(self, screen_x, screen_y) -> HMIBackend | None:
        return next((backend for backend in self.backends.values()
                     if backend.owns_screen_point(screen_x, screen_y)), None)
