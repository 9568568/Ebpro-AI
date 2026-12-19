"""Write and read the single-sheet workbooks exchanged with EasyBuilder Pro."""
from __future__ import annotations

import re
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile


_SHEET_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_DOC_RELS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml"
_PARTS = (
    ("workbook.xml", "sheet.main", "officeDocument"),
    ("styles.xml", "styles", "styles"),
    ("worksheets/sheet1.xml", "worksheet", "worksheet"),
    ("sharedStrings.xml", "sharedStrings", "sharedStrings"),
)
_STYLES = (
    '<styleSheet><fonts count="1"><font><sz val="11"/><name val="Calibri"/>'
    '</font></fonts><fills count="2"><fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill></fills><borders count="1"><border>'
    '<left/><right/><top/><bottom/><diagonal/></border></borders><cellStyleXfs count="1">'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="1">'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs><cellStyles count="1">'
    '<cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'
)


def _column_name(number):
    result = ""
    while number:
        number, digit = divmod(number - 1, 26)
        result = chr(ord("A") + digit) + result
    return result


def _base_parts(sheet_name):
    types = ET.Element("Types", xmlns="http://schemas.openxmlformats.org/package/2006/content-types")
    ET.SubElement(types, "Default", Extension="rels", ContentType="application/vnd.openxmlformats-package.relationships+xml")
    ET.SubElement(types, "Default", Extension="xml", ContentType="application/xml")
    root_rels = ET.Element("Relationships", xmlns=_PACKAGE_RELS)
    book_rels = ET.Element("Relationships", xmlns=_PACKAGE_RELS)
    for i, (part, mime, kind) in enumerate(_PARTS):
        ET.SubElement(types, "Override", ContentType=f"{_MIME}.{mime}+xml", PartName=f"/xl/{part}")
        target = part if i else "xl/" + part
        ET.SubElement(book_rels if i else root_rels, "Relationship", Target=target,
                      Type=f"{_DOC_RELS}/{kind}", Id=f"rId{i or 1}")
    book = ET.Element("workbook", {"xmlns:r": _DOC_RELS, "xmlns": _SHEET_NS})
    ET.SubElement(book, "workbookPr")
    ET.SubElement(ET.SubElement(book, "bookViews"), "workbookView", activeTab="0")
    ET.SubElement(ET.SubElement(book, "sheets"), "sheet", {"name": sheet_name, "sheetId": "1", "r:id": "rId2"})
    ET.SubElement(book, "calcPr", fullCalcOnLoad="true")
    styles = ET.fromstring(_STYLES)
    styles.set("xmlns", _SHEET_NS)
    return {"[Content_Types].xml": types, "_rels/.rels": root_rels,
            "xl/_rels/workbook.xml.rels": book_rels, "xl/styles.xml": styles,
            "xl/workbook.xml": book}


def write_workbook(rows, output_path: Path, *, sheet_name="sheet1") -> Path:
    output_path = Path(output_path)
    if output_path.suffix.lower() != ".xlsx":
        raise ValueError("配置表文件名须以 .xlsx 结尾。")
    shared = ET.Element("sst", xmlns=_SHEET_NS)
    indices = {}
    count = 0
    columns = []
    tmp = tempfile.NamedTemporaryFile(dir=output_path.parent, suffix=".xlsx", delete=False)
    with tmp:
        temporary = Path(tmp.name)
    try:
        with ZipFile(temporary, "w", ZIP_DEFLATED) as archive:
            # Cell values are shared-string indices. Only coordinates and integers enter the sheet XML.
            with archive.open("xl/worksheets/sheet1.xml", "w") as sheet:
                sheet.write((f'<worksheet xmlns="{_SHEET_NS}" xmlns:r="{_DOC_RELS}">'
                             '<sheetFormatPr defaultRowHeight="15"/><sheetData>').encode("ascii"))
                for i, values in enumerate(rows, start=1):
                    cells = [f'<row r="{i}">']
                    for j, value in enumerate(values):
                        if value not in indices:
                            indices[value] = len(indices)
                            text = ET.SubElement(ET.SubElement(shared, "si"), "t")
                            text.text = value
                            if value.strip() != value:
                                text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                        if j == len(columns):
                            columns.append(_column_name(j + 1))
                        cells.append(f'<c r="{columns[j]}{i}" t="s"><v>{indices[value]}</v></c>')
                    cells.append("</row>")
                    sheet.write("".join(cells).encode("ascii"))
                    count += len(values)
                sheet.write(b"</sheetData></worksheet>")
            shared.set("count", str(count))
            shared.set("uniqueCount", str(len(indices)))
            parts = _base_parts(sheet_name)
            parts["xl/sharedStrings.xml"] = shared
            for filename, document in parts.items():
                archive.writestr(filename, ET.tostring(document, encoding="utf-8", xml_declaration=True))
        temporary.replace(output_path)
    finally:
        temporary.unlink(missing_ok=True)
    return output_path


def workbook_rows(path: Path) -> list[list[str]]:
    """Read cell values from a locally generated or editor-exported configuration table."""
    with ZipFile(path) as archive:
        strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            strings = ["".join(t.text or "" for t in item.iterfind(".//{*}t")) for item in root.findall("{*}si")]
        rows = []
        with archive.open("xl/worksheets/sheet1.xml") as source:
            for _, row in ET.iterparse(source, events=("end",)):
                if row.tag == f"{{{_SHEET_NS}}}row":
                    rows.append(_row_values(row, strings))
                    row.clear()
        return rows


def _row_values(row, strings):
    values = []
    for cell in row.findall("{*}c"):
        match = re.fullmatch(r"([A-Z]{1,3})[1-9][0-9]*", cell.get("r", ""))
        if match is None or cell.find("{*}f") is not None:
            raise ValueError("配置表中有无法核对的单元格。")
        col = 0
        for char in match[1]:
            col = col * 26 + ord(char) - ord("A") + 1
        if col <= len(values) or col > 16384:
            raise ValueError("配置表的单元格顺序无效。")
        value = cell.findtext("{*}v", "")
        if cell.get("t") == "s":
            if not value.isascii() or not value.isdecimal() or int(value) >= len(strings):
                raise ValueError("配置表的文字索引无效。")
            value = strings[int(value)]
        elif cell.get("t") == "inlineStr":
            value = "".join(t.text or "" for t in cell.iterfind(".//{*}t"))
        values.extend([""] * (col - len(values) - 1))
        values.append(value)
    return values


def _records(kind, rows):
    if kind == "sampling":
        if rows[:1] != [["Version: 1"]]:
            raise ValueError("取样表的版本无效。")
        groups = []
        for row in rows[1:]:
            if row[:1] == ["Data Sampling"]:
                groups.append([row])
            elif groups:
                groups[-1].append(row)
            else:
                raise ValueError("取样组起始行无效。")
        return rows[:1], groups
    if kind == "alarms" and len(rows) >= 2 and rows[0][:1] == ["VERSION"] and "内容" in rows[1]:
        return rows[:2], rows[2:]
    raise ValueError("事件登录表的格式无效。")


def matching_table_headers(kind, submitted, exported):
    if submitted == exported:
        return True
    # Verified exports have identical columns and differ by the project model.
    known = [["VERSION", "3", "HARDWARE_VERSION", model] for model in ("44", "49", "98")]
    return (kind == "alarms" and len(submitted) == len(exported) == 2
            and submitted[0] in known and exported[0] in known and submitted[1] == exported[1])


def verify_workbook_append(kind: str, before: Path | None, submitted: Path, after: Path) -> dict:
    """核对原有记录和本次追加记录的每个单元格，返回编辑器从 1 开始的新增编号。"""
    try:
        header, entries = _records(kind, workbook_rows(submitted))
        previous_header, previous = _records(kind, workbook_rows(before)) if before is not None else (header, [])
        final_header, final = _records(kind, workbook_rows(after))
    except (OSError, BadZipFile, ET.ParseError, ValueError, KeyError) as exc:
        raise RuntimeError("无法读取配置表进行核对，请检查编辑器中的导入结果。") from exc
    offset = len(previous)
    if ((before is not None and previous_header != final_header)
            or not matching_table_headers(kind, header, final_header)):
        raise RuntimeError("配置表表头与编辑器导出格式不一致。")
    if final[:offset] != previous:
        raise RuntimeError("原有配置记录的回读不一致，请检查编辑器中已有的条目。")
    if not entries or final[offset:] != entries:
        raise RuntimeError("新增配置记录的回读不一致，请检查编辑器中的导入结果。")
    return {"indices": list(range(offset + 1, len(final) + 1)), "previous_count": offset,
            "imported_count": len(entries), "total_count": len(final)}
