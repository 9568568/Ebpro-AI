import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

from core import plc_panels as panels
from core.ebpro_canvas_reader import parse_clipboard_objects
from core.canvas_changes import ChangeConflict
from core.plc_panels import unique, unobstructed
from core.plc_evidence import references


class Panels(unittest.TestCase):
    def test_primary_group_uses_its_own_frame_and_rejects_uncertain_boundaries(self):
        rows = []
        rects = {}
        for group, top in ((1870, 0), (1873, 200), (1871, 400), (1872, 600)):
            rows.extend([dict(hwnd=group, cls="Button", cid=group, parent=1, enabled=True),
                         dict(hwnd=group + 10, cls="#32770", cid=0, parent=1, enabled=True),
                         dict(hwnd=group + 20, cls="Static", cid=2138, parent=group + 10, enabled=True)])
            rects[group] = (0, top, 500, top + 140)
            rects[group + 10] = (10, top + 15, 490, top + 130)
        with (patch("win32gui.GetParent", return_value=1),
              patch("win32gui.GetWindowRect", side_effect=rects.__getitem__),
              patch("win32gui.IsChild", side_effect=lambda parent, child: child == parent + 10),
              patch.object(panels, "_get", side_effect=lambda w: panels._GROUP_TITLES[w][0])):
            self.assertEqual(unique(panels._address_rows(rows), cid=2138), 1890)
            for group in (1871, 1872, 1873):
                self.assertEqual(unique(panels._address_rows(rows, group), cid=2138), group + 20)
            with self.assertRaises(ChangeConflict):
                panels._address_rows(rows[1:])
            rects[1883] = rects[1880]
            with self.assertRaises(ChangeConflict):
                panels._address_rows(rows)

    def test_partial_numeric_keeps_verified_fields_and_distinct_address_roles(self):
        values = {1174: "TempPV", 1206: True, 1205: True, 1856: True, 1857: False,
                  1952: "16-bit Unsigned", 1197: "2", 1875: True, 1876: False, 1200: "5"}
        def read(rows, cid, *args, **kwargs):
            if cid not in values:
                raise ChangeConflict("未知字段")
            return values[cid]
        def address(rows, *, group_id=None):
            return {None: ("BenchFX", "D", "18"), 1871: ("Local HMI", "LB", "21"),
                    1873: ("BenchXD", "HD", "22")}[group_id]
        with (patch.object(panels, "_page", return_value=(1, [])),
              patch.object(panels, "_value", side_effect=read),
              patch.object(panels, "_address", side_effect=address),
              patch.object(panels, "_safety", side_effect=ChangeConflict("未知安全页")),
              patch.object(panels, "guard")):
            result = panels.read_numeric(1, Mock(), partial=True)
            self.assertTrue(result["input_enabled"])
            self.assertEqual(result["data_format"], "16-bit Unsigned")
            self.assertEqual((result["decimals"], result["lower"]), ("2", "5"))
            self.assertNotIn("upper", result)
            self.assertNotIn("safety", result)
            self.assertIn("安全", result["unverified_fields"])
            by_role = {v["role"]: (v["device"], v["address"]) for v in references(result)}
            self.assertEqual(by_role["primary_read"], ("BenchFX", "D-18"))
            self.assertEqual(by_role["primary_write"], ("BenchXD", "HD-22"))
            self.assertEqual(by_role["notification"], ("Local HMI", "LB-21"))
            self.assertIsNone(references(dict(result, primary_write_device=None))[1]["device"])
            with self.assertRaises(ChangeConflict):
                panels.read_numeric(1, Mock())

    def test_unknown_tab_does_not_reset_other_tabs_or_suppress_focus_loss(self):
        for missing, error in (("一般属性", ChangeConflict), ("格式", ChangeConflict), ("格式", RuntimeError)):
            def page(root, dlg, name, title):
                if name == missing:
                    raise error("未知页")
                return 1, []
            values = {1174: "SpeedSP", 1206: False, 1952: "32-bit Float"}
            with (self.subTest(missing=missing),
                  patch.object(panels, "_page", side_effect=page),
                  patch.object(panels, "_value", side_effect=lambda rows, cid, *a, **kw: values[cid]),
                  patch.object(panels, "_address", return_value=("BenchFX", "D", "18")),
                  patch.object(panels, "_safety", return_value={"safety": "absent"}),
                  patch.object(panels, "guard") as guard):
                result = panels.read_numeric(1, Mock(), partial=True)
                self.assertEqual(result["safety"], "absent")
                self.assertIn(missing, result["unverified_fields"])
                if missing == "一般属性":
                    self.assertEqual(result["data_format"], "32-bit Float")
                    self.assertNotIn("input_enabled", result)
                else:
                    self.assertNotIn("data_format", result)
                    self.assertIs(result["input_enabled"], False)
                    self.assertEqual(result["primary_read_address"], "D-18")
                guard.side_effect = ChangeConflict("前台丢失")
                with self.assertRaisesRegex(ChangeConflict, "前台"):
                    panels.read_numeric(1, Mock(), partial=True)

    def test_partial_is_not_permission_to_accept_unstable_binding(self):
        with (patch.object(panels, "_page", return_value=(1, [])),
              patch.object(panels, "_value", return_value="RunFlag"),
              patch.object(panels, "_address", side_effect=[("BenchFX", "M", "7"), ("BenchFX", "M", "8")]),
              patch.object(panels, "_safety", side_effect=ChangeConflict("未知安全页")),
              patch.object(panels, "guard")):
            with self.assertRaisesRegex(ChangeConflict, "不稳定"):
                panels.read_bit(1, Mock(), 25, partial=True)

    def test_unknown_selector_keeps_only_proven_device_and_action(self):
        with (patch.object(panels, "_page", return_value=(1, [])),
              patch.object(panels, "_value", side_effect=lambda rows, cid, *a, **kw:
                           {1174: "RunFlag", 1151: "切换开关"}[cid]),
              patch.object(panels, "_device", return_value=(5, 4, "BenchFX")),
              patch.object(panels, "_address", side_effect=ChangeConflict("未知选择器")),
              patch.object(panels, "_safety", side_effect=ChangeConflict("未知安全页")),
              patch.object(panels, "guard")):
            result = panels.read_bit(1, Mock(), 25, partial=True)
            self.assertEqual(result["action"], "切换开关")
            self.assertEqual(result["device"], "BenchFX")
            self.assertNotIn("primary_write_address", result)
            self.assertEqual(references(result)[1]["state"], "unknown")

    def test_single_selection_and_cancel_even_on_panel_failure(self):
        widget = dict(type_id=29, x=10, y=20, width=80, height=30)
        canvas = dict(widgets=[widget], project="Demo", scope="checked")
        ex, editor = Mock(), Mock()
        editor.click_target.return_value = dict(hwnd=7, root=6), (32, 28)
        editor.copy_selection.return_value = b"Demo", 12
        with (patch.object(panels, "_editor", return_value=nullcontext((Mock(), Mock()))),
              patch.object(panels, "ChangeEditor", return_value=editor),
              patch.object(panels, "_selected_widget") as selected,
              patch.object(panels, "_object_scope", return_value="checked"),
              patch("win32gui.GetForegroundWindow", return_value=6),
              patch("win32gui.WindowFromPoint", return_value=7),
              patch.object(panels, "read_numeric", side_effect=ChangeConflict("读数失败")),
              patch.object(panels, "cancel") as cancel):
            with self.assertRaisesRegex(ChangeConflict, "读数失败"):
                panels.inspect_panel(ex, canvas, 1, partial=True)
            selected.assert_called_once_with(b"Demo", canvas, widget)
            editor.check_selection.assert_called_once()
            ex._open_widget_dialog.assert_called_once()
            cancel.assert_called_once()
            cancel.side_effect = ChangeConflict("关闭失败")
            with self.assertRaisesRegex(ChangeConflict, "关闭失败"):
                panels.inspect_panel(ex, canvas, 1, partial=True)

    def test_reused_ids(self):
        for cid in (1205, 1206):
            rows = [dict(cid=cid, cls="Edit", enabled=False, parent=1, hwnd=11),
                    dict(cid=cid, cls="Button", enabled=True, parent=2, hwnd=12)]
            self.assertEqual(unique(rows, cid=cid, cls="Button", parent=2, enabled=True), 12)
            with self.assertRaises(ChangeConflict):
                unique(rows, cid=cid, cls="Edit", parent=2, enabled=True)
            with self.assertRaises(ChangeConflict):
                unique(rows, cid=cid)

    def test_unknown_roles(self):
        refs = references({})
        self.assertEqual(len(refs), 7)
        self.assertTrue(all(r["state"] == "unknown" for r in refs))

    def test_occluded(self):
        w = dict(x=0, y=0, width=10, height=10)
        for index in (0, 1, 2, 3):
            with self.assertRaises(ChangeConflict):
                unobstructed(dict(widgets=[w, w]), index)

    def test_decorated_card_requires_proved_selection_before_dialog(self):
        templates = Path(__file__).resolve().parents[1] / "templates"
        raw = next(templates.glob("bit_switch_*.bin")).read_bytes()
        obj = parse_clipboard_objects(raw)
        widget, = obj["widgets"]
        card = dict(widget, type="rectangle", type_id=4, class_name="CDrawObject")
        canvas = dict(widgets=[card, widget], project="Demo", window_no=obj["source_window"], scope="checked")
        with self.assertRaises(ChangeConflict):
            unobstructed(canvas, 2)
        view = dict(hwnd=7, root=6)
        ex, editor = Mock(), Mock()
        editor.click_target.return_value = view, (22, 18)
        editor.copy_selection.return_value = raw, 12
        with (patch.object(panels, "_editor", return_value=nullcontext((Mock(), Mock()))),
              patch.object(panels, "ChangeEditor", return_value=editor),
              patch.object(panels, "_object_scope", return_value="checked"),
              patch("win32gui.GetForegroundWindow", return_value=6),
              patch("win32gui.WindowFromPoint", return_value=7),
              patch.object(panels, "read_bit", return_value={"action":"复归型"}),
              patch.object(panels, "cancel") as cancel):
            result = panels.inspect_panel(ex, canvas, 2)
            self.assertEqual(result["action"], "复归型")
            editor.check_selection.assert_called_once()
            ex._open_widget_dialog.assert_called_once()
            cancel.assert_called_once()
            ex.reset_mock()
            editor.copy_selection.return_value = next(templates.glob("rectangle_*.bin")).read_bytes(), 14
            with self.assertRaises(ChangeConflict):
                panels.inspect_panel(ex, canvas, 2)
            ex._open_widget_dialog.assert_not_called()
            for conflict in (dict(card, type_id=23), dict(card, class_name="CPartObject"), widget):
                with self.subTest(conflict=conflict), self.assertRaisesRegex(ChangeConflict, "重叠"):
                    panels.inspect_panel(ex, dict(canvas, widgets=[conflict, widget]), 2)
            self.assertEqual(editor.click_target.call_count, 2)
