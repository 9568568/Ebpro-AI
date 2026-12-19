import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree
from zipfile import ZipFile
import numpy as np

from core import history_data_display_blob, trend_display_blob
from core.data_sampling import build_data_sampling_xlsx, validate_data_sampling
from core.editor_workbook import verify_workbook_append, workbook_rows, write_workbook
from core.template_schema import load_template_schema, patch_schema_format


class DataSamplingTests(unittest.TestCase):
    def test_folded_ribbon_expands_before_opening_either_list(self):
        from core import ebpro_table_import as editor
        from core.image_detector import Box
        for title in ("资料取样", "事件登录"):
            root, expand, expanded = Mock(), Mock(), Mock()
            root.MenuItemControl.side_effect = [expand, expanded]
            with (self.subTest(title=title), patch.object(editor.gui, "IsIconic", return_value=False),
                  patch.object(editor.gui, "IsWindowEnabled", return_value=True),
                  patch.object(editor.auto, "ControlFromHandle", return_value=root),
                  patch.object(editor, "_capture_client", return_value=np.zeros((185, 100, 3))),
                  patch.object(editor, "_ocr_blocks", return_value=[(Box(10, 60, 70, 25), title, .99)]),
                  patch.object(editor, "_post_click") as click,
                  patch.object(editor, "_dialog", return_value=42)):
                self.assertEqual(editor._open_manager(17, title), 42)
            expand.GetInvokePattern.return_value.Invoke.assert_called_once()
            self.assertEqual([c.kwargs["Name"] for c in root.MenuItemControl.call_args_list],
                             ["展开功能区", "最小化功能区"])
            click.assert_called_once()

    def test_append_against_actual_two_group_export_and_reject_edits(self):
        fixtures = Path(__file__).with_name("fixtures")
        single = fixtures / "ebpro_data_sampling_v1.xlsx"
        two = fixtures / "ebpro_data_sampling_two_groups.xlsx"
        result = verify_workbook_append("sampling", single, single, two)
        self.assertEqual(result, dict(indices=[2], previous_count=1, imported_count=1, total_count=2))
        self.assertEqual(verify_workbook_append("sampling", None, two, two)["indices"], [1, 2])
        with TemporaryDirectory() as directory:
            changed = Path(directory) / "回读.xlsx"
            for row, error in ((6, "原有"), (-1, "新增")):
                rows = workbook_rows(two)
                rows[row][-1] = "32-bit Unsigned"
                write_workbook(rows, changed)
                with self.subTest(row=row), self.assertRaisesRegex(RuntimeError, error):
                    verify_workbook_append("sampling", single, single, changed)
            changed.write_bytes(b"")
            with self.assertRaisesRegex(RuntimeError, "无法读取"):
                verify_workbook_append("sampling", single, single, changed)

    def test_workbook_matches_official_parts_cells_and_string_indices(self):
        group = dict(description="四路温度取样", address="LW-100", interval_seconds=1,
                     channels=[{"name": n, "format": f} for n, f in
                               zip(("预热温度", "恒温温度", "回温温度", "出口温度"),
                                   ("16-bit Signed", "16-bit Unsigned", "32-bit Signed", "32-bit Float"))])
        fixture = Path(__file__).with_name("fixtures") / "ebpro_data_sampling_v1.xlsx"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "样本.xlsx"
            self.assertEqual(build_data_sampling_xlsx([group], path), path)
            self.assertEqual(workbook_rows(path), workbook_rows(fixture))
            with ZipFile(path) as written, ZipFile(fixture) as original:
                self.assertEqual(set(written.namelist()), set(original.namelist()))
                for part in original.namelist():
                    with self.subTest(part=part):
                        def contents(archive):
                            xml = ElementTree.fromstring(archive.read(part))
                            return [(elem.tag, elem.attrib, elem.text or "") for elem in xml.iter()]
                        self.assertEqual(contents(written), contents(original))

    def test_multiple_groups_keep_names_and_validate_before_replacing_file(self):
        group = dict(description="测试", address="RW-10", interval_seconds=0.2,
                     channels=[{"name":"=控制 & <#>", "format":"32-bit Float"}])
        with TemporaryDirectory() as directory:
            path = Path(directory) / "取样.xlsx"
            more = dict(description="慢速", address="LW-100", interval_seconds=180,
                        channel_formats=["16-bit Signed"], sampling_index=2)
            build_data_sampling_xlsx([group, more], path)
            rows = workbook_rows(path)
            self.assertEqual([r[1] for r in rows if r and r[0] == "Data Sampling"], ["测试", "慢速"])
            self.assertIn(["", "", "=控制 & <#>", "32-bit Float"], rows)
            self.assertIn(["", "Sample Mode", "Time-based", "180000 ms"], rows)
            self.assertIn(["", "", "通道 1", "16-bit Signed"], rows)
            before = path.read_bytes()
            cases = [[], [group] * 257, [group, {}], [group, dict(more, sampling_index=1)],
                     [dict(group, channels=[{"name":"\n","format":"16-bit Signed"}])],
                     [dict(group, channels=[{}])], [dict(group, channel_formats=["16-bit Signed"])],
                     [dict(group, unknown=3)]]
            for bad in cases:
                with self.assertRaises(ValueError):
                    build_data_sampling_xlsx(bad, path)
                self.assertEqual(path.read_bytes(), before)

    def test_full_group_and_channel_capacity(self):
        group = {"description": "连续取样", "address": "LW-1", "interval_seconds": 0.1,
                 "channel_formats": ["32-bit Float"] * 32}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "整表.xlsx"
            build_data_sampling_xlsx([group] * 256, path)
            rows = workbook_rows(path)
            self.assertEqual(sum(row[0] == "Data Sampling" for row in rows), 256)
            self.assertEqual(len(rows), 1 + 256 * (5 + 32))
            self.assertEqual(rows[-1], ["", "", "通道 32", "32-bit Float"])

    def test_hmi_history_is_opt_in_and_follows_the_last_channel(self):
        group = dict(description="取样", address="LW-7220", interval_seconds=1,
                     channel_formats=["16-bit Unsigned"])
        with TemporaryDirectory() as directory:
            path = Path(directory) / "history.xlsx"
            rows = workbook_rows(build_data_sampling_xlsx(
                [dict(group, hmi_history_folder="Sample_A"), dict(group, address="LW-7222")], path))
            self.assertEqual(rows[6:11], [
                ["", "", "通道 1", "16-bit Unsigned"],
                ["", "History File", "HMI memory"],
                ["", "", "Preservation Limit", "7 day(s)/file(s)"],
                ["", "", "Folder Name", "Sample_A"],
                ["Data Sampling", "取样"],
            ])
            self.assertEqual(len(rows), 16)

    def test_history_folder_validation_precedes_workbook_creation(self):
        group = dict(description="取样", address="LW-7220", interval_seconds=1,
                     channel_formats=["16-bit Unsigned"], hmi_history_folder="SampleA")
        with patch("core.data_sampling.write_workbook") as writer:
            for bad in ("", None, False, 7, "../x", "a/b", "a\\b", "C:x", "NUL", "com1", "a"*17,
                        "0sample", "_test", "Sample\n", "samplea"):
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "第 2 组"):
                    build_data_sampling_xlsx([group, dict(group, hmi_history_folder=bad)], Path("ignored.xlsx"))
            writer.assert_not_called()

    def test_existing_history_folder_blocks_append_before_import_but_allows_reuse(self):
        from contextlib import nullcontext
        from core import ebpro_table_import as editor
        group = dict(description="取样", address="LW-7220", interval_seconds=1,
                     channel_formats=["16-bit Unsigned"], hmi_history_folder="Sample_A")
        with TemporaryDirectory() as directory:
            path = Path(directory) / "new.xlsx"
            build_data_sampling_xlsx([group], path.with_name("before.xlsx"))
            build_data_sampling_xlsx([dict(group, address="LW-7222", hmi_history_folder="sample_a")], path)
            with (patch.object(editor, "_selected_editor", return_value=nullcontext(Mock())),
                  patch.object(editor.reader, "_editor_title", return_value="EasyBuilder Pro : demo.emtp"),
                  patch.object(editor.reader, "_same_project"), patch.object(editor, "_open_manager"),
                  patch.object(editor, "_count", return_value=(1, 256)), patch.object(editor, "_export"),
                  patch.object(editor, "_close_manager"), patch.object(editor, "_button") as submit):
                for reuse in (False, True):
                    with self.assertRaisesRegex(ValueError, "历史记录文件夹.*未提交写入"):
                        editor.import_workbook(Mock(), "sampling", path, reuse_existing=reuse)
                build_data_sampling_xlsx([group], path)
                receipt = editor.import_workbook(Mock(), "sampling", path, reuse_existing=True)
                self.assertEqual((receipt["indices"], receipt["imported_count"]), ([1], 0))
                submit.assert_not_called()

    def plan(self, **changes):
        arguments = dict(description="四温区测温", address="LW-100", interval_seconds=1,
                         channel_formats=["16-bit Signed", "32-bit Float", "16-bit Unsigned", "32-bit Signed"])
        return validate_data_sampling(**(arguments | changes))

    def test_mixed_formats_and_json_roundtrip(self):
        result = self.plan(sampling_index=1, address="lw-00100", interval_seconds=0.3)
        self.assertEqual(result, json.loads(json.dumps(result, ensure_ascii=False)))
        self.assertEqual(result["description"], "四温区测温")
        self.assertEqual(result["channel_count"], 4)
        self.assertEqual(result["total_words"], 6)
        self.assertEqual(result["address"], "LW-100")
        self.assertEqual([ch["address"] for ch in result["channels"]], ["LW-100", "LW-101", "LW-103", "LW-104"])
        self.assertEqual([ch["width_words"] for ch in result["channels"]], [1, 2, 1, 2])

    def test_tail_limit_in_each_local_area(self):
        limits = {"LW": 12900, "RW": 524287, "RW_A": 65535, "RWI": 65535,
                  **{f"EM{i}": 1073741823 for i in range(16)}}
        for area, last in limits.items():
            with self.subTest(area=area):
                formats = ["32-bit Unsigned"]
                self.assertEqual(self.plan(address=f"{area}-{last-1}", channel_formats=formats)["total_words"], 2)
                with self.assertRaisesRegex(ValueError, "第 1 通道"):
                    self.plan(address=f"{area}-{last}", channel_formats=formats)
                with self.assertRaisesRegex(ValueError, "第 2 通道"):
                    self.plan(address=f"{area}-{last}", channel_formats=["16-bit Signed", "16-bit Unsigned"])

    def test_editor_four_channel_fixture(self):
        formats = ["16-bit Signed", "16-bit Unsigned", "32-bit Signed", "32-bit Float"]
        result = self.plan(channel_formats=formats, sampling_index=1)
        self.assertEqual([ch["format"] for ch in result["channels"]], formats)
        self.assertEqual(result["total_words"], 6)
        self.assertEqual([ch["address"] for ch in result["channels"]], ["LW-100", "LW-101", "LW-102", "LW-104"])

    def test_real_editor_workbook_matches_sampling_plan(self):
        fixture = Path(__file__).with_name("fixtures") / "ebpro_data_sampling_v1.xlsx"
        with ZipFile(fixture) as archive:
            shared = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
            strings = ["".join(entry.itertext()) for entry in shared.findall("{*}si")]
            sheet = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        cells = {cell.attrib["r"]: strings[int(cell.findtext("{*}v"))]
                 for cell in sheet.findall(".//{*}c") if cell.get("t") == "s"}
        self.assertEqual((cells["A1"], cells["A2"], cells["C3"], cells["C5"]),
                         ("Version: 1", "Data Sampling", "Time-based", "Local HMI"))
        interval, unit = cells["D3"].split()
        self.assertEqual(unit, "ms")
        result = validate_data_sampling(
            description=cells["B2"], address=f"{cells['D5']}-{cells['G5']}",
            interval_seconds=int(interval) / 1000,
            channel_formats=[cells[f"D{row}"] for row in range(7, 11)],
        )
        self.assertEqual(result["description"], "四路温度取样")
        self.assertEqual(result["interval_seconds"], 1)
        self.assertEqual([ch["format"] for ch in result["channels"]],
                         ["16-bit Signed", "16-bit Unsigned", "32-bit Signed", "32-bit Float"])
        self.assertEqual([ch["address"] for ch in result["channels"]],
                         ["LW-100", "LW-101", "LW-102", "LW-104"])
        self.assertEqual(result["total_words"], 6)

    def test_slot_channel_and_period_boundaries(self):
        result = self.plan(channel_formats=["32-bit Float"] * 32, sampling_index=256, interval_seconds=7200)
        self.assertEqual(result["total_words"], 64)
        self.assertEqual(result["channels"][-1]["address"], "LW-162")
        self.assertEqual(self.plan(channel_formats=["16-bit Unsigned"], interval_seconds=0.1)["total_words"], 1)
        self.assertIsNone(self.plan()["sampling_index"])
        for seconds in (0.2, 0.9, 1, 119, 120, 180, 7140, 7200):
            with self.subTest(seconds=seconds):
                self.assertEqual(self.plan(interval_seconds=seconds)["interval_seconds"], seconds)

    def test_invalid_settings(self):
        cases = {
            "interval_seconds": [True, 0, 0.15, 1.1, 1.5, 119.5, 121, 179, 180.1, 7199, 7201,
                                 float("nan"), float("inf"), "1", 10**400],
            "sampling_index": [False, 0, -1, 257, 2.0],
            "address": ["LB-1", "LW_Bit-100", "LW--1", "LW-1.0", "LW-１", "LW-10\n", "EM16-1", None],
            "description": [" ", "跨\n行", "abc\0", "\ud800", "📍" * 15001, None],
            "channel_formats": [None, "16-bit Signed", [], ["32-bit Float"]*33, ["16-bit Hex"], [True], [{}]],
        }
        for field, values in cases.items():
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    self.plan(**{field: value})

    def test_display_sampling_index_matches_verified_template(self):
        root = Path(__file__).resolve().parents[1] / "templates"
        for name, encoder in (("trend_display", trend_display_blob),
                              ("history_data_display", history_data_display_blob)):
            entry, = load_template_schema(name, root)["formats"]
            raw = (root / f"{name}_{entry['id']}.bin").read_bytes()
            geometry = patch_schema_format(raw, entry, 40, 70, 280, 160)

            def encode(props):
                return encoder.patch_properties(raw, geometry, {"blob_properties": props})

            with self.subTest(type=name):
                self.assertEqual(encode({}), encode({"sampling_index": 1}))
                if name == "history_data_display":
                    self.assertNotEqual(encode({}), encode({"sampling_index": 2}))
                else:
                    with self.assertRaises(ValueError):
                        encode({"sampling_index": 2})
                for invalid in (True, "1", 0, 3):
                    with self.assertRaises(ValueError):
                        encode({"sampling_index": invalid})
