"""Encode the sampled EBPro Date/Time display and its optional text records."""
from __future__ import annotations

import struct

if __package__:
    from .drawing_blob import rgb, validate_template
    from .numeric_blob import _windows_font_extent
else:
    from drawing_blob import rgb, validate_template
    from numeric_blob import _windows_font_extent


TEMPLATE_HASH = "d59b7db6d932cb55ba16859cfd1a9b24390cbde60bd269fcbed3b44338525269"
DATE_FORMATS = {"MM/DD/YY": (0, "88/88/88"), "YYYY-MM-DD": (11, "8888-88-88")}
TIME_FORMATS = {"HH:MM:SS": (0, "88:88:88"), "HH:MM": (1, "88:88")}
FONTS = ("Arial", "Tahoma")
SIZES = (15, 18)
DISPLAY_FIELDS = ("show_date", "show_weekday", "show_time")
# The transparent clock was copied back from the saved and reopened editor.
# Its decoration reference is empty when both picture options are unchecked.
_DECORATION = slice(0x10B, 0x11B)


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "blob_properties": {
            "font": list(FONTS), "font_size": list(SIZES), "color": "#RRGGBB",
            **dict.fromkeys(DISPLAY_FIELDS, "boolean，默认 true"),
            "date_format": list(DATE_FORMATS), "time_format": list(TIME_FORMATS),
            "transparent": "boolean。为 true 时去除时钟底板，露出下方控件或页面底色",
        },
        "limitations": ["使用 HMI 本机日期与时间。至少启用日期或时间中的一项。",
                        "自定义底色和描边可用底层 rectangle 搭配透明时钟。"],
    }


def _format(props, key, options, default):
    choice = props.get(key, default)
    if not isinstance(choice, str) or choice not in options:
        raise ValueError(f"{key} 支持 {'、'.join(options)}。")
    return options[choice]


def _clock_fields(font, size, previews, enabled):
    extents = [_windows_font_extent(font, size, text) if show else (-2, 0)
               for text, show in zip(previews, enabled)]
    return [width + 2 for width, _ in extents], max(height for _, height in extents)


def clock_extent(props):
    previews = (DATE_FORMATS[props.get("date_format", "MM/DD/YY")][1], "WED",
                TIME_FORMATS[props.get("time_format", "HH:MM:SS")][1])
    widths, height = _clock_fields(props.get("font", "Arial"), props.get("font_size", 15),
                                   previews, [props.get(key, True) for key in DISPLAY_FIELDS])
    return 4 + sum(widths), height


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    validate_template(raw, geometry, TEMPLATE_HASH, widget, bitmap_reference)
    props = widget["blob_properties"]
    if unknown := props.keys() - {*DISPLAY_FIELDS, "font", "font_size", "color", "date_format",
                                  "time_format", "transparent"}:
        raise ValueError(f"日期/时间不支持以下属性：{', '.join(sorted(unknown))}。")
    if "transparent" in props and type(props["transparent"]) is not bool:
        raise ValueError("transparent 须为布尔值。")
    enabled = [props.get(key, True) for key in DISPLAY_FIELDS]
    if any(type(value) is not bool for value in enabled) or not (enabled[0] or enabled[2]):
        raise ValueError("显示开关须为布尔值，日期和时间至少启用一项。")
    font, size = props.get("font", "Arial"), props.get("font_size", 15)
    if font not in FONTS or type(size) is not int or size not in SIZES:
        raise ValueError("字体支持 Arial、Tahoma，字号支持 15、18。")
    date, date_preview = _format(props, "date_format", DATE_FORMATS, "MM/DD/YY")
    time, time_preview = _format(props, "time_format", TIME_FORMATS, "HH:MM:SS")
    color = rgb(props.get("color", "#000000"), "color")
    left, top, right, bottom = struct.unpack_from("<4i", geometry, 0x18)
    if not all(-32768 <= value <= 32767 for value in (left, top, right, bottom)):
        raise ValueError("日期/时间的边界坐标须在 -32768 到 32767 之间。")
    bounds = right - left + 1, bottom - top + 1
    previews = (date_preview, "WED", time_preview)
    widths, text_height = _clock_fields(font, size, previews, enabled)
    x = max(0, (bounds[0] - sum(widths)) // 2)
    y = max(0, (bounds[1] - text_height) // 2)
    anchors = []
    for width in widths:
        anchors.append(struct.pack("<2H", x, y))
        x += width

    # The editor saves separate optional date, weekday and time records.
    records = (bytes((date,)) + anchors[0],
               raw[0x14E:0x17B] + anchors[1],
               bytes((time,)) + anchors[2])
    result = bytearray(geometry[:0x147])
    if props.get("transparent"):
        result[_DECORATION] = bytes(16)
    struct.pack_into("<4h", result, 0xA4, left, top, right, bottom)
    result.append(sum(1 << index for index, show in enumerate(enabled) if show))
    result.append(raw[0x148])
    for record, show in zip(records, enabled):
        if show:
            result.extend(record)
    font_record = font.encode("ascii")
    result.extend(struct.pack("<2H", 1, len(font_record)))
    result.extend(font_record)
    result.extend(bytes((size,)) + color + raw[-2:])
    return bytes(result)
