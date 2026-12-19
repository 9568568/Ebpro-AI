"""Write one offline two-state PNG library in EBPro FLBX v1 format."""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import struct

from core.ebpro_assets import pair_id, read_png


# Observed FLBX marker, library version 1, and one picture group.
_FILE_HEADER = struct.pack("<HH4sHI", 3, 4, b"flbx", 1, 1)
# Version 1 PNG frame, with the same three options used in EBPro's stock libraries.
_PNG_FRAME = struct.pack("<HH3sIII", 1, 3, b"PNG", 2, 0, 0x00FFFFFF)


def write_two_state_flbx(output: Path, name: str, off: Path, on: Path) -> Path:
    """Create a new library, with state 0 first and state 1 second."""
    if output.suffix.casefold() != ".flbx":
        raise ValueError("输出文件扩展名必须为 .flbx。")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
        raise ValueError("素材名称限 1–64 个英文字母、数字、下划线或短横线。")

    off_png = read_png(off.parent, off.name)
    on_png = read_png(on.parent, on.name)
    # Use the production importer's matching-dimensions rule.
    pair_id(off_png, on_png)
    name_bytes = name.encode("ascii")
    group = struct.pack("<HH", 1, len(name_bytes)) + name_bytes + struct.pack("<I", 2)
    with output.open("xb") as stream:
        stream.write(_FILE_HEADER)
        stream.write(group)
        for frame in (off_png, on_png):
            stream.write(_PNG_FRAME)
            stream.write(struct.pack("<I", len(frame.data)))
            stream.write(frame.data)
    return output.resolve()


def main():
    parser = argparse.ArgumentParser(description="离线生成 EBPro 两态 PNG 图片库。")
    parser.add_argument("off", type=Path, help="状态 0（灭灯）PNG")
    parser.add_argument("on", type=Path, help="状态 1（亮灯）PNG")
    parser.add_argument("output", type=Path, help="要新建的 .flbx 文件")
    parser.add_argument("--name", default="AI_Bit_Lamp", help="库内的素材名称")
    args = parser.parse_args()
    try:
        path = write_two_state_flbx(args.output, args.name, args.off, args.on)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"生成失败：{exc}\n")
    print(path)


if __name__ == "__main__":
    main()
