"""Bounded visible rows of the 421s object tree only. Never query Address Grid."""
import re
import time

_PAGE = re.compile(r"([0-9]+)(?:\s*:\s*.*)?")
_ROW = re.compile(r"(?:\[(.*)\] )?([A-Z]+_[0-9]+)(?: \(([^()]*)\))?(?: \((?:最下层|最上层)\))?")


def parse_row(text):
    match = _ROW.fullmatch(text)
    if match:
        address = match[3] if match[3] not in ("最下层", "最上层") else None
        return dict(description=match[1] or "", name=match[2], address=address)
    return {"unparsed": text}


def collect(page, read, scroll, *, scroll_up=None, timeout=4, limit=64):
    end = time.monotonic() + timeout
    last, result, found = [], [], False
    seeking = scroll_up is not None
    previous = None
    for _ in range(limit):
        rows = read()
        if time.monotonic() > end:
            return result, "tree_timeout"
        if not rows or rows == previous:
            return result, "tree_stalled"
        previous = rows
        if seeking:
            # A preceding scan can leave the viewport below the page title.
            # Discard these rows until a forward scan can start at a marker.
            first = next((int(m[1]) for row in rows if (m := _PAGE.fullmatch(row))), None)
            if first is None or first > page:
                if not scroll_up():
                    return [], "tree_scroll_unavailable"
                continue
            seeking = False
        chunk = rows
        if last:
            overlaps = [i for i in range(1, min(len(last), len(rows))+1) if last[-i:] == rows[:i]]
            if len(overlaps) != 1:
                return result, "tree_overlap_unproven"
            chunk = rows[overlaps[0]:]
        for row in chunk:
            if marker := _PAGE.fullmatch(row):
                if found:
                    return result, None if int(marker[1]) != page else "duplicate_page"
                found = int(marker[1]) == page
                if not found and int(marker[1]) > page:
                    return [], "page_not_visible"
            elif found:
                result.append(parse_row(row))
        last = rows
        if not scroll():
            return result, "tree_scroll_unavailable"
    return result, "tree_limit"


def read_tree(root, page):
    import uiautomation as auto
    from uiautomation import uiautomation as ua
    import win32gui as g
    import win32process

    pid = win32process.GetWindowThreadProcessId(root)[1]
    panes = []

    def visit(h, _):
        if (g.GetDlgCtrlID(h) == 2287 and g.IsWindowVisible(h) and g.GetWindowText(h) == "目录树"
                and win32process.GetWindowThreadProcessId(h)[1] == pid):
            panes.append(h)
        return True

    g.EnumChildWindows(root, visit, None)
    if len(panes) != 1:
        return [], "tree_unavailable"
    pane = panes[0]
    tree = auto.ControlFromHandle(pane).TreeControl(searchDepth=6)
    if not tree.Exists(.35, .02) or tree.ProcessId != pid:
        return [], "tree_unavailable"
    api = ua._AutomationClient.instance().IUIAutomation
    cache, condition = api.CreateCacheRequest(), api.CreateTrueCondition()
    cache.AddProperty(30005)

    def read():
        if not g.IsChild(root, pane) or not g.IsWindowVisible(pane):
            return []
        items = tree.Element.FindAllBuildCache(2, condition, cache)
        return [items.GetElement(i).CachedName for i in range(items.Length)]

    def scroll(direction=-1):
        r = tree.BoundingRectangle
        x, y = (r.left+r.right)//2, (r.top+r.bottom)//2
        child = g.WindowFromPoint((x, y))
        if (not child or not g.IsChild(pane, child) or g.GetForegroundWindow() != root
                or win32process.GetWindowThreadProcessId(child)[1] != pid):
            return False
        steps = min(5, max(1, (r.bottom-r.top)//180))
        g.SendMessageTimeout(child, 0x20A, (direction*120*steps & 65535) << 16,
                             (x & 65535) | ((y & 65535) << 16), 2, 300)
        time.sleep(.12)
        return True

    return collect(page, read, scroll, scroll_up=lambda: scroll(1))
