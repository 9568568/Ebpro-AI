"""Verify that imported picture references stay bound to their project."""
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PySide6.QtGui import QColor, QImage

from core.ebpro_executor import EBProExecutor
from core.ebpro_assets import NativePicture
from core import ebpro_native_bridge as bridge
from core.ebpro_project_assets import EmbeddedLampAsset


class BitLampAssetTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.runner = EBProExecutor(base_x=0, base_y=0)
        self.runner.asset_inbox = Path(temp.name)
        self.window = SimpleNamespace(Name="EasyBuilder Pro : Project1 - [10 - WINDOW_010]",
                                      ProcessId=1, NativeWindowHandle=100)
        self.reference = bytes.fromhex("1255b958b930967652ad816ff67c558f")
        self.picture = NativePicture(self.reference, bytes(0x18), bytes(0xCE - 0x28))
        self.native = patch.dict("sys.modules", {
            "uiautomation": SimpleNamespace(UIAutomationInitializerInThread=nullcontext),
        })
        self.native.start()
        self.addCleanup(self.native.stop)

    def png(self, name, color, width=16, height=16):
        image = QImage(width, height, QImage.Format.Format_RGBA8888)
        image.fill(QColor(color))
        self.assertTrue(image.save(str(self.runner.asset_inbox / name)))

    def test_import_deduplicates_then_only_resolves_in_same_project(self):
        self.png("off.png", "gray")
        self.png("on.png", "green")
        with (patch.object(self.runner, "_main_window", return_value=self.window),
              patch("core.ebpro_native_bridge.is_native_bridge_available", return_value=False),
              patch("core.ebpro_picture_import.import_picture_pair", return_value=self.picture) as native):
            output = self.runner.import_bit_lamp_asset("off.png", "on.png")
            self.assertEqual(output["states"], 2)
            self.assertEqual(self.runner.import_bit_lamp_asset("off.png", "on.png"), output)
            native.assert_called_once()
            widget = {"blob_properties": {"image_asset_id": output["asset_id"]}}
            self.assertEqual(self.runner._native_picture(widget), self.picture)
            self.window.Name = "EasyBuilder Pro : Project1 - [11 - WINDOW_011]"
            self.assertEqual(self.runner._native_picture(widget), self.picture)
            self.window.Name = "EasyBuilder Pro : Project2 - [10 - WINDOW_010]"
            with self.assertRaisesRegex(ValueError, "另一个"):
                self.runner._native_picture(widget)

    def test_reject_mismatched_dimensions_before_native_import(self):
        self.png("off.png", "gray", 16, 16)
        self.png("on.png", "green", 17, 16)
        with patch("core.ebpro_picture_import.import_picture_pair") as native:
            with self.assertRaisesRegex(ValueError, "同宽同高"):
                self.runner.import_bit_lamp_asset("off.png", "on.png")
            native.assert_not_called()

    def test_421_imports_single_and_batch_through_the_editor_picture_manager(self):
        for name, color in (("off.png", "gray"), ("on.png", "green"), ("alt.png", "red")):
            self.png(name, color)
        editor = self.runner.asset_inbox / "EasyBuilder Pro.exe"
        editor.write_bytes(b"different editor build")
        self.window.Name = "EasyBuilder Pro V6.10.02.421 : Project1 - [10 - WINDOW_010]"
        alt = {"off_png": "off.png", "on_png": "alt.png"}

        def import_batch(_runner, _auto, _window, items, **_):
            [(paths, size)] = items
            self.assertEqual(size, (16, 16))
            self.assertEqual(paths[1].read_bytes(), (self.runner.asset_inbox / "alt.png").read_bytes())
            return [self.picture]

        with (patch.dict("os.environ", {"WEINTEK_EBPRO_EXE": ""}),
              patch.object(self.runner, "_main_window", return_value=self.window),
              patch.object(bridge, "is_native_bridge_available", return_value=True),
              patch.object(bridge, "running_editor_path", return_value=editor),
              patch.object(bridge, "import_picture_pair_native") as fast,
              patch("core.ebpro_picture_import.import_picture_pair", return_value=self.picture) as single,
              patch("core.ebpro_picture_import.import_picture_pairs_batch", side_effect=import_batch) as batch):
            first = self.runner.import_bit_lamp_asset("off.png", "on.png")
            results = self.runner.import_picture_assets_batch(
                [{"off_png": "off.png", "on_png": "on.png"}, alt, alt])
        fast.assert_not_called()
        single.assert_called_once()
        batch.assert_called_once()
        self.assertEqual(results, [first, results[1], results[1]])
        self.assertNotEqual(first["asset_id"], results[1]["asset_id"])

    def test_unavailable_picture_command_reuses_only_unfinished_pairs_in_fallback(self):
        for name, color in (("off.png", "gray"), ("on.png", "green"),
                            ("alt.png", "red"), ("other.png", "blue")):
            self.png(name, color)
        pairs = [{"off_png": "off.png", "on_png": name} for name in ("on.png", "alt.png", "other.png")]

        def import_remaining(_runner, _auto, _window, items, **_):
            self.assertEqual([paths[1].read_bytes() for paths, _ in items],
                             [(self.runner.asset_inbox / name).read_bytes() for name in ("alt.png", "other.png")])
            return [self.picture] * 2

        with (patch.object(self.runner, "_main_window", return_value=self.window),
              patch.object(bridge, "can_use_native_bridge", return_value=True),
              patch.object(bridge, "import_picture_pair_native", side_effect=[
                  self.picture, bridge.NativeOperationUnavailable("不可用")]) as fast,
              patch("core.ebpro_picture_import.import_picture_pairs_batch", side_effect=import_remaining) as batch,
              patch("core.ebpro_picture_import.import_picture_pair", return_value=self.picture) as single):
            results = self.runner.import_picture_assets_batch(pairs)
            self.assertEqual(self.runner.import_picture_assets_batch(pairs), results)
            self.assertEqual(fast.call_count, 2)
            fast.side_effect = bridge.NativeOperationUnavailable("不可用")
            self.runner.import_bit_lamp_asset("other.png", "on.png")
        batch.assert_called_once()
        single.assert_called_once()
        self.assertEqual(len({result["asset_id"] for result in results}), 3)

    def test_old_revision_imports_batch_in_editor_before_any_write(self):
        for name, color in (("off.png", "gray"), ("on.png", "green")):
            self.png(name, color)
        pong = (0, 10, 0, bytes(16), bytes(16), bytes(16), "", b"")
        with (patch.object(self.runner, "_main_window", return_value=self.window),
              patch.object(bridge, "can_use_native_bridge", return_value=True),
              patch.object(bridge, "_online_editor_path"), patch.object(bridge, "_verify_editor_build"),
              patch.object(bridge, "is_native_bridge_available", return_value=True),
              patch.object(bridge, "_pipe_call", return_value=pong) as request,
              patch("core.ebpro_picture_import.import_picture_pairs_batch", return_value=[self.picture]) as batch):
            items = self.runner.import_picture_assets_batch([{"off_png": "off.png", "on_png": "on.png"}])
        self.assertTrue(items[0]["asset_id"])
        self.assertEqual(request.call_count, 1)
        self.assertEqual(request.call_args.args[1], bridge.CMD_PING)
        batch.assert_called_once()

    def test_offline_asset_requires_its_generated_project(self):
        self.png("off.png", "gray")
        self.png("on.png", "green")
        self.runner.project_inbox = self.runner.asset_inbox
        source = self.runner.project_inbox / "source.emtp"
        source.touch()

        def embed(source, output, editor, off, on, token):
            output.touch()
            return EmbeddedLampAsset(token, output, self.picture, off.width, off.height)

        with patch("core.ebpro_executor.embed_lamp_asset", side_effect=embed) as offline:
            output = self.runner.import_bit_lamp_asset("off.png", "on.png", project_file=source.name)
            offline.assert_called_once()
        widget = {"blob_properties": {"image_asset_id": output["asset_id"]}}
        with patch.object(self.runner, "_main_window", return_value=self.window):
            with self.assertRaisesRegex(ValueError, "工程副本"):
                self.runner._native_picture(widget)
            self.window.Name = f"EasyBuilder Pro : {Path(output['project_file']).name} - [10 - WINDOW_010]"
            self.assertEqual(self.runner._native_picture(widget), self.picture)

    def test_asset_is_written_through_the_production_blob_encoder(self):
        root = Path(__file__).resolve().parents[1] / "templates"
        base = (root / "bit_lamp_50300.bin").read_bytes()
        widget = {"type": "bit_lamp", "x": 0, "y": 0, "width": 110, "height": 60,
                  "label": "灯亮", "blob_properties": {"image_asset_id": "registered"}}
        with (patch("core.ebpro_executor.load_template_payloads", return_value=[(50280, base)]),
              patch("core.ebpro_executor.windows_clipboard",
                    return_value=SimpleNamespace(RegisterClipboardFormat=lambda name: 50280)),
              patch.object(self.runner, "_native_picture", return_value=self.picture)):
            [(_, data)] = self.runner._prepare_payloads(self.runner._validate_widget(widget))
        self.assertEqual(len(data), len(base) + 156 + 4)
        self.assertEqual(data[0x224 + 156 + 4:0x234 + 156 + 4], self.reference)


if __name__ == "__main__":
    unittest.main()
