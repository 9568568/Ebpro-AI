"""Replay the paired 421s S7 captures without an open editor or local project."""
from contextlib import ExitStack, nullcontext
from hashlib import sha256
from pathlib import Path
import struct
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile

from core import plc_profile as profile, plc_styled as styled
from core.ebpro_canvas_reader import parse_clipboard_objects
from core.ebpro_executor import EBProExecutor
from core.plc_batch import ExternalBatch, binding, verify_fast_bindings
from core.plc_driver_registry import checked_profiles


# Keep the requests independent of the manifests under test.
CASES = (
    (213, 60, "16-bit Signed", "DBn-10002", "DBn-1000002"),
    (121, 40, "32-bit Float", "DBDn-10008", "DBDn-1000012"),
    (121, 40, "16-bit Signed", "DBn-10004", "DBn-1000004"),
    (121, 40, "32-bit Signed", "DBDn-10016", "DBDn-1000016"),
    (192, 58, "切换开关", "M-110", "M-113"),
    (192, 58, "复归型", "M-100", "M-103"),
    (216, 57, "16-bit Signed", "DBn-10020", "DBn-1000020"),
    (216, 57, "32-bit Float", "DBDn-10024", "DBDn-1000024"),
    (216, 57, "32-bit Signed", "DBDn-10028", "DBDn-1000028"),
)


def request(row, sample=0):
    width, height, kind, *addresses = CASES[row]
    point = dict(device="BenchS7", address=addresses[sample], width=width, height=height,
                 x=60 + 300 * (row % 3) + 5 * sample, y=50 + 120 * (row // 3) + 8 * sample)
    if width == 192:
        label, active = ("使能关", "使能开") if row == 4 else ("按住点动", "点动中")
        props = dict(label_font="黑体", label_size=20, label_color="#FFFFFF", label_color_state_1="#9BFFE6",
                     label_horizontal_position="center", label_vertical_position="center", label_text_align="center",
                     use_picture=False, use_vector=False, label_state_1=active)
        return dict(point, type="bit_switch", label=label, mode=kind, blob_properties=props)
    props = dict(data_format=kind, input_enabled=width == 216, integer_digits=4,
                 decimal_places=int(kind == "32-bit Float"), font_size={121:18, 213:32, 216:24}[width],
                 device_min=0, device_max=9999, font_color="#123247" if width == 121 else "#006F76",
                 use_vector=False, draw_interior=False, draw_frame=False, text_alignment="center",
                 horizontal_position="center", vertical_position="center")
    if width == 216:
        props["use_popup_keypad"] = True
    return dict(point, type="numeric", blob_properties=props)


def flipped(data, pos):
    buf = bytearray(data)
    buf[pos] ^= 1
    return bytes(buf)


class StyledS7(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profiles, _ = checked_profiles()
        with ZipFile(Path(__file__).parent / "fixtures" / "421s_s7_styles.zip") as archive:
            cls.pairs = [tuple(archive.read(f"sample-{n}-{i}.raw") for n in range(2)) for i in range(len(CASES))]

    def setUp(self):
        self.ex = EBProExecutor(base_x=20, base_y=20)
        self.ex.paste_index = 7
        cache = profile.batch_resources()
        cache.__enter__()
        self.addCleanup(cache.__exit__, None, None, None)

    def test_nine_variants_replay_both_directions_with_exact_geometry(self):
        resources = [p for p in self.profiles if p.get("styles")]
        self.assertEqual(len(resources), 8)
        seen = set()
        for row, pair in enumerate(self.pairs):
            with self.subTest(row=row):
                first, second = [self.ex._validate_widget(request(row, n)) for n in range(2)]
                p = profile.match(first, self.profiles, signature="dd0100")
                self.assertEqual(p, profile.match(second, self.profiles))
                style = p["style"]
                self.assertEqual(style["samples"], tuple(sha256(raw).hexdigest() for raw in pair))
                seen.add(style["protected"])
                for a, b, source, target in ((first, second, *pair), (second, first, *reversed(pair))):
                    old, new = (w["address"].split("-")[1] for w in (a, b))
                    moved = profile.encode(p, source, profile.frame(self.ex, a), profile.frame(self.ex, b),
                                           a["device"], old, new)
                    # Skip the session-specific copy ID and source window handle.
                    self.assertEqual(moved[:2] + moved[6:10] + moved[14:], target[:2] + target[6:10] + target[14:])
                    actual, = parse_clipboard_objects(moved, fields=True)["widgets"]
                    for key in ("type", "device", "address", "x", "y", "width", "height"):
                        self.assertEqual(actual[key], b[key])
                    if b["type"] == "numeric":
                        for key in ("data_format", "input_enabled"):
                            self.assertEqual(actual["blob_properties"][key], b["blob_properties"][key])
                    else:
                        self.assertEqual(actual["mode"], b["mode"])
        self.assertEqual(len(seen), 9)
        self.assertEqual(seen, {s["protected"] for p in resources for s in p["styles"]})

    def test_interleaved_variants_need_independent_live_seeds(self):
        first = [request(i) for i in range(len(CASES))]
        second = [request(i, 1) for i in range(len(CASES))]
        self.assertFalse(ExternalBatch(first).groups)
        batch = ExternalBatch(first + second)
        self.assertEqual(len(batch.groups), 9)
        scope = (1, "Demo", 10)
        for i, (a, b) in enumerate(zip(first, second)):
            with self.subTest(row=i):
                batch.begin(a, scope)
                self.assertTrue(batch.needs_sample())
                self.assertIsNone(batch.encode(self.ex, b, scope))
                self.assertIsNone(self.ex._extract_native_clipboard_blob(a, paste_index=3))
                raw, expected = self.pairs[i]
                batch.remember(self.ex, a, raw, scope)
                self.assertFalse(batch.needs_sample())
                self.assertEqual(batch.encode(self.ex, b, scope)[14:], expected[14:])
                verify_fast_bindings([b], expected, batch=batch)
                with self.assertRaises(RuntimeError):
                    verify_fast_bindings([b], flipped(expected, -1), batch=batch)
                self.assertIsNone(batch.encode(self.ex, dict(b, device="BenchOther"), scope))
        batch.begin(second[0], (1, "Demo", 11))
        self.assertTrue(batch.needs_sample())
        self.assertFalse(batch.seeds)
        self.assertFalse(batch.predictions)

    def test_protected_bytes_selector_dimensions_and_every_anchor_are_checked(self):
        for i, (raw, _) in enumerate(self.pairs):
            w = request(i)
            p = profile.match(w, self.profiles)
            frame = profile.frame(self.ex, w)
            _, body, slots = profile.single(raw, w["type"], w["device"])
            offset = slots[4].text
            tail = len(raw) - len(body) + slots[4].end
            selector = len(raw) - len(body) + slots[4].start - 3
            for pos in (selector, selector + 1, selector + 2, tail+p["shape"]["rect"]+8, len(raw)-1,
                        *(tail + anchor[0] for anchor in p["style"]["anchors"])):
                with self.subTest(row=i, pos=pos):
                    damaged = flipped(raw, pos)
                    with self.assertRaises(ValueError):
                        styled.confirm(p, damaged, frame, w["device"], offset)
                    with self.assertRaises(ValueError):
                        profile.encode(p, damaged, frame, frame, w["device"], offset, offset)
                    obj, = parse_clipboard_objects(damaged, fields=True)["widgets"]
                    if pos == selector:
                        # Flipping bit zero changes one known 421s selector
                        # to another. Only the observed area may be reported.
                        area = {"DBn": "DBDn", "DBDn": "DBn", "M": "Q"}[p["area"]]
                        self.assertEqual(obj.get("address"), f"{area}-{offset}")
                    else:
                        # Auxiliary selectors remain protected by confirm
                        # and encode above, independently of primary reads.
                        self.assertEqual(obj.get("address"), w["address"])
            truncated = raw[:tail + p["style"]["anchors"][-1][0] + 7]
            with self.assertRaises(ValueError):
                styled.confirm(p, truncated, frame, w["device"], offset)
            with self.assertRaises(ValueError):
                profile.encode(p, raw, frame, frame[:39], w["device"], offset, offset)
            wrong = bytearray(frame)
            struct.pack_into("<i", wrong, 32, w["x"] + w["width"])
            with self.assertRaises(ValueError):
                profile.encode(p, raw, frame, wrong, w["device"], offset, offset)

    def test_same_area_address_edit_retains_native_limits_precision_and_notification(self):
        from core import canvas_changes as changes
        from core.bit_lamp_blob import _string_record

        def canvas(raw):
            parsed = parse_clipboard_objects(raw, fields=True)
            parsed.update(mode="native", window_no=parsed["source_window"], project="Bench")
            return changes.identify(parsed, "scope", raw)

        source, _ = self.pairs[6]
        _, body, slots = profile.single(source, "numeric", "BenchS7")
        start = len(source) - len(body)
        # Grow just the primary offset, leaving every following field intact.
        changed = (source[:start + slots[4].start] + _string_record("500020", "address")
                   + source[start + slots[4].end:])
        before = canvas(source)
        entry = dict(action="update_object", expected={"count": 1},
                     changes={"device": "BenchS7", "address": "DBn-500020"})
        changes._check_object_result(self.ex, before, canvas(changed), 0, entry)
        self.assertEqual(entry["readback"]["address"], "DBn-500020")
        _, body, slots = profile.single(changed, "numeric", "BenchS7")
        start = len(changed) - len(body)
        fields = body.index(struct.pack("<BBdd", 4, 0, 0, 9999))
        for pos in (fields + 1, fields + 2, fields + 10, slots[5].end - 2,
                    slots[4].start - 2, slots[4].start - 1, slots[6].end - 2):
            with self.subTest(pos=pos):
                after = canvas(flipped(changed, start + pos))
                self.assertEqual(after["widgets"][0]["address"], "DBn-500020")
                with self.assertRaisesRegex(changes.ChangeConflict, "主偏移"):
                    changes._check_object_result(self.ex, before, after, 0, entry)

    def test_singleton_requires_real_binding_and_a_second_selection(self):
        # Even with no eligible followers, a successful paste only proves
        # insertion of the local template. Only the second copy proves binding.
        for i, incorrect in ((1, False), (4, False), (7, True)):
            w = request(i)
            raw, _ = self.pairs[i]
            main, editor = Mock(), Mock()
            main.WindowControl.return_value.Exists.return_value = False
            with self.subTest(row=i), ExitStack() as stack:
                for name, result in (("_ui_context", nullcontext()), ("_main_window", main),
                                     ("_activate", None), ("_focus_canvas", None),
                                     ("_checked_editor_hwnd", 1), ("_blob_paste_target", main)):
                    stack.enter_context(patch.object(self.ex, name, return_value=result))
                stack.enter_context(patch("core.ebpro_native_bridge.is_native_bridge_available", return_value=True))
                stack.enter_context(patch("core.ebpro_canvas_reader.read_active_canvas",
                                          return_value={"plc_devices": {"BenchS7": {"driver": "s7"}}}))
                stack.enter_context(patch("core.ebpro_change_editor.ChangeEditor", return_value=editor))
                sent = stack.enter_context(patch.object(self.ex, "_send_standard_paste", return_value=True))
                selects = stack.enter_context(patch.object(self.ex, "_select_new_device_widget", side_effect=[
                    (w, profile.frame(self.ex, w)), (w, flipped(raw, -1) if incorrect else raw)]))
                if incorrect:
                    with self.assertRaises(RuntimeError) as failed:
                        self.ex.place_single_widget(w, window_no=10)
                    self.assertTrue(failed.exception.widget_inserted)
                else:
                    self.assertTrue(self.ex.place_single_widget(w, window_no=10))
                sent.assert_called_once()
                local = parse_clipboard_objects(sent.call_args.args[2][0][1], fields=True)["widgets"][0]
                self.assertEqual(local["device"], "Local HMI")
                self.assertEqual(local["address"], "LB-0" if i == 4 else "LW-0")
                editor.edit_selected.assert_called_once_with(
                    "update_object", {"address": w["address"], "device": w["device"]}, w)
                self.assertEqual(selects.call_count, 2)

    def test_failed_seed_never_authorizes_a_follower(self):
        first, second = request(7), request(7, 1)
        batch = ExternalBatch([first, second])
        batch.begin(first, 10)
        with self.assertRaises(ValueError):
            batch.remember(self.ex, first, flipped(self.pairs[7][0], -1), 10)
        self.assertFalse(batch.seeds)
        self.assertIsNone(batch.encode(self.ex, second, 10))
        self.assertTrue(self.ex._uses_selected_dialog(second))

    def test_unknown_styles_bindings_and_driver_changes_fail_closed(self):
        for i in (1, 4, 7):
            w = request(i)
            self.assertIsNone(profile.match(w, self.profiles, signature="500200"))
            bad = [dict(w, width=w["width"]+1), dict(w, description="RunFlag"), dict(w, label_tag="RunFlag"),
                   dict(w, properties={}), dict(w, device="Local HMI"), dict(w, label="RunFlag")]
            bad.extend(dict(w, address=a) for a in (("M-10001", "M-01") if i == 4 else
                                                    ("DBDn-30004", "DBDn-10001", "DBDn-1009998")))
            changes = ({"label_size":21, "label_state_1":"RunFlag", "use_vector":0} if i == 4 else
                       {"input_enabled":int(i == 7), "font_size":{}, "device_max":10000, "decimal_places":2})
            bad.extend(dict(w, blob_properties={**w["blob_properties"], k:v}) for k,v in changes.items())
            for item in bad:
                with self.subTest(row=i, address=item["address"]):
                    self.assertIsNone(profile.match(item, self.profiles))
                    self.assertIsNone(binding(item, self.profiles))
                    if item["device"] != "Local HMI":
                        with self.assertRaises(ValueError):
                            self.ex._validate_widget(item)
            with (patch("core.ebpro_native_bridge.is_native_bridge_available", return_value=True),
                  patch("core.ebpro_canvas_reader.read_active_canvas",
                        return_value=dict(plc_devices={"BenchS7":dict(driver="xd")})),
                  self.assertRaises(ValueError)):
                self.ex._resolve_register_widgets([w])
        for item in (dict(request(1), device=2), {k:v for k,v in request(1).items() if k != "width"}):
            with self.assertRaises(ValueError):
                self.ex._validate_widget(item)

    def test_style_evidence_cannot_relax_measurements_or_behavior(self):
        for i in (0, 4):
            p = profile.match(request(i), self.profiles)
            style = p["style"]
            anchors = style["anchors"]
            bad = [dict(errors=(False, 0)), dict(errors=(1, 0)), dict(samples=(style["samples"][0],)*2),
                   dict(size=(True, 60)), dict(protected="invalid"), dict(anchors=()),
                   dict(anchors=((p["shape"]["rect"]+15, 0, 0), *anchors[1:])),
                   dict(anchors=((anchors[0][0], style["size"][0], 0), *anchors[1:]))]
            if i == 4:
                bad += [dict(anchors=(anchors[0], anchors[0])), dict(fields=dict(style["fields"], mode="复归型"))]
            else:
                props = style["fields"]["blob_properties"]
                bad += [dict(fields={"blob_properties":dict(props, **change)}) for change in
                        (dict(device_min=False), dict(input_enabled=True), dict(data_format="32-bit Float"))]
            for change in bad:
                with self.subTest(change=change), self.assertRaises(ValueError):
                    styled.validate(p, dict(style, **change))
