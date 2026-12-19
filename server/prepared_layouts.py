"""Bounded, process-local references for reusing a validated page over MCP or REST."""
from collections import OrderedDict
import json
from secrets import token_hex
from threading import Lock
from time import monotonic

from core import ebpro_canvas_reader as reader
from core.canvas_changes import digest


def active_scope(executor, number):
    with reader._editor(executor) as (_, main):
        page = reader._window_context(reader._editor_title(main), require_page=True,
                                      main_win=main, executor=executor)
        if not page["project"] or page["window_no"] != number:
            raise ValueError("请选中预检时的工程，并打开目标页。")
        return digest([page, reader._object_scope(main, page["project"])])


class PreparedLayouts:
    """The short cache lock never spans editor I/O. Only get() can authorize a write."""
    lifetime = 1800
    limit = 16
    max_bytes = 1_048_576

    def __init__(self):
        self._pages = OrderedDict()
        self._lock = Lock()

    def _expire(self):
        now = monotonic()
        while self._pages and next(iter(self._pages.values()))[0] <= now:
            self._pages.popitem(last=False)

    def put(self, scope, request, widgets, *, estimated_seconds=None):
        body = json.dumps(request, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        if len(body) > self.max_bytes:
            raise ValueError("布局超过预检缓存上限，请使用完整请求。")
        key = token_hex(16)
        with self._lock:
            self._expire()
            while len(self._pages) >= self.limit:
                self._pages.popitem(last=False)
            self._pages[key] = (monotonic() + self.lifetime, scope, body, digest(widgets),
                                request["window_no"], len(widgets), estimated_seconds)
        return key

    def _lookup(self, request):
        if set(request.model_dump(exclude_defaults=True)) - {"layout_id", "check", "resume"}:
            raise ValueError("使用 layout_id 时不可叠加布局、点表、目标页或其他参数。")
        with self._lock:
            self._expire()
            item = self._pages.get(request.layout_id)
        if not item:
            raise ValueError("layout_id 已失效。请用原布局和原断点编号查询进度，勿直接重贴。")
        return item

    def task_info(self, request):
        return self._lookup(request)[4:]

    def get(self, executor, request):
        _, scope, body, fingerprint, *_ = self._lookup(request)
        source = json.loads(body)
        if active_scope(executor, source["window_no"]) != scope:
            raise ValueError("编辑器、工程或窗口已变化。请用完整原请求重新核对。")
        return source, fingerprint, scope
