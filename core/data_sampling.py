"""Validate a time-based Local HMI sampling plan for an iP project."""
from __future__ import annotations

import re
from pathlib import Path

from .editor_workbook import write_workbook
from .numeric_blob import DATA_FORMATS, LOCAL_WORD_AREAS


MAX_GROUPS = 256
# EasyBuilder Pro User Manual 6.10, §22.2.2. These are inclusive last words.
_LAST_WORD = {
    "LW": 12900,
    "RW": 524287,
    "RW_A": 65535,
    "RWI": 65535,
    **{area: 1073741823 for area in LOCAL_WORD_AREAS if area.startswith("EM")},
}
_FORMAT_WORDS = {
    name: DATA_FORMATS[name][0] for name in (
        "16-bit Signed", "16-bit Unsigned", "32-bit Signed", "32-bit Unsigned", "32-bit Float",
    )
}
# Values offered by the iP time-based sampling selector in V6.10.02.421s.
_PERIODS_SECONDS = frozenset(
    [n / 10 for n in range(1, 10)] + list(range(1, 121)) + [m * 60 for m in range(3, 121)]
)


def validate_data_sampling(
    *, description: str, address: str, interval_seconds: int | float,
    channel_formats: list[str], sampling_index: int | None = None,
) -> dict:
    """校验定时资料取样设置，列出连续通道的首地址和占用字数。"""
    if not isinstance(description, str) or not description.strip() or not description.isprintable():
        raise ValueError("取样描述须为单行可显示文字。")
    if len(description) > 30000 or len(description.encode("utf-16-le")) > 60000:
        raise ValueError("取样描述超过编辑器输入框可接受的长度。")
    if sampling_index is not None and (type(sampling_index) is not int or not 1 <= sampling_index <= MAX_GROUPS):
        raise ValueError("取样编号须为 1–256 的整数。")
    if type(interval_seconds) not in (int, float) or interval_seconds not in _PERIODS_SECONDS:
        raise ValueError("取样周期支持 0.1–0.9 秒（每 0.1 秒一档）、1–120 整秒或 3–120 整分。")
    match = re.fullmatch(r"([A-Za-z][A-Za-z0-9_]*)-([0-9]{1,10})", address) if isinstance(address, str) else None
    if not match or match[1].upper() not in _LAST_WORD:
        raise ValueError("取样首地址须为本机字地址，例如 LW-100。")
    if not isinstance(channel_formats, list) or not 1 <= len(channel_formats) <= 32:
        raise ValueError("资料取样须包含 1–32 个通道。")

    area = match[1].upper()
    start = int(match[2])
    cursor = start
    channels = []
    for index, data_format in enumerate(channel_formats, start=1):
        if not isinstance(data_format, str) or data_format not in _FORMAT_WORDS:
            raise ValueError(f"第 {index} 通道的数据格式无效。")
        words = _FORMAT_WORDS[data_format]
        if cursor + words - 1 > _LAST_WORD[area]:
            raise ValueError(f"第 {index} 通道超出 {area} 的可用地址范围。")
        channels.append({"channel": index, "format": data_format,
                         "address": f"{area}-{cursor}", "width_words": words})
        cursor += words
    return {
        "sampling_index": sampling_index,
        "description": description,
        "device": "Local HMI",
        "address": f"{area}-{start}",
        "interval_seconds": interval_seconds,
        "channel_count": len(channels),
        "total_words": cursor - start,
        "channels": channels,
    }


def _group_rows(group, number):
    fields = {"description", "address", "interval_seconds", "channels", "channel_formats", "sampling_index",
              "hmi_history_folder"}
    if not isinstance(group, dict) or set(group) - fields:
        raise ValueError("取样组含有不支持的字段。")
    if ("channels" in group) == ("channel_formats" in group):
        raise ValueError("请使用 channels 或 channel_formats 指定一份通道列表。")
    names = []
    formats = group.get("channel_formats")
    if "channels" in group:
        entries = group["channels"]
        if not isinstance(entries, list) or not 1 <= len(entries) <= 32:
            raise ValueError("资料取样须包含 1–32 个通道。")
        formats = []
        for index, channel in enumerate(entries, 1):
            if not isinstance(channel, dict) or channel.keys() - {"name", "format"}:
                raise ValueError(f"第 {index} 通道须指定格式及可选名称。")
            name = channel.get("name", f"通道 {index}")
            if (not isinstance(name, str) or not name.strip() or not name.isprintable()
                    or len(name.encode("utf-16-le")) > 65534):
                raise ValueError(f"第 {index} 通道名称须为有效的单行文字。")
            names.append(name)
            formats.append(channel.get("format"))

    plan = validate_data_sampling(description=group.get("description"), address=group.get("address"),
                                  interval_seconds=group.get("interval_seconds"), channel_formats=formats,
                                  sampling_index=group.get("sampling_index"))
    if plan["sampling_index"] not in (None, number):
        raise ValueError("取样编号须与整表顺序一致，从 1 开始连续排列。")
    area, address = plan["address"].split("-")
    rows = [
        ["Data Sampling", plan["description"]],
        ["", "Sample Mode", "Time-based", f"{round(plan['interval_seconds'] * 1000)} ms"],
        ["", "", "High Priority: Off"],
        ["", "Read Address", "Local HMI", area, "System Tag: Off", "User-defined Tag: Off", address, "IDX: null"],
        ["", "Data Record", "Max Data Records: 1000", "Auto Stop: Off"],
    ]
    for index, fmt in enumerate(formats, 1):
        rows.append(["", "", names[index - 1] if names else f"通道 {index}", fmt])
    if "hmi_history_folder" in group:
        folder = group["hmi_history_folder"]
        if (not isinstance(folder, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,15}", folder)
                or re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", folder.upper())):
            raise ValueError("hmi_history_folder 须为字母开头的 1–16 位英文、数字或下划线，不能使用保留名称。")
        # 421s export with daily HMI history and the default seven-file limit.
        rows.extend([["", "History File", "HMI memory"],
                     ["", "", "Preservation Limit", "7 day(s)/file(s)"],
                     ["", "", "Folder Name", folder]])
    return rows


def build_data_sampling_xlsx(groups: list[dict], output_path: Path) -> Path:
    """按给定顺序生成定时资料取样整表。"""
    if not isinstance(groups, list) or not 1 <= len(groups) <= MAX_GROUPS:
        raise ValueError("取样整表须包含 1–256 组。")
    rows = [["Version: 1"]]
    folders = set()
    for i, group in enumerate(groups, 1):
        try:
            rows.extend(_group_rows(group, i))
            if "hmi_history_folder" in group:
                key = group["hmi_history_folder"].casefold()
                if key in folders:
                    raise ValueError("不同取样组不能共用历史记录文件夹。")
                folders.add(key)
        except ValueError as exc:
            raise ValueError(f"第 {i} 组资料取样无效。{exc}") from exc
    return write_workbook(rows, output_path)
