"""Read-only S7 symbol evidence from existing point tables, never PLC offsets."""
from collections import defaultdict
from dataclasses import dataclass
import re

from .plc_registers import s7_register
from .plc_symbolic import is_symbolic_address


@dataclass(frozen=True, slots=True)
class Segment:
    name: str
    quoted: bool
    indices: tuple[tuple[str, ...], ...]

    def describe(self):
        # Keep the original index spelling, including signs and leading zeroes.
        return dict(name=self.name, quoted=self.quoted, indices=[list(group) for group in self.indices])

    def comparison_key(self):
        # This key only flags possible alias collisions for manual review.
        # It is never used to select an address or to merge table entries.
        return self.name.casefold(), tuple(tuple(int(i) for i in group) for group in self.indices)


_NAME = re.compile(r'"([^"]+)"|([^\W\d]\w*)')
_GROUP = re.compile(r'\[(-?[0-9]+(?:,-?[0-9]+)*)\]')


def parse_symbol_path(address):
    """Split a validated table string without interpreting punctuation inside quotes."""
    if (not is_symbolic_address(address) or not address.isprintable()
            or address.startswith("VAR://")):
        raise ValueError("该点位不是可预览的 S7 符号路径。")
    if s7_register(address):
        raise ValueError("符号名与 S7 绝对地址重名。请核对工程符号路径，绝对地址用 address_mode=s7_absolute 导入。")
    cursor, segments = 0, []
    while cursor < len(address):
        name = _NAME.match(address, cursor)
        if not name or not (name[1] or name[2]).strip():
            raise ValueError("符号路径存在空名称。")
        cursor = name.end()
        groups = []
        while index := _GROUP.match(address, cursor):
            groups.append(tuple(index[1].split(",")))
            cursor = index.end()
        segments.append(Segment(name[1] or name[2], name[1] is not None, tuple(groups)))
        if cursor == len(address):
            break
        if address[cursor] != ".":
            raise ValueError("无法核实符号路径中的数组下标，请使用十进制数字。")
        cursor += 1
    return tuple(segments)


def _point_path(point):
    if not point.get("symbolic") or point.get("register_address") or point.get("local"):
        raise ValueError("该点位不是可预览的符号路径。")
    # Existing TPY, CODESYS XML and Sysmac caches store the vendor's declared
    # PLC type. A generic symbol table stores only its normalized data type.
    if any(k in point for k in ("plc_data_type", "type_class", "host", "taglink", "pou")):
        raise ValueError("该符号来自其他厂商点表，请使用当前西门子工程导出的通用点表。")
    if point["address"] != point.get("original_address"):
        raise ValueError("缓存地址与原始符号路径不一致，请重新导入点表。")
    return parse_symbol_path(point["address"])


class SymbolIndex:
    """One preview and device only. Unqualified leaf matches never bind."""

    def __init__(self):
        self.paths = defaultdict(list)
        self.leaves = defaultdict(list)

    def add(self, point):
        if not point.get("symbolic"):
            return
        try:
            path = _point_path(point)
        except ValueError:
            return  # Remain available by name for explicit blocked diagnostics.
        self.paths[tuple(part.comparison_key() for part in path)].append(point)
        if len(path) > 1 or path[-1].indices:
            self.leaves[path[-1].name.casefold()].append(point)

    def describe(self, point, row):
        path = _point_path(point)
        matches = self.paths[tuple(part.comparison_key() for part in path)]
        if len(matches) != 1:
            row.update(status="ambiguous", candidate_count=len(matches),
                       candidates=[p["name"] for p in matches[:8]],
                       review_paths=[p["address"] for p in matches[:8]],
                       reason="符号路径只在大小写、引号或下标写法上有区别，请先核对原始点表。")
            return False
        row["symbol_path"] = [part.describe() for part in path]
        return True

    def hint(self, row, *labels):
        keys = dict.fromkeys(text.strip().casefold() for text in labels if isinstance(text, str) and text.strip())
        count, sample = 0, []
        for key in keys:
            group = self.leaves.get(key, ())
            count += len(group)
            sample.extend(group[:8-len(sample)])
        if count:
            row.update(review_names=[p["name"] for p in sample], review_count=count,
                       review_paths=[p["address"] for p in sample],
                       reason="仅成员名匹配，请核对完整父级和数组下标后指定点位。")
