"""Interactively capture two rectangles and discover repeated int32 field groups."""
from __future__ import annotations

import argparse
import hashlib
import re
import struct
import sys

if __package__:
    from .clipboard_sniffer import TEMPLATE_DIR, capture_custom_formats
    from .template_schema import validate_schema, write_json_atomic
else:
    from clipboard_sniffer import TEMPLATE_DIR, capture_custom_formats
    from template_schema import validate_schema, write_json_atomic

RECT_A = (100, 120, 140, 60)
RECT_B = (260, 310, 210, 95)


def english_name(value):
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", value):
        raise argparse.ArgumentTypeError("控件英文名只能包含英文字母、数字、下划线，且以字母开头。")
    return value


def matching_groups(a: bytes, b: bytes, rect_a=RECT_A, rect_b=RECT_B):
    """Scan every byte, including unaligned offsets, for paired full groups."""
    rect_groups, anchors = [], []
    if len(a) != len(b):
        return rect_groups, anchors
    def pattern(rect):
        x, y, width, height = rect
        return struct.pack("<4i", x, y, x + width - 1, y + height - 1)

    pattern_a, pattern_b = pattern(rect_a), pattern(rect_b)
    occupied = set()
    for offset in range(max(0, len(a) - 15)):
        if a[offset:offset + 16] == pattern_a and b[offset:offset + 16] == pattern_b:
            rect_groups.append(dict(zip(("left", "top", "right", "bottom"), range(offset, offset + 16, 4))))
            occupied.update(range(offset, offset + 16))
    xy_a, xy_b = pattern_a[:8], pattern_b[:8]
    for offset in range(max(0, len(a) - 7)):
        if a[offset:offset + 8] == xy_a and b[offset:offset + 8] == xy_b:
            if not occupied.intersection(range(offset, offset + 8)):
                anchors.append({"x": offset, "y": offset + 4})
                occupied.update(range(offset, offset + 8))
    return rect_groups, anchors


def build_schema(name, display_name, sample_a, sample_b, *, rect_a=RECT_A, rect_b=RECT_B):
    by_name_a = {format_name: (format_id, raw) for format_id, format_name, raw in sample_a}
    if len(by_name_a) != len(sample_a) or len({name for _, name, _ in sample_b}) != len(sample_b):
        raise ValueError("剪贴板快照包含重复格式名，无法跨格式匹配。")
    entries = []
    for format_id, format_name, b in sample_b:
        a_entry = by_name_a.get(format_name)
        a = a_entry[1] if a_entry else None
        rects, anchors = matching_groups(a, b, rect_a, rect_b) if a is not None else ([], [])
        status = ("missing_in_a" if a is None else "length_mismatch" if len(a) != len(b)
                  else "matched" if rects or anchors else "no_match")
        entries.append({"id": format_id, "name": format_name, "byte_length": len(b),
                        "sha256": hashlib.sha256(b).hexdigest(),
                        "sample_a_sha256": hashlib.sha256(a).hexdigest() if a is not None else None,
                        "status": status, "rect_groups": rects, "anchor_groups": anchors})
    schema = {"version": 1, "template": name, "display_name": display_name,
              "encoding": "<i", "rect_mode": "inclusive",
              "ready": any(entry["rect_groups"] for entry in entries),
              "verification": "two_sample_matched",
              "samples": {"A": list(rect_a), "B": list(rect_b)}, "formats": entries}
    if schema["ready"]:
        validate_schema(schema, name)
    return schema


def save_profile(name, display_name, sample_a, sample_b, *, rect_a=RECT_A, rect_b=RECT_B):
    schema = build_schema(name, display_name, sample_a, sample_b, rect_a=rect_a, rect_b=rect_b)
    TEMPLATE_DIR.mkdir(parents=True, exist_ok=True)
    formats = []
    # Persist both snapshots for future third-sample comparison. Only B is the
    # active template; the private sample directory is not advertised by the UI.
    evidence = TEMPLATE_DIR / ".profiling"
    evidence.mkdir(exist_ok=True)
    for format_id, format_name, data in sample_a:
        (evidence / f"{name}_a_{format_id}.bin").write_bytes(data)
    for format_id, format_name, data in sample_b:
        filename = f"{name}_{format_id}.bin"
        path = TEMPLATE_DIR / filename
        temporary = path.with_suffix(".bin.tmp")
        temporary.write_bytes(data)
        temporary.replace(path)
        formats.append({"id": format_id, "name": format_name, "file": filename})
    # Publish schema then metadata. Content fingerprints reject mixed versions
    # if another process tries to generate while recording is in progress.
    write_json_atomic(TEMPLATE_DIR / f"{name}_schema.json", schema)
    write_json_atomic(TEMPLATE_DIR / f"{name}_meta.json", {
        "version": 1, "template": name, "display_name": display_name, "formats": formats,
    })
    return schema


def print_schema(schema):
    for entry in schema["formats"]:
        print(f"\n格式 {entry['id']} / {entry['name']!r}：{entry['byte_length']} 字节，{entry['status']}")
        for index, group in enumerate(entry["rect_groups"], 1):
            print(f"  矩形组 {index}: " + ", ".join(f"{key}=0x{offset:04X} ({offset})" for key, offset in group.items()))
        for index, group in enumerate(entry["anchor_groups"], 1):
            print(f"  锚点组 {index}: " + ", ".join(f"{key}=0x{offset:04X} ({offset})" for key, offset in group.items()))
    print(f"\n已保存 {schema['template']}_meta.json、.bin 及 _schema.json。")
    print("schema 已启用；请用第三组位置尺寸实机验证。" if schema["ready"] else
          "未找到完整闭区间矩形组，schema 标记 ready=false，执行器不会使用该模板。")


def main(argv=None):
    parser = argparse.ArgumentParser(description="两次 Ctrl+C 一键标定控件坐标偏移。")
    parser.add_argument("type", type=english_name, help="控件英文名，例如 bit_switch")
    parser.add_argument("display_name", help="中文显示名，例如 位状态设置")
    args = parser.parse_args(argv)
    try:
        print("录制期间请暂停桌面应用的生成任务；再次录制同名模板会更新其文件。", flush=True)
        input(f"第 1 步：将 {args.display_name} 设为 X=100, Y=120, 宽=140, 高=60，按 Ctrl+C 后在此按回车：")
        a = capture_custom_formats()
        print(f"样本 A 已读取，共 {len(a)} 个自定义格式。", flush=True)
        input("第 2 步：将同一控件改为 X=260, Y=310, 宽=210, 高=95，按 Ctrl+C 后在此按回车：")
        b = capture_custom_formats()
        schema = save_profile(args.type, args.display_name, a, b)
        print_schema(schema)
        return 0 if schema["ready"] else 2
    except (KeyboardInterrupt, EOFError):
        print("\n录制已取消。", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"标定失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
