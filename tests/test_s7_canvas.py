"""Read-only S7 preview with generated template records and mock editor sessions."""
import asyncio
from contextlib import nullcontext
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

from core.canvas_changes import ChangeConflict, digest, identify
from core import ebpro_canvas_reader as reader
from core.ebpro_canvas_reader import parse_clipboard_objects
from core.ebpro_executor import EBProExecutor
from core.hmi_backend import WeintekBackend
from core.local_selection import selection
from core.plc_tags import PLCTagStore
from core.s7_bindings import S7Preview, preview_s7_bindings
from server.api_mcp_server import create_app


TARGET = {"project": "Practice.emtp", "window_no": 30}
ROUTE = "/api/tags/preview-s7"
DEMO = """Name,Device,Address,Type,Comment,Access
Feedback,DemoA,M0.0,BOOL,运行反馈,RO
Command,DemoA,DB3.DBX0.1,BOOL,启动命令,RW
Actual,DemoA,IW20,INT,实际速度,RO
Target,DemoA,DB1.DBD4,REAL,目标速度,RW
Other,DemoB,Q0.0,BOOL,运行反馈,RW
"""


def page(*entries):
    """Synthetic readback metadata for cases without calibrated records."""
    widgets = [dict({"type": "bit_lamp", "x": 30*i, "y": 10, "width": 25, "height": 24,
                     "device": "Local HMI", "address": f"LB-{i}"}, **entry)
               for i, entry in enumerate(entries)]
    data = dict(**TARGET, scope="DemoInstance", snapshot=digest(widgets))
    for i, widget in enumerate(widgets):
        widget["object_ref"] = dict(**data, fingerprint=digest(widget), layer=i)
    return dict(**data, verified_objects=True, count=len(widgets), widgets=widgets)


class S7CanvasTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = PLCTagStore(tmp.name)
        source = Path(tmp.name) / "demo.csv"
        source.write_text(DEMO, encoding="utf-8")
        self.table_id = self.store.import_file(source.name, address_mode="s7_absolute")["table_id"]
        self.executor = EBProExecutor()
        self.executor.asset_inbox = self.store.inbox
        self.params = dict(device="DemoA", addressing="absolute", tag_table=self.table_id)

    def template(self, kind, description, address, **props):
        widget = dict(type=kind, description=description, address=address, x=10, y=14,
                      width=192, height=45, blob_properties=props)
        if kind == "bit_switch":
            widget["mode"] = "复归型"
        payload = self.executor._prepare_payloads(self.executor._validate_widget(widget),
                                                   absolute=True, stamp_clipboard_id=False)[0][1]
        actual = dict(parse_clipboard_objects(payload, fields=True), **TARGET)
        return identify(actual, "DemoScope", payload)

    def preview(self, canvas, **target):
        original = deepcopy(canvas)
        read = Mock(return_value=canvas)
        result = preview_s7_bindings(self.store, S7Preview(**self.params, canvas={**TARGET, **target}),
                                     read_canvas=read)
        read.assert_called_once()
        self.assertEqual(read.call_args.kwargs["expected_page"], ("Practice.emtp", 30))
        self.assertEqual(original, canvas)
        self.assertTrue(result["preview_only"])
        self.assertFalse(result["editor_verified"])
        return result

    def test_real_template_records_preserve_existing_binding_and_reference(self):
        for kind, desc, address, props, expected in [
            ("bit_lamp", "Feedback", "LB-14", {}, "M-0"),
            ("bit_switch", "启动命令", "LB-18", {}, "DBnBit-300001"),
            ("numeric", "实际速度", "LW-17", dict(input_enabled=False, data_format="16-bit Signed"), "IW-20"),
            ("numeric", "Target", "LW-22", dict(input_enabled=True, data_format="32-bit Float"), "DBDn-10004"),
        ]:
            with self.subTest(kind=kind, desc=desc):
                canvas = self.template(kind, desc, address, **props)
                result = self.preview(canvas)
                self.assertEqual(result["counts"], {"candidate": 1})
                row, = result["rows"]
                self.assertEqual(row["object_ref"], canvas["widgets"][0]["object_ref"])
                self.assertEqual(row["current"]["device"], "Local HMI")
                self.assertEqual(row["current"]["address"], address)
                self.assertEqual(row["matched_from"], "description")
                self.assertEqual(row["address"], expected)
                self.assertFalse(row["same_binding"])
                if props:
                    self.assertEqual(row["writing"], props["input_enabled"])
                if kind == "bit_switch":
                    self.assertEqual(row["current"]["mode"], "复归型")

    def test_conflicting_captions_and_exact_object_override(self):
        canvas = page(dict(type="rectangle"), dict(description="Feedback", label="启动命令"),
                      dict(label="运行反馈", device="DemoA", address="M-0"), dict(type="text"))
        result = self.preview(canvas)
        self.assertEqual(result["canvas"]["skipped"], {"rectangle": 1, "text": 1})
        self.assertEqual(result["canvas"]["count"], 4)
        first, second = result["rows"]
        self.assertEqual((first["index"], first["canvas_index"]), (1, 2))
        self.assertEqual(first["status"], "ambiguous")
        self.assertEqual(set(first["candidates"]), {"Feedback", "Command"})
        self.assertTrue(second["same_binding"])
        self.assertEqual(second["matched_from"], "label")
        override = dict(object_ref=first["object_ref"], tag="Command")
        selected = self.preview(canvas, overrides=[override])["rows"][0]
        self.assertEqual((selected["matched_from"], selected["tag"]), ("tag", "Command"))
        unknown = self.preview(canvas, overrides=[dict(override, tag="invalid")])["rows"][0]
        self.assertEqual(unknown["status"], "unmatched")
        with self.assertRaisesRegex(ValueError, "一次"):
            self.preview(canvas, overrides=[override, override])

    def test_unverified_or_incomplete_readback_never_invents_original_fields(self):
        canvas = self.template("bit_lamp", "Feedback", "LB-4", image="none")
        self.assertFalse(canvas["verified_objects"])
        row, = self.preview(canvas)["rows"]
        self.assertEqual(row["status"], "unverified")
        self.assertEqual(row["review_names"], ["Feedback"])
        self.assertNotIn("object_ref", row)
        self.assertNotIn("address", row)
        self.assertNotIn("binding_tag", row)
        with self.assertRaises(ChangeConflict):
            self.preview(canvas, overrides=[dict(object_ref=canvas["widgets"][0]["object_ref"], tag="Feedback")])
        controls = page(dict(type="numeric", description="Actual"),
                        dict(type="numeric", description="Target", blob_properties={"input_enabled": True}),
                        dict(device=None, description="Feedback"), dict(address=None, description="Feedback"))
        self.assertEqual(self.preview(controls)["counts"], {"unverified": 4})
        partial = self.preview(page(dict(type=None), dict(description="Feedback")))
        self.assertEqual(partial["canvas"]["skipped"], {"unknown": 1})
        self.assertFalse(partial["canvas"]["verified_objects"])
        self.assertEqual(partial["counts"], {"unverified": 1})

    def test_ambiguous_identity_wrong_snapshot_and_wrong_instance(self):
        canvas = page(dict(description="Feedback"), dict(description="Feedback"))
        for field in ("project", "scope", "snapshot", "fingerprint", "layer", "window_no"):
            original = canvas["widgets"][0]["object_ref"]
            tampered = dict(original)
            tampered[field] = False if field == "layer" else "changed"
            with self.subTest(field=field), self.assertRaises(ChangeConflict):
                self.preview(canvas, overrides=[dict(object_ref=tampered, tag="Command")])
        for target in (dict(project="Other"), dict(window_no=31), dict(scope="old", snapshot=canvas["snapshot"]),
                       dict(scope=canvas["scope"], snapshot="old")):
            with self.subTest(target=target), self.assertRaises(ChangeConflict):
                self.preview(canvas, **target)
        canvas["widgets"][1]["x"] = canvas["widgets"][0]["x"]
        self.assertEqual(self.preview(canvas)["counts"], {"unverified": 2})

    def test_reject_partial_results_and_overflow_but_allow_verified_empty(self):
        self.assertEqual(self.preview(page())["rows"], [])
        self.assertEqual(self.preview(page(dict(type="text")))["canvas"]["skipped"], {"text": 1})
        for bad in (None, dict(page(), count=1), dict(page(), ok=False), dict(page(), widgets=[None], count=1)):
            with self.assertRaises(RuntimeError):
                self.preview(bad)
        with self.assertRaisesRegex(ValueError, "1024"):
            self.preview(page(*[dict(label="Feedback") for _ in range(1025)]))

    def test_large_page_flags_conflicts_across_500_row_boundary(self):
        canvas = page(*[dict(type="bit_switch", label="Command") for _ in range(1024)])
        report = self.preview(canvas)
        self.assertEqual(report["counts"], {"conflict": 1024})
        for row in report["rows"]:
            self.assertNotIn("binding_tag", row)
            self.assertEqual(row["conflict_count"], 1023)
            self.assertEqual(len(row["conflicts_with"]), 8)
            self.assertNotIn(row["index"], row["conflicts_with"])
        self.assertEqual(report["rows"][1023]["conflicts_with"], list(range(1, 9)))

    def test_nearby_captions_are_review_hints_only(self):
        canvas = page(dict(type="text", x=4, y=50, width=64, label="运行反馈"),
                      dict(type="text", x=86, y=10, width=68, label="启动命令"),
                      dict(type="bit_switch", x=80, y=50, width=88))
        row, = self.preview(canvas)["rows"]
        self.assertEqual(row["status"], "unmatched")
        self.assertNotIn("binding_tag", row)
        self.assertNotIn("address", row)
        self.assertEqual([(h["side"], h["gap_px"], h["review_names"]) for h in row["caption_hints"]],
                         [("left", 12, ["Feedback"]), ("above", 16, ["Command"])])
        override = dict(object_ref=row["object_ref"], tag="Missing")
        ignored, = self.preview(canvas, overrides=[override])["rows"]
        self.assertEqual(ignored["status"], "unmatched")
        self.assertNotIn("caption_hints", ignored)
        override["tag"] = "Feedback"
        blocked, = self.preview(canvas, overrides=[override])["rows"]
        self.assertEqual(blocked["status"], "blocked")
        self.assertNotIn("caption_hints", blocked)

    def test_do_not_skip_nearer_controls_ties_or_invalid_geometry(self):
        for other in [dict(type="text", label="No match", x=50, width=18),
                      dict(type="picture", x=55, width=16),
                      dict(type="text", label="Command", x=5, width=35)]:
            canvas = page(dict(type="text", label="Feedback", x=0, width=40), other,
                          dict(type="bit_lamp", x=80))
            with self.subTest(other=other):
                self.assertNotIn("caption_hints", self.preview(canvas)["rows"][0])
        for x,y in [(0, 110), (500, 10), (None, 10)]:
            canvas = page(dict(type="text", label="Feedback", x=0, width=40),
                          dict(type="bit_lamp", x=x, y=y))
            self.assertNotIn("caption_hints", self.preview(canvas)["rows"][0])

    def test_static_caption_from_template_records_is_not_an_explicit_tag(self):
        blobs=[]
        for item in [dict(type="text", label="运行反馈", x=4, width=70),
                     dict(type="bit_lamp", address="LB-25", x=90, width=56)]:
            w = dict(item, y=30, height=32, blob_properties={})
            blobs.append(self.executor._prepare_payloads(self.executor._validate_widget(w), absolute=True,
                                                         stamp_clipboard_id=False)[0][1])
        raw = selection(blobs)
        canvas = identify(dict(parse_clipboard_objects(raw, fields=True), **TARGET), "DemoScope", raw)
        row, = self.preview(canvas)["rows"]
        self.assertNotIn("binding_tag", row)
        self.assertEqual(row["caption_hints"][0]["review_names"], ["Feedback"])

    def test_missing_or_mixed_sources_never_touch_editor(self):
        read = Mock(side_effect=AssertionError("unexpected read"))
        for args in ({}, dict(canvas=TARGET, controls=[dict(type="bit_lamp")]),
                     dict(canvas={"window_no": 30}), dict(canvas=dict(TARGET, scope="no snapshot")),
                     dict(canvas=dict(TARGET, widgets=[])), dict(canvas=dict(TARGET, window_no=True))):
            with self.subTest(args=args), self.assertRaises(ValidationError):
                S7Preview(**self.params, **args)
        preview_s7_bindings(self.store, S7Preview(**self.params, controls=[dict(type="bit_lamp", tag="Feedback")]),
                            read_canvas=read)
        with self.assertRaises(ValueError):
            preview_s7_bindings(self.store, S7Preview(**dict(self.params, tag_table="bad"), canvas=TARGET),
                                read_canvas=read)
        read.assert_not_called()

    def test_wrong_project_or_instance_stops_before_copy_or_native_enumeration(self):
        main = SimpleNamespace(Name="EasyBuilder Pro : Practice.emtp - [30 - Demo]",
                               NativeWindowHandle=0, ProcessId=42)
        backend = WeintekBackend(self.executor)
        with (patch.object(reader, "_editor", return_value=nullcontext((None, main))),
              patch.object(reader, "_copy_active_archive") as copy,
              patch.object(reader, "_native_or_unavailable") as native):
            for change in [dict(project="Other.emtp"), dict(window_no=99), dict(scope="old", snapshot="old")]:
                request = S7Preview(**self.params, canvas=dict(TARGET, **change))
                with self.subTest(change=change), self.assertRaises(ChangeConflict):
                    preview_s7_bindings(self.store, request, read_canvas=backend.read_active_canvas)
            copy.assert_not_called()
            native.assert_not_called()

    def test_native_reader_reordered_geometry_and_mixed_template_records(self):
        main = SimpleNamespace(Name="EasyBuilder Pro : Practice.emtp - [30 - Demo]",
                               NativeWindowHandle=0, ProcessId=42)
        widgets = [dict(type="bit_lamp", description="Feedback", address="LB-1", blob_properties={}),
                   dict(type="bit_switch", description="Command", mode="复归型", address="LB-2", blob_properties={}),
                   dict(type="numeric", description="Actual", address="LW-10",
                        blob_properties=dict(input_enabled=False, data_format="16-bit Signed"))]
        blobs = []
        for i, w in enumerate(widgets):
            validated = self.executor._validate_widget(dict(w, x=10+100*i, y=24, width=92, height=48))
            blobs.append(self.executor._prepare_payloads(validated, absolute=True, stamp_clipboard_id=False)[0][1])
        archive = selection(blobs)
        entries = [(30, 210, 24, 301, 71), (23, 10, 24, 101, 71), (25, 110, 24, 201, 71)]
        backend = WeintekBackend(self.executor)
        with (patch.object(reader, "_editor", return_value=nullcontext((None, main))),
              patch.object(reader, "can_use_native_bridge", return_value=True),
              patch.object(reader, "enumerate_canvas_native", return_value=entries),
              patch.object(reader, "read_canvas_native", return_value=archive) as read,
              patch.object(reader, "_copy_active_archive") as copy):
            request = S7Preview(**self.params, canvas=TARGET)
            result = preview_s7_bindings(self.store, request, read_canvas=backend.read_active_canvas)
            self.assertTrue(result["canvas"]["verified_objects"])
            self.assertEqual(result["counts"], {"candidate": 3})
            self.assertEqual([w["current"]["address"] for w in result["rows"]], ["LW-10", "LB-1", "LB-2"])
            self.assertEqual([w["address"] for w in result["rows"]], ["IW-20", "M-0", "DBnBit-300001"])
            self.assertEqual([w["object_ref"]["layer"] for w in result["rows"]], [2, 0, 1])
            read.assert_called_once()
            copy.assert_not_called()

    def test_multiclient_override_cannot_cross_equal_project_names(self):
        app = create_app(self.executor, "demo-key")
        instances = [dict(hwnd=h, pid=h+1, project=TARGET["project"], title=TARGET["project"]) for h in (100, 200)]
        def read(**options):
            result = page(dict(description="Command", type="bit_switch"))
            result["scope"] = str(self.executor.requested_instance)
            result["widgets"][0]["object_ref"]["scope"] = result["scope"]
            return result
        with (patch("core.ebpro_executor.editor_instances", return_value=instances),
              patch.object(WeintekBackend, "read_active_canvas", side_effect=read),
              TestClient(app, headers={"X-API-Key": "demo-key"}) as client):
            client.post("/api/editor/select", json={"hwnd": 100}).raise_for_status()
            result = client.post(ROUTE, json=dict(self.params, canvas=TARGET)).json()
            ref = result["rows"][0]["object_ref"]
            self.assertEqual(ref["scope"], "(100, 101)")
            target = dict(TARGET, overrides=[dict(object_ref=ref, tag="Feedback")])
            request = dict(self.params, canvas=target)
            stale = client.post(ROUTE, json=request, headers={"X-Maii-Editor-Hwnd": "200"})
            self.assertEqual(stale.status_code, 409, stale.text)
            same = client.post(ROUTE, json=request)
            self.assertEqual(same.json()["counts"], {"blocked": 1})
            self.assertIn("只读", same.json()["rows"][0]["reason"])

    def test_rest_mcp_cli_consistency_no_writes(self):
        from mcp_cli import invoke_tool
        canvas = self.template("bit_switch", "Command", "LB-30")
        app = create_app(self.executor, "demo-key")
        request = dict(self.params, canvas=TARGET)
        with (patch.object(WeintekBackend, "read_active_canvas", return_value=canvas) as read,
              patch.object(self.executor, "place_widgets") as place,
              patch.object(self.executor, "apply_hmi_change") as apply,
              TestClient(app, base_url="http://127.0.0.1") as client):
            self.assertEqual(client.post(ROUTE, json=request).status_code, 401)
            client.headers["X-API-Key"] = "demo-key"
            for invalid in [self.params, dict(request, controls=[dict(type="bit_lamp")])]:
                self.assertEqual(client.post(ROUTE, json=invalid).status_code, 422)
            read.assert_not_called()
            result = client.post(ROUTE, json=request)
            self.assertEqual(result.status_code, 200, result.text)
            reply = asyncio.run(app.state.mcp.call_tool("preview_s7_bindings", request))
            self.assertEqual(result.json(), json.loads(reply[0].text))
            with (patch("mcp_cli._ensure_service_endpoint"),
                  patch("mcp_cli._resolve_api_key", return_value="demo-key"),
                  patch("mcp_cli._http_json", side_effect=lambda method, url, key, body, **kw:
                        client.request(method, url, json=body).json())):
                self.assertEqual(invoke_tool("preview_s7_bindings", request), result.json())
            self.assertEqual(read.call_count, 3)
            wrong = dict(request, canvas=dict(TARGET, window_no=44))
            self.assertEqual(client.post(ROUTE, json=wrong).status_code, 409)
            place.assert_not_called()
            apply.assert_not_called()
