from collections import Counter
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from core import library_tree_selection as replay


class LibraryTreeSelectionTests(TestCase):
    def test_snapshot_expands_page_without_changing_filter_or_canvas_selection(self):
        import uiautomation as auto
        tree, edit, page, canvas = Mock(), Mock(), Mock(IsOffscreen=False), Mock()
        with (patch.object(replay, "_canvas_target", return_value=canvas),
              patch.object(replay.reader, "_window_directory", return_value=(tree, edit)),
              patch.object(replay.reader, "_checked_point", return_value=(50, 100)),
              patch.object(replay, "_items", side_effect=[(page, {}), (page, {"DW_0": Mock()})]),
              patch.object(auto, "Click")):
            self.assertEqual(replay.snapshot(Mock(), Mock(), {"window_no": 10}, 1), {"DW_0"})
        tree.SendKeys.assert_called_once_with("{Right}", waitTime=.12)
        edit.SendKeys.assert_not_called()
        canvas.SendKeys.assert_not_called()

    def test_flat_directory_uses_ids_within_the_active_page(self):
        names = ["9 : Other", "SB_0 (LB-14)", "10 : Page", "SB_0 (LB-14) (最下层)",
                 "SB_1 (LB-14)", "DW_0", "11 : Next", "TX_0"]
        nodes = [SimpleNamespace(Name=n, ControlTypeName="TreeItemControl") for n in names]
        auto = Mock()
        auto.WalkControl.return_value = [(n, 1) for n in nodes]
        page, entries = replay._items(auto, Mock(), 10)
        self.assertIs(page, nodes[2])
        self.assertEqual(list(entries), ["SB_0", "SB_1", "DW_0"])
        nodes[4].Name = "SB_0 (另一地址)"
        with self.assertRaisesRegex(RuntimeError, "唯一"):
            replay._items(auto, Mock(), 10)

    def test_moves_only_new_ids_even_with_identical_boxes_and_types(self):
        first = (5, 80, 85, 72, 38)
        second = (5, 170, 105, 72, 38)
        geometry = dict(SB_0=first, SB_1=second, SB_2=first, SB_3=second)
        tree = Mock()
        selected = None
        def pick(_, __, ___, tree_control, entries, key):
            nonlocal selected
            self.assertIs(tree_control, tree)
            selected = key
            return geometry[key]
        def move(_, __, ___, dx, dy):
            kind, x, y, w, h = geometry[selected]
            geometry[selected] = kind, x + dx, y + dy, w, h
        rows = dict.fromkeys(geometry)
        with (patch.object(replay, "_open_directory", return_value=(tree, rows)),
              patch.object(replay, "_items", return_value=(Mock(), rows)),
              patch.object(replay, "_pick", side_effect=pick) as click,
              patch.object(replay, "_move", side_effect=move) as nudge,
              patch.object(replay, "_single_geometry", side_effect=lambda *args: geometry[selected])):
            replay.move_new(Mock(), Mock(), {"window_no": 10}, frozenset(("SB_0", "SB_1")),
                            Counter((first, second)), 3, -2)
        self.assertEqual(nudge.call_count, 2)
        self.assertEqual({c.args[-1] for c in click.call_args_list}, {"SB_2", "SB_3"})
        self.assertEqual(geometry, dict(SB_0=first, SB_1=second, SB_2=(5, 83, 83, 72, 38),
                                        SB_3=(5, 173, 103, 72, 38)))

    def test_mismatched_id_or_shape_is_rejected_before_movement(self):
        before = frozenset(("SB_0",))
        geom = Counter({(5, 80, 85, 72, 38): 2})
        for ids in (["SB_3", "SB_1", "SB_2"], ["SB_0", "SB_1", "SB_2"]):
            with (self.subTest(ids=ids),
                  patch.object(replay, "_open_directory", return_value=(Mock(), dict.fromkeys(ids))),
                  patch.object(replay, "_pick", side_effect=[(5, 80, 85, 72, 38), (5, 99, 85, 72, 38)]),
                  patch.object(replay, "_move") as move, self.assertRaises(RuntimeError)):
                replay.move_new(Mock(), Mock(), {"window_no": 10}, before, geom, 3, 0)
            move.assert_not_called()
