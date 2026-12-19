"""Read local PLC worksheet cells as text in workbook order."""
from io import BytesIO
import re
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile
import zlib


MAX_FILE_BYTES = 8 * 1024 * 1024
_MAX_UNPACKED = 32 * 1024 * 1024
_CELL = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})")


def _safe_name(name):
    if (not name or "\\" in name or ":" in name or "\0" in name
            or any(p in {"", ".", ".."} for p in name.split("/"))):
        raise ValueError("工作簿中的文件路径无效。")
    return name


def _target(target):
    decoded = unquote(target)
    if decoded.startswith("/"):
        return _safe_name(decoded[1:])
    return "xl/" + _safe_name(decoded)


def _xml(archive, name):
    data = archive.read(name)
    # OOXML requires no DTD. Check UTF-8/16/32 markup before passing it to the parser.
    if b"<!DOCTYPE" in data.replace(b"\x00", b""):
        raise ValueError("工作簿中的 XML 文档声明不受支持。")
    return data


def _text(node):
    if node is None:
        return ""
    plain = node.find("{*}t")
    if plain is not None:
        return plain.text or ""
    # Phonetic guides (rPh) are separate from visible text runs.
    return "".join(t.text or "" for t in node.findall("{*}r/{*}t"))


def _cells(document, strings):
    previous = 0
    for _, row in ET.iterparse(BytesIO(document), events=("end",)):
        if row.tag.rsplit("}", 1)[-1] != "row":
            continue
        number = row.get("r", str(previous + 1))
        if not re.fullmatch(r"[1-9][0-9]{0,6}", number):
            raise ValueError("工作表行号无效。")
        n = int(number)
        if not previous < n <= 1048576:
            raise ValueError("工作表行号无效。")
        previous = n
        values = {}
        column = 0
        for cell in row.findall("{*}c"):
            reference = cell.get("r")
            if reference is None:
                index = column + 1
            else:
                match = _CELL.fullmatch(reference)
                if match is None or int(match[2]) != n:
                    raise ValueError("工作表单元格坐标无效。")
                index = 0
                for char in match[1]:
                    index = index * 26 + ord(char) - ord("A") + 1
            if not column < index <= 16384:
                raise ValueError("工作表列号无效。")
            column = index
            kind = cell.get("t", "n")
            value = cell.findtext("{*}v", "")
            # Only the saved <v> of a formula is considered, never its expression.
            if kind == "s" and value:
                if not re.fullmatch(r"[0-9]{1,9}", value) or int(value) >= len(strings):
                    raise ValueError("工作簿的文字编号无效。")
                value = strings[int(value)]
            elif kind == "inlineStr":
                value = _text(cell.find("{*}is"))
            elif kind == "e":
                value = ""
            if value.strip():
                values[index] = value
        row.clear()
        if values:
            yield n, values


def worksheets(data):
    """Yield sheet names and sparse rows. Consume each sheet before requesting the next."""
    try:
        with ZipFile(BytesIO(data)) as archive:
            infos = archive.infolist()
            if sum(info.file_size for info in infos) > _MAX_UNPACKED:
                raise ValueError("点表工作簿展开后不能超过 32 MB。")
            names = set()
            for info in infos:
                name = _safe_name(unquote(info.orig_filename.rstrip("/"))).casefold()
                if name in names or info.flag_bits & 1:
                    raise ValueError("工作簿含重复文件或需要密码，请另存为普通 XLSX。")
                names.add(name)
            book = ET.fromstring(_xml(archive, "xl/workbook.xml"))
            links = ET.fromstring(_xml(archive, "xl/_rels/workbook.xml.rels"))
            sheets = {}
            strings = []
            seen = set()
            for rel in links.findall("{*}Relationship"):
                ident = rel.get("Id", "")
                if not ident or ident in seen:
                    raise ValueError("工作簿中的工作表链接重复或缺失。")
                seen.add(ident)
                kind = rel.get("Type", "").rsplit("/", 1)[-1]
                if kind not in {"worksheet", "sharedStrings"}:
                    continue
                if rel.get("TargetMode", "Internal") != "Internal":
                    raise ValueError("点表工作表及文字内容须位于同一工作簿中。")
                path = _target(rel.get("Target", ""))
                if kind == "sharedStrings":
                    shared = ET.fromstring(_xml(archive, path))
                    strings = [_text(item) for item in shared.findall("{*}si")]
                else:
                    sheets[ident] = path
            for sheet in book.findall("{*}sheets/{*}sheet"):
                ident = next((v for k, v in sheet.attrib.items() if k.endswith("}id")), None)
                if ident not in seen:
                    raise ValueError("未找到工作表链接。")
                if ident in sheets:
                    yield sheet.get("name", ""), _cells(_xml(archive, sheets[ident]), strings)
    except (BadZipFile, ET.ParseError, KeyError, OSError, NotImplementedError, zlib.error, EOFError) as exc:
        raise ValueError("无法读取 XLSX 点表，请检查工作簿是否完整。") from exc
