"""Read CODESYS, Sysmac Studio and vendor register table formats."""
import csv
import io
from itertools import product
from math import prod
import re
from xml.etree import ElementTree as ET

from .plc_registers import h3u_register, s7_register
from .plc_address import requires_driver, s7_editor_register, s7_typed_register, vendor_register
from .plc_symbolic import is_symbolic_address
from .plc_tpy import _Tree, _SCALAR


def register_from_fields(fields, *, kind=None, words=1):
    """Select a register parser from the export layout, without using the device alias as a driver name."""
    address = fields["address"].strip()
    driver = fields.get("driver", "").strip().casefold()
    if driver in {"xd", "xc", "fx3u", "q", "dvp", "h5u"}:
        return vendor_register(driver, address, kind=kind, words=words)
    if driver == "h3u":
        register = h3u_register(address, kind=kind, words=words)
        if not register:
            raise ValueError("未知 H3U 寄存器。")
        return register
    if fields.get("siemens") or driver == "s7":
        register = s7_typed_register(address, words) if driver == "s7" else s7_editor_register(address)
        if register is None:
            raise ValueError("TIA 点位须使用受支持的 S7 绝对地址。")
        return register
    if driver:
        return None
    if re.fullmatch(r"(?i)(?:[IQM][BWD]|DB[BD]?n|DBnBit|[IQ])-\d+", address):
        return s7_editor_register(address)
    if requires_driver(address):
        # Ambiguous vendor addresses must be resolved once the project driver is known.
        return None
    if (address.startswith("%") and fields.get("device", "").strip()) or re.match(r"(?i)DB[0-9]+\.DB", address):
        return s7_register(address)
    source = "source" in fields and fields.get("device", "").strip()
    if source and (register := s7_register(address)):
        return register
    if source or re.fullmatch(r"(?i)(?:[DXY]|SD)-\d+", address):
        try:
            return h3u_register(address, kind=kind, words=words)
        except ValueError:
            # Without a declared driver, an H3U range is not evidence
            # against a D/M or octal I/O address on a different device.
            # Leave it unresolved until the project confirms the driver.
            if re.fullmatch(r"(?i)(?:[DM]-?[0-9]{1,10}|[XY]-?[0-7]{1,10})", address):
                return None
            raise
    return None


def sdf_columns(row):
    """Read headerless STEP 7 symbol rows and TIA rows with a tag-table path."""
    if len(row) == 4:
        return dict(zip(("name", "address", "data_type", "comment"), row))
    if len(row) == 10:
        return dict(zip(("name", "data_type", "address", "comment"), (row[0], *row[2:5])))
    raise ValueError("SDF 点表没有可识别的 STEP 7 或 TIA 列布局。")


def dimensions(pairs):
    result = []
    for lo, hi in pairs:
        if not all(re.fullmatch(r"-?\d{1,10}", v or "") for v in (lo, hi)) or int(lo) > int(hi):
            raise ValueError("点表中的数组边界无效。")
        result.append((int(lo), int(hi)))
    if not 1 <= len(result) <= 8:
        raise ValueError("点表中的数组维数无效。")
    return result


def indexed(name, indices):
    return name + "[" + ",".join(map(str, indices)) + "]"


def symbols(name, dtype, bounds, metadata, stride=0):
    if not is_symbolic_address(name):
        raise ValueError("点表中存在无法识别的符号路径。")
    indices = [range(lo, hi + 1) for lo, hi in bounds]
    compact = prod(map(len, indices)) > 16
    positions = [tuple(lo for lo, _ in bounds)] if compact else product(*indices)
    for ordinal, position in enumerate(positions):
        address = indexed(name, position) if bounds else name
        row = dict(name=address, address=address, data_type=dtype, **metadata)
        if compact:
            row.update(array_base=name, array_bounds=bounds, element_bytes=stride)
        if "byte_offset" in row:
            row["byte_offset"] += ordinal * stride
        yield "符号点位", row


def codesys_fields(data):
    try:
        root = ET.fromstring(data, parser=ET.XMLParser(target=_Tree("CODESYS XML")))
    except (ET.ParseError, LookupError):
        raise ValueError("无法读取 CODESYS 符号配置 XML。") from None
    if root.tag != "Symbolconfiguration" or root.find("NodeList") is None:
        raise ValueError("文件缺少 CODESYS 符号配置。")
    types = {}
    for t in root.findall("TypeList/*"):
        key = t.get("name")
        if not key or key in types:
            raise ValueError("符号配置类型名称缺失或重复。")
        types[key] = t
    visits = 0

    def expand(path, ref, offset, access, ancestors):
        nonlocal visits
        visits += 1
        if visits > 150000 or len(ancestors) > 48 or ref in ancestors:
            raise ValueError("符号类型嵌套或展开数量超限。")
        t = types.get(ref)
        if t is None:
            raise ValueError("找不到符号引用的类型。")
        m = dict(type_class=t.get("typeclass", ""), access=access)
        if offset is not None:
            m["byte_offset"] = offset
        base = t.get("iecname", "").upper()
        if t.tag == "TypeSimple" and _SCALAR.fullmatch(base):
            yield from symbols(path, base, [], m)
        elif t.tag == "TypeUserDef" and t.get("pouclass") in ("STRUCTURE", "UNION"):
            for member in t.findall("UserDefElement"):
                delta = int(member.attrib["byteoffset"])
                yield from expand(path+"."+member.attrib["iecname"], member.attrib["type"],
                                  offset+delta if offset is not None and delta >= 0 else None,
                                  access, ancestors | {ref})
        elif t.tag == "TypeArray":
            el = types[t.attrib["basetype"]]
            bounds = dimensions((r.get("minrange"), r.get("maxrange")) for r in t.findall("ArrayDim"))
            size = int(el.attrib["size"])
            if size < 0:
                raise ValueError("符号类型长度不能为负数。")
            if el.tag == "TypeSimple" and _SCALAR.fullmatch(el.attrib["iecname"].upper()):
                m["type_class"] = el.get("typeclass", "")
                yield from symbols(path, el.attrib["iecname"].upper(), bounds, m, size)
            else:
                if prod(hi - lo + 1 for lo, hi in bounds) > 10000:
                    raise ValueError("结构体数组过大，请拆分点表。")
                for ordinal, pos in enumerate(product(*(range(a, b + 1) for a, b in bounds))):
                    yield from expand(indexed(path, pos), t.attrib["basetype"],
                                      offset + ordinal * size if offset is not None else None,
                                      access, ancestors | {ref})

    def walk(n, path, access, depth):
        if depth > 48:
            raise ValueError("符号路径嵌套过深。")
        name = ".".join(filter(None, (path, n.attrib["name"])))
        access = n.get("access", access)
        if n.get("type"):
            yield from expand(name, n.attrib["type"], 0, access, set())
        for child in n.findall("Node"):
            yield from walk(child, name, access, depth+1)
    try:
        for node in root.findall("NodeList/Node"):
            yield from walk(node, "", "", 0)
    except (KeyError, OverflowError):
        raise ValueError("CODESYS 点表的类型或布局字段不完整。") from None


def omron_fields(data):
    encodings = ("utf-16",) if data.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "gb18030")
    for enc in encodings:
        try:
            text = data.decode(enc)
            break
        except UnicodeError:
            continue
    else:
        raise ValueError("无法识别 Sysmac 点表编码。")
    rows = csv.DictReader(io.StringIO(text, newline=""), delimiter="\t")
    if rows.fieldnames != "HOST NAME DATATYPE ADDRESS COMMENT TAGLINK RW POU".split():
        raise ValueError("Sysmac 点表的列名或顺序不正确。")
    for row in rows:
        if None in row or None in row.values():
            raise ValueError("Sysmac 点表的列数不一致。")
        dtype, bracket, tail = row["DATATYPE"].strip().upper().partition("[")
        if not _SCALAR.fullmatch(dtype):
            continue
        bounds = []
        if bracket:
            if not tail.endswith("]") or not re.fullmatch(r"-?\d+\.\.-?\d+(?:,-?\d+\.\.-?\d+)*",tail[:-1]):
                raise ValueError("Sysmac 数组范围无效。")
            bounds = dimensions(part.split("..") for part in tail[:-1].split(","))
        yield from symbols(row["NAME"].strip(), dtype, bounds, dict(comment=row["COMMENT"], access=row["RW"],
                           taglink=row["TAGLINK"], host=row["HOST"], pou=row["POU"], mapped_address=row["ADDRESS"]))


def gx_comments(text, overrides, skipped):
    """Recognize a GX Works2 device-comment table by its exact column layout."""
    lines = iter(csv.reader(io.StringIO(text), delimiter="\t", strict=True))
    header = next(lines, [])
    if len(header) == 1:
        header = next(lines, [])
    if [s.strip() for s in header] != ["软元件名", "注释"]:
        return None
    if overrides is not None and not isinstance(overrides, dict):
        raise ValueError("GX Works2 覆盖项须按地址提供。")

    def canonical(value):
        match = re.fullmatch(r"([XYMDTP])([0-9]{1,5})", value.strip().upper()) if isinstance(value, str) else None
        if not match or match[1] in "XY" and re.search("[89]", match[2]):
            raise ValueError("GX Works2 地址不支持，FX 的 X/Y 须为八进制。")
        return match[1] + str(int(match[2]))

    pending = {}
    for raw, fields in (overrides or {}).items():
        key = canonical(raw)
        if (key in pending or not isinstance(fields, dict) or not fields
                or fields.keys() - {"data_type", "access", "min", "max", "mode"}
                or any(type(v) not in (str, int, float) or not str(v).strip() for v in fields.values())):
            raise ValueError("GX Works2 覆盖项重复或字段无效。")
        pending[key] = {k: str(v) for k, v in fields.items()}
    result = []
    for row in lines:
        if not any(s.strip() for s in row):
            continue
        if len(row) != 2 or len(result) + len(skipped) >= 10000:
            raise ValueError("GX Works2 注释表须为两列，最多 10000 行。")
        address = canonical(row[0])
        if address.startswith("P"):
            skipped.append(address)
            continue
        fields = dict(name=address, address=address, comment=row[1], driver="fx3u",
                      data_type="BOOL" if address[0] in "XYM" else "INT", access="RO")
        fields.update(pending.pop(address, {}))
        result.append((f"第 {lines.line_num} 行", fields))
    if pending:
        raise ValueError("GX Works2 存在未匹配的地址覆盖项。")
    return result
