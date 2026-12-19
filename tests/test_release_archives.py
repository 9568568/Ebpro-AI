import json
from pathlib import Path, PureWindowsPath
import runpy
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile



class ReleaseArchiveTests(unittest.TestCase):
    def test_frozen_ui_requires_dynamic_timezone_in_its_own_pyz(self):
        script = Path(__file__).resolve().parents[1] / "packaging" / "check_frozen_ui.py"
        check = runpy.run_path(str(script))["check_frozen_ui"]
        readers = Mock()
        archive = readers.CArchiveReader.return_value
        embedded = archive.open_embedded_archive.return_value
        embedded.toc = dict.fromkeys(["core.editor_transport_check", "core.ebpro_executor"])
        with patch.dict("sys.modules", {"PyInstaller.archive.readers": readers}):
            with self.assertRaisesRegex(ValueError, "win32timezone"):
                check("MaiiStudioUI.exe")
            archive.open_embedded_archive.assert_called_once_with("PYZ.pyz")
            embedded.toc["win32timezone"] = 1
            check("MaiiStudioUI.exe")

    def test_utf8_quickstart_covers_enterprise_startup_and_customer_workflows(self):
        from core.public_messages import public_text
        root = Path(__file__).resolve().parents[1] / "packaging" / "deepseek-folder"
        guide = (root / "快速上手与常见问题.md").read_text(encoding="utf-8")
        self.assertEqual(public_text(guide), guide)
        for term in ("MCP\\本机配置", "plan_hmi_change", "apply_hmi_change", "save_clipboard_to_library",
                     "place_library_item", "timeout_seconds", "Failed to import encodings module",
                     "App\\MaiiStudioUI.exe", "App\\MaiiStudioMCP.exe", "受信任进程"):
            self.assertIn(term, guide)
        self.assertTrue((root / "先看这里.txt").is_file())

    def test_complete_archive_keeps_application_and_empty_workspace(self):
        script = Path(__file__).resolve().parents[1] / "packaging" / "build_release_archives.py"
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder)
            package = destination / "Maii-HMI-Studio"
            app = package / "App/MaiiStudioUI.exe"
            app.parent.mkdir(parents=True)
            app.write_bytes(b"portable-app")
            (package / "Workspace/inputs").mkdir(parents=True)
            archive = runpy.run_path(str(script))["build_archive"](package, destination)
            self.assertEqual(list(destination.glob("*.zip")), [archive])
            with ZipFile(archive) as full:
                self.assertEqual(full.read(f"{package.name}/App/MaiiStudioUI.exe"), b"portable-app")
                self.assertIn(f"{package.name}/Workspace/inputs/", full.namelist())

    def test_final_archive_check_detects_local_examples_and_encoded_paths(self):
        script = Path(__file__).resolve().parents[1] / "packaging" / "build_release_archives.py"
        check = runpy.run_path(str(script))["check_portable_archive"]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "portable.zip"
            cases = (
                ("Maii/MCP/本机配置/mcp-servers.json", b"{}"),
                ("MCP/本机配置/", b""),
                ("Maii/.local/api_key.txt", b"example"),
                ("Maii/App/debug.pdb", b"example"),
                ("Maii/settings.pem", b"example"),
                ("Maii/Workspace/inputs/Bench.emtp", b"example"),
                ("settings.json", json.dumps({"command": str(PureWindowsPath('X:/', 'Users', 'Example', 'App'))}).encode()),
                ("Maii/settings.json", json.dumps({"command": str(PureWindowsPath("X:/", "CoDeX", "somewhere"))}).encode()),
                ("guide.txt", "/".join(("X:", "codex", "build")).encode("utf-16-be")),
                ("config.toml", b"X" * (1024 * 1024 - 4) + str(PureWindowsPath("X:/", "codex", "App")).encode()),
            )
            for name, data in cases:
                with self.subTest(name=name):
                    with ZipFile(path, "w") as out:
                        out.writestr(name, data)
                    with self.assertRaisesRegex(ValueError, "本机配置|开发路径"):
                        check(path)

    def test_runtime_trust_store_may_contain_certificates_only(self):
        script = Path(__file__).resolve().parents[1] / "packaging" / "build_release_archives.py"
        check = runpy.run_path(str(script))["check_portable_archive"]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "portable.zip"
            ca = "Maii/App/_internal/certifi/cacert.pem"
            with ZipFile(path, "w") as archive:
                archive.writestr(ca, b"-----BEGIN CERTIFICATE-----\nexample\n-----END CERTIFICATE-----")
            check(path)
            with ZipFile(path, "w") as archive:
                archive.writestr(ca, b"-----BEGIN RSA " + b"PRIVATE KEY-----\nexample")
            with self.assertRaisesRegex(ValueError, "密钥"):
                check(path)
