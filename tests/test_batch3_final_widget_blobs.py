from pathlib import Path
import struct
import unittest

from core import operation_log_blob, recipe_view_blob, table_blob, xy_plot_blob
from core.template_profiler import matching_groups
from core.template_schema import load_template_schema, patch_schema_format


GEOMETRY_FIXTURES = Path(__file__).with_name("fixtures") / "template_geometry"
TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
BATCH3_ENCODERS = {"recipe_view": recipe_view_blob, "operation_log": operation_log_blob,
                   "xy_plot": xy_plot_blob, "table": table_blob}
BOUNDS = (44, 49, 418, 201)
INCLUSIVE = (44, 49, 461, 249)


class FinalBatchWidgetBlobTests(unittest.TestCase):
    def sample(self, kind):
        schema = load_template_schema(kind)
        self.assertTrue(schema["ready"])
        entry, = schema["formats"]
        source = (TEMPLATES / f"{kind}_{entry['id']}.bin").read_bytes()
        return schema, entry, source

    def encode(self, kind, properties, bounds=BOUNDS):
        _, entry, source = self.sample(kind)
        geometry = patch_schema_format(source, entry, *bounds)
        return BATCH3_ENCODERS[kind].patch_properties(source, geometry, {"blob_properties": properties})

    def test_two_sample_geometry_and_template_fingerprints(self):
        for kind, encoder in BATCH3_ENCODERS.items():
            with self.subTest(kind=kind):
                schema, entry, source = self.sample(kind)
                sample_a = (GEOMETRY_FIXTURES / f"{kind}_a_{entry['id']}.bin").read_bytes()
                self.assertEqual(entry["sha256"], encoder.TEMPLATE_HASH)
                self.assertEqual(matching_groups(sample_a, source, schema["samples"]["A"], schema["samples"]["B"]),
                                 (entry["rect_groups"], entry["anchor_groups"]))
                result = self.encode(kind, {})
                for group in entry["rect_groups"]:
                    self.assertEqual(tuple(struct.unpack_from("<i", result, group[key])[0]
                                           for key in ("left", "top", "right", "bottom")), INCLUSIVE)
                bad = source[:-1] + bytes((source[-1] ^ 1,))
                with self.assertRaises(ValueError):
                    encoder.patch_properties(bad, source, {"blob_properties": {}})

    def test_table_dividers_follow_rows_columns_and_line_widths(self):
        result = self.encode("table", {"rows": 4, "columns": 5, "border_width": 3, "grid_width": 2,
                                      "filled": True, "border_color": "#254971", "grid_color": "#5F859D"})
        self.assertEqual(struct.unpack_from("<4h", result, 0xA4), INCLUSIVE)
        self.assertEqual((result[0x145], result[0x156], result[0x13F] & 2), (3, 2, 2))
        self.assertEqual(result[0x14A:0x14D], bytes.fromhex("254971"))
        self.assertEqual(result[0x15B:0x15E], bytes.fromhex("5F859D"))
        self.assertEqual(struct.unpack_from("<I3hI4h", result, 0x16F), (3, 50, 99, 148, 4, 83, 166, 249, 332))

    def test_recipe_display_settings(self):
        result = self.encode("recipe_view", {"font_size": 18, "show_grid": False, "grid_color": "#1F5180",
                                            "background_color": "#E6EDF6"})
        self.assertEqual((result[0x1EF], result[0xFD] & 1), (18, 1))
        self.assertEqual(result[0x268:0x26B], bytes.fromhex("1F5180"))
        self.assertEqual(result[0x24C:0x24F], bytes.fromhex("E6EDF6"))

    def test_operation_log_time_column_and_grid_settings(self):
        result = self.encode("operation_log", {"font_size": 18, "show_grid": False, "grid_color": "#4A6B96",
                                               "time_format": "HH:MM", "show_time": False})
        self.assertEqual(struct.unpack_from("<4h", result, 0xA4), INCLUSIVE)
        self.assertEqual((result[0x185], result[0x19F], result[0x1A0] & 4), (18, 1, 4))
        self.assertEqual(result[0x196:0x199], bytes.fromhex("4A6B96"))
        self.assertEqual([result[i] for i in (0x1C2, 0x1D8, 0x24E)], [0, 2, 9])

    def test_xy_channel_axes_and_chart_appearance(self):
        result = self.encode("xy_plot", {"channels": 2, "background_color": "#E7F0F9", "series_color": "#2F77BE",
                                         "show_reference_line_1": True, "x_min": 12, "x_max": 3456,
                                         "y_min": 23, "y_max": 4567})
        self.assertEqual(len(result), 1854)
        self.assertEqual((result[0x557], result[0x177], result[0x5DC]), (2, 1, 0))
        self.assertEqual(result[0x2C4:0x2C7], bytes.fromhex("E7F0F9"))
        self.assertEqual(result[0x5B7:0x5BA], bytes.fromhex("2F77BE"))
        self.assertEqual(struct.unpack_from("<4d", result, 0x5BB), (12, 3456, 23, 4567))
        self.assertEqual(struct.unpack_from("<d", result, 0x5E3), (4567,))

    def test_invalid_property_values(self):
        for kind, props in (
            ("recipe_view", {"font_size": 23}), ("recipe_view", {"show_grid": 1}),
            ("operation_log", {"time_format": "mm"}), ("operation_log", {"show_time": "false"}),
            ("xy_plot", {"channels": 3}), ("xy_plot", {"x_min": 55, "x_max": 20}),
            ("xy_plot", {"y_min": True}), ("table", {"columns": 256}),
            ("table", {"grid_width": 9}), ("table", {"border_color": "red"}),
        ):
            with self.subTest(kind=kind, props=props), self.assertRaises(ValueError):
                self.encode(kind, props)
        with self.assertRaises(ValueError):
            self.encode("table", {"columns": 4}, (20, 30, 3, 40))
