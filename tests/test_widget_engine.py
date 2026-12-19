"""Portable engine contract tests: no EBPro, clipboard, Qt, or server needed."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from pydantic import ValidationError

from engine import (EngineValidationError, PLCBinding, ScreenDocument,
                    UnverifiedCapabilityWarning, WidgetGeometry,
                    WidgetProperties, WidgetRegistry, screen_to_legacy, widget_to_legacy)


ROOT = Path(__file__).resolve().parents[1]


def sample():
    return {
        "schema_version": "1.0", "id": "motor_panel", "name": "电机控制画面",
        "canvas": {"width": 800, "height": 480, "unit": "px"},
        "widgets": [
            {"id": "start", "type": "bit_switch", "definition_version": "1.0",
             "geometry": {"x": 50, "y": 50, "width": 120, "height": 60},
             "bindings": {"value": {"device_id": "local_hmi", "area": "LB", "address": 0, "data_type": "bool"}},
             "properties": {"label": "启动", "description": "电机启动按钮"}},
            {"id": "running", "type": "bit_lamp", "definition_version": "1.0",
             "geometry": {"x": 220, "y": 50, "width": 80, "height": 80},
             "bindings": {"value": {"device_id": "local_hmi", "area": "LB", "address": 10, "data_type": "bool"}},
             "properties": {"description": "电机运行指示灯"}},
        ],
    }


class ModelTests(unittest.TestCase):
    def test_json_parse_and_round_trip(self):
        document = ScreenDocument.model_validate_json(json.dumps(sample(), ensure_ascii=False))
        self.assertEqual(len(document.widgets), 2)
        self.assertEqual(document.widgets[0].properties.label, "启动")
        self.assertEqual(ScreenDocument.model_validate_json(document.model_dump_json()), document)

    def test_duplicate_ids_rejected(self):
        value = sample()
        value["widgets"][1]["id"] = "start"
        with self.assertRaisesRegex(ValidationError, "Duplicate widget id"):
            ScreenDocument.model_validate(value)

    def test_canvas_bounds_and_exact_edges(self):
        for field, val in (("x", 750), ("y", 450)):
            value = sample()
            value["widgets"][0]["geometry"][field] = val
            with self.subTest(field=field), self.assertRaisesRegex(ValidationError, "outside canvas"):
                ScreenDocument.model_validate(value)
        value = sample()
        value["widgets"][0]["geometry"].update(x=680, y=420)
        self.assertEqual(ScreenDocument.model_validate(value).widgets[0].geometry.x, 680)

    def test_geometry_is_strict_positive_int32_and_nonnegative(self):
        base = {"x": 0, "y": 0, "width": 1, "height": 1}
        for key, val in (("x", -1), ("y", -1), ("width", 0), ("height", -1),
                         ("width", True), ("x", "1"), ("height", 1.5), ("x", 2**31)):
            with self.subTest(key=key, val=val), self.assertRaises(ValidationError):
                WidgetGeometry.model_validate({**base, key: val})

    def test_unknown_properties_and_fields_are_not_discarded(self):
        for key in ("mode", "color", "addres"):
            with self.subTest(key=key), self.assertRaises(ValidationError):
                WidgetProperties.model_validate({key: "unexpected"})
        value = sample()
        value["widgets"][0]["extra"] = True
        with self.assertRaises(ValidationError):
            ScreenDocument.model_validate(value)

    def test_binding_address_is_numeric_not_legacy_string_or_coerced(self):
        base = sample()["widgets"][0]["bindings"]["value"]
        for address in (-1, "LB-10", "10", True, 1.2, 2**31):
            with self.subTest(address=address), self.assertRaises(ValidationError):
                PLCBinding.model_validate({**base, "address": address})
        for area in ("lb", "LB-10", "", "LB 1"):
            with self.subTest(area=area), self.assertRaises(ValidationError):
                PLCBinding.model_validate({**base, "area": area})

    def test_version_empty_label_and_nonfinite_extension_rejected(self):
        value = sample()
        value["schema_version"] = "2.0"
        with self.assertRaises(ValidationError):
            ScreenDocument.model_validate(value)
        for properties in ({"label": ""}, {"behavior": {"number": float("inf")}}):
            with self.assertRaises(ValidationError):
                WidgetProperties.model_validate(properties)


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.registry = WidgetRegistry()

    def test_only_two_builtin_definitions(self):
        self.assertEqual([x.type for x in self.registry.list_widgets()], ["bit_lamp", "bit_switch"])
        self.assertEqual(self.registry.list_widgets(backend="unknown"), [])
        for name, display, access in (("bit_switch", "位状态设置", "read_write"),
                                      ("bit_lamp", "位状态指示灯", "read")):
            definition = self.registry.get_widget(name)
            self.assertEqual(definition.display_name, display)
            self.assertTrue(definition.available)
            self.assertEqual(definition.binding_slots["value"].access, access)
            self.assertEqual(definition.backend.template, name)

    def test_unknown_type_and_definition_version(self):
        widget = sample()["widgets"][0]
        widget["type"] = "not_registered"
        self.assertEqual(self.registry.validate_widget(widget)[0].code, "unknown_widget_type")
        with self.assertRaises(KeyError):
            self.registry.get_widget("not_registered")
        widget["type"], widget["definition_version"] = "bit_switch", "2.0"
        self.assertIn("definition_version_mismatch", [d.code for d in self.registry.validate_widget(widget)])

    def test_business_capabilities_not_inferred_from_ready(self):
        for name in ("bit_switch", "bit_lamp"):
            definition = self.registry.get_widget(name)
            self.assertTrue(self.registry.resolve_template(name).binary_schema["ready"])
            self.assertIn("attributes_unverified", [d.code for d in definition.diagnostics])
            for key in ("binding.value", "label", "description", "properties"):
                self.assertEqual(definition.capabilities[key].status, "unverified")
            self.assertEqual(definition.capabilities["mode"].status, "unsupported")

    def test_unsupported_behavior_and_extensions(self):
        widget = sample()["widgets"][0]
        for props in ({"behavior": {"mode": "切换开关"}}, {"behavior": {"color": "red"}},
                      {"extensions": {"ebpro": {"标签": {"9999": "guess"}}}},
                      {"extensions": {"other": {"标签": {"1272": True}}}}):
            widget["properties"] = props
            with self.subTest(props=props):
                self.assertIn("unsupported_property", [d.code for d in self.registry.validate_widget(widget)])

    def test_binding_support_is_explicit(self):
        for key, value in (("device_id", "plc_1"), ("area", "LW"), ("data_type", "int16"), ("bit_index", 0)):
            widget = sample()["widgets"][0]
            widget["bindings"]["value"][key] = value
            with self.subTest(key=key):
                self.assertIn("unsupported_binding", [d.code for d in self.registry.validate_widget(widget)])
        widget = sample()["widgets"][0]
        widget["bindings"]["read_address"] = widget["bindings"].pop("value")
        self.assertIn("unsupported_binding_slot", [d.code for d in self.registry.validate_widget(widget)])

    def test_input_schema_is_specialized_and_declares_capabilities(self):
        schema = self.registry.get_input_schema("bit_lamp")
        self.assertEqual(schema["properties"]["type"]["const"], "bit_lamp")
        self.assertFalse(schema["properties"]["properties"]["properties"]["behavior"]["additionalProperties"])
        self.assertEqual(schema["properties"]["bindings"]["properties"]["value"]["properties"]["area"]["enum"], ["LB"])
        self.assertEqual(schema["x-capabilities"]["label"]["status"], "unverified")
        json.dumps(schema)

    def test_registration_copies_definition_and_refresh_keeps_it(self):
        definition = self.registry.get_widget("bit_switch")
        definition.display_name = "自定义名称"
        self.registry.register(definition)
        definition.display_name = "外部修改"
        self.registry.refresh()
        self.assertEqual(self.registry.get_widget("bit_switch").display_name, "自定义名称")
        queried = self.registry.get_widget("bit_switch")
        queried.binding_slots["value"].areas.append("LW")
        self.assertEqual(self.registry.get_widget("bit_switch").binding_slots["value"].areas, ["LB"])

    def test_unknown_schema_keywords_are_not_ignored(self):
        definition = self.registry.get_widget("bit_switch")
        definition.property_schema["required"] = ["label"]
        with self.assertRaisesRegex(ValueError, "Unsupported property schema"):
            self.registry.register(definition)

    def test_resolution_is_read_only_and_uses_names_not_schema_ids(self):
        before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (ROOT / "templates").glob("*") if path.is_file()}
        for name, size in (("bit_switch", 974), ("bit_lamp", 981)):
            resolution = self.registry.resolve_template(name)
            self.assertTrue(resolution.available)
            self.assertEqual(resolution.formats[0].byte_length, size)
            self.assertEqual(resolution.formats[0].name, "EBClipboardObject")
            resolution.binary_schema.clear()
            self.assertTrue(self.registry.resolve_template(name).binary_schema)
        self.registry.refresh()
        self.assertEqual(before, {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in before})
        with self.assertRaises(ValueError):
            self.registry.resolve_template("bit_lamp", backend="other")


class TemplateDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        for name in ("bit_switch", "bit_lamp"):
            for suffix in ("_meta.json", "_schema.json", "_50300.bin"):
                shutil.copyfile(ROOT / "templates" / (name + suffix), self.root / (name + suffix))

    def codes(self):
        registry = WidgetRegistry(self.root)
        self.assertNotIn("bit_switch", [x.type for x in registry.list_widgets()])
        self.assertEqual(len(registry.list_widgets(include_unavailable=True)), 2)
        return [d.code for d in registry.resolve_template("bit_switch").diagnostics]

    def test_missing_binary_and_missing_meta(self):
        (self.root / "bit_switch_50300.bin").unlink()
        self.assertIn("template_missing", self.codes())
        (self.root / "bit_switch_meta.json").unlink()
        self.assertIn("template_missing", self.codes())

    def test_missing_schema(self):
        (self.root / "bit_switch_schema.json").unlink()
        self.assertIn("schema_missing", self.codes())

    def test_length_and_sha_mismatch(self):
        path = self.root / "bit_switch_50300.bin"
        raw = path.read_bytes()
        path.write_bytes(raw + b"!")
        self.assertIn("length_mismatch", self.codes())
        path.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
        self.assertIn("sha256_mismatch", self.codes())

    def test_refresh_rechecks_files_and_restores_availability(self):
        registry = WidgetRegistry(self.root)
        path = self.root / "bit_switch_50300.bin"
        original = path.read_bytes()
        path.unlink()
        self.assertTrue(registry.get_widget("bit_switch").available)  # stable snapshot
        registry.refresh()
        self.assertFalse(registry.get_widget("bit_switch").available)
        path.write_bytes(original)
        registry.refresh()
        self.assertTrue(registry.get_widget("bit_switch").available)

    def test_format_ids_are_session_local(self):
        old, new = self.root / "bit_switch_50300.bin", self.root / "bit_switch_60000.bin"
        old.rename(new)
        path = self.root / "bit_switch_meta.json"
        meta = json.loads(path.read_text(encoding="utf-8"))
        meta["formats"][0].update(id=60000, file=new.name)
        path.write_text(json.dumps(meta), encoding="utf-8")
        resolution = WidgetRegistry(self.root).resolve_template("bit_switch")
        self.assertTrue(resolution.available)
        self.assertEqual(resolution.formats[0].recorded_id, 60000)

    def test_malformed_metadata_schema_and_missing_format(self):
        path = self.root / "bit_switch_meta.json"
        original = path.read_text(encoding="utf-8")
        for malformed in ("not JSON", "[]", '{"version": 2}', original.replace("50300.bin", "../escape.bin")):
            path.write_text(malformed, encoding="utf-8")
            with self.subTest(malformed=malformed):
                self.assertIn("metadata_invalid", self.codes())
        meta = json.loads(original)
        meta["formats"][0]["name"] = "wrong-name"
        path.write_text(json.dumps(meta), encoding="utf-8")
        self.assertIn("format_missing", self.codes())
        path.write_text(original, encoding="utf-8")
        (self.root / "bit_switch_schema.json").write_text("{}", encoding="utf-8")
        self.assertIn("schema_invalid", self.codes())

    def test_unavailable_template_cannot_be_adapted(self):
        (self.root / "bit_switch_50300.bin").unlink()
        with self.assertRaises(EngineValidationError):
            widget_to_legacy(sample()["widgets"][0], WidgetRegistry(self.root), allow_unverified=True)


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.registry = WidgetRegistry()

    def test_two_widget_offline_flow_requires_explicit_unverified_opt_in(self):
        document = ScreenDocument.model_validate(sample())
        with self.assertRaises(EngineValidationError) as failure:
            screen_to_legacy(document, self.registry)
        self.assertIn("unverified_capability", str(failure.exception))
        with self.assertWarns(UnverifiedCapabilityWarning):
            result = screen_to_legacy(document, self.registry, allow_unverified=True)
        self.assertEqual(result, [
            {"type": "bit_switch", "x": 50, "y": 50, "width": 120, "height": 60,
             "address": "LB-0", "label": "启动", "description": "电机启动按钮"},
            {"type": "bit_lamp", "x": 220, "y": 50, "width": 80, "height": 80,
             "address": "LB-10", "description": "电机运行指示灯"},
        ])
        self.assertEqual(document, ScreenDocument.model_validate(sample()))

    def test_geometry_only_path_needs_no_opt_in_and_no_negative_compensation(self):
        widget = sample()["widgets"][0]
        widget.pop("bindings")
        widget.pop("properties")
        self.assertEqual(widget_to_legacy(widget, self.registry),
                         {"type": "bit_switch", "x": 50, "y": 50, "width": 120, "height": 60})

    def test_known_raw_extensions_are_controlled_and_preserved(self):
        widget = sample()["widgets"][0]
        widget["properties"]["extensions"] = {"ebpro": {"一般属性": {"1174": "描述"}, "标签": {"1272": True}}}
        with self.assertWarns(UnverifiedCapabilityWarning):
            result = widget_to_legacy(widget, self.registry, allow_unverified=True)
        self.assertEqual(result["properties"], widget["properties"]["extensions"]["ebpro"])
        result["properties"]["标签"]["1272"] = False
        self.assertTrue(widget["properties"]["extensions"]["ebpro"]["标签"]["1272"])
        widget["properties"]["extensions"]["ebpro"]["标签"]["1272"] = "true"
        with self.assertRaisesRegex(EngineValidationError, "invalid_property"):
            widget_to_legacy(widget, self.registry, allow_unverified=True)

    def test_unsupported_mode_not_bypassed_by_opt_in(self):
        widget = sample()["widgets"][0]
        widget["properties"]["behavior"] = {"mode": "切换开关"}
        with self.assertRaisesRegex(EngineValidationError, "unsupported"):
            widget_to_legacy(widget, self.registry, allow_unverified=True)

    def test_mode_conversion_requires_an_explicit_definition(self):
        definition = self.registry.get_widget("bit_lamp")
        definition.property_schema["properties"]["behavior"]["properties"]["mode"] = {"type": "string", "enum": ["无"]}
        definition.capabilities["mode"].status = "unverified"
        self.registry.register(definition)
        widget = sample()["widgets"][1]
        widget["properties"]["behavior"] = {"mode": "无"}
        with self.assertWarns(UnverifiedCapabilityWarning):
            result = widget_to_legacy(widget, self.registry, allow_unverified=True)
        self.assertEqual(result["mode"], "无")

    def test_validation_repeated_on_mutated_documents(self):
        doc = ScreenDocument.model_validate(sample())
        doc.widgets.append(doc.widgets[0])
        with self.assertRaisesRegex(ValidationError, "Duplicate widget id"):
            screen_to_legacy(doc, self.registry)

    def test_all_invalid_bindings_still_fail_with_opt_in(self):
        for key, val in (("device_id", "plc_1"), ("area", "LW"), ("data_type", "int16"), ("bit_index", 1)):
            widget = sample()["widgets"][0]
            widget["bindings"]["value"][key] = val
            with self.subTest(key=key), self.assertRaisesRegex(EngineValidationError, "unsupported_binding"):
                widget_to_legacy(widget, self.registry, allow_unverified=True)

    def test_no_desktop_or_transport_modules_imported_in_fresh_process(self):
        code = '''
import importlib.abc
import sys
class NoDesktop(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'PySide6', 'fastapi', 'mcp', 'uiautomation', 'win32api', 'win32clipboard', 'win32con', 'pythoncom', 'server'}:
            raise AssertionError('Desktop/transport dependency: ' + fullname)
        if fullname in {'core.ebpro_executor', 'core.windows_input'}:
            raise AssertionError('Execution dependency: ' + fullname)
sys.meta_path.insert(0, NoDesktop())
from engine import ScreenDocument, WidgetRegistry, screen_to_legacy
registry = WidgetRegistry()
document = ScreenDocument(id='offline', name='offline', canvas={'width':800,'height':480}, widgets=[
    {'id': name, 'type': name, 'geometry': {'x':index*200,'y':0,'width':100,'height':50}}
    for index,name in enumerate(['bit_switch','bit_lamp'])])
assert len(screen_to_legacy(document, registry)) == 2
assert len(registry.list_widgets()) == 2
'''
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
