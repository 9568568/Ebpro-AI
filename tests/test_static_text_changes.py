"""Exercise the real change journal against independent, simulated text readbacks."""
from contextlib import nullcontext
from copy import deepcopy
import unittest
from unittest.mock import Mock, patch

from core import canvas_changes, ebpro_canvas_reader, ebpro_change_editor, static_text_changes
from core.ebpro_executor import EBProExecutor


class TextPage:
    """Two identical captions on a page without complete archive fingerprints."""

    def __init__(self):
        self.rows = [
            dict(type="text", type_id=21, class_name="CPartObject", label="RunFlag",
                 x=x, y=40, width=90, height=20,
                 blob_properties=dict(color="#123456", font="Arial", font_size=16, alignment="右对齐"))
            for x in (20, 240)
        ]
        self.events = []
        self.saved = None

    def session(self):
        return nullcontext()

    def canvas(self):
        return canvas_changes.identify(
            dict(project="Demo", window_no=10, count=len(self.rows), widgets=deepcopy(self.rows)), "session")

    def select(self, before, target):
        self.events.append(("select", before["widgets"].index(target)))

    def edit_selected(self, action, changes, target):
        self.events.append((action, changes))
        # Do not echo the request as proof of what the editor persisted.
        self.rows = deepcopy(self.saved)


class StaticTextChangeTests(unittest.TestCase):
    def setUp(self):
        self.executor = EBProExecutor()
        self.page = TextPage()
        port = patch.object(ebpro_change_editor, "ChangeEditor", return_value=self.page)
        port.start()
        self.addCleanup(port.stop)

    def plan(self, properties):
        ref = self.page.canvas()["widgets"][1]["object_ref"]
        return self.executor.plan_hmi_change("update_object", object_ref=ref, changes={"properties": properties})

    def test_color_aliases_normalize_without_mutating_caller(self):
        for tab, key in (("Label", "Color"), ("标签", "颜色"), ("文字/批注", "color")):
            with self.subTest(tab=tab, key=key):
                request = {tab: {key: "#abcdef"}}
                plan = self.plan(request)
                expected = {"文字/批注": {"color": "#ABCDEF"}}
                self.assertEqual(plan["changes"]["properties"], expected)
                self.assertEqual(plan["expected"]["properties"], expected)
                self.assertEqual(request, {tab: {key: "#abcdef"}})
                self.executor.apply_hmi_change(plan["plan_id"], cancel=True)
        self.assertEqual(self.page.events, [])

    def test_security_page_keeps_its_binding(self):
        fields = {"安全": {"address": "LB-10"}}
        self.assertEqual(self.plan(fields)["changes"]["properties"], fields)
        self.assertEqual(self.page.events, [])

    def test_native_fields_and_literal_content_are_preserved(self):
        fields = {"文字/批注": {"1439": "18", "1051": "right", "颜色 :": "#123abc",
                             "1283": "TempPV", "斜体": True}}
        self.assertEqual(self.plan(fields)["changes"], {
            "label": "TempPV", "properties": {"文字/批注": {
                "font_size": 18, "alignment": "右对齐", "color": "#123ABC", "italic": True}}})

    def test_missing_glyph_stops_before_opening_properties(self):
        with (patch.object(static_text_changes, "_missing_font_glyphs", return_value=("R",)),
              self.assertRaisesRegex(ValueError, "字体")):
            self.plan({"文字/批注": {"font": "Arial"}})
        self.assertFalse(self.page.events)

    def test_partial_page_uses_fresh_selection_and_checks_old_caption(self):
        for changed in (False, True):
            with self.subTest(changed=changed):
                self.page = TextPage()
                with patch.object(ebpro_change_editor, "ChangeEditor", return_value=self.page):
                    self.page.original_text = deepcopy(self.page.rows[1])
                    saved = deepcopy(self.page.original_text)
                    saved["blob_properties"]["color"] = "#abcdef"
                    if changed:
                        saved["label"] = "AlarmBit"
                    self.page.read_static_text = Mock(return_value=saved)
                    del self.page.rows[1]["label"], self.page.rows[1]["blob_properties"]
                    self.page.saved = deepcopy(self.page.rows)
                    plan = self.plan({"文字/批注": {"color": "#ABCDEF"}})
                    if changed:
                        self.assert_review(plan)
                    else:
                        result = self.executor.apply_hmi_change(plan["plan_id"])
                        self.assertEqual(result["readback"]["source"], "selection")
                    self.page.read_static_text.assert_called_once()

    def test_invalid_style_never_reaches_selection_or_journal(self):
        invalid = [
            {"MissingTab": {"color": "#123456"}},
            {"文字/批注": {"MissingField": "#123456"}},
            {"文字/批注": {"color": "#fff"}},
            {"标签": {"颜色": "112233"}},
            {"Label": {"Color": "#12345Z"}},
            {"文字/批注": {"color": 123456}},
            {"文字/批注": {"font_size": True}},
            {"文字/批注": {"font_size": 0}},
            {"文字/批注": {"font": "  "}},
            {"文字/批注": {"alignment": "diagonal"}},
            {"文字/批注": {"斜体": True, "1780": False}},
            {"文字/批注": {"下划线": 1}},
            {"文字/批注": {"color": "#ABCDEF", "颜色": "#334455"}},
            {"Label": {"Color": "#111111"}, "标签": {"颜色": "#222222"}},
            *({"文字/批注": {str(i): 1}} for i in range(7)),
        ]
        for fields in invalid:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.plan(fields)
        self.assertEqual(self.page.events, [])
        self.assertFalse(self.executor._change_plans)

    def test_font_and_size_can_resize_only_the_selected_caption(self):
        plan = self.plan({"文字/批注": {"颜色": "#abcdef", "字体": "Tahoma", "尺寸": 20, "水平": "left"}})
        style = dict(color="#ABCDEF", font="Tahoma", font_size=20, alignment="左对齐")
        self.assertEqual(plan["changes"], {"properties": {"文字/批注": style}})
        sibling = deepcopy(self.page.rows[0])
        self.page.saved = deepcopy(self.page.rows)
        self.page.saved[1].update(width=108, height=26, blob_properties={**style, "color": "#abcdef"})
        result = self.executor.apply_hmi_change(plan["plan_id"])
        self.assertEqual((result["state"], result["confirmed"]), ("applied", 1))
        self.assertEqual(self.page.events[:2], [("select", 1), ("update_object", plan["changes"])])
        self.assertEqual(self.page.rows[0], sibling)

    def assert_review(self, plan):
        with self.assertRaises(canvas_changes.ChangeConflict) as failure:
            self.executor.apply_hmi_change(plan["plan_id"])
        self.assertEqual(failure.exception.details["state"], "needs_review")
        self.assertEqual(failure.exception.details["confirmed"], 0)

    def test_each_style_field_requires_matching_readback(self):
        original = deepcopy(self.page.rows)
        for key, value in dict(color="#ABCDEF", font="Tahoma", font_size=20, alignment="左对齐").items():
            for missing in (False, True):
                with self.subTest(key=key, missing=missing):
                    self.page.rows = deepcopy(original)
                    plan = self.plan({"文字/批注": {key: value}})
                    self.page.saved = deepcopy(original)
                    if missing:
                        del self.page.saved[1]["blob_properties"][key]
                    self.assert_review(plan)

    def test_verified_style_cannot_hide_movement_or_collateral_edits(self):
        original = deepcopy(self.page.rows)
        for mutation in ("origin", "caption", "sibling_color"):
            with self.subTest(mutation=mutation):
                self.page.rows = deepcopy(original)
                plan = self.plan({"文字/批注": {"font_size": 20}})
                self.page.saved = deepcopy(original)
                sibling, target = self.page.saved
                target["blob_properties"]["font_size"] = 20
                if mutation == "origin":
                    target["x"] += 1
                elif mutation == "caption":
                    target["label"] = "AlarmBit"
                else:
                    sibling["blob_properties"]["color"] = "#556677"
                self.assert_review(plan)


class TextDialogTests(unittest.TestCase):
    def setUp(self):
        self.executor = Mock()
        self.dlg = Mock(ProcessId=7)
        self.panel = Mock(ClassName="#32770", Name="文字标签", IsOffscreen=False, ProcessId=7)
        self.dlg.GetChildren.return_value = [self.panel]
        self.fields = {}
        for ident in ("1545", "1552", "1547", "1439", "1051"):
            kind = "CheckBoxControl" if ident in ("1545", "1552") else "ComboBoxControl"
            self.fields[ident] = Mock(AutomationId=ident, ControlTypeName=kind, IsOffscreen=False, ProcessId=7)
            self.fields[ident].GetTogglePattern.return_value.ToggleState = 0
        self.panel.GetChildren.return_value = list(self.fields.values())

    def test_text_comboboxes_and_color_use_own_sheet(self):
        with (patch.object(ebpro_change_editor, "_verify_property_point") as verify,
              patch.object(ebpro_canvas_reader, "_color_swatch") as swatch,
              patch.object(ebpro_canvas_reader, "_picker_color") as picker):
            static_text_changes.write_style(self.executor, self.dlg, {
                "font": "Arial", "font_size": 18, "alignment": "左对齐", "color": "#123456"})
            self.assertEqual([c.args[0] for c in self.executor._write_dialog_control.call_args_list],
                             [self.fields[k] for k in ("1547", "1439", "1051")])
            self.assertEqual(self.executor._wait_value.call_count, 3)
            swatch.assert_called_once_with(self.executor, self.panel, "1988")
            verify.assert_called_with(self.dlg, swatch.return_value)
            self.assertEqual(picker.call_args.args[2:], (self.dlg, self.dlg, swatch.return_value, "#123456"))

    def test_unverified_or_library_fields_never_write(self):
        for ident in ("1545", "1552", "1547"):
            with self.subTest(ident=ident), self.assertRaises(ValueError):
                if ident == "1547":
                    self.fields[ident].ProcessId = 8
                else:
                    self.fields[ident].GetTogglePattern.return_value.ToggleState = 1
                static_text_changes.write_style(self.executor, self.dlg, {"font": "Arial"})
            self.fields[ident].GetTogglePattern.return_value.ToggleState = 0
        self.executor._write_dialog_control.assert_not_called()

    def test_ambiguous_or_obscured_swatch_never_opens_picker(self):
        with (patch.object(ebpro_canvas_reader, "_picker_color") as picker,
              patch.object(ebpro_canvas_reader, "_color_swatch", side_effect=RuntimeError("重复")),
              self.assertRaisesRegex(RuntimeError, "重复")):
            static_text_changes.write_style(self.executor, self.dlg, {"color": "#123456"})
        picker.assert_not_called()
        with (patch.object(ebpro_canvas_reader, "_picker_color") as picker,
              patch.object(ebpro_canvas_reader, "_color_swatch"),
              patch.object(ebpro_change_editor, "_verify_property_point",
                           side_effect=canvas_changes.ChangeConflict("遮挡")),
              self.assertRaisesRegex(canvas_changes.ChangeConflict, "遮挡")):
            static_text_changes.write_style(self.executor, self.dlg, {"color": "#123456"})
        picker.assert_not_called()
