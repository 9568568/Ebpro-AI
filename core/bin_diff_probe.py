"""Compare captured clipboard templates without assuming their binary layout."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import struct
import sys

if __package__:
    from .clipboard_sniffer import TEMPLATE_DIR, template_name
else:
    from clipboard_sniffer import TEMPLATE_DIR, template_name


TYPES = {"int32": ("<i", 4), "int16": ("<h", 2)}


def parse_rect(text: str) -> tuple[int, int, int, int]:
    try:
        values = tuple(int(value.strip()) for value in text.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("矩形必须是四个逗号分隔的整数：x,y,w,h。") from exc
    if len(values) != 4 or values[2] <= 0 or values[3] <= 0:
        raise argparse.ArgumentTypeError("矩形必须是 x,y,w,h，且宽度、高度大于 0。")
    return values


def load_formats(prefix: str) -> dict[int, dict]:
    template_name(prefix)
    metadata = json.loads((TEMPLATE_DIR / f"{prefix}_meta.json").read_text(encoding="utf-8"))
    if not isinstance(metadata, dict) or metadata.get("version") != 1:
        raise ValueError(f"{prefix} 元数据版本不支持。")
    entries = metadata.get("formats")
    if not isinstance(entries, list):
        raise ValueError(f"{prefix} 缺少 formats 数组。")
    result = {}
    root = TEMPLATE_DIR.resolve()
    for entry in entries:
        format_id = int(entry["id"])
        if format_id < 0xC000:
            continue
        if format_id > 0xFFFF or format_id in result:
            raise ValueError(f"{prefix} 格式 ID 非法或重复：{format_id}")
        filename = entry["file"]
        if not isinstance(filename, str):
            raise ValueError("二进制文件名必须是字符串。")
        path = (root / filename).resolve()
        if path.parent != root or path.suffix.lower() != ".bin":
            raise ValueError(f"二进制路径必须是 templates 内的 .bin 文件：{filename!r}")
        result[format_id] = {"name": entry.get("name", ""), "path": path}
    return result


def same_offset_matches(data_a: bytes, data_b: bytes, val_a: int, val_b: int, encoding: str) -> list[int]:
    """Check every byte offset, including unaligned and overlapping matches."""
    try:
        pattern_a = struct.pack(encoding, val_a)
        pattern_b = struct.pack(encoding, val_b)
    except struct.error:
        return []
    offsets = []
    start = 0
    while True:
        offset = data_a.find(pattern_a, start)
        if offset < 0:
            return offsets
        if data_b[offset:offset + len(pattern_b)] == pattern_b:
            offsets.append(offset)
        start = offset + 1


def candidate_modes(rect):
    x, y, width, height = rect
    return {"XYWH": {"X": x, "Y": y, "W": width, "H": height},
            "RECT": {"X": x, "Y": y, "Right": x + width, "Bottom": y + height}}


def scan_values(data_a: bytes, data_b: bytes, rect_a, rect_b, format_id: int):
    modes_a, modes_b = candidate_modes(rect_a), candidate_modes(rect_b)
    layouts = []
    complete_match = False
    for mode, fields_a in modes_a.items():
        for dtype, (encoding, size) in TYPES.items():
            fields = {}
            all_changed = True
            print(f"\n  模式={mode}, 类型={dtype} ({encoding})")
            for field, val_a in fields_a.items():
                val_b = modes_b[mode][field]
                matches = same_offset_matches(data_a, data_b, val_a, val_b, encoding)
                fields[field] = matches
                all_changed = all_changed and val_a != val_b
                try:
                    struct.pack(encoding, val_a)
                    struct.pack(encoding, val_b)
                except struct.error:
                    print(f"    {field}: {val_a} -> {val_b} 超出 {dtype} 范围，跳过。")
                    continue
                if not matches:
                    print(f"    {field}: {val_a} -> {val_b}，无同偏移命中。")
                for offset in matches:
                    note = "（值未变化，不能据此定位）" if val_a == val_b else ""
                    print(f"    格式ID={format_id}, {dtype}, {field}, "
                          f"offset=0x{offset:04X} ({offset}), {val_a} -> {val_b}{note}")
            complete_match = complete_match or (all_changed and all(fields.values()))
            if all_changed and all(len(offsets) == 1 for offsets in fields.values()):
                offsets = {field: matches[0] for field, matches in fields.items()}
                ordered = sorted(offsets.values())
                if any(right < left + size for left, right in zip(ordered, ordered[1:])):
                    print("    字段字节范围相互重叠，不推荐该布局。")
                    continue
                if len(data_a) != len(data_b):
                    print("    文件长度不同，不推荐将候选偏移直接用于二进制写入。")
                    continue
                layouts.append({
                    "mode": mode, "data_type": dtype, "struct_format": encoding,
                    "byte_order": "little", "fields": offsets,
                })
    return layouts, complete_match


def changed_blocks(data_a: bytes, data_b: bytes):
    """Yield maximal changed intervals [start, end), including added tails."""
    start = None
    for offset in range(max(len(data_a), len(data_b))):
        different = (offset >= len(data_a) or offset >= len(data_b)
                     or data_a[offset] != data_b[offset])
        if different and start is None:
            start = offset
        elif not different and start is not None:
            yield start, offset
            start = None
    if start is not None:
        yield start, max(len(data_a), len(data_b))


def integer_view(data: bytes, base: int) -> str:
    if not data:
        return "<缺失>"
    parts = []
    # Decode complete chunks starting at the changed block, without padding or
    # assuming these chunks are actual coordinate fields.
    for size in (1, 2, 4):
        values = []
        for offset in range(0, len(data) - size + 1, size):
            chunk = data[offset:offset + size]
            signed = int.from_bytes(chunk, "little", signed=True)
            unsigned = int.from_bytes(chunk, "little", signed=False)
            values.append(f"0x{base + offset:04X}:{signed}/{unsigned}")
        if values:
            parts.append(f"int{size * 8}/uint{size * 8}=[{', '.join(values)}]")
    return "; ".join(parts)


def print_diff(data_a: bytes, data_b: bytes):
    print("\n全量字节差异（区间使用 [起点, 终点)，未作缩放假设）：")
    count = 0
    for start, end in changed_blocks(data_a, data_b):
        count += 1
        chunk_a, chunk_b = data_a[start:end], data_b[start:end]
        print(f"  [{count}] [0x{start:04X}, 0x{end:04X}) / [{start}, {end}), 长度={end - start}")
        print(f"    A hex: {chunk_a.hex(' ') if chunk_a else '<缺失>'}")
        print(f"    B hex: {chunk_b.hex(' ') if chunk_b else '<缺失>'}")
        print(f"    A LE: {integer_view(chunk_a, start)}")
        print(f"    B LE: {integer_view(chunk_b, start)}")
    if not count:
        print("  无变化字节。")
    print("  整数按变化块起点分组解析，仅供排查；相邻未变化字节未纳入，不能直接视作完整字段值。")


def probe(prefix_a: str, prefix_b: str, rect_a, rect_b):
    formats_a, formats_b = load_formats(prefix_a), load_formats(prefix_b)
    common = sorted(formats_a.keys() & formats_b.keys())
    if not common:
        raise ValueError("两个样本没有共有自定义格式 ID；请在同一 Windows 会话重新采集。")
    for label, ids in (("仅 A", formats_a.keys() - formats_b.keys()), ("仅 B", formats_b.keys() - formats_a.keys())):
        if ids:
            print(f"{label} 存在的格式 ID（跳过）：{sorted(ids)}")
    recommendations = []
    for format_id in common:
        entry_a, entry_b = formats_a[format_id], formats_b[format_id]
        data_a, data_b = entry_a["path"].read_bytes(), entry_b["path"].read_bytes()
        print(f"\n=== 格式 ID {format_id} (0x{format_id:04X}) ===")
        print(f"A: {entry_a['path'].name}, 总字节长度={len(data_a)}")
        print(f"B: {entry_b['path'].name}, 总字节长度={len(data_b)}")
        print(f"长度一致：{len(data_a) == len(data_b)}")
        if entry_a["name"] != entry_b["name"]:
            print(f"格式名不一致：{entry_a['name']!r} / {entry_b['name']!r}，仍报告差异，但不推荐布局。")
        layouts, complete = scan_values(data_a, data_b, rect_a, rect_b, format_id)
        if not complete or not layouts or len(data_a) != len(data_b):
            print_diff(data_a, data_b)
        else:
            print("\n标准模式已有完整候选。仍须用第三组坐标尺寸样本验证。")
        if entry_a["name"] == entry_b["name"]:
            for layout in layouts:
                recommendations.append({"format_id": format_id, "format_name": entry_a["name"],
                                        "byte_length": len(data_a), **layout})
    if recommendations:
        print("\n推荐的 templates/bit_switch_layout_offsets.json 结构（仅打印，不写文件）：")
        print("两个样本只能给出候选，尤其 int16 可能命中 int32 的低半部分。")
        if len(recommendations) > 1:
            print("存在多个完整候选，尚未唯一锁定；请用第三组样本或大于 32767 的可用测试值消除歧义。")
        config = {"version": 1, "status": "candidate_requires_verification",
                  "samples": {"A": prefix_a, "B": prefix_b}, "candidates": recommendations}
        print(json.dumps(config, ensure_ascii=False, indent=2))
        print("fields 中偏移为十进制字节偏移；RECT 模式写入 Right=X+Width、Bottom=Y+Height。")
    else:
        print("\n尚未锁定四字段的唯一、非重叠偏移，不生成推荐配置。请让两样本四字段均变化，并尽量使用互不相同的数值。")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="威纶通剪贴板二进制同偏移数值搜索及全量差异探测。")
    parser.add_argument("sample_a", type=template_name, help="样本 A 前缀，例如 bit_a")
    parser.add_argument("sample_b", type=template_name, help="样本 B 前缀，例如 bit_b")
    parser.add_argument("--rectA", required=True, type=parse_rect, help="样本 A 的 x,y,w,h")
    parser.add_argument("--rectB", required=True, type=parse_rect, help="样本 B 的 x,y,w,h")
    args = parser.parse_args(argv)
    try:
        probe(args.sample_a, args.sample_b, args.rectA, args.rectB)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"探测失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
