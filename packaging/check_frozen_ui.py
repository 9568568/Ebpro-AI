"""Check the actual UI executable, independently of the build machine's import path."""
import sys


def check_frozen_ui(executable):
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(executable)).open_embedded_archive("PYZ.pyz")
    required = {"core.editor_transport_check", "core.ebpro_executor", "win32timezone"}
    missing = required.difference(archive.toc)
    if missing:
        raise ValueError("MaiiStudioUI.exe 内嵌模块缺失：" + ", ".join(sorted(missing)))


if __name__ == "__main__":
    try:
        check_frozen_ui(sys.argv[1])
    except ValueError as exc:
        sys.exit(str(exc))
