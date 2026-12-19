"""Label calibration, scope and placement receipts through the shared executor."""
from contextlib import ExitStack, nullcontext
import unittest
from unittest.mock import MagicMock, patch

from core.ebpro_executor import EBProExecutor
from core import ebpro_native_bridge as editor_access, label_tag_batch, label_tag_blob


def lamp(i, tag=None, **options):
    return {"type": "bit_lamp", "label_tag": tag or f"Caption{i % 3}", "address": f"LB-{i}",
            "x": 10 + i % 8 * 100, "y": 10 + i // 8 * 60, "width": 80, "height": 45, **options}


class LabelBatchTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.executor = ex = EBProExecutor()
        self.main = main = MagicMock(ProcessId=12, NativeWindowHandle=32)
        self.scope = (12, 32, "Training", 4)
        main.WindowControl.return_value.Exists.return_value = False
        for name, result in {"_ui_context": nullcontext(), "_main_window": main, "_checked_editor_hwnd": 32,
                             "_standard_paste_selected": False, "_require_no_modal": None, "_activate": None,
                             "_focus_canvas": None, "_register_addresses": None, "_external_scope": self.scope,
                             "_blob_paste_target": main}.items():
            self.stack.enter_context(patch.object(ex, name, return_value=result))
        self.codec = self.stack.enter_context(patch.object(label_tag_batch, "label_tag_blob"))
        self.codec.QUALIFIED_TYPES = {"bit_lamp", "word_lamp"}
        self.codec.register_group.side_effect = label_tag_blob.register_group
        self.codec.calibrate.return_value = "calibration"
        self.codec.encode.side_effect = lambda seed, *, frame, widget, entry: widget["address"].encode()
        self.entries = [{"name": f"Caption{i}", "states": [[f"状态{i}", "On"], ["Off", ""]]} for i in range(3)]
        self.read = self.stack.enter_context(patch.object(ex, "read_label_library", return_value={
            "entries": self.entries, "languages": ["默认", "English"]}))
        self.fonts = self.stack.enter_context(patch("core.label_language_fonts.read_language_fonts",
                                                   return_value=("Arial", "Arial")))
        self.stack.enter_context(patch("core.ebpro_canvas_reader._editor", return_value=nullcontext((None, main))))
        self.stack.enter_context(patch("core.ebpro_canvas_reader.read_active_canvas", return_value={"plc_devices": {}}))
        self.stack.enter_context(patch.object(ex, "_prepare_payloads", return_value=[(1, b"template")]))
        self.standard = self.stack.enter_context(patch.object(ex, "_send_standard_paste", return_value=True))
        self.stack.enter_context(patch.object(ex, "_select_new_device_widget",
                                              side_effect=lambda port, w, n: (w, b"original copy")))
        self.port = self.stack.enter_context(patch("core.ebpro_change_editor.ChangeEditor")).return_value
        self.port.edit_selected.side_effect = lambda action, fields, w: (w, b"verified copy")
        self.stack.enter_context(patch("core.ebpro_executor.ensure_editor_paste_cache"))
        self.stack.enter_context(patch("core.ebpro_native_bridge.switch_window_native"))
        self.stack.enter_context(patch("core.ebpro_native_bridge.read_canvas_native", return_value=b"mock canvas"))
        self.verify = self.stack.enter_context(patch("core.plc_batch.verify_fast_bindings"))
        self.stack.enter_context(patch("core.ebpro_canvas_reader.switch_project_window"))
        self.paste = self.stack.enter_context(patch("core.ebpro_native_bridge.paste_blobs_native"))
        self.paste.side_effect = lambda pid, path, blobs, **kw: {"pasted": len(blobs), "active_window": 10}

    def place(self, widgets):
        return self.executor.place_widgets(widgets, lambda msg: None, window_no=10)

    def test_calibrates_once_per_group_and_chunks_in_request_order(self):
        items = [lamp(i) for i in range(43)] + [lamp(i, type="word_lamp", address=f"LW-{i}") for i in range(2)]
        result = self.place(items)
        self.assertEqual((result["label_fast_count"], result["label_dialog_count"], result["count"]), (43, 2, 45))
        self.assertEqual(self.codec.calibrate.call_count, 2)
        for call in self.codec.calibrate.call_args_list:
            self.assertEqual((call.kwargs["plain"], call.kwargs["bound"]), (b"original copy", b"verified copy"))
        self.read.assert_called_once_with()
        self.assertEqual(self.port.edit_selected.call_count, 2)
        self.assertEqual([c.args[2] for c in self.paste.call_args_list],
                         [[w["address"].encode() for w in items[1:41]], [b"LB-41", b"LB-42"], [b"LW-1"]])
        self.assertIsNone(self.executor._label_batch)

    def test_changed_project_and_missing_library_entry_prevent_fast_write(self):
        with self.assertRaisesRegex(ValueError, "Missing"):
            self.place([lamp(0), lamp(1, "Missing")])
        self.standard.assert_not_called()
        self.paste.assert_not_called()
        self.assertIsNone(self.executor._label_batch)
        # The scope changes after the verified sample but before encoding the remainder.
        self.executor._external_scope.side_effect = [self.scope, self.scope, self.scope, (8, 9, "Other", 11)]
        with self.assertRaisesRegex(RuntimeError, "窗口已变化"):
            self.place([lamp(0), lamp(1)])
        self.paste.assert_not_called()
        self.assertIsNone(self.executor._label_batch)

    def test_unqualified_styles_external_addresses_singles_and_bad_seed_keep_dialogs(self):
        items = [lamp(0), lamp(1), lamp(2, blob_properties={"label_size": 16}),
                 lamp(3, device="Training PLC", address="Rack.Lamp"), lamp(4, type="word_lamp", address="LW-4")]
        self.codec.calibrate.return_value = None
        result = self.place(items)
        self.assertEqual((result["label_fast_count"], result["label_dialog_count"]), (0, 5))
        self.assertEqual(self.codec.calibrate.call_count, 2)
        self.paste.assert_not_called()
        self.assertEqual(self.port.edit_selected.call_count, 5)

    def test_an_unmatched_copy_can_be_followed_by_a_verified_seed(self):
        self.codec.calibrate.side_effect = [None, "verified"]
        result = self.place([lamp(0), lamp(0, x=111), lamp(1), lamp(2)])
        self.assertEqual((result["label_dialog_count"], result["label_fast_count"]), (3, 1))
        self.paste.assert_called_once()
        self.assertEqual(self.standard.call_count, 3)

    def test_unknown_language_fonts_keep_the_existing_property_path(self):
        self.fonts.return_value = None
        result = self.place([lamp(0), lamp(1)])
        self.assertEqual((result["label_dialog_count"], result["label_fast_count"]), (2, 0))
        self.fonts.assert_called_once()
        self.codec.calibrate.assert_not_called()

    def test_explicit_local_device_and_implicit_local_address_share_calibration(self):
        result = self.place([lamp(0, device="Local HMI"), lamp(1, address="Local HMI:LB-1"), lamp(2)])
        self.assertEqual((result["label_dialog_count"], result["label_fast_count"]), (1, 2))
        self.assertEqual(self.paste.call_args.args[2], [b"LB-1", b"LB-2"])

    def test_local_and_two_named_register_devices_use_separate_confirmed_samples(self):
        def external(i, name):
            return lamp(i, device=name, address=f"0x-{i + 1}")

        self.codec.calibrate.side_effect = lambda kind, **w: w["seed_widget"].get("device", "local")
        self.codec.encode.side_effect = lambda seed, *, frame, widget, entry: (
            seed + "/" + widget["address"]).encode()
        result = self.place([lamp(0), external(1, "LineA"), external(2, "LineB"), lamp(3),
                             external(4, "LineB"), external(5, "LineA"),
                             lamp(6, device="LineA", address="Rack.Signal")])
        self.assertEqual((result["label_dialog_count"], result["label_fast_count"]), (4, 3))
        self.assertEqual([call.args[0] for call in self.codec.calibrate.call_args_list], ["bit_lamp"] * 3)
        self.assertEqual(self.paste.call_args.args[2], [b"local/LB-3", b"LineB/0x-5", b"LineA/0x-6"])
        self.assertEqual([w["device"] for w in self.verify.call_args.args[0]], ["LineB", "LineA"])
        self.assertEqual(self.port.edit_selected.call_args.args[1]["address"], "Rack.Signal")

    def test_register_driver_without_confirmed_bytes_keeps_dialogs_in_a_mixed_batch(self):
        self.codec.calibrate.side_effect = lambda kind, **params: (
            None if params["seed_widget"].get("device") else "local")
        result = self.place([lamp(0), lamp(1, device="Other", address="0x-19"), lamp(2),
                             lamp(3, device="Other", address="0x-20")])
        self.assertEqual((result["label_dialog_count"], result["label_fast_count"]), (3, 1))
        self.assertEqual(self.paste.call_args.args[2], [b"LB-2"])

    def test_identical_display_uses_original_picker_and_never_the_fast_encoder(self):
        self.entries[:] = [{"name": "A", "states": [["B : C"]]}, {"name": "A : B", "states": [["C"]]}]
        result = self.place([lamp(0, "A"), lamp(1, "A : B")])
        self.assertEqual(result["label_dialog_count"], 2)
        self.assertEqual([call.args[1]["label_tag"] for call in self.port.edit_selected.call_args_list], ["A", "A : B"])
        self.codec.calibrate.assert_not_called()
        self.paste.assert_not_called()

    def test_library_names_differing_only_by_case_are_not_chosen_silently(self):
        self.entries.append({"name": "cAPTION0", "states": [["Other"]]})
        with self.assertRaisesRegex(ValueError, "Caption0"):
            self.place([lamp(0), lamp(1)])
        self.standard.assert_not_called()
        self.codec.calibrate.assert_not_called()

    def test_missing_channel_before_write_falls_back_partial_write_is_not_replayed(self):
        self.paste.side_effect = editor_access.NativeOperationUnavailable("暂时不可用")
        result = self.place([lamp(0), lamp(1), lamp(2)])
        self.assertEqual((result["mode"], result["label_fast_count"], result["label_dialog_count"]),
                         ("clipboard", 0, 3))
        self.standard.reset_mock()
        partial = RuntimeError("批次中断")
        partial.pasted_count = 1
        self.paste.side_effect = partial
        with self.assertRaisesRegex(RuntimeError, "批次中断"):
            self.place([lamp(0), lamp(1), lamp(2)])
        self.standard.assert_called_once()
        self.assertIsNone(self.executor._label_batch)

    def test_standard_only_and_unconfirmed_are_counted_as_observed(self):
        self.executor._standard_paste_selected.return_value = True
        self.standard.side_effect = [True, False]
        result = self.place([lamp(0), lamp(1)])
        self.assertEqual((result["state"], result["label_fast_count"], result["label_dialog_count"]),
                         ("pending", 0, 1))
        self.read.assert_not_called()
        self.paste.assert_not_called()

    def test_independent_external_and_label_calibrations_share_request_order(self):
        first, second = ({**lamp(i), "device": "Training PLC", "address": f"Rack.Signal{i}"}
                         for i in range(2))
        del first["label_tag"], second["label_tag"]
        external = MagicMock(groups={"run": [first, second]}, seeds={}, scope=self.scope, fast_count=0, dialog_count=0)
        external.needs_sample.side_effect = lambda: external.current and not external.seeds
        external.begin.side_effect = lambda w, scope: setattr(external, "current", w.get("device"))
        external.remember.side_effect = lambda *args: external.seeds.update(run=True)
        external.encode.side_effect = lambda e, w, scope: w["address"].encode() if w.get("device") else None
        with patch("core.plc_batch.ExternalBatch", return_value=external):
            result = self.place([lamp(0), first, lamp(1), second])
        self.assertEqual([result[k] for k in ("label_fast_count", "label_dialog_count",
                                              "external_fast_count", "external_dialog_count")], [1, 1, 1, 1])
        self.assertEqual([c.args[2] for c in self.paste.call_args_list], [[b"LB-1", b"Rack.Signal1"]])
