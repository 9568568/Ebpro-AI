"""Workspace PLC tag tables and deterministic, brand-neutral bindings."""
from copy import deepcopy
import csv
from decimal import Decimal
import hashlib
import io
import json
import math
from pathlib import Path
import re
import threading
import unicodedata
from xml.etree.ElementTree import ParseError

from .asset_providers import read_json, write_json
from .plc_address import decode, requires_driver, s7_typed_register
from .plc_driver_registry import driver_key
from .plc_symbolic import is_symbolic_address
from .plc_tpy import tpy_fields
from .plc_vendor_tables import codesys_fields, gx_comments, omron_fields, register_from_fields, sdf_columns
from .plc_workbook import MAX_FILE_BYTES, worksheets


_LOCK = threading.RLock()
_MODBUS = re.compile(r"([0134])X([0-9]+)")
_FORMATS = {".csv", ".tsv", ".xlsx", ".tpy", ".xml", ".txt", ".sdf"}
_HEADERS = {
    "name": ("名称", "符号", "符号名", "变量名", "标签名", "name", "symbol", "tag", "tag name", "variable name"),
    "address": ("地址", "plc地址", "寄存器", "符号地址", "标签地址", "address", "symbolic address", "tag address", "register address"),
    "device": ("设备", "设备名", "设备名称", "PLC设备", "PLC名称", "device", "device_name", "PLC device"),
    "data_type": ("数据类型", "类型", "data_type", "datatype", "type"),
    "logical_address": ("逻辑地址", "logical address"),
    "station": ("站号", "station", "station_id"),
    "driver": ("驱动", "driver"),
    "mode": ("开关动作", "动作", "mode"),
    "comment": ("注释", "备注", "说明", "描述", "comment", "description", "remarks"),
    "source": ("来源", "数据来源", "source", "origin"),
    "unit": ("单位", "unit"), "decimals": ("小数位", "decimals"),
    "min": ("最小值", "下限", "min"), "max": ("最大值", "上限", "max"),
    "access": ("读写属性", "读写", "读写权限", "读写方式", "访问权限", "访问模式", "权限",
               "access", "access_mode", "read/write", "r/w"),
}
_ACCESS = {
    "read_only": {"r", "ro", "read", "readonly", "只读", "读"},
    "write_only": {"w", "wo", "write", "writeonly", "只写", "写"},
    "read_write": {"rw", "readwrite", "读写", "可读写"},
}
_TYPES = {
    "BOOL": ("bit", 1, "bit"), "BIT": ("bit", 1, "bit"),
    "BYTE": ("word", 1, "16-bit Unsigned"), "USINT": ("word", 1, "16-bit Unsigned"),
    "SINT": ("word", 1, "16-bit Signed"), "TIME": ("word", 2, "32-bit Unsigned"),
    "INT": ("word", 1, "16-bit Signed"), "WORD": ("word", 1, "16-bit Unsigned"),
    "UINT": ("word", 1, "16-bit Unsigned"), "REAL": ("word", 2, "32-bit Float"),
    "FLOAT": ("word", 2, "32-bit Float"), "DINT": ("word", 2, "32-bit Signed"),
    "DWORD": ("word", 2, "32-bit Unsigned"), "UDINT": ("word", 2, "32-bit Unsigned"),
    "16-BIT SIGNED": ("word", 1, "16-bit Signed"),
    "16-BIT UNSIGNED": ("word", 1, "16-bit Unsigned"),
    "32-BIT SIGNED": ("word", 2, "32-bit Signed"),
    "32-BIT UNSIGNED": ("word", 2, "32-bit Unsigned"),
    "32-BIT FLOAT": ("word", 2, "32-bit Float"),
}
_BIT_CONTROLS = {"bit_switch", "bit_lamp", "indicator", "standard_button", "direct_window"}
_WORD_CONTROLS = {"numeric", "set_word", "word_lamp", "slider", "bar_graph", "meter", "option_list",
                  "numeric_input", "numeric_output", "gauge", "progress_bar", "combo",
                  "multi_state_switch", "indirect_window", "moving_shape"}
_STRING_CONTROLS = {"ascii", "character_input", "character_display"}
_READONLY = {"bit_lamp", "word_lamp", "meter", "bar_graph", "indicator", "numeric_output", "gauge", "progress_bar",
             "direct_window", "indirect_window", "moving_shape"}


def has_tag_reference(value):
    if isinstance(value, dict):
        return value.get("tag") is not None or any(has_tag_reference(v) for v in value.values())
    return isinstance(value, (list, tuple)) and any(has_tag_reference(v) for v in value)


def strip_null_tags(value):
    if isinstance(value, dict):
        return {k:strip_null_tags(v) for k,v in value.items() if k != "tag" or v is not None}
    if isinstance(value, list):
        return [strip_null_tags(v) for v in value]
    return value


def _norm(value):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", value).casefold())


def tag_access(point):
    """取得点位读写属性。未注明时根据输入区或其他地址的常规用途推断。"""
    # Tables imported by older versions could override input-area permissions.
    if point.get("register_address", "").partition("-")[0] in {"I", "IB", "IW", "ID", "X"}:
        return "read_only"
    explicit = point.get("access")
    if explicit:
        return explicit
    address = point["address"].upper()
    if re.fullmatch(r"I\d+\.[0-7]|(?:AIW|IW|1X|3X)\d+|X[0-9A-F]+", address):
        return "read_only"
    return "read_write"


def _address(value):
    original = value.strip()
    value = re.sub(r"\s+", "", value).upper().removeprefix("%")
    local = re.fullmatch(r"(LB|LW_BIT|RW_BIT|RW_A_BIT|RBI|LW|RW|RW_A|RWI|EM(?:1[0-5]|[0-9]))-?(\d+)", value)
    if local:
        area = local[1].replace("_BIT", "_Bit")
        return f"{area}-{int(local[2])}", "bit" if area in {"LB", "RBI"} or area.endswith("_Bit") else "word", True
    match = re.fullmatch(r"(I|Q|M|V|SM)(\d+)\.([0-7])", value)
    if match:
        return f"{match[1]}{int(match[2])}.{match[3]}", "bit", False
    match = re.fullmatch(r"(VW|MW|IW|QW|AIW|AQW|VD|MD)(\d+)", value)
    if match:
        return f"{match[1]}{int(match[2])}", "word", False
    if re.fullmatch(r"(?:H[MD]|[XY])-?[0-9]{1,10}", value):
        return value.replace("-", ""), "word" if value.startswith("HD") else "bit", False
    if re.fullmatch(r"U[BW]-[0-9]{1,10}", value):
        return value, "bit" if value.startswith("UB-") else "word", False
    if re.fullmatch(r"[MD]-[0-9]{1,10}", value):
        return value.replace("-", ""), "bit" if value[0] == "M" else "word", False
    if re.fullmatch(r"[XY][0-9A-F]+|[MS]\d+", value):
        return value, "bit", False
    if re.fullmatch(r"[DW][0-9A-F]+", value):
        return value, "word", False
    match = re.fullmatch(r"([0134]X)-?(\d+)", value)
    if match:
        return f"{match[1]}{int(match[2])}", "bit" if value[0] in "01" else "word", False
    if is_symbolic_address(original):
        return original, "symbolic", False
    raise ValueError(f"不支持的 PLC 地址：{original}。")


def _register_limit(value, places):
    """Convert an engineering limit to an exact 32-bit-or-smaller register value."""
    if type(places) is not int or not 0 <= places <= 4:
        raise ValueError("小数位须为 0–4 的整数。")
    engineering = Decimal(str(value))
    if not engineering.is_finite() or abs(engineering) > 0xFFFFFFFF:
        raise ValueError("限值超出寄存器范围。")
    raw = int(engineering.scaleb(places))
    if Decimal(raw).scaleb(-places) != engineering:
        raise ValueError("限值超出指定的小数精度。")
    return raw


def _row(fields, *, tpy=False, vendor_symbol=False):
    name, raw = fields.get("name", "").strip(), fields.get("address", "").strip()
    if not name or (not (tpy or vendor_symbol) and len(name) > 128) or not name.isprintable():
        raise ValueError("点位名称须为 1–128 个可显示字符。")
    declared = fields.get("data_type", "").strip().upper()
    declared_kind, declared_words, _ = _TYPES.get(declared, (None, 1, None))
    driver = fields.get("driver", "").strip().casefold()
    vendor_symbol = vendor_symbol or driver in {"twincat", "codesys", "omron", "s7commplus"}
    if fields.get("siemens") and driver not in {"", "s7"}:
        raise ValueError("西门子绝对地址与声明的驱动冲突。")
    register = None if tpy or vendor_symbol else register_from_fields(
        {**fields, "address": raw}, kind=declared_kind, words=declared_words)
    if register:
        address, kind, local = re.sub(r"\s+", "", raw).upper().removeprefix("%"), register.kind, False
    else:
        address, kind, local = (raw, "symbolic", False) if tpy or vendor_symbol else _address(raw)
    string = re.fullmatch(r"(WSTRING|STRING|ASCII)(?:\[(\d+)\]|\s*\(\s*(\d+)\s*\))?", declared)
    if string:
        length = int(string[2] or string[3] or (80 if tpy else 16))
        if not 1 <= length <= 2048:
            raise ValueError("字符串容量须为 1–2048 个字符。")
        storage = length + int(tpy)  # TwinCAT strings reserve a terminating character.
        wide = string[1] == "WSTRING"
        typed = ("string", storage if wide else (storage + 1) // 2, "Unicode" if wide else "ASCII")
    else:
        default = "BOOL" if kind == "bit" else "WORD"
        if kind == "word":
            if (register and register.words == 2) or address.startswith(("VD", "MD")):
                default = "DINT"
            elif re.match(r"^(?:VW|MW|IW|QW|AIW|AQW)", address):
                default = "INT"
        typed = _TYPES.get(declared or default)
    if typed is None:
        raise ValueError(f"点位「{name}」的数据类型不受支持。")
    if kind != "symbolic" and (kind == "bit") != (typed[0] == "bit"):
        raise ValueError(f"点位「{name}」的地址与数据类型不兼容。")
    if register and register.words != typed[1]:
        raise ValueError("寄存器宽度与点位数据类型不匹配。")
    if register and register.s7_span:
        register.s7_span.check_type(declared)
    if kind != "symbolic" and address.startswith(("VD", "MD")) and typed[1] != 2:
        raise ValueError(f"点位「{name}」的双字地址须使用 32 位类型。")
    item = dict(name=name, address=address, original_address=raw, kind=typed[0], width=typed[1], data_type=typed[2],
                local=local, comment=fields.get("comment", "").strip(), unit=fields.get("unit", "").strip())
    if kind == "symbolic":
        item["symbolic"] = True
    if tpy or vendor_symbol or register:
        item["plc_data_type"] = declared
    elif kind == "symbolic":
        item["declared_type"] = declared
    if register:
        item["register_address"] = register.editor
        if register.read_only:
            item["access"] = "read_only"
    if driver:
        item["driver"] = driver
    if station := fields.get("station", "").strip():
        item["station"] = station_number(station, driver)
    if mode := fields.get("mode", "").strip():
        item["mode"] = mode
    if fields.get("source"):
        item["source"] = fields["source"].strip()
    if device := fields.get("device", "").strip():
        if not device.isprintable() or len(device) > 128:
            raise ValueError(f"点位「{name}」的设备名称须为 1–128 个可显示字符。")
        item["device"] = device
    if access := fields.get("access", "").strip():
        normalized = next((key for key, aliases in _ACCESS.items() if _norm(access) in aliases), None)
        if not normalized:
            raise ValueError(f"点位「{name}」的读写属性须为只读、只写或读写。")
        if register and register.read_only and normalized != "read_only":
            raise ValueError("输入区只读，不能声明为可写。")
        item["access"] = normalized
    modbus = _MODBUS.fullmatch(address) if not item.get("symbolic") else None
    if driver == "modbus_tcp" and not modbus:
        raise ValueError("需要 MODBUS 原生地址。")
    if modbus:
        span = decode("modbus_tcp", f"{modbus[1]}x-{modbus[2]}", words=item["width"])
        if span.read_only and item.get("access", "read_only") != "read_only":
            raise ValueError("MODBUS 输入区只读。")
    for key in ("decimals", "min", "max"):
        if value := fields.get(key, "").strip():
            try:
                number = float(value)
            except ValueError:
                raise ValueError(f"点位「{name}」的 {key} 须为数值。") from None
            if not math.isfinite(number):
                raise ValueError(f"点位「{name}」的 {key} 须为有限数值。")
            if key == "decimals" and (not number.is_integer() or not 0 <= number <= 4):
                raise ValueError("小数位须为 0–4 的整数。")
            item[key] = int(number) if number.is_integer() else number
    if "min" in item and "max" in item and item["min"] > item["max"]:
        raise ValueError(f"点位「{name}」的下限不能超过上限。")
    if item["kind"] == "word":
        limits = {"16-bit Signed":(-32768,32767), "16-bit Unsigned":(0,65535),
                  "32-bit Signed":(-2147483648,2147483647), "32-bit Unsigned":(0,4294967295),
                  "32-bit Float":(-3.4028235e38,3.4028235e38)}
        low, high = limits[item["data_type"]]
        for key in ("min", "max"):
            if key in item:
                raw_limit = (item[key] if item["data_type"] == "32-bit Float" else
                             _register_limit(fields[key], item.get("decimals", 0)))
                if not low <= raw_limit <= high:
                    raise ValueError(f"点位「{name}」的限值超出数据类型或小数精度范围。")
    return item


def _register_columns(fields, *, siemens=False):
    if "logical_address" in fields:
        fields["address"] = fields.pop("logical_address")
        siemens = True
    if siemens:
        fields["siemens"] = True
    return fields


def _text_fields(data, aliases, *, sdf=False, gx_overrides=None, skipped=None):
    encodings = (("utf-16",) if sdf and data.startswith((b"\xff\xfe", b"\xfe\xff"))
                 else ("utf-8-sig", "gb18030"))
    for encoding in encodings:
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("点表编码无法识别，请另存为 UTF-8。")
    if "\0" in text:
        raise ValueError("点表包含无效字符。")
    if not sdf and "\t" in text and "软元件名" in text:
        try:
            gx = gx_comments(text, gx_overrides, skipped if skipped is not None else [])
        except csv.Error:
            raise ValueError("GX Works2 引号或分隔符无效。") from None
        if gx is not None:
            yield from gx
            return
    if gx_overrides is not None:
        raise ValueError("覆盖项仅适用于 GX Works2 注释表。")
    first = next((line for line in text.splitlines() if line.strip() and not line.lstrip().startswith(("#","//",";"))), "")
    delimiter = "\t" if not sdf and "\t" in first else ","
    try:
        rows = [row for row in csv.reader(io.StringIO(text), delimiter=delimiter, strict=True)
                if any(cell.strip() for cell in row) and not row[0].lstrip().startswith(("#", "//", ";"))]
    except csv.Error:
        raise ValueError("点表引号或分隔符格式无效。") from None
    header = None
    for index, row in enumerate(rows, 1):
        keys = [aliases.get(_norm(cell)) for cell in row]
        if "name" in keys and ("address" in keys or "logical_address" in keys):
            if {"address", "logical_address"}.issubset(keys):
                raise ValueError("点表有多个地址列。")
            if header is not None or len([k for k in keys if k]) != len({k for k in keys if k}):
                raise ValueError("点表表头重复。")
            header = keys
            continue
        if header is None and sdf:
            fields = sdf_columns(row)
        elif header is None:
            # SMART exports may consist solely of symbol/address/type/comment rows.
            if len(row) not in (2, 3, 4):
                raise ValueError(f"第 {index} 行缺少名称和地址表头。")
            third = row[2].strip().upper() if len(row) > 2 else ""
            typed = third in _TYPES or third.startswith(("STRING", "WSTRING", "ASCII"))
            fields = dict(name=row[0], address=row[1], data_type=third if typed else "",
                          comment=row[3] if len(row) == 4 else row[2] if len(row) == 3 and not typed else "")
        else:
            if len(row) != len(header):
                raise ValueError(f"第 {index} 行列数与表头不一致。")
            fields = {key: cell for key, cell in zip(header, row) if key}
        yield f"第 {index} 行", _register_columns(fields, siemens=sdf)


def _xlsx_fields(data, aliases):
    try:
        for name, rows in worksheets(data):
            header = None
            for number, cells in rows:
                if header is None:
                    named = {col: aliases[_norm(value)] for col, value in cells.items() if _norm(value) in aliases}
                    keys = set(named.values())
                    if "name" not in keys or not {"address", "logical_address"} & keys:
                        continue
                    if {"address", "logical_address"}.issubset(keys):
                        raise ValueError(f"工作表「{name}」第 {number} 行有多个地址列。")
                    if len(named) != len(set(named.values())):
                        raise ValueError(f"工作表「{name}」第 {number} 行的点表表头重复。")
                    header = named
                else:
                    fields = {key: cells.get(col, "") for col, key in header.items()}
                    if any(value.strip() for value in fields.values()):
                        yield f"工作表「{name}」第 {number} 行", _register_columns(fields)
            if header is not None:
                return
    except ParseError:
        raise ValueError("无法读取 XLSX 工作表，请检查文件是否完整。") from None
    raise ValueError("XLSX 中没有同时含名称和地址表头的工作表。")


def station_number(value, driver):
    raw = str(value).strip()
    if not re.fullmatch(r"[0-9]{1,3}", raw) or not 0 <= int(raw) <= 255:
        raise ValueError("站号须为 0–255 的十进制整数。")
    if driver == "modbus_tcp" and int(raw) == 0:
        raise ValueError("禁止使用 MODBUS 广播站号。")
    return str(int(raw))


def parse_plc_tags(data: bytes, *, suffix=None, address_mode="auto", device_filter=None,
                   driver=None, target_device=None, gx_overrides=None, skipped=None):
    for field in (target_device, driver):
        if field is not None and (not isinstance(field, str) or not field.strip()
                                  or not field.isprintable() or len(field) > 128):
            raise ValueError("目标设备或驱动名称无效。")
    if address_mode not in ("auto", "s7_absolute"):
        raise ValueError("点表寻址方式须为 auto 或 s7_absolute。")
    if not isinstance(data, bytes) or not data or len(data) > MAX_FILE_BYTES:
        raise ValueError("请提供不超过 8 MB 的有效点表。")
    if suffix is None:
        prefix = data[:256].replace(b"\x00", b"").lstrip(b"\xef\xbb\xbf\xff\xfe \t\r\n")
        suffix = ".xlsx" if data.startswith(b"PK\x03\x04") else ".csv"
        if prefix.startswith(b"<"):
            suffix = ".xml" if b"Symbolconfiguration" in data[:4096].replace(b"\x00", b"") else ".tpy"
        elif prefix.startswith(b"HOST\tNAME\tDATATYPE\tADDRESS\t"):
            suffix = ".txt"
    suffix = suffix.lower()
    if gx_overrides is not None and suffix not in (".csv", ".tsv"):
        raise ValueError("覆盖项仅适用于 GX Works2 CSV 或 TSV。")
    if device_filter is not None:
        if suffix not in (".csv", ".tsv", ".xlsx"):
            raise ValueError("按设备筛选仅适用于包含设备列的 CSV、TSV、XLSX。")
        if (not isinstance(device_filter, str) or not device_filter.strip()
                or len(device_filter.strip()) > 128 or not device_filter.isprintable()):
            raise ValueError("device_filter 须为点表中的设备名称。")
        device_filter = device_filter.strip().casefold()
    if address_mode == "s7_absolute" and suffix not in (".csv", ".tsv", ".xlsx", ".sdf"):
        raise ValueError("西门子绝对地址模式仅支持 CSV、TSV、XLSX 或 SDF。")
    aliases = {_norm(alias): key for key, names in _HEADERS.items() for alias in names}
    if suffix == ".tpy":
        rows = tpy_fields(data)
    elif suffix == ".xml":
        rows = codesys_fields(data)
    elif suffix == ".txt":
        rows = omron_fields(data)
    elif suffix == ".xlsx":
        rows = _xlsx_fields(data, aliases)
    else:
        rows = _text_fields(data, aliases, sdf=suffix == ".sdf", gx_overrides=gx_overrides, skipped=skipped)
    points = []
    for number, (location, fields) in enumerate(rows, 1):
        if number > 10000:
            raise ValueError("点表须包含 1–10000 个点位。")
        try:
            if device_filter is not None:
                device = fields.get("device", "").strip()
                if not device:
                    raise ValueError("按设备筛选时，每行都需要填写设备名称。")
                if device.casefold() != device_filter:
                    continue
            if target_device and not fields.get("device", "").strip():
                fields["device"] = target_device.strip()
            if fields.get("driver"):
                fields["driver"] = driver_key(fields["driver"])
            if driver:
                if fields.get("driver") and fields["driver"] != driver_key(driver):
                    raise ValueError("指定驱动与点表驱动不一致。")
                fields["driver"] = driver_key(driver)
            if address_mode == "s7_absolute":
                fields["siemens"] = True
            point = _row(fields, tpy=suffix == ".tpy", vendor_symbol=suffix in {".xml", ".txt"})
            if suffix == ".txt":
                point["address"] = "VAR://" + point["address"]
            point.update({key: fields[key] for key in ("type_class", "byte_offset", "array_base", "array_bounds", "element_bytes", "taglink", "host", "pou", "mapped_address") if key in fields})
            points.append(point)
        except ValueError as exc:
            raise ValueError(f"{location}：{exc}") from None
    if device_filter is not None and not points:
        raise ValueError("点表中没有与 device_filter 匹配的设备。")
    if not points or len(points) > 10000:
        raise ValueError("点表须包含 1–10000 个点位。")
    seen = set()
    for point in points:
        # Legacy S7 comparison operates on a single name index. The generic
        # importer and typed imports use an independent namespace per device.
        namespace = "" if address_mode == "s7_absolute" and not driver else point.get("device", "").casefold()
        key = namespace, point["name"].casefold()
        if key in seen:
            raise ValueError(f"点表包含重复名称「{point['name']}」。请用 device_filter 分设备导入，或使用唯一点位名。")
        seen.add(key)
    if len({(p.get("device", "").casefold(), p.get("register_address", p["address"]).casefold()) for p in points}) != len(points):
        raise ValueError("点表包含重复地址，请合并别名后导入。")
    _allocate(points)
    return points


def _allocate(points):
    occupied = {"LB": set(), "LW": set()}
    for point in points:
        if point["local"]:
            area, number = point["address"].rsplit("-", 1)
            start = int(number)
            if start + point["width"] > 65536:
                raise ValueError("本机地址超出允许范围。")
            span = set(range(start, start + point["width"]))
            if occupied.setdefault(area, set()) & span:
                raise ValueError("点表中的本机地址范围重叠。")
            occupied[area].update(span)
            point["weintek_address"] = point["address"]
    cursors = {"LB": 0, "LW": 0}
    for point in points:
        if point["local"]:
            continue
        area = "LB" if point["kind"] == "bit" else "LW"
        start = cursors[area]
        while any(n in occupied[area] for n in range(start, start + point["width"])):
            start += 1
        if start + point["width"] > 65536:
            raise ValueError("本机演示地址空间不足。")
        point["weintek_address"] = f"{area}-{start}"
        occupied[area].update(range(start, start + point["width"]))
        cursors[area] = start + point["width"]


def _csv_bytes(rows):
    output = io.StringIO(newline="")
    csv.writer(output).writerows(rows)
    return output.getvalue().encode("utf-8-sig")


def _source_bytes(source, message):
    if source.suffix.lower() not in _FORMATS or not source.is_file() or source.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(message)
    with source.open("rb") as stream:
        data = stream.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(message)
    return data


def _external_address_hint(address):
    """Suggest an import option without assigning a driver from the address or device alias."""
    if requires_driver(address):
        return ("请先核对工程的设备类型。仅当驱动为 XINJE MTX XD/XL Series 时，"
                "用 driver='xd' 重新导入对应点位，并指定工程设备名。")
    if re.fullmatch(r"[IQM](?:[0-9]+\.[0-7]|[BWD][0-9]+)", address):
        return "若使用西门子绝对寻址，请用 address_mode=s7_absolute 重新导入对应点位。"
    return "请按工程中的设备类型填写驱动列或用 driver 参数重新导入，并核对地址格式。"


class PLCTagStore:
    def __init__(self, inbox):
        self.inbox = Path(inbox).resolve()

    def path(self, value):
        path = Path(value)
        if ".." in path.parts or "\0" in str(value) or any(":" in part for part in path.parts if part != path.anchor):
            raise ValueError("点表路径须位于工作区内。")
        path = (self.inbox / path).resolve()
        if not path.is_relative_to(self.inbox):
            raise ValueError("点表路径须位于工作区内。")
        return path

    def load(self, table_id=None):
        with _LOCK:
            if table_id is None:
                table_id = read_json(self.path("_plc_tags/active.json"))
            if not isinstance(table_id, str) or not re.fullmatch(r"tags-[0-9a-f]{20}", table_id):
                raise ValueError("请先导入点表或指定有效点表编号。")
            table = read_json(self.path(f"_plc_tags/{table_id}.json"))
            if not isinstance(table, dict) or table.get("table_id") != table_id:
                raise ValueError("找不到指定点表。")
            try:
                digest = hashlib.sha256(json.dumps([table["name"], table["tags"]], ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:20]
            except (KeyError, TypeError):
                raise ValueError("点表数据不完整，请重新导入。") from None
            if "tags-" + digest != table_id:
                raise ValueError("点表数据已变化，请重新导入。")
            return table

    @staticmethod
    def summary(table):
        points = table["tags"]
        unresolved = [p for p in points if not (p["local"] or p.get("register_address")
                      or p.get("symbolic") or _MODBUS.fullmatch(p["address"]))]
        warnings = []
        if unresolved:
            hints = dict.fromkeys(_external_address_hint(p["address"]) for p in unresolved)
            warnings.append(f"有 {len(unresolved)} 个点位尚未解析为外部地址。" + "".join(hints))
        return {key: table[key] for key in ("table_id", "name", "weintek_csv")} | dict(
            weintek_csv_purpose="local_demo",
            weintek_csv_note="*-weintek.csv 仅供本机演示。点表保留原地址，外部绑定请将 table_id 传给 tag_table 并核对设备和地址。",
            unresolved_external_count=len(unresolved), warnings=warnings,
            total=len(points), bit_count=sum(p["kind"] == "bit" for p in points),
            word_count=sum(p["kind"] == "word" for p in points),
            string_count=sum(p["kind"] == "string" for p in points), preview=points[:8])

    def list(self):
        with _LOCK:
            folder = self.path("_plc_tags")
            tables = [self.summary(self.load(path.stem)) for path in sorted(folder.glob("tags-*.json"))]
            return dict(tables=tables, active_table=read_json(self.path("_plc_tags/active.json")))

    def import_file(self, file_path, table_name=None, *, address_mode="auto", device_filter=None,
                    driver=None, target_device=None, gx_overrides=None):
        with _LOCK:
            source = self.path(file_path)
            data = _source_bytes(source, "请提供工作区内不超过 8 MB 的 CSV、TSV、XLSX、SDF、TPY、CODESYS XML 或 Sysmac TXT 文件。")
            if table_name is not None and (not isinstance(table_name, str) or not table_name.strip()
                                         or not table_name.isprintable() or len(table_name) > 64):
                raise ValueError("点表名称须为 1–64 个可显示字符。")
            skipped = []
            points = parse_plc_tags(data, skipped=skipped, suffix=source.suffix, address_mode=address_mode,
                                    device_filter=device_filter, driver=driver, target_device=target_device,
                                    gx_overrides=gx_overrides)
            name = table_name.strip() if table_name else source.stem[:64]
            ident = "tags-" + hashlib.sha256(json.dumps([name, points], ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:20]
            csv_path = self.path(f"_plc_tags/{ident}-weintek.csv")
            rows = []
            for p in points:
                area, address = p["weintek_address"].rsplit("-", 1)
                rows.append([p["name"], "Local HMI", area, address, p["comment"],
                             "Bit" if p["kind"] == "bit" else "16-bit Unsigned" if p["kind"] == "string" else p["data_type"]])
            csv_path.parent.mkdir(parents=True, exist_ok=True)
            csv_path.write_bytes(_csv_bytes(rows))
            table = dict(table_id=ident, name=name, tags=points, weintek_csv=csv_path.relative_to(self.inbox).as_posix())
            write_json(self.path(f"_plc_tags/{ident}.json"), table)
            write_json(self.path("_plc_tags/active.json"), ident)
            summary = self.summary(table)
            if skipped:
                summary.update(skipped_count=len(skipped), skipped_pointers=skipped,
                               skipped_reason="程序指针不用于 HMI 绑定")
            if device_filter is not None:
                summary["device_filter"] = points[0]["device"]
            return summary

    def import_local_file(self, file_path, *, address_mode="auto", device_filter=None,
                          driver=None, target_device=None, gx_overrides=None):
        source = Path(file_path)
        data = _source_bytes(source, "请选择本地不超过 8 MB 的 CSV、TSV、XLSX、SDF、TPY、CODESYS XML 或 Sysmac TXT 点表。")
        parse_plc_tags(data, suffix=source.suffix, address_mode=address_mode, device_filter=device_filter,
                       driver=driver, target_device=target_device, gx_overrides=gx_overrides)
        relative = f"_plc_tags/sources/{hashlib.sha256(data).hexdigest()[:20]}{source.suffix.lower()}"
        with _LOCK:
            target = self.path(relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            return self.import_file(relative, source.stem[:64], address_mode=address_mode, device_filter=device_filter,
                                    driver=driver, target_device=target_device, gx_overrides=gx_overrides)


def _control_kind(kind):
    if kind in _BIT_CONTROLS:
        return "bit"
    if kind in _WORD_CONTROLS:
        return "word"
    if kind in _STRING_CONTROLS:
        return "string"
    return None


def _array_element(points, requested, device):
    indexed = re.fullmatch(r"(.+)\[(-?\d{1,10}(?:,-?\d{1,10}){0,7})\]", requested.removeprefix("VAR://"))
    if not indexed:
        return []
    indices = tuple(map(int, indexed[2].split(",")))
    base = indexed[1].casefold()
    matches = []
    for point in points:
        if point.get("array_base", "").casefold() != base:
            continue
        if point.get("device") and point["device"].casefold() != device.casefold():
            continue
        prefix = "VAR://" if point["address"].startswith("VAR://") else ""
        if requested.startswith("VAR://") and not prefix:
            continue
        bounds = point["array_bounds"]
        if len(bounds) != len(indices) or any(not lo <= i <= hi for (lo, hi), i in zip(bounds, indices)):
            continue
        name = point["array_base"] + "[" + ",".join(map(str, indices)) + "]"
        element = dict(point, name=name, address=prefix + name, original_address=name)
        if "byte_offset" in point:
            ordinal = 0
            for (lo, hi), index in zip(bounds, indices):
                ordinal = ordinal * (hi - lo + 1) + index - lo
            element["byte_offset"] += ordinal * point["element_bytes"]
        matches.append(element)
    return matches


def checked_s7_register(point):
    """Recheck cached register tables against the current S7 width rules."""
    if not point.get("register_address"):
        return None
    if point.get("driver") not in (None, "s7"):
        return None
    register = s7_typed_register(point["address"], point["width"])
    if not register:
        return None
    if (register.editor != point["register_address"] or register.kind != point["kind"]
            or register.words != point["width"]):
        raise ValueError("西门子地址、位数或类型与点表记录不一致，请重新导入。")
    register.s7_span.check_type(point.get("plc_data_type"))
    return register


def point_aliases(point):
    return {point["name"].casefold(), point["address"].casefold(),
            point.get("original_address", point["address"]).casefold()}


def _s7_switch(item, point, tabs):
    general = tabs.get("一般属性", {})
    action = point.get("mode")
    if action and action not in ("复归型", "切换开关"):
        raise ValueError("点表中的西门子开关动作须为复归型或切换开关。")
    requested = (item.get("mode"), general.get("1151"), general.get("开关类型"))
    action = action or next((v for v in requested if v is not None), None)
    if action is None:
        return
    if any(value is not None and value != action for value in requested):
        raise ValueError("位开关动作与 PLC 点表或属性页不一致。")
    if item.get("blob_properties"):
        item["mode"] = action
    else:
        # The top-level dialog shortcut addresses 1153, not the bit action selector.
        item.pop("mode", None)
        tabs.setdefault("一般属性", {})["1151"] = action
        item["properties"] = tabs


def _s7_numeric(item, point, register, access, tabs):
    """Bind input semantics before generic access checks, keeping styled controls in one encoding."""
    general = tabs.get("一般属性", {})
    blob = item.get("blob_properties") or {}
    styled = bool(blob)
    fmt = tabs.get("格式", {})
    display = point["data_type"]
    if any(value != display for value in (fmt.get("1952", display), fmt.get("资料格式", display),
                                          blob.get("data_format", display))):
        raise ValueError("数值控件的资料格式与 PLC 点位的数据类型不一致。")
    flags = [section[key] for section, key in ((general, "1206"), (general, "启用输入功能"),
                                                (blob, "input_enabled")) if key in section]
    if flags and (type(flags[0]) is not bool or any(v is not flags[0] for v in flags)):
        raise ValueError("数值控件的输入权限须为一致的布尔值。")
    # Physical inputs continue to require an explicit display-only request, including cached tables.
    if not flags and register.read_only:
        raise ValueError("西门子输入区只读，须明确关闭数值输入功能。")
    enabled = flags[0] if flags else access == "read_write"
    if enabled and access == "read_only":
        raise ValueError("外部 PLC 点位为只读，不能绑定写入控件。")
    if styled:
        blob.update(data_format=display, input_enabled=enabled)
    else:
        fmt = tabs.setdefault("格式", {})
        fmt["1952"] = display
        tabs.setdefault("一般属性", {})["1206"] = enabled
        item["properties"] = tabs
    if "decimals" in point:
        decimals = point["decimals"]
        if str(blob.get("decimal_places", fmt.get("1197", decimals))) != str(decimals):
            raise ValueError("数值控件小数位与 PLC 点表不一致。")
        if styled:
            blob["decimal_places"] = decimals
        else:
            fmt["1197"] = str(decimals)
    if enabled and ("min" in point or "max" in point):
        if "min" not in point or "max" not in point or point["min"] >= point["max"]:
            raise ValueError("西门子设定值须同时提供有效的上下限。")
        for key, field, alias in (("min", "1200", "设备下限"), ("max", "1203", "设备上限")):
            value = point[key]
            raw = value if display == "32-bit Float" else _register_limit(value, point.get("decimals", 0))
            if (any(str(fmt.get(k, value)) != str(value) for k in (field, alias))
                    or blob.get("device_" + key, raw) != raw):
                raise ValueError("数值控件的上下限与 PLC 点表不一致。")
            if styled:
                blob["device_" + key] = raw
            else:
                fmt[field] = str(value)
    return enabled


def bind_plc_tags(widgets=None, blocks=None, *, table, auto_bind=False, local_demo=False, auto_style=False):
    if type(auto_bind) is not bool:
        raise ValueError("点表自动匹配参数须为布尔值。")
    if type(auto_style) is not bool:
        raise ValueError("auto_style 须为布尔值。")
    widgets, blocks = deepcopy(widgets or []), deepcopy(blocks or [])
    if not isinstance(widgets, list) or not isinstance(blocks, list) or not all(isinstance(item, dict) for item in [*widgets,*blocks]):
        raise ValueError("控件与组件须为对象列表。")
    points = table["tags"]
    bindings, claimed = [], set()
    point_index = None
    style_profiles = None

    def bind(item, kind, field="address", writing=True, widget=False):
        nonlocal point_index, style_profiles
        if not isinstance(item, dict):
            raise ValueError("点位绑定项须为对象。")
        chosen_device = item.get("device")
        if chosen_device is not None and (not isinstance(chosen_device, str) or not chosen_device.strip()):
            raise ValueError("device 须为工程中已配置的设备名称。")
        explicit = item.pop("tag", None)
        if explicit is not None and (not isinstance(explicit, str) or not explicit.strip()):
            raise ValueError("tag 须为非空点位名称或地址。")
        label = item.get("label") or item.get("title") or item.get("text") or item.get("name") or ""
        point = None
        if explicit is not None:
            key = explicit.strip().casefold()
            if len(widgets) == 1 and not blocks:
                matches = [p for p in points if key in point_aliases(p)]
            else:
                if point_index is None:
                    point_index = {}
                    for p in points:
                        for alias in point_aliases(p):
                            point_index.setdefault(alias, []).append(p)
                matches = point_index.get(key, [])
            if chosen_device:
                matches = [p for p in matches if not p.get("device") or
                           p["device"].casefold() == chosen_device.strip().casefold()]
            if not matches and chosen_device and chosen_device != "Local HMI" and widget:
                matches = _array_element(points, explicit.strip(), chosen_device.strip())
            if len(matches) != 1:
                raise ValueError(f"找不到唯一点位「{explicit}」。")
            point = matches[0]
            if point["kind"] != kind:
                raise ValueError(f"控件「{label}」与点位「{point['name']}」的位、字或字符串类型不兼容。")
        elif auto_bind and (not item.get(field) or item[field] in {"LB-0", "LW-0", "LB-900", "LW-900"}):
            key = _norm(label)
            scores = []
            for p in points:
                if chosen_device and p.get("device") and chosen_device.strip().casefold() != p["device"].casefold():
                    continue
                if p["kind"] != kind or writing and p["name"] in claimed or not key:
                    continue
                words = [_norm(p["name"]), _norm(p["comment"])]
                score = max((100 if key == word else min(len(key), len(word)) if word and min(len(key),len(word)) >= 2 and (key in word or word in key) else 0) for word in words)
                if score:
                    scores.append((score, p))
            if scores:
                highest = max(s for s, _ in scores)
                best = [p for score, p in scores if score == highest]
                if len(best) > 1:
                    raise ValueError(f"控件「{label}」匹配到多个点位，请用 tag 明确指定。")
                point = best[0]
        if point is None:
            return
        actual = point["weintek_address"]
        device = point.get("device") or chosen_device
        symbolic = point.get("symbolic", False)
        modbus = (_MODBUS.fullmatch(point["address"])
                  if device and device != "Local HMI" and not symbolic else None)
        register = point.get("register_address")
        device_binding = not local_demo and widget and (symbolic or modbus is not None or register)
        if not local_demo and not device_binding:
            guarded = not symbolic and requires_driver(point["address"])
            if not widget and guarded and (device or register):
                raise ValueError(f"组件只支持本机映射。请用独立控件绑定外部点位「{point['name']}」。")
            if guarded or (widget and device and device.strip().casefold() != "local hmi"):
                raise ValueError(f"点位「{point['name']}」没有可核对的外部地址，不能将本机地址绑定到外部设备。"
                                 + _external_address_hint(point["address"]))
        s7 = None
        infer_style = False
        if device_binding:
            s7 = checked_s7_register(point)
            access = tag_access(point)
            if s7 and item.get("type") in {"numeric", "bit_switch"}:
                infer_style = auto_style and item.get("properties") is None
                if (auto_style and explicit is not None and item.get(field)
                        and item[field] not in (register, point["address"], point.get("original_address"))):
                    raise ValueError("控件地址与西门子点表不一致。自动匹配样式时请只指定 tag。")
                tabs = item.get("properties") or {}
                if item.get("blob_properties") and tabs:
                    raise ValueError("外部控件不能同时指定 blob_properties 与属性页 properties。")
                if {"1646", "2510", " Down"}.intersection(tabs.get("一般属性", {})):
                    raise ValueError("点表已指定西门子设备及地址，禁止通过属性页覆盖。")
                if item["type"] == "numeric":
                    writing = _s7_numeric(item, point, s7, access, tabs)
                else:
                    _s7_switch(item, point, tabs)
            if (register or symbolic or modbus) and writing and access == "read_only":
                raise ValueError("外部 PLC 点位为只读，不能绑定写入控件。")
            if (register or symbolic or modbus) and access == "write_only" and (not writing or item.get("type") in {"numeric", "bit_switch"}):
                raise ValueError("外部 PLC 点位为只写，不能绑定显示控件或安全条件。")
            if not device or device.strip().casefold() == "local hmi":
                noun = "符号" if symbolic else "外部"
                raise ValueError(f"请为{noun}点位「{point['name']}」指定工程中的设备名称 device。")
            item["device"] = device
            actual = register or (f"{modbus[1]}x-{modbus[2]}" if modbus else point["address"])
        if writing:
            claimed.add(point["name"])
        item[field] = actual
        bindings.append(dict(label=label, tag_name=point["name"], plc_address=point.get("original_address",point["address"]),
                             address=actual, data_type=point["data_type"], kind=point["kind"]))
        if device_binding:
            bindings[-1].update(device=device, symbolic=symbolic)
            if infer_style:
                from .plc_profile import validate_resources
                from .plc_styled import complete_s7_style
                if style_profiles is None:
                    style_profiles = validate_resources()
                if complete_s7_style(item, point, writing, style_profiles):
                    bindings[-1]["auto_style"] = True
        elif not point["local"]:
            bindings[-1]["local_mapping"] = True
        if widget:
            if device_binding and not s7 and (modbus or register) and item.get("type") == "numeric":
                properties = item.get("properties") or {}
                display = properties.setdefault("格式", {}).setdefault("1952", point["data_type"])
                fmt = (item.get("blob_properties") or {}).get("data_format", point["data_type"])
                if register and (display != point["data_type"] or fmt != point["data_type"]):
                    raise ValueError("数值控件的资料格式与 PLC 点位的数据类型不一致。")
                item["properties"] = properties
            elif not device_binding:
                _properties(item, point)
        elif kind == "word" and "items" not in item:
            for src, dst in (("unit", "unit"), ("decimals", "decimal_places"), ("min", "device_min"), ("max", "device_max")):
                if src in point:
                    item.setdefault(dst, point[src])

    for item in widgets:
        kind = _control_kind(item.get("type", item.get("kind")))
        if kind:
            writing = item.get("type", item.get("kind")) not in _READONLY and not (
                item.get("type") == "numeric" and (
                    (item.get("blob_properties") or {}).get("input_enabled") is False
                    or (item.get("properties") or {}).get("一般属性", {}).get("1206") is False))
            bind(item, kind, writing=writing, widget=True)
            tabs = item.get("properties")
            safety = tabs.get("安全") if isinstance(tabs, dict) else None
            if isinstance(safety, dict) and safety.get("tag") is not None:
                if not safety.get("device") and item.get("device"):
                    safety["device"] = item["device"]
                bind(safety, "bit", writing=False, widget=True)
        elif item.get("tag") is not None:
            raise ValueError("此控件类型不支持点位绑定。")
        else:
            item.pop("tag", None)
    for block in blocks:
        kind = block.get("type")
        if kind == "header_bar":
            bind(block, "bit", "status_address", False)
        elif kind in {"metric_card", "bar_graph"}:
            bind(block, "word", writing=False)
        elif kind == "form_card":
            if block.get("tag") is not None:
                if len(block.get("rows", [])) != 1:
                    raise ValueError("多行表单须在每一行分别指定 tag。")
            for i, row in enumerate(block.get("rows", [])):
                if isinstance(row, (tuple, list)) and len(row) == 6:
                    row = dict(zip(("label","address","integer_digits","decimal_places","unit","demo_value"),row))
                    block["rows"][i] = row
                if block.get("tag") is not None:
                    row["tag"] = block.pop("tag")
                bind(row, "word")
        elif kind == "button_bar":
            if block.get("tag") is not None or auto_bind and any("value" in item for item in block.get("items",[])):
                bind(block, "word", "mode_address")
            for item in block.get("items", []):
                if "value" in item and block.get("mode_address") and item.get("tag") is None:
                    item.pop("tag", None)
                    continue
                bind(item, "word" if "value" in item else "bit")
                if "value" in item and item.get("address"):
                    address = item.pop("address")
                    if block.get("mode_address") not in (None, address):
                        raise ValueError("同组模式按钮须绑定同一状态字。")
                    block["mode_address"] = address
        elif block.get("tag") is not None:
            raise ValueError("此组件类型不支持点位绑定。")
        block.pop("tag", None)
    return dict(widgets=widgets, blocks=blocks, tag_bindings=bindings)


def _properties(widget, point):
    kind = widget.get("type")
    if kind in {"numeric", "ascii", "option_list"} and widget.get("label"):
        if not widget.get("description"):
            widget["description"] = widget["label"]
        widget.pop("label")
    props = widget.setdefault("blob_properties", {})
    if props is None:
        props = widget["blob_properties"] = {}
    if kind in {"numeric", "set_word"} and point["kind"] == "word":
        if kind == "set_word" and point["data_type"] == "32-bit Float":
            raise ValueError("此设值操作不支持浮点点位，请使用数值输入。")
        props.setdefault("data_format", point["data_type"])
        if str(props["data_format"]).startswith("32-bit") and point["width"] < 2:
            raise ValueError("32 位控件不能绑定仅占一个字的点位，请统一数据类型。")
    if kind == "numeric":
        for source, dest in (("decimals","decimal_places"),("min","device_min"),("max","device_max")):
            if source in point:
                value = point[source]
                if source in {"min", "max"} and point["data_type"] != "32-bit Float":
                    value = _register_limit(value, props.get("decimal_places", 0))
                props.setdefault(dest, value)
    if kind == "set_word":
        mode = widget.get("mode")
        key = "min" if mode == "递减 (JOG-)" else "max" if mode == "递加 (JOG+)" else None
        if key and key in point:
            props.setdefault(key + "_value", _register_limit(point[key], point.get("decimals", 0)))
    if kind == "ascii":
        props.setdefault("word_count", point["width"])


def apply_tag_properties(widgets, table, bindings):
    used = {b["address"]: b["tag_name"] for b in bindings if not b.get("device") and not b.get("symbolic")}
    points = {p["name"]: p for p in table["tags"]}
    for widget in widgets:
        if widget.get("address") in used:
            point = points[used[widget["address"]]]
            if widget.get("type") in {"numeric", "set_word"}:
                widget.setdefault("blob_properties", {}).pop("data_format", None)
                if widget["type"] == "numeric" and point["data_type"] == "32-bit Float":
                    for key in ("min","max"):
                        if key in point:
                            widget["blob_properties"]["device_"+key] = point[key]
            _properties(widget, point)
    return widgets


def write_channel_csv(path, bindings, table):
    points = {p["name"]: p for p in table["tags"]}
    rows = [["变量名", "PLC地址", "数据类型", "注释"]]
    seen = set()
    for binding in bindings:
        if binding["address"] not in seen:
            seen.add(binding["address"])
            rows.append([binding["address"], binding["plc_address"], binding["data_type"],
                         points[binding["tag_name"]]["comment"]])
    Path(path).write_bytes(_csv_bytes(rows))
