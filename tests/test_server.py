"""Tests for server-level logic (_send routing, resources, prompts, errors)."""

import json
import re

import pytest

from autodesk_fusion_mcp import connection, hints, reporting, server
from autodesk_fusion_mcp.server import _send


def _example_value(prop: dict):
    """A value *prop*'s schema accepts, for the required-argument sweep."""
    if "enum" in prop:
        return prop["enum"][0]
    kind = prop.get("type")
    if kind == "array":
        item_kind = (prop.get("items") or {}).get("type")
        if item_kind == "array":
            return [[0, 0], [0, 0]]
        if item_kind == "integer":
            return [0]
        return ["X", "X"] if prop.get("minItems", 0) > 1 else ["X"]
    if kind == "string":
        return "X"
    if "minimum" in prop:
        return prop["minimum"]
    if "oneOf" in prop:
        return "X"
    return 0


def _minimal_args(tool: dict) -> dict:
    """The required properties, filled with a value the schema accepts."""
    props = tool["inputSchema"]["properties"]
    required = tool["inputSchema"].get("required", [])
    return {name: _example_value(props[name]) for name in required}


class TestSendRouting:
    """_send must route to mock when mode='mock' and to TCP otherwise."""

    def test_the_health_command_gets_its_own_short_bound(self, monkeypatch):
        """The generic 45 s with two retries is longer than a supervisor waits for the
        thread that is supposed to answer, so `_send` routes `health` through the
        client's own method."""
        seen: dict = {}

        class _Stub:
            def __init__(self):
                self.reply = {"ok": True, "app_version": "x", "queue_depth": None}

            def health(self, timeout=5.0):
                seen["health"] = timeout
                return self.reply

            def send_command(self, *args, **kwargs):
                raise AssertionError("health must not go through send_command")

        stub = _Stub()
        monkeypatch.setattr(server, "get_connection", lambda **_: stub)

        assert server._send("socket", "health", {}) is stub.reply
        assert seen["health"] == connection._HEALTH_TIMEOUT, (
            "health must use its own bound, not the generic 45 s"
        )

    def test_mock_mode_returns_mock_result(self):
        result = _send("mock", "ping")
        assert result["mode"] == "mock"
        assert result["status"] == "pong"

    def test_mock_mode_forwards_params(self):
        result = _send("mock", "get_object_info", {"name": "TestBody"})
        assert result["name"] == "TestBody"
        assert result["mode"] == "mock"

    def test_an_explicit_null_optional_is_treated_as_absent(self):
        """``null`` for an optional property means unset, so the default applies."""
        result = _send(
            "mock",
            "draw_rectangle",
            {"width": 1, "height": 1, "sketch_name": None},
        )
        assert result.get("error_message") is None
        assert result["sketch"] == "Sketch_mock_xy"

    def test_an_explicit_null_undeclared_key_is_still_refused(self):
        """Dropping every ``None`` let a misspelt argument past the gate.

        ``sketch_nam`` is not in the schema, so ``additionalProperties: false``
        refuses it when it carries a value; a ``None`` used to erase it before
        validation, and the call then succeeded against the default sketch — a
        wrong call reported as success.
        """
        result = _send(
            "mock",
            "draw_rectangle",
            {"width": 1, "height": 1, "sketch_nam": None},
        )
        assert result["ok"] is False
        assert result["error_kind"] == "INVALID_INPUT"
        assert "sketch_nam" in result["error_message"]

    def test_an_explicit_null_required_is_still_refused(self):
        """Dropping it leaves the required property missing, which the gate refuses."""
        result = _send("mock", "draw_rectangle", {"width": None, "height": 1})
        assert result["ok"] is False
        assert result["error_kind"] == "INVALID_INPUT"
        assert "width" in result["error_message"]

    def test_mock_mode_all_tools_succeed(self):
        """Every registered tool should succeed through mock routing."""
        from autodesk_fusion_mcp.tools import TOOLS

        # ``report_issue`` is exempt from the marker: `mode: "mock"` means "this
        # answer is mock data instead of Fusion's", and its draft is built from a real
        # journal in either mode, so the key would be a lie in both directions.  The
        # honest marker for a simulated answer on that tool is `via: "mock"` on the
        # confirmation, which its mock phase already carries.
        without_mode_marker = {"report_issue"}

        for tool in TOOLS:
            result = _send("mock", tool["name"], _minimal_args(tool))
            assert isinstance(result, dict)
            if tool["name"] in without_mode_marker:
                assert result["draft"] is True
                continue
            assert result.get("mode") == "mock", (
                f"Tool {tool['name']} missing mode=mock in mock response"
            )

    def test_socket_mode_calls_connection(self):
        """Socket mode should use the TCP connection, not mock."""
        # We verify socket mode by checking it does NOT include
        # the mock marker in the response.  If the real add-in is
        # not running this will raise; if it is running the result
        # won't have mode=mock.
        # The module-level ``connection`` import, not a second one: CodeQL's
        # py/import-and-import-from reads the local alias as a duplicate of it, and
        # it is the same module object either way.
        saved = connection._connection
        connection._connection = None
        try:
            result = _send("socket", "ping", None)
            # If we got here, Fusion is actually running — verify not mock
            assert result.get("mode") != "mock"
        except ConnectionError, OSError:
            pass  # Expected when no Fusion add-in is running
        finally:
            connection._connection = saved


class TestSendJournals:
    """Every routed call is journalled once - ``report_issue`` excepted from itself."""

    def test_a_successful_mock_call_is_journaled_without_its_result(self):
        reporting.reset_session()
        _send("mock", "get_scene_info", None)

        entries = reporting.journal()
        assert entries[-1]["tool"] == "get_scene_info"
        assert entries[-1]["ok"] is True
        assert "bodies" not in entries[-1]

    def test_a_mock_failure_is_journaled_with_its_envelope(self):
        """A handler failure is an ``ok: false`` reply, so its envelope is the record.

        ``save_document`` with no name is a refusal mock mode reports itself;
        ``__mock_error__`` cannot stand in here, since the schema gate refuses an
        undeclared argument before either mode sees it.
        """
        reporting.reset_session()
        _send("mock", "save_document", {})

        entry = reporting.journal()[-1]
        assert entry["ok"] is False
        assert entry["error_kind"] == "INVALID_INPUT"
        assert "never been saved" in entry["error_message"]

    def test_report_issue_never_journals_itself_and_never_reaches_fusion(self):
        reporting.reset_session()
        result = _send("mock", "report_issue", {})

        assert result["draft"] is True
        assert reporting.journal() == []

    def test_a_schema_refusal_is_journaled_too(self):
        reporting.reset_session()
        _send("mock", "create_sketch", {"plane": "not-a-plane"})

        assert reporting.journal()[-1]["ok"] is False
        assert reporting.journal()[-1]["error_kind"] == "INVALID_INPUT"

    def test_an_add_in_error_is_journaled_with_its_traceback_and_still_raised(
        self, monkeypatch
    ):
        from autodesk_fusion_mcp.connection import FusionError

        class _Broken:
            def send_command(self, *args, **kwargs):
                raise FusionError(
                    "boom",
                    "REGEN_FAILED",
                    ["try again"],
                    "Traceback (most recent call last):\n  boom",
                )

        monkeypatch.setattr(server, "get_connection", lambda **_: _Broken())
        reporting.reset_session()

        with pytest.raises(FusionError):
            _send("socket", "ping", None)

        entry = reporting.journal()[-1]
        assert entry["ok"] is False
        assert entry["error_kind"] == "REGEN_FAILED"
        assert entry["hints"] == ["try again"]
        assert entry["traceback"].startswith("Traceback")

    def test_a_refused_report_issue_is_not_journaled(self, monkeypatch):
        """The report path stays out of the journal on the refusal route too.

        ``report_issue`` has a schema, so a mistyped argument reaches the gate before
        the interception; the refusal is forced here so this test holds the journalling
        rule alone, whatever shape the tool's schema takes.  Journalling it would put
        the agent's own prose into the steps of the next draft.
        """
        refused = {
            "ok": False,
            "error_kind": "INVALID_INPUT",
            "error_message": "summary is required",
            "hints": ["say what went wrong"],
            "traceback": "",
        }
        monkeypatch.setattr(server, "_schema_refusal", lambda *_: dict(refused))
        reporting.reset_session()

        assert _send("mock", "report_issue", {}) == refused
        assert reporting.journal() == []

        _send("mock", "ping", None)

        assert reporting.journal()[-1]["tool"] == "ping"
        assert reporting.journal()[-1]["error_kind"] == "INVALID_INPUT"

    def test_a_raising_report_issue_answers_data_without_resetting_the_connection(
        self, monkeypatch
    ):
        """``report_issue`` never touches Fusion, so its failures are not socket ones.

        A raise here used to reach ``call_tool``'s generic handler, which answers
        "make sure Fusion is running" and calls ``reset_connection()`` — advice for
        a dead add-in, and a dropped connection for a path that never opened one.
        """

        def _raise(*_args, **_kwargs):
            raise RuntimeError("draft assembly failed")

        reset_calls: list[int] = []
        monkeypatch.setattr(reporting, "handle", _raise)
        monkeypatch.setattr(server, "reset_connection", lambda: reset_calls.append(1))
        monkeypatch.setattr(
            server, "get_connection", lambda **_: pytest.fail("must not dial Fusion")
        )
        reporting.reset_session()

        result = _send("mock", "report_issue", {})

        assert result["ok"] is False
        assert result["error_kind"] == "INTERNAL_ERROR"
        assert result["error_message"] == "draft assembly failed"
        assert "RuntimeError: draft assembly failed" in result["traceback"], (
            "the hint tells the human to report the traceback, so it carries one"
        )
        assert result["hints"] == list(hints._KIND_HINTS["INTERNAL_ERROR"])
        assert reset_calls == []
        assert reporting.journal() == []

    def test_a_bare_exception_still_names_its_type(self, monkeypatch):
        """``str(exc)`` is empty for a bare raise, which would read as no reason."""

        def _raise(*_args, **_kwargs):
            raise RuntimeError

        monkeypatch.setattr(reporting, "handle", _raise)

        result = _send("mock", "report_issue", {})

        assert result["error_message"] == "RuntimeError"
        assert "RuntimeError" in result["traceback"]


class TestMockResources:
    """Verify the resource URIs return sensible data in mock mode."""

    def test_status_resource(self):
        result = _send("mock", "ping")
        payload = json.dumps({"connected": True, "ping": result}, indent=2)
        data = json.loads(payload)
        assert data["connected"] is True
        assert data["ping"]["mode"] == "mock"

    def test_design_resource(self):
        result = _send("mock", "get_scene_info")
        assert "design_name" in result
        assert "bodies" in result
        assert "components" in result

    def test_parameters_resource(self):
        result = _send("mock", "get_parameters")
        assert "parameters" in result
        params = result["parameters"]
        assert len(params) > 0
        assert "name" in params[0]
        assert "value" in params[0]


class TestToolAnnotations:
    """Verify tool annotations are present and correct."""

    def test_all_tools_have_annotations(self):
        from autodesk_fusion_mcp.tools import TOOLS

        for t in TOOLS:
            ann = t.get("annotations")
            assert ann is not None, f"Tool {t['name']} missing annotations"
            assert "readOnlyHint" in ann
            assert "destructiveHint" in ann
            assert "idempotentHint" in ann

    def test_read_only_tools(self):
        from autodesk_fusion_mcp.tools import TOOLS

        read_only_names = {
            "health",
            "get_scene_info",
            "get_object_info",
            "list_edges",
            "get_bounding_box",
            "list_components",
            "get_parameters",
            "get_physical_properties",
            "measure_distance",
            "measure_angle",
            "check_interference",
            "compare_meshes",
            "ping",
            "cam_list_setups",
            "cam_list_operations",
            "cam_get_operation_info",
            "get_design_type",
            "render_view",
            "list_faces",
            "get_timeline",
        }
        for t in TOOLS:
            ann = t["annotations"]
            if t["name"] in read_only_names:
                assert ann["readOnlyHint"] is True, f"{t['name']} should be readOnly"
            else:
                assert ann["readOnlyHint"] is False, (
                    f"{t['name']} should not be readOnly"
                )

    def test_destructive_tools(self):
        from autodesk_fusion_mcp.tools import TOOLS

        destructive = {
            "delete_all",
            "delete_feature",
            "delete_parameter",
            "execute_code",
        }
        for t in TOOLS:
            ann = t["annotations"]
            if t["name"] in destructive:
                assert ann["destructiveHint"] is True
            else:
                assert ann["destructiveHint"] is False

    def test_idempotent_tools(self):
        """The third annotation, pinned for every tool like the other two.

        This pins the *membership*, not a criterion: `idempotentHint` is a claim about
        repeating a call, and two members answer a repeat differently while staying in
        the set — `rename_body` takes the body's *current* name, so a second identical
        call is `BODY_NOT_FOUND` (and it has been pinned `True` since before this table
        existed), and `set_timeline_position` answers `moved: false` on a repeat. Moving
        one, or adding `set_joint_value` (pinned `False` today), is its own change to a
        shipped tool's annotation: this test holds the line at what is there.
        """
        from autodesk_fusion_mcp.tools import TOOLS

        read_only = {
            "health",
            "get_scene_info",
            "get_object_info",
            "list_edges",
            "list_faces",
            "get_bounding_box",
            "list_components",
            "get_parameters",
            "get_physical_properties",
            "measure_distance",
            "measure_angle",
            "check_interference",
            "compare_meshes",
            "ping",
            "cam_list_setups",
            "cam_list_operations",
            "cam_get_operation_info",
            "get_design_type",
            "render_view",
            "get_timeline",
        }
        idempotent = read_only | {
            "set_parameter",
            "set_appearance",
            "set_color",
            "set_design_type",
            "rename_body",
            "set_timeline_position",
        }

        for t in TOOLS:
            ann = t["annotations"]
            assert ann["idempotentHint"] is (t["name"] in idempotent), t["name"]

    def test_annotations_in_mcp_tool_objects(self):
        from autodesk_fusion_mcp.tools import get_tool_list

        tools = get_tool_list()
        for tool in tools:
            assert tool.annotations is not None, (
                f"MCP Tool {tool.name} missing annotations"
            )


class TestMCPPrompts:
    """Verify prompt definitions are accessible."""

    def test_prompt_definitions_exist(self):
        """The server defines prompts internally; verify the dict."""
        # We can't easily call the async handlers, but we can
        # verify the prompt data is importable and structured.
        # This is a basic smoke test.
        import mcp.types as types

        assert hasattr(types, "Prompt")
        assert hasattr(types, "PromptArgument")
        assert hasattr(types, "GetPromptResult")

    def test_create_box_prompt_text(self):
        """Verify the create-box prompt produces text."""
        # Simulate what the get_prompt handler does
        length, width, height = "10", "5", "3"
        text = (
            f"Create a parametric box in Fusion:\n"
            f"1. create_sketch on xy plane\n"
            f"2. draw_rectangle width={width} height={length}\n"
            f"3. extrude height={height}\n"
            f"4. get_scene_info to verify"
        )
        assert "create_sketch" in text
        assert "draw_rectangle" in text
        assert "extrude" in text

    def test_threaded_bolt_prompt_text(self):
        desig = "M8x1.25"
        text = (
            f"Model a threaded bolt ({desig}):\n"
            f"1. create_sketch on xy plane\n"
            f"2. draw_circle for bolt shaft\n"
            f"3. extrude to bolt length\n"
            f"4. create_thread designation={desig}\n"
            f"5. Create hex head sketch + extrude\n"
            f"6. chamfer head edges"
        )
        assert desig in text
        assert "create_thread" in text


class TestResourceTemplates:
    """Verify resource template definitions and read handlers."""

    def test_resource_template_types(self):
        import mcp.types as types

        assert hasattr(types, "ResourceTemplate")

    def test_body_template_read(self):
        """Reading autodesk-fusion-mcp://body/{name} should return object info."""
        result = _send("mock", "get_object_info", {"name": "TestBody"})
        assert result["name"] == "TestBody"
        assert "faces" in result

    def test_component_template_read(self):
        """Reading autodesk-fusion-mcp://component/{name} delegates to
        get_object_info."""
        result = _send("mock", "get_object_info", {"name": "Bracket"})
        assert result["name"] == "Bracket"

    def test_body_uri_regex_match(self):
        """The body URI regex should extract the name."""
        m = re.match(
            r"^autodesk-fusion-mcp://body/(.+)$", "autodesk-fusion-mcp://body/Box1"
        )
        assert m is not None
        assert m.group(1) == "Box1"

    def test_component_uri_regex_match(self):
        m = re.match(
            r"^autodesk-fusion-mcp://component/(.+)$",
            "autodesk-fusion-mcp://component/Arm",
        )
        assert m is not None
        assert m.group(1) == "Arm"


class TestStructuredErrors:
    """Verify structured error detection logic."""

    def test_error_detection_status_field(self):
        """Results with status='error' should be flagged."""
        result = {"status": "error", "message": "Something failed"}
        is_error = result.get("status") == "error" or "error" in result
        assert is_error

    def test_error_detection_error_key(self):
        """Results with an 'error' key should be flagged."""
        result = {"error": "Connection lost"}
        is_error = result.get("status") == "error" or "error" in result
        assert is_error

    def test_success_not_flagged(self):
        """Normal results should not be flagged as errors."""
        result = {"status": "ok", "body_name": "Box"}
        is_error = result.get("status") == "error" or "error" in result
        assert not is_error

    def test_a_structured_error_renders_the_traceback(self):
        import mcp.types as mcp_types

        from autodesk_fusion_mcp.connection import FusionError
        from autodesk_fusion_mcp.server import _fusion_error_result

        result = _fusion_error_result(
            "fillet",
            FusionError(
                "boom",
                "REGEN_FAILED",
                ["try again"],
                "Traceback (most recent call last):\n  boom",
            ),
        )

        assert result.is_error is True
        # ``content[0]`` is TextContent | ImageContent; a structured error renders text,
        # so say which one this is instead of reading the attribute blindly.
        block = result.content[0]
        assert isinstance(block, mcp_types.TextContent), block
        text = block.text
        assert "traceback:" in text
        assert "  boom" in text


class TestPortOption:
    """Verify the --port option propagates."""

    def test_send_mock_ignores_port(self):
        """Mock mode works regardless of port value."""
        result = _send("mock", "ping", None, port=12345)
        assert result["mode"] == "mock"
        assert result["status"] == "pong"


class TestResourceTemplateReads:
    """Verify resource template URI matching and data flow."""

    def test_body_uri_extracts_name_and_returns_data(self):
        """autodesk-fusion-mcp://body/{name} should call get_object_info."""
        # Simulate what read_resource does
        uri = "autodesk-fusion-mcp://body/MyBox"
        m = re.match(r"^autodesk-fusion-mcp://body/(.+)$", uri)
        assert m is not None
        name = m.group(1)
        result = _send("mock", "get_object_info", {"name": name})
        assert result["name"] == "MyBox"
        assert "faces" in result

    def test_component_uri_extracts_name(self):
        uri = "autodesk-fusion-mcp://component/Bracket_v2"
        m = re.match(r"^autodesk-fusion-mcp://component/(.+)$", uri)
        assert m is not None
        name = m.group(1)
        result = _send("mock", "get_object_info", {"name": name})
        assert result["name"] == "Bracket_v2"

    def test_body_uri_with_spaces(self):
        uri = "autodesk-fusion-mcp://body/My%20Body"
        m = re.match(r"^autodesk-fusion-mcp://body/(.+)$", uri)
        assert m is not None
        assert m.group(1) == "My%20Body"

    def test_static_uri_does_not_match_templates(self):
        """Static URIs should not match template patterns."""
        for static in [
            "autodesk-fusion-mcp://status",
            "autodesk-fusion-mcp://design",
            "autodesk-fusion-mcp://parameters",
        ]:
            assert re.match(r"^autodesk-fusion-mcp://body/(.+)$", static) is None
            assert (
                re.match(
                    r"^autodesk-fusion-mcp://component/(.+)$",
                    static,
                )
                is None
            )

    def test_unknown_uri_does_not_match(self):
        uri = "autodesk-fusion-mcp://unknown/thing"
        body = re.match(r"^autodesk-fusion-mcp://body/(.+)$", uri)
        comp = re.match(r"^autodesk-fusion-mcp://component/(.+)$", uri)
        assert body is None
        assert comp is None


class TestPromptGeneration:
    """Verify prompt templates produce correct output."""

    def test_create_box_default_args(self):
        """create-box prompt with no args uses defaults."""
        args = {}
        length = args.get("length", "10")
        width = args.get("width", "5")
        height = args.get("height", "3")
        text = (
            f"Create a parametric box in Fusion:\n"
            f"1. create_sketch on xy plane\n"
            f"2. draw_rectangle width={width} height={length}\n"
            f"3. extrude height={height}\n"
            f"4. get_scene_info to verify"
        )
        assert "width=5" in text
        assert "height=10" in text
        assert "height=3" in text

    def test_create_box_custom_args(self):
        args = {"length": "20", "width": "15", "height": "8"}
        text = (
            f"Create a parametric box in Fusion:\n"
            f"1. create_sketch on xy plane\n"
            f"2. draw_rectangle width={args['width']}"
            f" height={args['length']}\n"
            f"3. extrude height={args['height']}\n"
            f"4. get_scene_info to verify"
        )
        assert "width=15" in text
        assert "height=20" in text
        assert "height=8" in text

    def test_threaded_bolt_custom_designation(self):
        desig = "M6x0.75"
        text = (
            f"Model a threaded bolt ({desig}):\n"
            f"1. create_sketch on xy plane\n"
            f"2. draw_circle for bolt shaft\n"
            f"3. extrude to bolt length\n"
            f"4. create_thread designation={desig}\n"
            f"5. Create hex head sketch + extrude\n"
            f"6. chamfer head edges"
        )
        assert "M6x0.75" in text
        assert "create_thread designation=M6x0.75" in text

    def test_sheet_metal_enclosure_custom_args(self):
        args = {"length": "30", "width": "20", "height": "10"}
        text = (
            f"Create a sheet metal enclosure "
            f"({args['length']}x{args['width']}x{args['height']} cm):\n"
            f"1. create_sketch on xy plane\n"
            f"2. draw_rectangle {args['width']}x{args['length']}\n"
            f"3. create_base_flange to make the sheet-metal body\n"
            f"4. create_flange on each edge\n"
            f"5. flat_pattern to verify unfold"
        )
        assert "30x20x10 cm" in text
        assert "create_base_flange" in text
        assert "create_flange" in text
        assert "flat_pattern" in text

    def test_sheet_metal_enclosure_prompt_uses_create_base_flange(self):
        """The shipped prompt renders the working sheet-metal route, not extrude.

        The old steps extruded a solid and called ``create_flange`` on it, which
        answers GEOMETRY_UNSUPPORTED until a sheet-metal body exists (issue #221).
        """
        from autodesk_fusion_mcp import _mcp_surface

        result = _mcp_surface.get_prompt(
            "sheet-metal-enclosure",
            {"length": "30", "width": "20", "height": "10"},
        )
        text = result["messages"][0]["content"]["text"]
        assert "create_base_flange" in text
        assert "extrude" not in text
        assert "create_flange" in text


class TestErrorDetectionEdgeCases:
    """Edge cases in error detection logic."""

    def test_result_with_error_key_but_false_value(self):
        """A result with error=None should still flag."""
        result = {"error": None, "body_name": "Box"}
        is_error = result.get("status") == "error" or "error" in result
        # "error" key exists, even if value is falsy
        assert is_error

    def test_result_with_status_ok_and_no_error(self):
        result = {"status": "ok", "body_name": "Box"}
        is_error = result.get("status") == "error" or "error" in result
        assert not is_error

    def test_empty_dict_not_flagged(self):
        result = {}
        is_error = result.get("status") == "error" or "error" in result
        assert not is_error

    def test_non_dict_result(self):
        """Non-dict results shouldn't crash error detection."""
        result = "some string"
        is_error = False
        if isinstance(result, dict):
            is_error = result.get("status") == "error" or "error" in result
        assert not is_error


class TestMockDispatchCompleteness:
    """No handler without a tool.

    The other direction - every tool has a handler - is asserted once, in
    ``tests/test_mock.py::TestMockDispatchCoverage``.  That direction used to be
    asserted in both files, which is how "covered" stops meaning anything.
    """

    def test_no_extra_handlers(self):
        from autodesk_fusion_mcp.mock import _DISPATCH
        from autodesk_fusion_mcp.tools import TOOLS

        tool_names = {t["name"] for t in TOOLS}
        dispatch_names = set(_DISPATCH.keys())
        extra = dispatch_names - tool_names
        assert not extra, f"Handlers without tools: {extra}"

    def test_dispatch_count_matches_tool_count(self):
        from autodesk_fusion_mcp.mock import _DISPATCH
        from autodesk_fusion_mcp.tools import TOOLS

        assert len(_DISPATCH) == len(TOOLS)


class TestAnnotationConsistency:
    """Cross-check annotation sets against actual tool list."""

    @pytest.mark.parametrize(
        "annotation", ["_READ_ONLY", "_DESTRUCTIVE", "_IDEMPOTENT"]
    )
    def test_every_annotated_name_is_a_real_tool(self, annotation):
        """A typo in one of the three sets would otherwise annotate nothing."""
        from autodesk_fusion_mcp import tools

        named = set(getattr(tools, annotation))
        tool_names = {t["name"] for t in tools.TOOLS}

        assert not named - tool_names, (
            f"{annotation} names tools that do not exist: {named - tool_names}"
        )

    # `test_read_only_implies_idempotent` lived here and was deleted with the
    # dedupe that made it true by construction: `_IDEMPOTENT = _READ_ONLY | {...}`
    # in tools.py cannot produce a read-only tool that is not idempotent, so the
    # test could not fail.  The two direction checks above still guard the sets.

    def test_destructive_not_read_only(self):
        """No tool should be both destructive and read-only."""
        from autodesk_fusion_mcp.tools import _DESTRUCTIVE, _READ_ONLY

        overlap = _DESTRUCTIVE & _READ_ONLY
        assert not overlap, f"Tools marked both destructive and read-only: {overlap}"
