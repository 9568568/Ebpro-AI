"""Read addressable TwinCAT TPY symbols without loading any external XML resources."""
import re
from xml.etree import ElementTree as ET

from .plc_symbolic import is_symbolic_address


MAX_ARRAY_ELEMENTS = 1024
_ARRAY = re.compile(r"ARRAY\s*\[\s*(-?\d{1,10})\s*\.\.\s*(-?\d{1,10})\s*\]\s*OF\s+(.+)", re.I)
_SCALAR = re.compile(r"BOOL|BYTE|SINT|USINT|INT|UINT|WORD|DINT|UDINT|DWORD|TIME|REAL|W?STRING(?:\s*\(\s*\d{1,4}\s*\))?", re.I)


class _Tree(ET.TreeBuilder):
    def __init__(self, format_name="TPY"):
        super().__init__()
        self.count = 0
        self.format_name = format_name

    def start(self, tag, attrs):
        self.count += 1
        if self.count > 150_000:
            raise ValueError(f"{self.format_name} 文件条目过多，请拆分后导入。")
        return super().start(tag.rsplit("}", 1)[-1], attrs)

    def end(self, tag):
        return super().end(tag.rsplit("}", 1)[-1])

    def doctype(self, name, pubid, system):
        raise ValueError(f"{self.format_name} 文件不支持 DTD 或外部实体。")


def _text(node, child):
    return (node.findtext(child) or "").strip()


def _function_block(node):
    if node.find("FbInfo") is not None:
        return True
    markers = [node.get("PouType", ""), _text(node, "PouType")]
    for prop in node.findall("Properties/Property"):
        if (prop.get("Name") or _text(prop, "Name")).casefold() == "poutype":
            markers.append(prop.get("Value") or _text(prop, "Value"))
    return any(value.strip().casefold() == "functionblock" for value in markers)


def tpy_fields(data):
    try:
        root = ET.fromstring(data, parser=ET.XMLParser(target=_Tree()))
    except (ET.ParseError, LookupError):
        raise ValueError("无法读取 TPY 文件，请核对编码和文件完整性。") from None
    if root.tag != "PlcProjectInfo" or root.find("Symbols") is None:
        raise ValueError("此文件缺少 TwinCAT 工程符号表。")

    types = {}
    scopes = {}
    blocked = set()
    for definition in root.findall("DataTypes/DataType"):
        name_node = definition.find("Name")
        name = _text(definition, "Name").casefold()
        if not name:
            continue
        namespace = name_node.get("Namespace", "").casefold()
        # An unqualified name denotes the local definition when a library repeats it.
        scopes[definition] = namespace
        types.setdefault(name, []).append(definition)
        if namespace:
            types.setdefault(f"{namespace}.{name}", []).append(definition)
        if _function_block(definition):
            blocked.add(definition)

    def resolve(name, reference=None, scope=""):
        candidates = types.get(name.casefold(), ())
        attrs = reference.attrib if reference is not None else {}
        if token := attrs.get("Decoration"):
            candidates = [d for d in candidates if d.find("Name").get("Decoration", "").casefold() == token.casefold()]
        if ns := attrs.get("Namespace"):
            candidates = [d for d in candidates if scopes[d] == ns.casefold()]
        if len(candidates) > 1:
            candidates = [d for d in candidates if scopes[d] == scope] or [d for d in candidates if not scopes[d]]
        return candidates[0] if len(candidates) == 1 else None

    def lookup(node, scope=""):
        return resolve(_text(node, "Type"), node.find("Type"), scope)

    visits = 0
    blocked_paths = set()

    def expand(path, declared, definition, comment, readonly, parents, scope=""):
        nonlocal visits
        visits += 1
        if visits > 150_000 or len(parents) > 64:
            raise ValueError("TPY 类型展开过多，请拆分点表后导入。")
        if definition in blocked:
            blocked_paths.add(path.casefold())
            return
        if definition in parents or not is_symbolic_address(path):
            return
        scope = scopes.get(definition, scope)
        if _SCALAR.fullmatch(declared):
            fields = dict(name=path, address=path, data_type=declared, comment=comment)
            if readonly:
                fields["access"] = "R"
            yield fields
            return

        dimensions = definition.findall("ArrayInfo") if definition is not None else []
        if dimensions:
            if len(dimensions) != 1:
                return
            lower = _text(dimensions[0], "LBound")
            size = _text(dimensions[0], "Elements")
            if not re.fullmatch(r"-?\d{1,10}", lower) or not re.fullmatch(r"\d{1,10}", size):
                return
            start, count = int(lower), int(size)
            element_type, element_def = _text(definition, "Type"), lookup(definition, scope)
        elif match := _ARRAY.fullmatch(declared):
            start, end = int(match[1]), int(match[2])
            count = end - start + 1
            element_type = match[3].strip()
            element_def = resolve(element_type, scope=scope)
        else:
            if definition is None:
                return
            ancestors = parents | {definition}
            members = definition.findall("SubItem")
            for field in members:
                field_name = _text(field, "Name")
                if field_name:
                    child = f"{path}.{field_name}"
                    if _function_block(field):
                        blocked_paths.add(child.casefold())
                    else:
                        yield from expand(child, _text(field, "Type"), lookup(field, scope),
                                          _text(field, "Comment") or comment, readonly, ancestors, scope)
            if not members and (alias := _text(definition, "Type")):
                yield from expand(path, alias, lookup(definition, scope), comment, readonly, ancestors, scope)
            return
        if element_def in blocked:
            blocked_paths.add(path.casefold())
        elif 0 < count <= MAX_ARRAY_ELEMENTS:
            ancestors = parents | {definition} if definition is not None else parents
            for i in range(start, start + count):
                yield from expand(f"{path}[{i}]", element_type, element_def, comment, readonly, ancestors, scope)

    # Some exports also list structure members as top-level symbols. Resolve
    # parents first so explicit children cannot reintroduce a function block.
    seen = {}
    symbols = root.findall("Symbols/Symbol")
    def path_depth(symbol):
        path = _text(symbol, "Name")
        return path.count(".") + path.count("[")

    for symbol in sorted(symbols, key=path_depth):
        address = _text(symbol, "Name")
        if not is_symbolic_address(address) or any(p in blocked_paths for p in _parents(address.casefold())):
            continue
        if _function_block(symbol):
            blocked_paths.add(address.casefold())
            continue
        constant = "Constant" in symbol.find("Name").attrib
        for fields in expand(address, _text(symbol, "Type"), lookup(symbol), _text(symbol, "Comment"), constant, set()):
            key = fields["address"].casefold()
            if key in seen:
                if seen[key]["data_type"].upper() != fields["data_type"].upper():
                    raise ValueError("TPY 中同一符号的类型不一致，请核对点表。")
                if key == address.casefold():
                    seen[key].update({k: v for k, v in fields.items() if v})
            else:
                seen[key] = fields
                if len(seen) > 10_000:
                    raise ValueError("点表须包含 1–10000 个点位。")
    for fields in seen.values():
        yield "TPY 点位", fields


def _parents(address):
    yield address
    for match in re.finditer(r"[.\[]", address):
        yield address[:match.start()]
