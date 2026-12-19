"""Quality checks use measured bounds, expose no labels and never contact an editor."""
from copy import deepcopy
from unittest import TestCase

from core.layout_quality import assess_quality


def lamp(x, y):
    return dict(type="bit_lamp", x=x, y=y, width=24, height=24, address="LB-12")


class LayoutQualityTests(TestCase):
    def assess(self, widgets, native=None):
        return assess_quality(widgets, native or widgets, (1024, 600), {10, 11})

    def test_static_background_and_repeated_read_only_lamps(self):
        widgets = [dict(type="rectangle", x=0, y=0, width=1024, height=600, blob_properties={"filled": True}),
                   lamp(40, 100), lamp(100, 100), lamp(160, 100),
                   dict(type="function_key", x=20, y=510, width=200, height=50, label="RunFlag",
                        blob_properties=dict(window_no=11, label_state_1="RunFlag", label_size=16))]
        quality = self.assess(widgets)
        self.assertEqual(quality["state"], "clear", quality)
        self.assertEqual((quality["lamp_count"], quality["navigation_target_count"]), (3, 1))
        self.assertEqual((quality["labeled_button_count"], quality["dual_label_count"]), (1, 1))
        self.assertEqual(quality["min_font_size"], 16)
        self.assertNotIn("RunFlag", repr(quality))
        cover = dict(type="rectangle", x=37, y=95, width=32, height=32, blob_properties={"filled": True})
        covered = self.assess(widgets + [cover])
        self.assertIn(dict(code="lamp_overlap", index=2, other_index=6), covered["issues"])

    def test_native_auto_sized_text_clipping_and_lamp_occlusion(self):
        widgets = [lamp(40, 100), dict(type="text", label="TempPV", x=80, y=100, width=120, height=30,
                                       blob_properties=dict(font="Arial", font_size=16, align_in_box=True))]
        native = deepcopy(widgets)
        native[1].update(x=50, width=10)
        before = deepcopy(widgets)
        quality = self.assess(widgets, native)
        self.assertEqual(quality["state"], "needs_review")
        self.assertIn(dict(code="lamp_overlap", index=1, other_index=2), quality["issues"])
        self.assertIn(dict(code="text_clip", index=2), quality["issues"])
        self.assertEqual(widgets, before)
        self.assertNotIn("TempPV", repr(quality))

    def test_isolated_alignment_drift_and_one_sided_button_label(self):
        widgets = [lamp(40, 100), lamp(100, 100), lamp(160, 105),
                   dict(type="bit_switch", x=40, y=200, width=180, height=60, label="MotorCmd",
                        blob_properties=dict(label_size=10))]
        quality = self.assess(widgets)
        self.assertIn(dict(code="alignment_drift", index=3, other_index=1), quality["issues"])
        self.assertIn(dict(code="button_state_label_missing", index=4), quality["issues"])
        self.assertIn(dict(code="small_font", index=4), quality["issues"])
        self.assertEqual(quality["dual_label_count"], 0)
        self.assertNotIn("MotorCmd", repr(quality))

    def test_issues_are_limited_and_redacted(self):
        widgets = [dict(type="function_key", x=i*40, y=100, width=38, height=35, label="AlarmBit",
                        blob_properties=dict(window_no=55)) for i in range(15)]
        result = self.assess(widgets)
        self.assertGreater(result["issue_count"], 20)
        self.assertEqual(len(result["issues"]), 20)
        self.assertNotIn("AlarmBit", repr(result))
        for issue in result["issues"]:
            self.assertLessEqual(issue.keys(), {"code", "index", "other_index"})
