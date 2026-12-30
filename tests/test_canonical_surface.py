"""The MCP surface lives in the add-in, and both halves answer from it.

``addon/server`` owns the tool registry, the schema gate, the reply formatter, the
resource/template and prompt definitions, and ``reporting``.  The package imports each
file by path through ``_canonical.py``; these tests hold the canonical modules to the
behaviour the package's mock stdio server has always had, and compare the stdlib gate
against the ``jsonschema`` implementation it replaced.
"""

from __future__ import annotations

import ast
import importlib
import json
import sys
from pathlib import Path
from typing import cast

import jsonschema.exceptions
import jsonschema.validators
import mcp.types as types
import pytest

from autodesk_fusion_mcp import (
    _canonical,
    _schema_gate,
    hints,
    mock,
    reporting,
    server,
    tools,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST = REPO_ROOT / "addon" / "AutodeskFusionMCP.manifest"


def _example_value(prop: dict):
    """A value *prop*'s schema accepts, for constructing baseline objects."""
    if "enum" in prop:
        return prop["enum"][0]
    kind = prop.get("type")
    if kind == "array":
        item_kind = (prop.get("items") or {}).get("type")
        if item_kind == "array":
            return [[0, 0], [0, 0], [0, 0]]
        if item_kind == "integer":
            item = (prop.get("items") or {}).get("minimum", 0)
            return [max(item, 0)] * prop.get("minItems", 1)
        return ["X"] * max(prop.get("minItems", 1), 1)
    if kind == "string":
        return "X"
    if kind == "integer":
        return int(prop.get("minimum", 0))
    if kind == "number":
        return float(prop.get("minimum", 0.0))
    if kind == "boolean":
        return True
    if "oneOf" in prop:
        return 1.0
    return 0


def _minimal_args(tool: dict) -> dict:
    props = tool["inputSchema"]["properties"]
    return {
        name: _example_value(props[name])
        for name in tool["inputSchema"].get("required", [])
    }


def _legacy_refusal(command_type: str, params: dict) -> dict | None:
    """The pre-#301 ``jsonschema`` gate, kept here as the parity oracle.

    It calls the same ``_schema_gate.gate_message`` the new gate uses so the comparison
    isolates the validator itself: keyword detection, nesting and error ordering.
    """
    spec = tools.get_tool_by_name(command_type)
    if spec is None:
        return None
    schema = spec.get("inputSchema") or {}
    if "properties" not in schema:
        return None
    cls = jsonschema.validators.validator_for(schema)
    for err in cls(schema).iter_errors(params):
        return {
            "ok": False,
            "error_kind": "INVALID_INPUT",
            "error_message": _schema_gate.gate_message(err),
            "hints": list(hints._KIND_HINTS["INVALID_INPUT"]),
            "traceback": "",
        }
    return None


def _invalid_corpus() -> list[tuple[str, dict]]:
    cases: list[tuple[str, dict]] = []
    for tool in tools.TOOLS:
        name = tool["name"]
        base = _minimal_args(tool)
        props = tool["inputSchema"]["properties"]
        cases.append((name, {}))
        cases.append((name, {**base, "__undeclared__": 1}))
        invalid_values: tuple[object, ...] = ("__wrong__", -1, True, None, [], {})
        for prop_name in props:
            for bad in invalid_values:
                params = dict(base)
                params[prop_name] = bad
                cases.append((name, params))
    cases.extend(
        [
            ("create_box_parametric", {"length": 0, "width": 1.0, "height": 1.0}),
            ("create_box_parametric", {"length": True, "width": 1.0, "height": 1.0}),
            ("draw_circles", {"count": 0, "radius": 1.0, "spacing": 1.0}),
            ("draw_circles", {"count": 501, "radius": 1.0, "spacing": 1.0}),
            ("fillet", {"radius": 1.0, "edge_points": [[0, 0]]}),
            ("extrude", {"height": 1.0, "direction": "both"}),
        ]
    )
    return cases


class TestCanonicalSharedObjects:
    def test_tools_shim_and_canonical_module_are_one_object(self):
        canonical = _canonical.load("tools")
        assert tools.TOOLS is canonical.TOOLS
        assert tools.get_tool_by_name is canonical.get_tool_by_name
        assert tools.list_tools is canonical.list_tools
        assert len(canonical.TOOLS) == 107

    def test_tool_entries_are_plain_mcp_wire_dicts(self):
        entries = tools.list_tools()
        assert len(entries) == 107
        first = entries[0]
        assert first["name"] == "get_scene_info"
        assert set(first) == {
            "name",
            "title",
            "description",
            "inputSchema",
            "annotations",
        }
        assert first["inputSchema"]["type"] == "object"
        assert first["inputSchema"]["additionalProperties"] is False
        assert set(first["annotations"]) == {
            "readOnlyHint",
            "destructiveHint",
            "idempotentHint",
        }

    def test_package_get_tool_list_still_returns_mcp_types(self):
        import mcp.types as types

        listed = tools.get_tool_list()
        assert len(listed) == 107
        assert all(isinstance(tool, types.Tool) for tool in listed)
        by_name = {tool.name: tool for tool in listed}
        assert by_name["ping"].input_schema["properties"] == {}

    def test_reporting_shim_and_canonical_module_are_one_object(self):
        canonical = _canonical.load("reporting")
        assert reporting.record is canonical.record
        assert reporting.handle is canonical.handle
        assert reporting.package_version is canonical.package_version

    def test_schema_gate_and_surface_shims_are_the_canonical_objects(self):
        schema_gate = _canonical.load("schema_gate")
        surface = _canonical.load("mcp_surface")
        from autodesk_fusion_mcp import _mcp_surface, _schema_gate

        assert _schema_gate.schema_refusal is schema_gate.schema_refusal
        assert _mcp_surface.format_result is surface.format_result

    def test_no_addon_module_imports_a_package_only_dependency(self):
        allowed = set(sys.stdlib_module_names) | {"__future__", "adsk"}
        for path in sorted((REPO_ROOT / "addon").rglob("*.py")):
            parsed = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(parsed):
                if isinstance(node, ast.Import):
                    roots = {alias.name.split(".")[0] for alias in node.names}
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    roots = {(node.module or "").split(".")[0]}
                else:
                    continue
                assert roots <= allowed, f"{path} imports {sorted(roots - allowed)}"


class TestSchemaGateParity:
    def test_every_corpus_case_matches_the_legacy_gate(self):
        mismatches = []
        for tool_name, params in _invalid_corpus():
            legacy = _legacy_refusal(tool_name, params)
            current = server._schema_refusal(tool_name, params)
            if legacy != current:
                mismatches.append((tool_name, params, legacy, current))
        assert not mismatches, mismatches[:3]

    def test_keyword_messages_match_the_pinned_vocabulary(self):
        cases = [
            ("draw_circles", {"count": 0, "radius": 1.0, "spacing": 1.0}, "at least 1"),
            (
                "draw_circles",
                {"count": 501, "radius": 1.0, "spacing": 1.0},
                "at most 500",
            ),
            (
                "draw_circles",
                {"count": 2, "radius": 1.0, "spacing": 1.0, "axis": "q"},
                "axis",
            ),
            ("export_stl", {}, "body_name"),
            (
                "fillet",
                {"radius": 1.0, "edge_points": [[0, 0]]},
                "edge_points needs at least 3 items",
            ),
            (
                "create_box_parametric",
                {"length": 0, "width": 1.0, "height": 1.0},
                "length: ",
            ),
            (
                "create_box",
                {"length": 1.0, "width": 1.0, "height": 1.0, "name": "x"},
                "name",
            ),
        ]
        for tool_name, params, fragment in cases:
            refusal = server._schema_refusal(tool_name, params)
            assert refusal is not None, (tool_name, params)
            assert refusal["error_kind"] == "INVALID_INPUT"
            assert fragment in refusal["error_message"]

    def test_gate_message_accepts_a_jsonschema_validation_error(self):
        err = jsonschema.exceptions.ValidationError(
            "'q' is not one of ['x', 'y']",
            validator="enum",
            validator_value=["x", "y"],
            instance="q",
            path=["axis"],
        )
        assert (
            _schema_gate.gate_message(err) == "Unknown axis: 'q'. Expected one of: x, y"
        )

    def test_a_valid_call_passes_and_unknown_command_passes(self):
        assert (
            server._schema_refusal(
                "draw_circles", {"count": 2, "radius": 1.0, "spacing": 1.0}
            )
            is None
        )
        assert server._schema_refusal("no_such_command", {"anything": 1}) is None


class TestSchemaGateKeywords:
    """Every keyword the add-in's schemas use has a direct test, valid and invalid."""

    def surface(self):
        return _canonical.load("schema_gate")

    def test_type_covers_every_declared_json_type_and_lists(self):
        surface = self.surface()
        assert surface.first_error({"type": "integer"}, 1.0) is None
        assert surface.first_error({"type": "integer"}, True) is not None
        assert surface.first_error({"type": "number"}, "x") is not None
        assert surface.first_error({"type": "boolean"}, 1) is not None
        assert surface.first_error({"type": "null"}, None) is None
        assert surface.first_error({"type": ["number", "string"]}, "x") is None
        assert surface.gate_message(
            surface.first_error({"type": ["number", "string"]}, [])
        ).startswith(" must be of type")

    def test_enum_uses_json_equality_not_python_equality(self):
        surface = self.surface()
        assert surface.first_error({"enum": [0, 1]}, 1.0) is None
        assert surface.first_error({"enum": [0, 1]}, True) is not None
        assert surface.first_error({"enum": [[1, {"a": 2}]]}, [1, {"a": 2}]) is None
        assert surface.first_error({"enum": [[1, {"a": 2}]]}, [1, {"a": 3}]) is not None
        assert surface.first_error({"enum": ["x"]}, "y") is not None

    def test_minimum_maximum_and_count_bounds_ignore_other_types(self):
        surface = self.surface()
        assert surface.first_error({"minimum": 1}, True) is None
        assert surface.first_error({"minimum": 1}, 0) is not None
        assert surface.first_error({"maximum": 1}, "x") is None
        assert surface.first_error({"maximum": 1}, 2) is not None
        assert surface.first_error({"minItems": 2}, "xx") is None
        assert surface.first_error({"minItems": 2}, [1]) is not None
        assert surface.first_error({"maxItems": 1}, "xx") is None
        assert surface.first_error({"maxItems": 1}, [1, 2]) is not None

    def test_required_properties_and_additional_properties_nest(self):
        surface = self.surface()
        schema = {
            "type": "object",
            "required": ["a"],
            "properties": {"a": {"type": "number"}},
            "additionalProperties": False,
        }
        assert surface.first_error(schema, {"a": 1}) is None
        assert surface.gate_message(surface.first_error(schema, {})) == "a is required"
        assert "a must be of type number" in surface.gate_message(
            surface.first_error(schema, {"a": "x"})
        )
        extra = surface.first_error(schema, {"a": 1, "x": 1, "y": 2})
        assert extra is not None
        assert extra.message == (
            "Additional properties are not allowed ('x', 'y' were unexpected)"
        )

    def test_additional_properties_schema_and_non_object_instances(self):
        surface = self.surface()
        schema = {
            "type": "object",
            "properties": {"a": {"type": "number"}},
            "additionalProperties": {"type": "string"},
        }
        assert surface.first_error(schema, {"a": 1, "x": "ok"}) is None
        found = surface.first_error(schema, {"a": 1, "x": 2})
        assert found is not None and found.validator == "type"
        assert surface.first_error({"required": ["a"]}, []) is None
        assert surface.first_error({"properties": {"a": {"type": "string"}}}, 1) is None

    def test_items_handles_object_and_tuple_schemas_and_skips_non_arrays(self):
        surface = self.surface()
        assert surface.first_error({"items": {"type": "string"}}, ["a"]) is None
        found = surface.first_error({"items": {"type": "string"}}, ["a", 1])
        assert found is not None and found.path == [1]
        assert surface.first_error({"items": {"type": "string"}}, "a") is None
        pair = {"items": [{"type": "number"}, {"type": "string"}]}
        assert surface.first_error(pair, [1, "a"]) is None
        assert surface.first_error(pair, [1, 2]) is not None

    def test_one_of_requires_exactly_one_match(self):
        surface = self.surface()
        schema = {"oneOf": [{"type": "number"}, {"type": "string"}]}
        assert surface.first_error(schema, 1) is None
        none = surface.first_error(schema, [])
        assert none is not None and none.validator == "oneOf"
        many = surface.first_error(
            {"oneOf": [{"type": "number"}, {"type": "integer"}]}, 1
        )
        assert many is not None and "valid under each" in many.message

    def test_boolean_schemas_and_unshaped_message_precedence(self):
        surface = self.surface()
        assert surface.first_error(True, 1) is None
        assert surface.first_error(None, 1) is None
        assert surface.first_error(False, 1) is not None
        err = jsonschema.exceptions.ValidationError(
            "'abc' does not match '^[0-9]+$'",
            validator="pattern",
            validator_value="^[0-9]+$",
            instance="abc",
            path=["code"],
        )
        assert surface.gate_message(err) == "code: 'abc' does not match '^[0-9]+$'"


class TestCanonicalResultFormatting:
    def test_success_formatting_is_shared_and_matches_the_package_server(self):
        result = {
            "ok": True,
            "body_name": "Body1",
            "height": 3.0,
            "mode": "mock",
            "deltas": {
                "body_count_before": 0,
                "body_count_after": 1,
                "body_count_delta": 1,
                "mass_g_before": 0.0,
                "mass_g_after": 7.85,
                "mass_g_delta": 7.85,
                "bbox_before": None,
                "bbox_after": {"min": [0, 0, 0], "max": [1, 1, 1]},
            },
        }
        surface = _canonical.load("mcp_surface")
        canonical = surface.format_result("extrude", result)
        assert canonical["isError"] is False
        text = canonical["content"][0]["text"]
        assert "**extrude** OK" in text
        assert "body_name: Body1" in text
        assert "(Δ+1)" in text

        package_server = server._format_result("extrude", result)
        assert isinstance(package_server, list)
        blocks = cast(list[types.ContentBlock], package_server)
        block = blocks[0]
        assert isinstance(block, types.TextContent)
        assert block.text == text

    def test_error_formatting_sets_is_error_and_renders_hints(self):
        result = {
            "ok": False,
            "error_kind": "PROFILE_NOT_CLOSED",
            "error_message": "No profiles in sketch",
            "hints": ["close the loop"],
            "traceback": "Traceback (...)",
        }
        surface = _canonical.load("mcp_surface")
        canonical = surface.format_result("extrude", result)
        assert canonical["isError"] is True
        text = canonical["content"][0]["text"]
        assert "PROFILE_NOT_CLOSED" in text
        assert "close the loop" in text
        assert "Traceback (...)" in text

        package_server = cast(
            types.CallToolResult, server._format_result("extrude", result)
        )
        assert package_server.is_error is True
        block = package_server.content[0]
        assert isinstance(block, types.TextContent)
        assert block.text == text

    def test_image_content_uses_wire_camel_case(self):
        surface = _canonical.load("mcp_surface")
        result = mock.mock_command("render_view", {})
        canonical = surface.format_result("render_view", result)
        assert [block["type"] for block in canonical["content"]] == ["text", "image"]
        image = canonical["content"][1]
        assert image["mimeType"] == "image/png"
        assert image["data"] == result["image_base64"]


class TestCanonicalResourcesAndPrompts:
    def test_resources_and_templates_are_plain_wire_definitions(self):
        surface = _canonical.load("mcp_surface")
        resources = surface.list_resources()
        assert [resource["uri"] for resource in resources] == [
            "autodesk-fusion-mcp://status",
            "autodesk-fusion-mcp://design",
            "autodesk-fusion-mcp://parameters",
        ]
        assert all(resource["mimeType"] == "application/json" for resource in resources)

        templates = surface.list_resource_templates()
        assert [template["uriTemplate"] for template in templates] == [
            "autodesk-fusion-mcp://body/{name}",
            "autodesk-fusion-mcp://component/{name}",
        ]
        assert all(template["mimeType"] == "application/json" for template in templates)

    def test_read_resource_builds_payloads_for_static_and_template_uris(self):
        surface = _canonical.load("mcp_surface")
        calls = []

        def fetch(command, params=None):
            calls.append((command, params))
            return {"name": "Shaft", "ok": True}, None

        result = surface.read_resource("autodesk-fusion-mcp://body/Shaft", fetch)
        assert calls == [("get_object_info", {"name": "Shaft"})]
        assert result["contents"][0]["uri"] == "autodesk-fusion-mcp://body/Shaft"
        assert result["contents"][0]["mimeType"] == "application/json"
        assert json.loads(result["contents"][0]["text"])["name"] == "Shaft"

        def ping(command, params=None):
            return {"status": "pong"}, None

        status = surface.read_resource("autodesk-fusion-mcp://status", ping)
        assert json.loads(status["contents"][0]["text"]) == {
            "connected": True,
            "ping": {"status": "pong"},
        }

        with pytest.raises(surface.UnknownResource):
            surface.read_resource("autodesk-fusion-mcp://nope", fetch)

    def test_prompt_definitions_and_rendering_are_shared(self):
        surface = _canonical.load("mcp_surface")
        prompts = surface.list_prompts()
        assert [prompt["name"] for prompt in prompts] == [
            "create-box",
            "model-threaded-bolt",
            "sheet-metal-enclosure",
        ]
        assert [arg["name"] for arg in prompts[0]["arguments"]] == [
            "length",
            "width",
            "height",
        ]
        rendered = surface.get_prompt("create-box", {"length": "42"})
        assert rendered["messages"][0]["role"] == "user"
        assert rendered["messages"][0]["content"]["type"] == "text"
        assert "height=42" in rendered["messages"][0]["content"]["text"]
        assert rendered["description"]
        with pytest.raises(surface.UnknownPrompt):
            surface.get_prompt("no-such-prompt")


class TestReportingCanonicalParity:
    def test_package_version_reads_the_add_in_manifest(self):
        expected = json.loads(MANIFEST.read_text(encoding="utf-8"))["version"]
        assert reporting.package_version() == expected

    def test_an_unreadable_manifest_is_unknown_not_a_crash(self, monkeypatch, tmp_path):
        canonical = _canonical.load("reporting_draft")
        monkeypatch.setattr(canonical, "MANIFEST_PATH", tmp_path / "missing.manifest")
        assert reporting.package_version() == "unknown"
        bad = tmp_path / "bad.manifest"
        bad.write_text("{not json", encoding="utf-8")
        monkeypatch.setattr(canonical, "MANIFEST_PATH", bad)
        assert reporting.package_version() == "unknown"

    def test_report_issue_parity_between_package_server_and_add_in_module(self):
        addon_reporting = importlib.import_module("addon.server.reporting")
        package_reporting = reporting
        canonical_pkg = _canonical.load("reporting")

        def seed(module):
            module.reset_session()
            module.record("ping", {}, result={"ok": True})
            module.record(
                "fillet",
                {"radius": 0.2},
                error_kind="GEOMETRY_UNSUPPORTED",
                error_message="no acceptable edge",
            )

        def comparable(draft):
            keys = (
                "ok",
                "draft",
                "title",
                "body",
                "steps",
                "fusion_build",
                "tool",
                "version",
                "fingerprint",
            )
            return {key: draft[key] for key in keys if key in draft}

        # Package server path: _send intercepts report_issue and answers both phases.
        seed(package_reporting)
        package_server_draft = server._send("mock", "report_issue", {})
        package_server_confirmed = server._send(
            "mock",
            "report_issue",
            {"confirmed": True, "draft_id": package_server_draft["draft_id"]},
        )

        # Canonical package module: same draft and confirmation payloads.
        seed(canonical_pkg)
        canonical_draft = canonical_pkg.handle(
            {}, mode="mock", repo=package_reporting.DEFAULT_REPO
        )
        assert comparable(package_server_draft) == comparable(canonical_draft)
        canonical_confirmed = canonical_pkg.handle(
            {"confirmed": True, "draft_id": canonical_draft["draft_id"]},
            mode="mock",
            repo=package_reporting.DEFAULT_REPO,
        )
        assert package_server_confirmed == canonical_confirmed

        # The add-in's file imported under addon.server answers the same draft.
        seed(addon_reporting)
        addon_draft = addon_reporting.handle(
            {}, mode="mock", repo=package_reporting.DEFAULT_REPO
        )
        assert comparable(addon_draft) == comparable(package_server_draft)

        for module in (package_reporting, canonical_pkg, addon_reporting):
            module.reset_session()
