"""Bounded evidence from successful, read-only audits. Never authorize an edit."""
from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass
from secrets import token_hex
from threading import Lock
from time import monotonic

from core import ebpro_canvas_reader as reader
from core.canvas_changes import digest
from core.layout_checkpoint import _fields


def project_scope(executor, number):
    """Group pages from one editor and project, excluding individual MDI child handles."""
    with reader._editor(executor) as (_, main):
        page = reader._window_context(reader._editor_title(main), require_page=True,
                                      main_win=main, executor=executor)
        if not page["project"] or page["window_no"] != number:
            raise ValueError("点表验收期间目标页发生变化。")
        return digest([page["project"], str(main.ProcessId), str(main.NativeWindowHandle)])


@dataclass(frozen=True)
class _Page:
    expires: float
    project: str
    table: str
    number: int
    size: int
    rows: tuple
    writers: tuple
    unmatched: int


def _evidence(project, table, number, widgets, bindings, expires):
    points = table["tags"]
    indices = defaultdict(list)
    for i, point in enumerate(points, 1):
        indices[point["name"]].append((i, point.get("device")))
    # Require exactly one table row for each actual external device/address.
    # Unbound addresses and ambiguous aliases cannot establish coverage.
    resolved = defaultdict(set)
    available = Counter()
    for binding in bindings:
        if not binding.get("device"):
            continue
        device = binding["device"]
        key = device, binding["address"]
        available[key] += 1
        resolved[key].update(i for i, d in indices[binding["tag_name"]] if not d or d == device)
    rows, writers = [], []
    unmatched = 0
    for w in widgets:
        if not w.get("device"):
            continue
        key = w["device"], w["address"]
        if len(resolved[key]) != 1 or available[key] <= 0:
            unmatched += 1
            continue
        available[key] -= 1
        row, = resolved[key]
        rows.append(row)
        if w["type"] == "bit_switch" or _fields(w).get("input_enabled"):
            writers.append(row)
    return _Page(expires, project, digest(points), number, len(points), tuple(rows), tuple(writers), unmatched)


class AuditReceipts:
    """Snapshots last at most 30 minutes. Store row numbers, never tag names or values."""
    lifetime = 1800
    limit = 32

    def __init__(self):
        self._lock = Lock()
        self._pages = OrderedDict()

    def _expire(self):
        now = monotonic()
        while self._pages and next(iter(self._pages.values())).expires <= now:
            self._pages.popitem(last=False)

    def record(self, project, table, number, widgets, bindings):
        key = token_hex(16)
        with self._lock:
            self._expire()
            page = _evidence(project, table, number, widgets, bindings, monotonic() + self.lifetime)
            while len(self._pages) >= self.limit:
                self._pages.popitem(last=False)
            self._pages[key] = page
        return key

    def coverage(self, keys):
        if not keys or len(keys) > self.limit:
            raise ValueError("请提供 1–32 个已通过逐页验收的 audit_id。")
        with self._lock:
            self._expire()
            if any(key not in self._pages for key in keys):
                raise ValueError("验收编号无效或已过期，请重新逐页验收。")
            pages = [self._pages[key] for key in keys]
        if len({(p.project, p.table) for p in pages}) != 1:
            raise ValueError("不能合并不同编辑器、工程或点表的验收结果。")
        numbers = sorted(p.number for p in pages)
        if len(set(numbers)) != len(numbers):
            raise ValueError("同一窗口只能使用一份验收结果。")
        total = pages[0].size
        rows = Counter(i for p in pages for i in p.rows)
        refs = Counter(i for p in pages for i in set(p.rows))
        writes = Counter(i for p in pages for i in p.writers)
        missing = [i for i in range(1, total + 1) if i not in rows]
        repeated = sorted(i for i, n in rows.items() if n > refs[i])
        duplicates = sorted(i for i, n in writes.items() if n > 1)
        unmatched = sum(p.unmatched for p in pages)
        ok = bool(total) and not (missing or repeated or duplicates or unmatched)
        return dict(ok=ok, coverage=dict(
            source="audited_snapshots", state="complete" if ok else "needs_review", windows=numbers,
            table_count=total, covered_count=len(rows), binding_count=sum(rows.values()),
            cross_page_count=sum(n > 1 for n in refs.values()), unmatched_count=unmatched,
            missing_count=len(missing), missing_rows=missing[:20],
            repeated_on_page_count=len(repeated), repeated_on_page_rows=repeated[:20],
            multiple_writer_count=len(duplicates), multiple_writer_rows=duplicates[:20]))
