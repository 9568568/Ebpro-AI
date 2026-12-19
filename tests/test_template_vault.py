from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from core import clipboard_sniffer, clipboard_translation, ebpro_executor, runtime_paths, template_schema
from core.event_alarms import build_event_alarms_xlsx
from core.template_vault import (list_template_files, pack_templates_vault, read_template_bytes,
                                 read_template_text, vault_available)


SOURCE = Path(__file__).resolve().parents[1] / "templates"


class VaultTests(unittest.TestCase):
    def test_packaged_resources_without_plaintext_directory(self):
        expected = list_template_files(root=SOURCE)
        with TemporaryDirectory() as directory, ExitStack() as stack:
            bundle = Path(directory)
            root = bundle / "templates"
            archive = bundle / "templates.vault"
            result = pack_templates_vault(SOURCE, archive)
            self.assertEqual(result["file_count"], len(expected))
            self.assertNotIn(b"bit_switch_meta.json", archive.read_bytes())
            stack.enter_context(patch.object(runtime_paths, "_SOURCE_ROOT", bundle))
            for module in (clipboard_sniffer, template_schema, ebpro_executor):
                stack.enter_context(patch.object(module, "TEMPLATE_DIR", root))
            mock_clip = stack.enter_context(patch.object(clipboard_sniffer, "windows_clipboard"))
            mock_clip.return_value.RegisterClipboardFormat.return_value = 0xC001
            self.assertTrue(vault_available(root))
            self.assertEqual(list_template_files(), expected)
            self.assertFalse(any(".profiling" in name for name in expected))
            for name in expected:
                self.assertEqual(read_template_bytes(name), (SOURCE / name).read_bytes(), name)
            kinds = ebpro_executor.EBProExecutor.list_available_templates()
            self.assertEqual(len(kinds), 34)
            self.assertEqual(set(kinds), set(ebpro_executor.BLOB_ENCODERS))
            for kind in kinds:
                entry, = template_schema.load_template_schema(kind)["formats"]
                (fmt, raw), = clipboard_sniffer.load_template_payloads(kind)
                self.assertEqual(fmt, 0xC001)
                self.assertEqual(hashlib.sha256(raw).hexdigest(), entry["sha256"])
                self.assertEqual(len(raw), entry["byte_length"])
            variants = list_template_files("_schema.json", root=root / "variants")
            self.assertEqual(variants, ["moving_shape_three_schema.json", "multi_state_switch_three_schema.json"])
            clipboard_translation._models.cache_clear()
            self.addCleanup(clipboard_translation._models.cache_clear)
            models = clipboard_translation._models()
            self.assertEqual(len(models), len(clipboard_translation._KINDS) + 3)
            self.assertEqual([m["types"] for m in models if m["kind"] == "numeric"], [{0x1D}, {0x1E}])
            spec = "ebpro_event_alarms_workbook.json"
            self.assertEqual(json.loads(read_template_text(spec)), json.loads((SOURCE / spec).read_bytes()))
            self.assertEqual(hashlib.sha256(read_template_bytes("editor_paste_421s.bin", root)).hexdigest(),
                             "7c9fa136d4413fa6173637e883b6998d32e1d675f88cddff9dcbcf331820f4b8")
            self.assertTrue(build_event_alarms_xlsx([{"address": "LB-10", "trigger": "ON", "message": "温度高"}],
                                                   bundle / "报警.xlsx").is_file())
            self.assertFalse(root.exists())

    def test_invalid_tag_rejected_and_custom_root_stays_independent(self):
        with TemporaryDirectory() as directory:
            bundle = Path(directory)
            custom = bundle / "custom"
            custom.mkdir()
            (custom / "sample.json").write_bytes(b'{"value":1}')
            archive = bundle / "templates.vault"
            pack_templates_vault(custom, archive)
            first = archive.read_bytes()
            pack_templates_vault(custom, archive)
            second = archive.read_bytes()
            self.assertNotEqual(first, second)
            archive.write_bytes(second[:-1] + bytes([second[-1] ^ 1]))
            with patch.object(runtime_paths, "_SOURCE_ROOT", bundle):
                with self.assertRaisesRegex(ValueError, "校验失败"):
                    list_template_files()
                self.assertFalse(vault_available(custom))
                self.assertEqual(read_template_text("sample.json", custom), '{"value":1}')
                for path in ("../sample.json", str(Path.cwd() / "sample.bin"), "variants/../sample.bin", "x.json:alt"):
                    with self.subTest(path=path), self.assertRaises(ValueError):
                        read_template_bytes(path, custom)
