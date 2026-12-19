"""Documented register syntax for H3U Ethernet and S7 absolute-address devices."""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class S7Span:
    """Physical bit range in one S7 area or DB, independent of EBPro display encoding."""
    area: str
    start: int
    bits: int

    def check_type(self, declared):
        if not declared:
            return
        if declared.startswith(("STRING", "WSTRING", "ASCII")):
            raise ValueError("西门子绝对寄存器不支持直接绑定字符串点位。")
        if (self.bits == 8) != (declared in {"BYTE", "SINT", "USINT"}):
            raise ValueError("西门子字节地址须使用 BYTE、SINT 或 USINT，不能与字或双字地址混用。")


@dataclass(frozen=True)
class RegisterAddress:
    area: str
    value: str
    kind: str
    words: int = 1
    read_only: bool = False
    s7_span: S7Span | None = None

    @property
    def editor(self):
        return f"{self.area}-{self.value}"


# Register ranges in the EasyBuilder Pro PLC connection guides. These are
# property-dialog values and do not certify any clipboard encoding.
_H3U_LIMITS = {
    "X": (0, 0o377), "Y": (0, 0o377), "M": (0, 7679),
    "M8000": (8000, 8511), "SM": (0, 1023), "S": (0, 4095),
    "T_Bit": (0, 511), "C_Bit": (0, 255),
    "D": (0, 8511), "SD": (0, 1023), "R": (0, 32767),
    "T": (0, 255), "C": (0, 199), "C_Double": (200, 255),
}
_H3U_BITS = frozenset({"X", "Y", "M", "M8000", "SM", "S", "T_Bit", "C_Bit"})
_H3U_AREAS = {area.upper(): area for area in _H3U_LIMITS}
_H3U_ADDRESS = re.compile(r"(M8000(?=-)|T_BIT|C_BIT|C_DOUBLE|SM|SD|[XYMSTCDR])-?([0-9][0-9A-Z]*)")
_S7_BIT = re.compile(r"([IQMEA])X?([0-9]{1,10})\.([0-9]{1,2})")
_S7_WORD = re.compile(r"([IQMEA])([BWD])([0-9]{1,10})")
_S7_DB = re.compile(r"DB([0-9]{1,10})\.DB([XBWD])([0-9]{1,10})(?:\.([0-9]{1,2}))?")
_S7_AREA = {"E": "I", "A": "Q"}
_S7_WORDS = {"B": 1, "W": 1, "D": 2}
_S7_BYTES = {"B": 1, "W": 2, "D": 4}
_S7_DB_AREAS = {"B": "DBBn", "W": "DBn", "D": "DBDn"}


def is_register_shorthand(address):
    """Recognize addresses that can also be unqualified PLC symbol names."""
    value = re.sub(r"\s+", "", address).upper()
    return (bool(re.fullmatch(r"(?:H[MD]|U[BW])[0-9]+|[XY][0-9A-F]+", value))
            or any(pattern.fullmatch(value) for pattern in (_H3U_ADDRESS, _S7_WORD, _S7_DB)))


def h3u_register(address, *, kind=None, words=1):
    """Translate compact H3U labels, keeping X/Y in the editor's octal notation."""
    match = _H3U_ADDRESS.fullmatch(address.strip().upper())
    if not match:
        return None
    area, number = _H3U_AREAS[match[1]], match[2]
    octal = area in {"X", "Y"}
    if not re.fullmatch(r"[0-7]{1,10}" if octal else r"[0-9]{1,10}", number):
        raise ValueError("汇川 H3U 的 X/Y 地址须使用八进制，其余寄存器使用十进制。")
    value = int(number, 8 if octal else 10)
    if area == "M" and value >= 8000:
        area = "M8000"
    if kind == "bit" and area in {"T", "C"}:
        area += "_Bit"
    if area == "C" and value >= 200:
        area = "C_Double"
    actual_kind = "bit" if area in _H3U_BITS else "word"
    if kind and kind != actual_kind:
        raise ValueError("汇川 H3U 的寄存器区与位／字类型不匹配。")
    if actual_kind == "word" and (area == "C_Double" and words != 2 or area in {"T", "C"} and words != 1):
        raise ValueError("汇川 H3U 的计时器／计数器寄存器与数据宽度不匹配。")
    minimum, maximum = _H3U_LIMITS[area]
    last = value + words - 1 if area in {"D", "SD", "R"} else value
    if not minimum <= value <= last <= maximum:
        raise ValueError("汇川 H3U 地址或数据宽度超出寄存器范围。")
    return RegisterAddress(area, format(value, "o") if octal else str(value), actual_kind, words, area == "X")


def s7_register(address):
    """Translate standard Siemens absolute addresses into EBPro area/value pairs."""
    value = re.sub(r"\s+", "", address).upper().removeprefix("%")
    if bit := _S7_BIT.fullmatch(value):
        area = _S7_AREA.get(bit[1], bit[1])
        byte, index = int(bit[2]), int(bit[3])
        if byte > 65535 or index > 7:
            raise ValueError("西门子 S7 位地址超出范围，位号须为 0–7。")
        return RegisterAddress(area, str(byte * 10 + index), "bit", read_only=area == "I",
                               s7_span=S7Span(area, byte * 8 + index, 1))
    if word := _S7_WORD.fullmatch(value):
        area = _S7_AREA.get(word[1], word[1])
        byte, size = int(word[3]), word[2]
        if size == "W" and byte > 65533 or byte + _S7_BYTES[size] > 65536:
            raise ValueError("西门子 S7 字节偏移或数据宽度超出寄存器范围。")
        return RegisterAddress(area + size, str(byte), "word", _S7_WORDS[size], area == "I",
                               S7Span(area, byte * 8, _S7_BYTES[size] * 8))
    if db := _S7_DB.fullmatch(value):
        block, size, byte = int(db[1]), db[2], int(db[3])
        if not 1 <= block <= 65535 or (size == "X") != (db[4] is not None):
            raise ValueError("西门子 S7 数据块号或地址格式无效。")
        if size == "X":
            bit = int(db[4])
            if byte > 9999 or bit > 7:
                raise ValueError("西门子 S7 DBnBit 字节偏移或位号超出范围。")
            return RegisterAddress("DBnBit", str((block * 10000 + byte) * 10 + bit), "bit",
                                   s7_span=S7Span(f"DB{block}", byte * 8 + bit, 1))
        if byte + _S7_BYTES[size] > 10000:
            raise ValueError("西门子 S7 DBn 字节偏移或数据宽度超出范围。")
        return RegisterAddress(_S7_DB_AREAS[size], str(block * 10000 + byte), "word", _S7_WORDS[size],
                               s7_span=S7Span(f"DB{block}", byte * 8, _S7_BYTES[size] * 8))
    return None

