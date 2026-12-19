"""Exercise the offline project writer without an installed editor or desktop."""

import hashlib
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtGui import QColor, QImage

from core.ebpro_assets import read_png
from core import ebpro_project_assets as codec


class OfflineProjectAssetTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.key = bytes(range(16))
        self.off = self.png("off.png", "purple")
        self.on = self.png("on.png", "orange")
        self.source = self.root / "source.emtp"
        self.output = self.root / "copy.emtp"
        self.existing_frame = bytes(range(1, 17))
        self.existing_group = bytes(range(17, 33))
        png = self.png("existing.png", "green").data
        prefix = bytes(codec._FRAME_COUNT_OFFSET - len(codec._IMAGE_TABLE_PREFIX))
        self.original = (
            prefix + codec._IMAGE_TABLE_PREFIX + struct.pack("<I", 1)
            + b"\xff" + self.existing_frame + struct.pack("<I", len(png)) + png
            + codec._GROUP_TABLE_PREFIX + struct.pack("<I", 1) + codec._GROUP_CLASS
            + struct.pack("<HHI", 0x401, 0, 1) + codec._BITMAP_CLASS
            + codec._FRAME_PREFIX[:4] + self.existing_frame + codec._PNG_OPTIONS + self.existing_group
            + b"\0\0\x03\0" + codec._FOOTER
        )
        self.source.write_bytes(codec._pack_project(self.original, self.key))
        editor = patch.object(codec, "_codec_key", return_value=self.key)
        editor.start()
        self.addCleanup(editor.stop)

    def png(self, name, color):
        image = QImage(12, 12, QImage.Format.Format_RGBA8888)
        image.fill(QColor(color))
        self.assertTrue(image.save(str(self.root / name)))
        return read_png(self.root, name)

    def import_pair(self):
        return codec.embed_lamp_asset(self.source, self.output, self.root / "editor.exe",
                                      self.off, self.on, "bitlamp_test")

    def test_output_keeps_original_records_and_resolves_clipboard_picture(self):
        source_hash = hashlib.sha256(self.source.read_bytes()).digest()
        asset = self.import_pair()
        data = codec._unpack_project(self.output.read_bytes(), self.key)
        tables = codec._tables(data)
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).digest(), source_hash)
        self.assertEqual(tables.groups[self.existing_group], (self.existing_frame,))
        self.assertEqual(len(tables.groups), 2)
        frame_ids = tables.groups[asset.picture.reference]
        self.assertEqual([tables.images[ref] for ref in frame_ids], [self.off.data, self.on.data])
        self.assertEqual(len(asset.picture.picture_block), 166)
        self.assertTrue(asset.picture.picture_block.endswith(asset.picture.reference))
        self.assertEqual(len(tables.images), 3)

    def test_cli_legacy_offline_import_creates_readable_project_copy(self):
        from urllib.parse import urlsplit
        from fastapi.testclient import TestClient
        from core.ebpro_executor import EBProExecutor
        from mcp_cli import invoke_tool
        from server.api_mcp_server import create_app

        executor = EBProExecutor()
        executor.asset_inbox = executor.project_inbox = self.root
        client = TestClient(create_app(executor, "offline-test-key"))
        def send(method, url, key, body, timeout):
            response = client.request(method, urlsplit(url).path, headers={"X-API-Key": key}, json=body)
            response.raise_for_status()
            return response.json()
        original = self.source.read_bytes()
        with (patch("mcp_cli._http_json", side_effect=send), patch("mcp_cli._ensure_service_endpoint"),
              patch("mcp_cli._resolve_api_key", return_value="offline-test-key")):
            result = invoke_tool("import_bit_lamp_asset", dict(off_png="off.png", on_png="on.png",
                                                               project_file=self.source.name))
        self.assertEqual(self.source.read_bytes(), original)
        tables = codec._tables(codec._unpack_project(Path(result["project_file"]).read_bytes(), self.key))
        asset = executor._embedded_assets[result["asset_id"]]
        frames = tables.groups[asset.picture.reference]
        self.assertEqual([tables.images[f] for f in frames], [self.off.data, self.on.data])

    def test_refuses_existing_destination_and_invalid_envelope(self):
        self.output.write_bytes(b"existing output")
        with self.assertRaises(FileExistsError):
            self.import_pair()
        self.assertEqual(self.output.read_bytes(), b"existing output")
        self.output = self.root / "new.emtp"
        self.source.write_bytes(b"unrecognized source")
        with self.assertRaisesRegex(ValueError, "封装"):
            self.import_pair()
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
