"""Verify release binaries before they enter the portable package."""

from pathlib import Path
import sys

import pefile


def check_components(folder: Path) -> None:
    for is_library, filename in ((True, "ebpro_bridge_v3.dll"), (False, "ebpro_attach.exe")):
        with pefile.PE(str(folder / filename)) as image:
            if image.FILE_HEADER.Machine != 0x014C or bool(image.is_dll()) != is_library:
                raise ValueError("编辑器支持组件需要使用 x86 Release 配置。")
            dependencies = {
                entry.dll.lower() for table in ("DIRECTORY_ENTRY_IMPORT", "DIRECTORY_ENTRY_DELAY_IMPORT")
                for entry in getattr(image, table, ())
            }
            if any(name.startswith((b"api-ms-win-crt-", b"ucrtbase", b"vcruntime", b"msvcp", b"msvcr"))
                   for name in dependencies):
                raise ValueError("编辑器支持组件需要使用静态运行库。")
            if is_library:
                exports = getattr(image, "DIRECTORY_ENTRY_EXPORT", None)
                if not exports or not any((symbol.name or b"").lstrip(b"_") == b"MaiiWriteSafetyRevision"
                                          for symbol in exports.symbols):
                    raise ValueError("编辑器支持组件尚未包含新版写入保护，请重新构建。")


if __name__ == "__main__":
    try:
        check_components(Path(sys.argv[1]))
    except (OSError, ValueError, pefile.PEFormatError) as exc:
        print(exc)
        sys.exit(1)
