"""Encode the independently sampled native EBPro Text/Comment object."""
import ctypes
from ctypes import wintypes
from functools import lru_cache
import hashlib
import re
import unicodedata

if __package__:
    from .label_layout import horizontal_codes
    from .bit_lamp_blob import _string_record
    from .numeric_blob import FONT_SIZES, USER_CATEGORIES, _windows_font_dc, measure_text_lines
else:
    from label_layout import horizontal_codes
    from bit_lamp_blob import _string_record
    from numeric_blob import FONT_SIZES, USER_CATEGORIES, _windows_font_dc, measure_text_lines


TEMPLATE_HASH = "1fab87ff0c47436e7662b905fa15bd16c660f6f413a52d155777cfe1d819e245"
TEXT_ALIGNMENT = horizontal_codes(0, 1, 2)
BLINK = {0: 0, 1000: 0x10, 500: 0x20}
MARQUEE = {"不移动": 0, "向左": 1, "向右": 2, "向上": 3, "向下": 4}
_SAFETY_RECORD = bytes.fromhex("0000000309004c6f63616c20484d49000100300000")
_GGI_MARK_NONEXISTING_GLYPHS = 1
_STYLE_MASKS = {"italic": 0x02, "underline": 0x04}
_FIELDS = {"font", "font_size", "color", "alignment", "blink_ms", "marquee", "rasterize", "annotation",
           "security_enabled", "security_address", "security_condition", "user_category",
           "align_in_box", "vertical_alignment", "auto_font", *_STYLE_MASKS}


def capabilities():
    return {
        "geometry": ["x", "y"],
        "widget_fields": {"label": "文字正文，支持换行"},
        "blob_properties": {
            "font": "已安装字体，例如仿宋、黑体、Arial",
            "font_size": "EBPro 原生字号",
            "color": "#RRGGBB",
            "alignment": list(TEXT_ALIGNMENT),
            "align_in_box": "boolean，按给定矩形计算位置，默认 false",
            "vertical_alignment": ["top", "center", "bottom"],
            "auto_font": "boolean，缺字时自动选择兼容字体，默认 false",
            "blink_ms": sorted(BLINK),
            "marquee": list(MARQUEE),
            "rasterize": "boolean",
            "annotation": "boolean，仅作为批注时在 HMI 运行画面中隐藏",
            **dict.fromkeys(_STYLE_MASKS, "boolean"),
            "security_enabled": "boolean",
            "security_address": "本机 LB-n",
            "security_condition": ["ON", "OFF"],
            "user_category": list(USER_CATEGORIES),
        },
        "limitations": ["EBPro 按正文、字体和字号自动计算文字宽高；请求仍须提供 width 和 height。"],
    }


@lru_cache(maxsize=512)
def _missing_font_glyphs(text, font, size):
    glyphs = ctypes.windll.gdi32.GetGlyphIndicesW
    glyphs.argtypes = (wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int,
                       ctypes.POINTER(wintypes.WORD), wintypes.DWORD)
    glyphs.restype = wintypes.DWORD
    chars = list(dict.fromkeys(char for char in text if char not in "\r\n"))
    if not chars:
        return ()
    # GDI indexes UTF-16 units, including both halves of supplementary characters.
    lengths = [2 if ord(char) > 0xFFFF else 1 for char in chars]
    units = sum(lengths)
    indices = (wintypes.WORD * units)()
    with _windows_font_dc(font, size, allow_substitute=False) as dc:
        if glyphs(dc, "".join(chars), units, indices, _GGI_MARK_NONEXISTING_GLYPHS) == 0xFFFFFFFF:
            raise OSError("无法验证字体字形。")
    missing = []
    offset = 0
    for char, length in zip(chars, lengths):
        if all(index == 0xFFFF for index in indices[offset:offset + length]):
            missing.append(char)
        offset += length
    return tuple(missing)


def _body_record(label):
    if not isinstance(label, str):
        raise ValueError("文字正文须为字符串。")
    lines = re.split(r"\r\n|\r|\n", label)
    if any(unicodedata.category(char) in {"Cc", "Cs"} for line in lines for char in line):
        raise ValueError("文字正文只支持换行和普通字符。")
    encoded = "\r\n".join(lines).encode("utf-16-le")
    cells = len(encoded) // 2
    if not 1 <= cells <= 255:
        raise ValueError("文字正文须有 1–255 个 UTF-16 编码单元。")
    return b"\xff\xfe\xff" + bytes([cells]) + encoded


def text_lines(label, font, size):
    return measure_text_lines(font, size, label, static=True, allow_substitute=True)


def resolve_text_widget(widget):
    """Apply opt-in layout to the origin used by the editor's text object."""
    props = widget.get("blob_properties") or {}
    for key in ("align_in_box", "auto_font"):
        if key in props and type(props[key]) is not bool:
            raise ValueError(f"{key} 须为布尔值。")
    vertical = props.get("vertical_alignment", "center")
    if vertical not in ("top", "center", "bottom"):
        raise ValueError("vertical_alignment 须为 top、center 或 bottom。")
    if not (props.get("align_in_box") or props.get("auto_font")):
        return widget
    label = widget.get("label") or "文字"
    _body_record(label)
    font, size = props.get("font", "仿宋"), props.get("font_size", 16)
    alignment = props.get("alignment", "置中对齐")
    if not isinstance(font, str) or not font or type(size) is not int or size not in FONT_SIZES:
        raise ValueError("请检查文字字体和字号。")
    if not isinstance(alignment, str) or alignment not in TEXT_ALIGNMENT:
        raise ValueError("请检查水平对齐方式。")
    if props.get("auto_font") and _missing_font_glyphs(label, font, size):
        compatible = next((face for face in ("Arial", "仿宋", "黑体") if face != font
                           and not _missing_font_glyphs(label, face, size)), None)
        if compatible:
            font = compatible
            props = {**props, "font": font, "rasterize": True}
    if not props.get("align_in_box"):
        return {**widget, "blob_properties": props}
    lines = text_lines(label, font, size)
    free_x = max(0, widget["width"] - max(width for width, _ in lines))
    free_y = max(0, widget["height"] - sum(height for _, height in lines))
    dx = (0, free_x // 2, free_x)[TEXT_ALIGNMENT[alignment]]
    dy = {"top": 0, "center": free_y // 2, "bottom": free_y}[vertical]
    return {**widget, "blob_properties": props, "x": widget["x"] + dx, "y": widget["y"] + dy}


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_HASH or len(raw) != len(geometry):
        raise ValueError("文字模板指纹不匹配。")
    if bitmap_reference is not None or widget.get("mode") or widget.get("address") or widget.get("description"):
        raise ValueError("原生文字使用 label 提供文字正文；其它属性使用 blob_properties。")
    props = widget["blob_properties"]
    if unknown := props.keys() - _FIELDS:
        raise ValueError(f"文字尚无对应 Blob 写入规则：{', '.join(sorted(unknown))}。")

    font = props.get("font", "仿宋")
    if not isinstance(font, str) or not font.strip():
        raise ValueError("font 须为非空字体名。")
    size = props.get("font_size", 16)
    if type(size) is not int or size not in FONT_SIZES:
        raise ValueError("font_size 须使用 EBPro 原生字号。")
    alignment = props.get("alignment", "置中对齐")
    if alignment not in TEXT_ALIGNMENT:
        raise ValueError("alignment 支持左对齐、置中对齐、右对齐。")
    blink = props.get("blink_ms", 0)
    if type(blink) is not int or blink not in BLINK:
        raise ValueError("blink_ms 支持 0、500、1000。")
    marquee = props.get("marquee", "不移动")
    if marquee not in MARQUEE:
        raise ValueError("marquee 支持不移动、向左、向右、向上、向下。")
    for key in props.keys() & {*_STYLE_MASKS, "security_enabled", "rasterize", "annotation"}:
        if type(props[key]) is not bool:
            raise ValueError(f"{key} 须为布尔值。")
    category = props.get("user_category", "none")
    if category not in USER_CATEGORIES:
        raise ValueError("user_category 支持 none、A–L、Administrator。")
    security_fields = {"security_address", "security_condition"} & props.keys()
    if security_fields and props.get("security_enabled") is False:
        raise ValueError("指定安全条件时须启用安全寄存器。")
    address = props.get("security_address", "LB-0")
    match = re.fullmatch(r"LB-([0-9]{1,5})", address, re.IGNORECASE) if isinstance(address, str) else None
    if not match:
        raise ValueError("security_address 须为本机 LB-n 地址。")
    condition = props.get("security_condition", "ON")
    if condition not in ("ON", "OFF"):
        raise ValueError("security_condition 支持 ON、OFF。")

    buf = bytearray(geometry)
    body = bytearray(buf[0x1F4:0x204])
    body[0] = size
    if "color" in props:
        color = props["color"]
        if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            raise ValueError("color 须为 #RRGGBB 颜色。")
        body[9:12] = bytes.fromhex(color[1:])
    body[13] = TEXT_ALIGNMENT[alignment]
    body[14] = BLINK[blink] | sum(mask for key, mask in _STYLE_MASKS.items() if props.get(key))
    body[15] = MARQUEE[marquee]
    label = widget.get("label") or "文字"
    buf[0x1DA:0x204] = _body_record(label) + _string_record(font, "font") + body
    buf[0x14F] = (buf[0x14F] & 0xF0) | USER_CATEGORIES[category]
    if props.get("rasterize"):
        buf[0xFA] |= 0x02
    if props.get("annotation"):
        buf[0x1D8] = 0xFF
    if props.get("security_enabled") or security_fields:
        flags = 0x01 | (0x08 if condition == "OFF" else 0)
        digits = match[1]
        buf[0x14E] |= flags
        native = bytearray(_SAFETY_RECORD)
        native[3] = buf[0x14E]
        native[0x10:0x13] = len(digits).to_bytes(2, "little") + digits.encode("ascii")
        buf[0x178:0x178] = native
        buf[0xEE:0xF4] = _string_record(digits, "security_address")
    return bytes(buf)
