from copy import deepcopy
import unittest

from core.plc_tags import bind_plc_tags, parse_plc_tags


class CountedPoints(list):
    def __init__(self, points):
        super().__init__(points)
        self.scans = 0

    def __iter__(self):
        self.scans += 1
        return super().__iter__()


class ExplicitTagLookupTests(unittest.TestCase):
    def setUp(self):
        self.table = {"tags": parse_plc_tags(
            "name,device,address,type\n"
            "Lamp A,Rack A,Practice.Ready,BOOL\n"
            "Lamp B,Rack B,Practice.Ready,BOOL\n"
            "Practice.Local,,%M1.3,BOOL\n".encode()
        )}

    def test_aliases_and_device_resolution_are_the_same_for_one_and_many(self):
        widgets = [
            {"type": "bit_lamp", "tag": " practice.READY ", "device": "rack b"},
            {"type": "bit_lamp", "tag": "lamp a"},
            {"type": "bit_lamp", "tag": "%m1.3"},
            {"type": "bit_lamp", "tag": "M1.3"},
        ]
        original = deepcopy(widgets)
        batch = bind_plc_tags(widgets, table=self.table)
        self.assertEqual(widgets, original)
        for index, request in enumerate(widgets):
            single = bind_plc_tags([request], table=self.table)
            self.assertEqual(batch["widgets"][index], single["widgets"][0])
            self.assertEqual(batch["tag_bindings"][index], single["tag_bindings"][0])
        first = batch["widgets"][0]
        self.assertEqual((first["device"], first["address"]), ("Rack B", "Practice.Ready"))
        self.assertEqual(batch["widgets"][2]["address"], batch["widgets"][3]["address"])
        for count in (1, 2):
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, "唯一"):
                bind_plc_tags([{"type": "bit_lamp", "tag": "Practice.Ready"}] * count, table=self.table)
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, "唯一"):
                bind_plc_tags([{"type": "bit_lamp", "tag": "Practice.Ready", "device": "Rack C"}] * count,
                              table=self.table)

    def test_explicit_batch_scans_points_once(self):
        points = CountedPoints(self.table["tags"])
        widgets = [{"type": "bit_lamp", "tag": "Practice.Ready", "device": "Rack A"} for _ in range(200)]
        result = bind_plc_tags(widgets, table={"tags": points})
        self.assertEqual(points.scans, 1)
        self.assertEqual(len(result["tag_bindings"]), 200)
