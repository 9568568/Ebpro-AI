"""Build EasyBuilder Pro event tables for bit-triggered Local HMI alarms."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .editor_workbook import write_workbook
from .template_vault import read_template_text


MAX_ALARMS = 10000
_FIELDS = {"address", "trigger", "message", "category", "color"}


def _alarm_values(alarm):
    if not isinstance(alarm, dict) or alarm.keys() - _FIELDS:
        raise ValueError("报警条目含有不支持的字段。")
    address = alarm.get("address")
    match = re.fullmatch(r"LB-([0-9]{1,5})", address, re.IGNORECASE) if isinstance(address, str) else None
    if not match or int(match[1]) > 12895:
        raise ValueError("触发地址须为 LB-0 至 LB-12895 的本机位地址。")
    trigger = alarm.get("trigger")
    if not isinstance(trigger, str) or trigger.upper() not in {"ON", "OFF"}:
        raise ValueError("报警触发条件须为 ON 或 OFF。")
    message = alarm.get("message")
    if (not isinstance(message, str) or not message.strip() or not message.isprintable()
            or len(message.encode("utf-16-le")) > 65534):
        raise ValueError("报警内容须为有效的单行文字。")
    category = alarm.get("category", 0)
    if type(category) is not int or not 0 <= category <= 255:
        raise ValueError("报警类别须为 0–255 的整数。")
    color = alarm.get("color", "#000000")
    if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        raise ValueError("报警颜色须采用 #RRGGBB 格式。")
    number = str(int(match[1]))
    return {
        "类别": f"{category}: Category {category}",
        "地址 (读取地址)": number,
        "地址 (触发条件)": number,
        "触发条件": "bt: 1" if trigger.upper() == "ON" else "bt: 0",
        "内容": message,
        "颜色": ":".join(str(int(color[i:i + 2], 16)) for i in (1, 3, 5)),
    }


def build_event_alarms_xlsx(alarms: list[dict], output_path: Path) -> Path:
    """生成中文事件登录整表，保留原厂表头、列序与其他列的默认值。"""
    if not isinstance(alarms, list) or not 1 <= len(alarms) <= MAX_ALARMS:
        raise ValueError("事件登录整表须包含 1–10000 条报警。")
    spec = json.loads(read_template_text("ebpro_event_alarms_workbook.json"))
    header = spec["header"]
    columns = {name: i for i, name in enumerate(header)}

    def rows():
        yield spec["version"]
        yield header
        for number, alarm in enumerate(alarms, 1):
            row = spec["defaults"].copy()
            try:
                for field, value in _alarm_values(alarm).items():
                    row[columns[field]] = value
            except ValueError as exc:
                raise ValueError(f"第 {number} 条报警无效。{exc}") from exc
            yield row

    return write_workbook(rows(), output_path, sheet_name="Event")
