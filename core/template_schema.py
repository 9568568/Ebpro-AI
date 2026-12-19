"""Shared schema validation and binary patching for independently profiled templates."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import struct

if __package__:
    from .clipboard_sniffer import TEMPLATE_DIR, template_name
    from .template_vault import read_template_text
else:
    from clipboard_sniffer import TEMPLATE_DIR, template_name
    from template_vault import read_template_text


def write_json_atomic(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def validate_schema(schema: dict, name: str | None = None) -> dict:
    if not isinstance(schema, dict) or schema.get("version") != 1:
        raise ValueError("模板 schema 版本不支持。")
    if name is not None and schema.get("template") != name:
        raise ValueError("schema 模板名称与请求不一致。")
    if schema.get("encoding") != "<i" or schema.get("rect_mode") != "inclusive":
        raise ValueError("仅支持 int32 小端与闭区间矩形 schema。")
    if schema.get("ready") is not True:
        raise ValueError("schema 尚未找到完整矩形组，请重新录制两组校准样本。")
    formats = schema.get("formats")
    if not isinstance(formats, list) or not formats:
        raise ValueError("schema 缺少格式数组。")
    seen_names = set()
    has_rect = False
    for entry in formats:
        if not isinstance(entry, dict):
            raise ValueError("schema 中每个格式必须是对象。")
        format_name = entry.get("name")
        if not isinstance(format_name, str) or not format_name or format_name in seen_names:
            raise ValueError("schema 的格式名称为空或重复。")
        seen_names.add(format_name)
        size = entry.get("byte_length")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise ValueError("schema 的 byte_length 必须是非负整数。")
        digest = entry.get("sha256")
        if digest is not None and (not isinstance(digest, str) or len(digest) != 64
                                   or any(char not in "0123456789abcdef" for char in digest)):
            raise ValueError("schema 的 sha256 无效。")
        occupied = set()
        for group_type, keys in (("rect_groups", ("left", "top", "right", "bottom")),
                                 ("anchor_groups", ("x", "y"))):
            groups = entry.get(group_type, [])
            if not isinstance(groups, list):
                raise ValueError(f"{group_type} 必须是数组。")
            has_rect = has_rect or (group_type == "rect_groups" and bool(groups))
            for group in groups:
                if not isinstance(group, dict) or set(group) != set(keys):
                    raise ValueError(f"{group_type} 字段不完整。")
                for key in keys:
                    offset = group[key]
                    if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= size - 4:
                        raise ValueError(f"schema 偏移越界：{key}={offset!r}")
                    field_bytes = set(range(offset, offset + 4))
                    if occupied & field_bytes:
                        raise ValueError("schema 中字段字节范围相互重叠。")
                    occupied.update(field_bytes)
    if not has_rect:
        raise ValueError("schema 至少需要一个完整矩形组，不能仅靠 X/Y 锚点启用。")
    return schema


def load_template_schema(name: str, root: Path | None = None) -> dict:
    template_name(name)
    try:
        schema = json.loads(read_template_text(f"{name}_schema.json", root or TEMPLATE_DIR))
    except FileNotFoundError as exc:
        raise ValueError(f"模板 {name!r} 缺少 schema，请运行 core/template_profiler.py 标定。") from exc
    return validate_schema(schema, name)


def patch_schema_format(raw: bytes, entry: dict, x: int, y: int, width: int, height: int) -> bytes:
    if len(raw) != entry["byte_length"]:
        raise ValueError(f"格式 {entry['name']} 字节长度与 schema 不一致，请重新标定。")
    if entry.get("sha256") and hashlib.sha256(raw).hexdigest() != entry["sha256"]:
        raise ValueError(f"格式 {entry['name']} 模板内容与 schema 指纹不符，请重新标定。")
    if any(isinstance(value, bool) or not isinstance(value, int) for value in (x, y, width, height)):
        raise ValueError("矩形坐标和尺寸必须是整数。")
    values = {"x": x, "y": y, "left": x, "top": y,
              "right": x + width - 1, "bottom": y + height - 1}
    if width <= 0 or height <= 0 or any(
        isinstance(value, bool) or not isinstance(value, int) or not -(2**31) <= value < 2**31
        for value in values.values()
    ):
        raise ValueError("矩形尺寸必须为正，坐标及闭区间边界必须位于有符号 int32 范围。")
    buf = bytearray(raw)
    for group in entry.get("rect_groups", []) + entry.get("anchor_groups", []):
        for field, offset in group.items():
            struct.pack_into("<i", buf, offset, values[field])
    return bytes(buf)
