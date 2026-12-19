"""Project evidence used to bind captions during one placement request."""
from collections import Counter, defaultdict
import re

from . import label_tag_blob


def _group(widget):
    kind = widget["type"]
    if (not widget.get("label_tag") or kind not in label_tag_blob.QUALIFIED_TYPES
            or widget.get("properties") or widget.get("blob_properties")
            or widget.get("description") is not None or widget.get("mode") or widget.get("label")):
        return None
    address = widget.get("address")
    if widget.get("device"):
        return label_tag_blob.register_group(kind, widget["device"], address)
    if address:
        area = {"bit_switch": "LB", "bit_lamp": "LB", "word_lamp": "LW", "set_word": "LW"}.get(kind)
        if not area or not re.fullmatch(area + "-[0-9]+", address):
            return None
    return kind, None, None


class LabelBatch:
    def __init__(self, widgets):
        counts = Counter(_group(widget) for widget in widgets)
        self.groups = {group for group, count in counts.items() if group and count > 1}
        self.tags = {widget["label_tag"] for widget in widgets if _group(widget) in self.groups}
        self.scope = None
        self.entries = {}
        self.ordered_entries = []
        self.ambiguous = set()
        self.seeds = {}
        self.unsuitable = set()
        self.language_fonts = None

    def load(self, executor, scope):
        """Read the library from the actual editor selected for this batch."""
        from . import ebpro_canvas_reader as reader
        from .label_language_fonts import read_language_fonts

        with reader._editor(executor) as (_, main):
            if main.NativeWindowHandle != executor._batch_main_win.NativeWindowHandle:
                raise RuntimeError("目标工程已变化，请核对工程和窗口后继续。")
            library = executor.read_label_library()
            self.set_entries(scope, library["entries"])
            self.language_fonts = read_language_fonts(main.NativeWindowHandle, library["languages"])
        if scope != executor._external_scope():
            raise RuntimeError("读取文字标签库期间目标窗口已变化，请核对工程和窗口。")

    def set_entries(self, scope, entries):
        counts = Counter(entry["name"].casefold() for entry in entries)
        self.entries = {entry["name"]: entry for entry in entries}
        for name in self.tags:
            if name not in self.entries or counts[name.casefold()] != 1:
                raise ValueError(f"当前工程中未找到唯一的文字标签 {name!r}，请核对文字标签库。")
        # A separator may occur in either the library name or its text. The
        # ordinary picker can distinguish rows using its current display.
        if any(" : " in entry["name"] for entry in entries):
            displays = defaultdict(set)
            for entry in entries:
                for state in entry["states"]:
                    for text in state:
                        displays[entry["name"] + " : " + text].add(entry["name"])
            self.ambiguous = {name for owners in displays.values() if len(owners) > 1 for name in owners}
        self.scope = scope
        self.ordered_entries = entries

    def begin(self, executor, widget):
        if _group(widget) not in self.groups:
            return
        scope = executor._external_scope()
        if self.scope is None and scope is not None:
            self.load(executor, scope)
        elif self.scope is not None and self.scope != scope:
            raise RuntimeError("文字标签校准所在的窗口已变化，请核对工程后继续。")

    def remember(self, executor, widget, plain, observation):
        group = _group(widget)
        if (not self.scope or self.language_fonts is None or group not in self.groups or group in self.seeds
                or widget["label_tag"] in self.ambiguous or observation is None):
            return
        if self.scope != executor._external_scope():
            raise RuntimeError("首件文字标签核对期间目标窗口已变化。")
        actual, bound = observation
        condition = (group, widget["label_tag"], widget.get("address"), widget["width"], widget["height"],
                     actual["width"], actual["height"])
        if condition in self.unsuitable:
            return
        seed = label_tag_blob.calibrate(widget["type"], plain=plain, bound=bound, seed_widget=widget,
                                        bound_widget=actual, entries=self.ordered_entries,
                                        language_fonts=self.language_fonts)
        if seed is not None:
            self.seeds[group] = seed
        else:
            self.unsuitable.add(condition)

    def encode(self, executor, widget):
        group = _group(widget)
        if group not in self.seeds or widget["label_tag"] in self.ambiguous:
            return None
        if self.scope != executor._external_scope():
            raise RuntimeError("文字标签校准所在的窗口已变化，请核对工程后继续。")
        formats = executor._prepare_payloads(widget, absolute=True, stamp_clipboard_id=False)
        if len(formats) != 1:
            return None
        raw = label_tag_blob.encode(self.seeds[group], frame=formats[0][1], widget=widget,
                                    entry=self.entries[widget["label_tag"]])
        return executor._stamp_unique_clipboard_id(raw) if raw is not None else None
