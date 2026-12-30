"""One validation module, called by the add-in and by mock mode.

Mock mode has no Fusion to refuse anything, so it applies the add-in's own parameter
checks.  These tests compare the two *answers* — the envelope mock mode returns and the
exception the handler raises — instead of trusting both to call the same function: the
same ``error_kind`` and the same ``error_message``.  Most parameter sets below are
refused before any body is read, which is why the body many of these calls pass is a
sentinel that any read of would fail on; the cases whose command resolves a body or a
face first - ``ruled_surface``'s ``rule_type``, ``thicken_surface``'s ``direction``,
``extrude``'s ``direction`` and others - pass a real one.  Either way the two sides are
compared on kind and message.
"""

from __future__ import annotations

import builtins

import pytest

from addon.server import hints as addon_hints
from addon.server import rules
from addon.server.cam_tool import build_tool_json
from autodesk_fusion_mcp import _rules, mock
from tests.fakes.bodies import FakeBody, FakeFace, body_with_edges
from tests.fakes.collection import FakeCollection
from tests.fakes.design import FakeComponent, FakeDesign, FakeOccurrence
from tests.fakes.sketch import FakeSketch

#: Refused from the parameters alone, so no body is ever touched.
BAD_EDGE_SELECTORS = [
    {"edge_indices": [0], "edge_points": [[0, 0, 0]]},
    {"edge_selection": "top", "edge_indices": [0]},
    {"edge_selection": "top", "edge_points": [[0, 0, 0]]},
    {"edge_indices": []},
    {"edge_points": []},
    {"edge_selection": "diagonal"},
    {"edge_indices": [1.9]},
    {"edge_indices": [True]},
    {"edge_points": [[0, 0]]},
    {"edge_points": [0]},
    # A bare 3 is not a point: it must not read as "three coordinates" either.
    {"edge_points": [3]},
    # Neither selector is a list: iterating one used to raise ``TypeError``.
    {"edge_indices": 3},
    {"edge_points": 3},
]


@pytest.fixture
def bare_handler(handler_module):
    """A handler with no design: the parameter checks run before one is needed."""
    return handler_module.CommandHandler.__new__(handler_module.CommandHandler)


@pytest.mark.parametrize("params", BAD_EDGE_SELECTORS)
def test_the_handler_and_the_mock_refuse_an_edge_selector_alike(bare_handler, params):
    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler._select_edges(
            object(),
            params.get("edge_selection", "all"),
            indices=params.get("edge_indices"),
            points=params.get("edge_points"),
        )

    refused = mock._edge_selector_error(params)

    assert refused is not None
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


def test_a_usable_edge_selector_is_refused_by_neither_side():
    """The table above must not have turned a call Fusion accepts into a refusal."""
    assert mock._edge_selector_error({"edge_selection": "top"}) is None
    assert mock._edge_selector_error({"edge_indices": [0, 1]}) is None
    assert mock._edge_selector_error({"edge_points": [[0, 0, 0]]}) is None
    assert rules.edge_selector_refusal({"edge_selection": "all"}) is None
    assert rules.edge_selector_refusal({"edge_indices": [0, 1]}) is None
    assert rules.edge_selector_refusal({"edge_points": [[0, 0, 0]]}) is None


BAD_FACE_SELECTORS = [
    {"face_selection": "top", "face_indices": [0]},
    {"face_indices": 3},
    {"face_indices": []},
    {"face_indices": [1.9]},
    {"face_indices": [True]},
    {"face_indices": ["0"]},
    {"face_indices": [0, "1"]},
    # A repr containing whitespace must still classify through the hint rule.
    {"face_indices": [[0, 1]]},
]


@pytest.mark.parametrize("params", BAD_FACE_SELECTORS)
def test_the_handler_and_the_mock_refuse_a_face_selector_alike(bare_handler, params):
    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler._select_faces(
            object(),
            params.get("face_selection"),
            indices=params.get("face_indices"),
        )

    refused = mock._face_selector_error(params)

    assert refused is not None
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)
    assert refused["hints"] == addon_hints.classify(raised.value)[1]


@pytest.mark.parametrize(
    ("params", "message", "expected_hints"),
    [
        (
            {"face_selection": "top", "face_indices": [0]},
            "face_selection 'top' cannot be combined with face_indices — "
            "pass one selector, not two",
            [
                "Only one face selector applies at a time; nothing was written.",
                "Pass face_indices, or face_selection — not both.",
            ],
        ),
        (
            {"face_indices": 3},
            "face_indices needs a list of whole numbers, got 3",
            [
                "A face selector is a list; nothing was written.",
                "Pass face_indices as whole numbers from list_faces.",
            ],
        ),
        (
            {"face_indices": []},
            "face_indices was empty — name at least one face, or omit it to use "
            "the default selection",
            [
                "Face indices are positional and come from list_faces.",
                "Re-run list_faces after the body changes — an index can move.",
            ],
        ),
        (
            {"face_indices": [0.5]},
            "Face index 0.5 is not a whole number — indices are whole numbers from "
            "list_faces",
            [
                "Face indices are whole numbers from list_faces; nothing was written.",
                "Call list_faces (body_name=...) and pass one of its indices.",
            ],
        ),
    ],
)
def test_face_selector_refusals_are_one_sentence_each(params, message, expected_hints):
    refused = rules.face_selector_refusal(params)

    assert refused is not None
    assert (refused.error_kind, str(refused)) == ("INVALID_INPUT", message)
    kind, hints = addon_hints.classify(refused)
    assert kind == "INVALID_INPUT"
    assert hints == expected_hints


def test_a_usable_face_selector_is_refused_by_neither_side():
    for params in ({"face_selection": "top"}, {"face_indices": [0, 1]}, {}):
        assert rules.face_selector_refusal(params) is None
        assert mock._face_selector_error(params) is None


@pytest.mark.parametrize(
    ("command", "params"),
    [
        (
            "shell",
            {
                "thickness": 0.2,
                "body_name": "Plate",
                "face_selection": "top",
                "face_indices": [0],
            },
        ),
        (
            "draft_faces",
            {
                "body_name": "Plate",
                "angle": 2,
                "face_selection": "vertical",
                "face_indices": [0],
            },
        ),
        (
            "offset_faces",
            {
                "body_name": "Plate",
                "distance": 0.2,
                "face_selection": "top",
                "face_indices": [0],
            },
        ),
        ("split_face", {"body_name": "Plate", "face_indices": []}),
        ("shell", {"thickness": 0.2, "body_name": "Plate", "face_indices": 3}),
        (
            "draft_faces",
            {"body_name": "Plate", "angle": 2, "face_indices": 3},
        ),
        (
            "offset_faces",
            {"body_name": "Plate", "distance": 0.2, "face_indices": 3},
        ),
        ("split_face", {"body_name": "Plate", "face_indices": 3}),
        ("shell", {"thickness": 0.2, "body_name": "Plate", "face_indices": []}),
        ("draft_faces", {"body_name": "Plate", "angle": 2, "face_indices": []}),
        (
            "offset_faces",
            {"body_name": "Plate", "distance": 0.2, "face_indices": []},
        ),
        ("shell", {"thickness": 0.2, "body_name": "Plate", "face_indices": [True]}),
        (
            "draft_faces",
            {"body_name": "Plate", "angle": 2, "face_indices": [True]},
        ),
        (
            "offset_faces",
            {"body_name": "Plate", "distance": 0.2, "face_indices": [True]},
        ),
        ("split_face", {"body_name": "Plate", "face_indices": [True]}),
        ("shell", {"thickness": 0.2, "body_name": "Plate", "face_indices": [2.5]}),
        ("split_face", {"body_name": "Plate", "face_indices": ["0"]}),
    ],
)
def test_the_four_face_tools_refuse_a_bad_selector_like_mock(
    bound_handler, command, params
):
    body = FakeBody("Plate", faces=FakeCollection([FakeFace(), FakeFace()]))
    handler = bound_handler(FakeDesign(bodies=[body]))

    with pytest.raises(addon_hints.Refusal) as raised:
        getattr(handler, command)(**params)

    refused = mock.mock_command(command, params)

    assert refused["ok"] is False
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)
    assert refused["hints"] == addon_hints.classify(raised.value)[1]


@pytest.mark.parametrize(
    ("command", "params"),
    [
        (
            "draft_faces",
            {"body_name": "Plate", "angle": 2, "face_selection": "sideways"},
        ),
        (
            "offset_faces",
            {"body_name": "Plate", "distance": 0.2, "face_selection": "sideways"},
        ),
    ],
)
def test_unknown_face_selection_is_the_same_sentence_on_both_sides(
    bound_handler, command, params
):
    body = FakeBody("Plate", faces=FakeCollection([FakeFace(), FakeFace()]))
    handler = bound_handler(FakeDesign(bodies=[body]))

    with pytest.raises(RuntimeError) as raised:
        getattr(handler, command)(**params)

    refused = mock.mock_command(command, params)

    assert refused["ok"] is False
    assert refused["error_kind"] == "INVALID_INPUT"
    assert refused["error_message"] == str(raised.value)
    assert refused["hints"] == addon_hints.classify(raised.value)[1]
    assert any("all / top / bottom / vertical" in h for h in refused["hints"])


@pytest.mark.parametrize(
    ("command", "params"),
    [
        (
            "draft_faces",
            {
                "body_name": "Block",
                "angle": 2,
                "face_selection": "all",
                "pull_direction_plane": "zz",
            },
        ),
        ("split_body", {"body_name": "Block", "splitting_plane": "zz"}),
        ("split_body", {"body_name": "Block", "splitting_body": "Tool/"}),
        ("split_face", {"body_name": "Block", "splitting_plane": "zz"}),
    ],
    ids=["draft-plane", "split-plane", "split-body-name", "split-face-plane"],
)
def test_plane_and_splitting_body_refusals_match_the_handler(
    bound_handler, command, params
):
    """The plane rule and splitting_body lookup answer the same sentence as mock."""
    body = FakeBody("Block", faces=FakeCollection([FakeFace()]))
    tool = FakeBody("Tool", faces=FakeCollection([FakeFace()]))
    handler = bound_handler(FakeDesign(bodies=[body, tool]))

    with pytest.raises(addon_hints.Refusal) as raised:
        getattr(handler, command)(**params)

    refused = mock.mock_command(command, params)

    assert refused["ok"] is False
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)
    assert refused["hints"] == addon_hints.classify(raised.value)[1]


def test_the_handler_and_the_mock_refuse_a_target_body_on_a_new_body(bare_handler):
    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler._resolve_target_body("Body1", "new_body")

    refused = mock._target_body_error({"target_body": "Body1"})

    assert refused is not None
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


def test_a_usable_operation_is_refused_by_neither_side(bare_handler):
    for operation in rules.OPERATION_NAMES:
        assert rules.operation_refusal(operation) is None
        bare_handler._operation_type(operation)
        reply = mock.mock_command("extrude", {"height": 1.0, "operation": operation})
        assert reply["ok"] is True


def test_a_non_string_operation_is_a_refusal_not_a_crash():
    """A direct caller can send a list; membership must not raise TypeError."""
    operation = ["cut"]

    refusal = rules.operation_refusal(operation)
    assert refusal is not None
    assert refusal.error_kind == "INVALID_INPUT"
    refused = mock.mock_command("extrude", {"height": 1.0, "operation": operation})
    assert refused["ok"] is False
    assert refused["error_kind"] == "INVALID_INPUT"


@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("extrude", {"height": 1.0, "operation": "frobnicate"}),
        ("revolve", {"angle": 90, "operation": "frobnicate"}),
        (
            "sweep",
            {
                "profile_index": 0,
                "path_sketch_name": "Path",
                "operation": "frobnicate",
            },
        ),
        (
            "loft",
            {"profile_sketch_names": ["S1", "S2"], "operation": "frobnicate"},
        ),
    ],
)
def test_an_unknown_operation_is_refused_before_the_design_is_read(
    bare_handler, method, params
):
    with pytest.raises(addon_hints.Refusal) as raised:
        getattr(bare_handler, method)(**params)

    assert raised.value.error_kind == "INVALID_INPUT"
    assert str(raised.value) == (
        "Unknown operation 'frobnicate' — use new_body/join/cut/intersect"
    )


def test_an_unknown_boolean_operation_is_refused_before_the_design_is_read(
    bare_handler,
):
    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler.boolean_operation(
            target_body="NoSuch", tool_body="Tool", operation="frobnicate"
        )

    assert raised.value.error_kind == "INVALID_INPUT"
    assert str(raised.value) == (
        "Unknown boolean op 'frobnicate' — use join/cut/intersect"
    )


def test_boolean_operation_judges_its_operation_before_the_body_lookup(bound_handler):
    handler = bound_handler(FakeDesign(features=0, bodies=[FakeBody("Tool")]))
    params = {
        "target_body": "NoSuch",
        "tool_body": "Tool",
        "operation": "frobnicate",
    }

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.boolean_operation(**params)

    refused = mock.mock_command("boolean_operation", params)
    assert refused["ok"] is False
    assert refused["error_kind"] == "INVALID_INPUT"
    assert refused["error_message"] == str(raised.value)


@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("extrude", {"height": 1.0, "direction": "both"}),
        ("revolve", {"angle": 90, "axis_direction_x": 0, "axis_direction_y": 0}),
        ("loft", {"profile_sketch_names": ["S1"]}),
        ("set_design_type", {"design_type": "hybrid"}),
        (
            "add_joint",
            {
                "component_one": "A",
                "component_two": "B",
                "joint_type": "slider",
                "face_one": 0,
                "face_two": 0,
                "axis": "w",
            },
        ),
        (
            "create_as_built_joint",
            {
                "component_one": "A",
                "component_two": "B",
                "joint_type": "slider",
                "face_one": 0,
                "face_two": 0,
                "axis": "w",
            },
        ),
    ],
)
def test_parameter_only_refusals_precede_the_design_read(bare_handler, method, params):
    refused = mock.mock_command(method, params)
    assert refused["ok"] is False
    assert refused["error_kind"] == "INVALID_INPUT"

    with pytest.raises(RuntimeError) as raised:
        getattr(bare_handler, method)(**params)

    assert addon_hints.classify(raised.value)[0] == "INVALID_INPUT"
    assert str(raised.value) == refused["error_message"]


@pytest.mark.parametrize("operation", ["cut", "join", "intersect"])
def test_a_target_body_on_a_targeted_operation_is_refused_by_neither_side(operation):
    """No body is looked up here: mock mode has no design to look it up in."""
    assert rules.target_body_refusal({"target_body": "Body1"}, operation) is None
    assert (
        mock._target_body_error({"target_body": "Body1", "operation": operation})
        is None
    )


def test_a_missing_target_body_is_not_a_refusal(bare_handler):
    assert bare_handler._resolve_target_body(None, "new_body") is None
    assert rules.target_body_refusal({}, "new_body") is None
    assert mock._target_body_error({"operation": "new_body"}) is None


def test_the_handler_and_the_mock_refuse_an_unknown_rule_type_alike(bound_handler):
    """The text one place owns, compared as the handler raises it and the mock sends it.

    ``ruled_surface`` reaches the check only after it has a body and an edge, so the
    body is a fake one: the refusal is still decided by the parameter alone.
    """
    body = body_with_edges("Body1", [((0.0, 0.0, 0.0), (0.0, 10.0, 0.0))])
    handler = bound_handler(FakeDesign(bodies=[body]))

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.ruled_surface("Body1", edge_index=0, rule_type="Tangent")

    refused = mock._ruled_surface({"body_name": "Body1", "rule_type": "Tangent"})

    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


@pytest.mark.parametrize("rule_type", ["normal", "tangent"])
def test_a_usable_rule_type_is_refused_by_neither_side(rule_type):
    assert rules.rule_type_refusal(rule_type) is None


def test_the_handler_and_the_mock_refuse_an_unknown_direction_alike(bound_handler):
    """One message, one kind, both sides - the value every mode must refuse.

    ``thicken_surface`` looks its body up before it judges the direction, so the body is
    a fake one, which Fusion never holds: the refusal is still decided by the parameter
    alone, because mock mode judges only the name's shape.
    """
    surface = FakeBody("Surface")
    handler = bound_handler(FakeDesign(bodies=[surface]))

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.thicken_surface("Surface", thickness=0.2, direction="both")

    refused = mock._thicken_surface(
        {"body_name": "Surface", "thickness": 0.2, "direction": "both"}
    )

    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


def test_the_handler_and_the_mock_refuse_a_zero_revolve_axis_alike(bound_handler):
    """A zero direction has no axis; the shared rule says so on both sides."""
    sketch = FakeSketch(name="Sketch1", profile_count=1)
    handler = bound_handler(FakeDesign(sketches=[sketch]))
    params = {
        "angle": 90,
        "sketch_name": "Sketch1",
        "axis_direction_x": 0,
        "axis_direction_y": 0,
        "axis_direction_z": 0,
    }

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.revolve(**params)

    refused = mock.mock_command("revolve", params)

    assert refused["ok"] is False
    assert refused["error_kind"] == raised.value.error_kind == "INVALID_INPUT"
    assert refused["error_message"] == str(raised.value)
    assert refused["hints"] == addon_hints.classify(raised.value)[1]


@pytest.mark.parametrize(
    ("field", "value", "fragment"),
    [
        # A numeric string is not a number: the handler would crash on dx * dx.
        ("axis_direction_x", "1", "must be a number"),
        ("axis_direction_x", None, "must be a number"),
        ("axis_direction_y", [0], "must be a number"),
        ("axis_origin_x", {"x": 0}, "must be a number"),
        ("axis_origin_x", True, "must be a number"),
        ("axis_direction_x", "0", "must be a number"),
        # 10**400 is a valid JSON number whose float() raises OverflowError.
        ("axis_direction_x", 10**400, "outside the range Fusion can store"),
        ("axis_origin_x", 10**400, "outside the range Fusion can store"),
        ("axis_direction_x", float("nan"), "must be finite"),
        ("axis_origin_y", float("inf"), "must be finite"),
        ("axis_origin_z", None, "must be a number"),
        ("axis_direction_z", 10**400, "outside the range Fusion can store"),
    ],
)
def test_a_bad_revolve_axis_value_is_refused_on_both_sides(
    bound_handler, field, value, fragment
):
    """A direct caller is not the schema: bad values are refused, not crashed."""
    handler = bound_handler(FakeDesign())
    params = {"angle": 90, "sketch_name": "Sketch1", field: value}

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.revolve(**params)

    refused = mock.mock_command("revolve", params)

    assert refused["ok"] is False
    assert refused["error_kind"] == raised.value.error_kind == "INVALID_INPUT"
    assert fragment in refused["error_message"]
    assert refused["error_message"] == str(raised.value)
    assert refused["hints"] == addon_hints.classify(raised.value)[1]


def test_two_near_dbl_max_axis_components_are_refused(bound_handler):
    """Two components near DBL_MAX overflow hypot to inf: refused, not zero."""
    handler = bound_handler(FakeDesign())
    params = {
        "angle": 90,
        "sketch_name": "Sketch1",
        "axis_direction_x": 1.5e308,
        "axis_direction_y": 1.5e308,
    }

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.revolve(**params)

    refused = mock.mock_command("revolve", params)

    assert refused["ok"] is False
    assert refused["error_kind"] == raised.value.error_kind == "INVALID_INPUT"
    assert "length overflows" in refused["error_message"]
    assert refused["error_message"] == str(raised.value)
    assert refused["hints"] == addon_hints.classify(raised.value)[1]
    assert refused["hints"] == [
        "Scale axis_direction_x/y/z down: only the direction matters, not the "
        "magnitude."
    ]


def test_a_zero_axis_is_judged_before_the_sketch_lookup(bound_handler):
    """A bad direction and a missing sketch reports the direction on both sides."""
    handler = bound_handler(FakeDesign(bodies=[FakeBody("Body1")]))
    params = {
        "angle": 90,
        "sketch_name": "NoSuchSketch",
        "axis_direction_x": 0,
        "axis_direction_y": 0,
        "axis_direction_z": 0,
    }

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.revolve(**params)

    refused = mock.mock_command("revolve", params)

    assert "zero-length" in str(raised.value)
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


@pytest.mark.parametrize(
    ("direction", "end"),
    [
        ({}, [10.0, 0.0, 0.0]),
        (
            {"axis_direction_x": 0, "axis_direction_y": 1},
            [0.0, 10.0, 0.0],
        ),
        (
            {"axis_direction_x": 0, "axis_direction_y": 0, "axis_direction_z": 2},
            [0.0, 0.0, 10.0],
        ),
    ],
)
def test_a_usable_revolve_axis_direction_passes_the_shared_rule(direction, end):
    assert rules.revolve_axis_refusal(direction) is None
    answered = mock._revolve({"angle": 90, **direction})
    assert "error_kind" not in answered
    assert answered["axis_model_end"] == end


@pytest.mark.parametrize(
    ("direction", "end"),
    [
        ({"axis_direction_x": 1e-200}, [10.0, 0.0, 0.0]),
        (
            {"axis_direction_x": 1e-200, "axis_direction_y": 1e-200},
            [10 / 2**0.5, 10 / 2**0.5, 0.0],
        ),
        (
            {"axis_direction_x": 10**200, "axis_direction_y": 10**200},
            [10 / 2**0.5, 10 / 2**0.5, 0.0],
        ),
        (
            {"axis_direction_x": 1e200, "axis_direction_y": 1e200},
            [10 / 2**0.5, 10 / 2**0.5, 0.0],
        ),
    ],
)
def test_extreme_finite_axis_magnitudes_normalise_on_both_sides(
    bound_handler, direction, end
):
    """A tiny or huge finite direction normalises, not underflows or crashes."""
    sketch = FakeSketch(name="Sketch1", profile_count=1)
    handler = bound_handler(FakeDesign(sketches=[sketch]))
    params = {"angle": 90, "sketch_name": "Sketch1", **direction}

    add_in_reply = handler.revolve(**params)
    answered = mock.mock_command("revolve", params)

    assert add_in_reply["axis_model_end"] == pytest.approx(end)
    assert answered["axis_model_end"] == pytest.approx(end)


@pytest.mark.parametrize("direction", ["symmetric", "positive", "negative"])
def test_a_usable_direction_passes_the_shared_rule(direction):
    """The rule's None reaches an answer through mock, not just the constant.

    The handler half of this is pinned in tests/test_addon_extrude_extent.py.
    """
    assert rules.direction_refusal(direction) is None

    answered = mock._extrude({"height": 1.0, "direction": direction})

    assert "error_kind" not in answered
    assert answered["direction"] == direction


def test_an_unknown_extrude_direction_is_one_sentence_on_both_sides(bound_handler):
    """Judged before the sketch lookup, so a design with no sketch still refuses it.

    The caller learns the typo, not "No profiles in sketch" - which is the mistake a
    refusal checked in the wrong order would report instead.  ``extrude`` used to read
    its direction by equality, so an unread value built on the positive side and
    answered ``ok: true``.
    """
    handler = bound_handler(FakeDesign(bodies=[FakeBody("Body1")]))

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.extrude(height=1.0, direction="Negative")

    refused = mock._extrude({"height": 1.0, "direction": "Negative"})

    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


@pytest.mark.parametrize("direction", [None, 5, ["negative"], {"side": "negative"}])
def test_a_non_string_extrude_direction_is_a_refusal_not_a_crash(
    bound_handler, direction
):
    """A direct caller is not the schema: membership compares, it does not hash."""
    handler = bound_handler(FakeDesign(bodies=[FakeBody("Body1")]))

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.extrude(height=1.0, direction=direction)

    refused = mock._extrude({"height": 1.0, "direction": direction})

    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


def test_a_target_body_conflict_does_not_mask_a_mistyped_direction(bound_handler):
    """Both sides judge the direction before the target: the two mistakes report alike.

    ``extrude`` refuses from the parameters alone where the handler's order puts that
    check - before the sketch and before ``target_body`` - and mock has to judge in the
    same order or the two modes name different mistakes for one call.
    """
    handler = bound_handler(FakeDesign(bodies=[FakeBody("Body1")]))

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.extrude(height=1.0, direction="both", target_body="Body1")

    refused = mock._extrude(
        {"height": 1.0, "direction": "both", "target_body": "Body1"}
    )

    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


def test_the_sketch_plane_z_note_is_one_sentence_on_both_sides(bare_handler):
    """A dropped z is a success note (R9), so it never becomes an error envelope."""
    result = bare_handler._report_dropped_z({"sketch": "Sketch1"}, 0.5)

    assert result["ignored_z"] == 0.5
    assert result["note"] == rules.sketch_plane_z_note()
    assert mock._sketch_plane_fields([0.5])["note"] == result["note"]
    assert "error_kind" not in result


def test_a_zero_sketch_plane_z_carries_no_note_on_either_side(bare_handler):
    assert "note" not in bare_handler._report_dropped_z({}, 0)
    assert mock._sketch_plane_fields([0]) == {}


def test_the_point_shape_refusal_names_the_count_it_found():
    """Pinned as literal text, not as a hint match.

    ``hints.py`` classifies this by matching "needs three coordinates", so a reworded
    message that keeps the phrase would still classify and still pass a loose test.  The
    count is what tells the caller which point was wrong: a two-element point and a bare
    number are different mistakes, and one sentence reports both.
    """
    short = rules.edge_selector_refusal({"edge_points": [[0, 0]]})
    bare = rules.edge_selector_refusal({"edge_points": [3]})

    assert short is not None
    assert bare is not None
    assert (short.error_kind, str(short)) == (
        "INVALID_INPUT",
        "Each edge point needs three coordinates, got 2",
    )
    assert (bare.error_kind, str(bare)) == (
        "INVALID_INPUT",
        "Each edge point needs three coordinates, got 3",
    )
    # The table answer too, so the malformed point cannot lose its own shape rule
    # without a failure; classify(short) (what the add-in's refusal path calls) and
    # mock mode carry the same full list.
    expected_hints = [
        "Each edge point is [x, y, z] in centimetres; nothing was written.",
        "Pass edge_points as a list of [x, y, z] triples, or use edge_indices.",
    ]
    assert addon_hints.classify(short) == ("INVALID_INPUT", expected_hints)
    # The bare-string path proves the table's kind, which classify(short) takes
    # from the Refusal without consulting the rules.
    assert addon_hints.classify(str(short)) == ("INVALID_INPUT", expected_hints)
    refused = mock.mock_command("fillet", {"radius": 0.1, "edge_points": [[0, 0]]})
    assert refused["error_kind"] == "INVALID_INPUT"
    assert refused["hints"] == expected_hints


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"edge_indices": 3}, "edge_indices needs a list of whole numbers, got 3"),
        (
            {"edge_points": 3},
            "edge_points needs a list of three-number points, got 3",
        ),
    ],
)
def test_a_selector_that_is_not_a_list_is_refused_with_its_own_hints(params, message):
    """Pinned as literal text plus the hints, not just the kind.

    Iterating one raised ``TypeError`` out of the validator: the add-in reported
    ``UNKNOWN`` with no hints, and mock mode raised through ``mock_command``.  The
    hints rule matters as much as the refusal - without it the fallback answered
    with the first ``INVALID_INPUT`` entry, which advises about inf and nan.
    """
    refusal = rules.edge_selector_refusal(params)

    assert refusal is not None
    assert (refusal.error_kind, str(refusal)) == ("INVALID_INPUT", message)
    assert addon_hints.classify(refusal)[1] == [
        "An edge selector is a list; nothing was written.",
        "Pass edge_indices as whole numbers, or edge_points as [x, y, z] triples.",
    ]


#: One parameter set per ``rules.py`` validator: the tool it belongs to, the
#: parameters that earn the refusal, and the exact kind, sentence and hints both
#: modes answer.  The tool is a column because two validators share the same
#: parameters (``add_joint`` and ``create_as_built_joint`` differ only by
#: ``joint_type``), and because a shared ``handler_base`` helper is reached through
#: the tools that call it rather than one of its own.
PARAMETER_REFUSALS = [
    (
        "add_joint",
        {"component_one": "A", "component_two": "A", "face_one": 0, "face_two": 0},
        "INVALID_INPUT",
        "component_one and component_two must differ",
        ("Pass two different components; a joint needs two.",),
    ),
    (
        "add_joint",
        {"component_one": "A", "component_two": "B"},
        "INVALID_INPUT",
        "add_joint needs joint geometry: pass face_one/face_two "
        "(and body_one/body_two when a component holds more than one body). "
        "Component origin points are not valid joint geometry.",
        (
            "Pass face_one and face_two.",
            "Add body_one/body_two when the component holds more than one body.",
        ),
    ),
    (
        "create_as_built_joint",
        {"component_one": "A", "component_two": "B", "joint_type": "revolute"},
        "INVALID_INPUT",
        "A revolute as-built joint needs geometry: pass face_one/face_two "
        "(and body_one/body_two when a component holds more than one body). "
        "Only 'rigid' works without it.",
        ("Pass face_one and face_two, or use joint_type='rigid'.",),
    ),
    (
        "create_rigid_group",
        {"component_names": ["A"]},
        "INVALID_INPUT",
        "Need at least 2 components for rigid group",
        ("Pass at least two component names.",),
    ),
    (
        "create_construction_plane",
        # The angle is judged before the axis and the plane, so a call missing it
        # answers this sentence even when the other two are bad as well.
        {"method": "angle", "edge_name": "w", "plane": "zz"},
        "INVALID_INPUT",
        "method='angle' needs an angle in degrees, not None",
        ("Pass angle (degrees) with method='angle'.",),
    ),
    (
        "create_construction_plane",
        # Judged for any method that is given an angle: the tangent branch interpolates
        # it too, so mock must ask the same rule outside method="angle".
        {
            "method": "tangent",
            "body_name": "B",
            "face_index": 0,
            "plane": "xy",
            "angle": float("nan"),
        },
        "INVALID_INPUT",
        "angle must be finite, not nan",
        ("Pass a finite number of degrees.",),
    ),
    (
        "create_construction_plane",
        {"method": "angle", "plane": "xy", "angle": "45"},
        "INVALID_INPUT",
        "angle must be a number of degrees, not '45'",
        ("Pass a number; it is interpolated into a 'deg' expression.",),
    ),
    (
        "create_construction_plane",
        # An int too large for a float: `float()` raises, and `math.isfinite` would
        # have let that escape as an untyped error.
        {"method": "angle", "plane": "xy", "angle": 10**400},
        "INVALID_INPUT",
        "angle is outside the range Fusion can store",
        ("Send a value in Fusion's numeric range.",),
    ),
    (
        "create_construction_axis",
        # `intersection` resolves two plane names, and mock used to rehearse success.
        {"method": "intersection", "plane_one": "zz", "plane_two": "yz"},
        "INVALID_INPUT",
        "Unknown plane 'zz' — use xy, yz, or xz",
        ("Pass xy, yz or xz; the plane is lowercased, so XZ works.",),
    ),
    (
        "create_construction_plane",
        # The tangent branches name a body, so an empty one is the shared refusal -
        # the same sentence every other body-naming tool answers.
        {"method": "tangent", "face_index": 0, "plane": "xy"},
        "INVALID_INPUT",
        "A body name is required",
        ("Pass a body name; get_scene_info lists the bodies in this design.",),
    ),
    (
        "create_construction_plane",
        {"method": "tangent", "body_name": "Body1"},
        "INVALID_INPUT",
        "tangent needs face_index and plane",
        (
            "list_faces reports every face's index and surface_type.",
            "plane is xy, yz or xz, and angle defaults to 0 degrees.",
        ),
    ),
    # The perpendicular branch takes a point too, and a short one is a refusal on both
    # sides - the guard was `two_points`-only before this row existed.
    (
        "create_construction_axis",
        {
            "method": "perpendicular_at_point",
            "body_name": "Plate",
            "face_index": 0,
            "point_one": [0, 0],
        },
        "INVALID_INPUT",
        "point_one must be [x, y, z] in centimetres",
        ("Pass three numbers, in centimetres: [x, y, z].",),
    ),
    (
        "create_construction_axis",
        {"method": "perpendicular_at_point"},
        "INVALID_INPUT",
        "perpendicular_at_point needs face_index, point_one - it builds an axis "
        "normal to a face at a point",
        ("list_faces reports a body's face indices; point_one is [x, y, z] in cm.",),
    ),
    # ``handler_base._body_by_name``: any tool that names a body reaches it, so the
    # rows ride on tools from two domains — a check wired per tool, not per domain.
    (
        "get_physical_properties",
        {"body_name": ""},
        "INVALID_INPUT",
        "A body name is required",
        ("Pass a body name; get_scene_info lists the bodies in this design.",),
    ),
    (
        "move_body",
        {"body_name": ""},
        "INVALID_INPUT",
        "A body name is required",
        ("Pass a body name; get_scene_info lists the bodies in this design.",),
    ),
    (
        "set_color",
        {"body_name": "", "red": 255, "green": 0, "blue": 0},
        "INVALID_INPUT",
        "A body name is required",
        ("Pass a body name; get_scene_info lists the bodies in this design.",),
    ),
    # ``handler_base._point3d``: reached by both construction tools, and judged per
    # point so the message names the one that is wrong.
    (
        "create_construction_plane",
        {"method": "three_points", "point_one": [0, 0]},
        "INVALID_INPUT",
        "point_one must be [x, y, z] in centimetres",
        ("Pass three numbers, in centimetres: [x, y, z].",),
    ),
    # Export and CAM: a format and a body, and a toolpath target, are all judged
    # before Fusion is asked.
    (
        "export",
        {},
        "INVALID_INPUT",
        "Specify format (stl/step/f3d) or file_path with extension",
        (
            "Pass format='stl', 'step' or 'f3d', or a file_path that ends in one "
            "of those.",
        ),
    ),
    # A path that names a format the tool cannot write keeps the sentence the handler
    # raised before the validator existed (D2); it is the one way around the enum.
    (
        "export",
        {"file_path": "model.obj"},
        "INVALID_INPUT",
        "Unknown format: obj. Expected: stl, step, f3d",
        (
            "Pass format='stl', 'step' or 'f3d', or a file_path that ends in one "
            "of those.",
        ),
    ),
    (
        "export",
        {"format": "stl"},
        "INVALID_INPUT",
        "body_name required for STL export",
        ("Pass body_name naming the body to export.",),
    ),
    (
        "export",
        {"format": "step"},
        "INVALID_INPUT",
        "body_name required for STEP export",
        ("Pass body_name naming the body to export.",),
    ),
    # A symmetry constraint's third entity, judged from the parameters alone: mock
    # mode has no sketch to look the index up in, and the handler refuses it before
    # it reads one, so both sides answer the same sentence.
    (
        "add_constraint",
        {"constraint_type": "symmetry", "entity_one": 0, "entity_two": 1},
        "INVALID_INPUT",
        "symmetry needs symmetry_line — the index of the sketch line the two "
        "entities are mirrored about",
        ("Pass symmetry_line: the index of a sketch line to mirror about.",),
    ),
    (
        "cam_generate_toolpath",
        {},
        "INVALID_INPUT",
        "Provide setup_name, operation_name, or generate_all=true",
        (
            "Pass operation_name to generate that one operation, or setup_name "
            "for all of that setup's.",
            "generate_all=true generates every setup's toolpaths.",
        ),
    ),
    # Surface trim: the tool and the cell indices are judged from the parameters
    # alone, before Fusion computes any cell to check an index against.
    (
        "trim_surface",
        {"body_name": "Surf1", "keep_cells": [0]},
        "INVALID_INPUT",
        "trim_surface needs exactly one of tool_name (a body) or tool_plane "
        "(xy, xz or yz)",
        ("Pass tool_name (a body), or tool_plane (xy, xz or yz), but not both.",),
    ),
    (
        "trim_surface",
        {"body_name": "Surf1", "keep_cells": ["left"], "tool_name": "Cutter"},
        "INVALID_INPUT",
        "keep_cells takes cell indices, not 'left'",
        ("Pass whole-number cell indices, counted from 0.",),
    ),
    # An empty list is judged from the parameters alone: mock mode and the add-in
    # answer the same sentence.  Before this rule the call reached Fusion, which
    # answered ``2 : InternalValidationError`` - measured on 2707.1.23, and a sentence
    # that names nothing a caller can act on.
    (
        "trim_surface",
        {"body_name": "Surf1", "keep_cells": [], "tool_name": "Cutter"},
        "INVALID_INPUT",
        "keep_cells must name at least one cell to keep",
        ("A trim has to leave a cell behind; name the cells that survive.",),
    ),
    # A direct-wire caller is not the schema: a string is iterable, so "0" would be
    # read as cell 0 and "12" as cells 1 and 2; a bool is an int; a fractional float
    # would truncate to a cell nobody asked for.
    (
        "trim_surface",
        {"body_name": "Surf1", "keep_cells": "0", "tool_name": "Cutter"},
        "INVALID_INPUT",
        "keep_cells takes a list of cell indices",
        ("Pass whole-number cell indices, counted from 0, as an array.",),
    ),
    (
        "trim_surface",
        {"body_name": "Surf1", "keep_cells": [1.9], "tool_name": "Cutter"},
        "INVALID_INPUT",
        "keep_cells takes cell indices, not 1.9",
        ("Pass whole-number cell indices, counted from 0.",),
    ),
    (
        "trim_surface",
        {"body_name": "Surf1", "keep_cells": [True], "tool_name": "Cutter"},
        "INVALID_INPUT",
        "keep_cells takes cell indices, not True",
        ("Pass whole-number cell indices, counted from 0.",),
    ),
    (
        "trim_surface",
        {"body_name": "Surf1", "keep_cells": [-1], "tool_name": "Cutter"},
        "INVALID_INPUT",
        "keep_cells counts from 0, so a cell index is 0 or more",
        ("Cell 0 is the first; the reply's cells is the last plus one.",),
    ),
    (
        "trim_surface",
        {"body_name": "Surf1", "keep_cells": None, "tool_name": "Cutter"},
        "INVALID_INPUT",
        "keep_cells takes a list of cell indices",
        ("Pass whole-number cell indices, counted from 0, as an array.",),
    ),
    # ``"²".isdigit()`` is True and ``int("²")`` raises: the converter reads with
    # ``isdecimal`` so this is a refusal rather than an internal error.
    (
        "trim_surface",
        {"body_name": "Surf1", "keep_cells": ["²"], "tool_name": "Cutter"},
        "INVALID_INPUT",
        "keep_cells takes cell indices, not '²'",
        ("Pass whole-number cell indices, counted from 0.",),
    ),
    # One body named as both target and tool: judged from the two names, the way a
    # joint between one component and itself is, so mock mode answers it too.
    (
        "trim_surface",
        {"body_name": "Surf1", "keep_cells": [0], "tool_name": "Surf1"},
        "INVALID_INPUT",
        "trim_surface cannot trim a body with itself",
        ("Pass a plane or a different body.",),
    ),
    # The hint half is the migration advice: `from_body` was advertised for two
    # releases and never worked, so losing the sentence that says so would ship green
    # without this row (the parity test compares one `_rules` function to itself).
    (
        "cam_create_setup",
        {"body_name": "Body1", "stock_mode": "from_body"},
        "INVALID_INPUT",
        "Unknown stock_mode 'from_body' - use one of: relative_box, fixed_box, "
        "relative_cylinder, fixed_cylinder, from_solid",
        (
            "Fusion's own ids, measured: default, fixedbox, relativecylinder, "
            "fixedcylinder, solid.",
            "`from_body` was advertised before this was measured and never worked; the "
            "working name for that mode is `from_solid`.",
        ),
    ),
    (
        "import_step",
        {"file_path": "  "},
        "INVALID_INPUT",
        "import_step needs a file_path naming a STEP file",
        ("Pass the path to a .step or .stp file.",),
    ),
    (
        "import_step",
        {"file_path": "part.obj"},
        "INVALID_INPUT",
        "Not a STEP file: part.obj",
        (
            "import_step takes a .step or .stp file.",
            "For a mesh (STL, OBJ, 3MF), call import_mesh.",
        ),
    ),
    (
        "import_mesh",
        {"file_path": "part.step"},
        "INVALID_INPUT",
        "Not a mesh file: part.step — call import_step for a STEP file",
        ("import_mesh takes STL, OBJ or 3MF; call import_step for a STEP file.",),
    ),
    (
        "move_component",
        {"component_name": "  "},
        "INVALID_INPUT",
        "move_component needs a component_name naming an occurrence",
        ("Pass a component name or occurrence label; list_components reports both.",),
    ),
    (
        "move_component",
        {"component_name": "A", "rotation_axis": "diagonal"},
        "INVALID_INPUT",
        "Unknown rotation_axis 'diagonal' — use x, y or z",
        ("Pass rotation_axis as 'x', 'y' or 'z'.",),
    ),
    (
        "move_component",
        {"component_name": "A", "x": float("nan")},
        "INVALID_INPUT",
        "x must be finite, not nan",
        ("Pass a finite number: x/y/z in cm, rotation_angle in degrees.",),
    ),
    (
        "move_component",
        {"component_name": "A", "rotation_angle": float("inf")},
        "INVALID_INPUT",
        "rotation_angle must be finite, not inf",
        ("Pass a finite number: x/y/z in cm, rotation_angle in degrees.",),
    ),
    (
        "move_component",
        {"component_name": "A", "y": "3"},
        "INVALID_INPUT",
        "y must be a number, not '3'",
        ("Pass a finite number: x/y/z in cm, rotation_angle in degrees.",),
    ),
    (
        "move_component",
        {"component_name": "A", "z": 10**400},
        "INVALID_INPUT",
        "z is outside the range Fusion can store",
        ("Send a value in Fusion's numeric range.",),
    ),
    # A thickness no feature can build: one shared rule, four sentences, both tools.
    (
        "shell",
        {"body_name": "Surf1", "thickness": "0.2"},
        "INVALID_INPUT",
        "thickness must be a number of cm, not '0.2'",
        ("Pass a thickness in cm; a string, bool or null is not one.",),
    ),
    (
        "shell",
        {"body_name": "Surf1", "thickness": 10**400},
        "INVALID_INPUT",
        "thickness is outside the range Fusion can store",
        ("Send a value in Fusion's numeric range.",),
    ),
    (
        "shell",
        {"body_name": "Surf1", "thickness": -(10**400)},
        "INVALID_INPUT",
        "thickness is outside the range Fusion can store",
        ("Send a value in Fusion's numeric range.",),
    ),
    (
        "shell",
        {"body_name": "Surf1", "thickness": float("nan")},
        "INVALID_INPUT",
        "thickness must be finite, not nan",
        ("Pass a finite number in cm.",),
    ),
    (
        "shell",
        {"body_name": "Surf1", "thickness": 0},
        "INVALID_INPUT",
        "thickness must be positive, not 0 - a thickness of zero or less "
        + "builds nothing",
        ("Pass a thickness greater than zero; a typical wall is 0.1-0.3 cm.",),
    ),
    (
        "thicken_surface",
        {"body_name": "Surf1", "thickness": "0.2"},
        "INVALID_INPUT",
        "thickness must be a number of cm, not '0.2'",
        ("Pass a thickness in cm; a string, bool or null is not one.",),
    ),
    (
        "thicken_surface",
        {"body_name": "Surf1", "thickness": 10**400},
        "INVALID_INPUT",
        "thickness is outside the range Fusion can store",
        ("Send a value in Fusion's numeric range.",),
    ),
    (
        "thicken_surface",
        {"body_name": "Surf1", "thickness": -(10**400)},
        "INVALID_INPUT",
        "thickness is outside the range Fusion can store",
        ("Send a value in Fusion's numeric range.",),
    ),
    (
        "thicken_surface",
        {"body_name": "Surf1", "thickness": float("nan")},
        "INVALID_INPUT",
        "thickness must be finite, not nan",
        ("Pass a finite number in cm.",),
    ),
    (
        "thicken_surface",
        {"body_name": "Surf1", "thickness": 0},
        "INVALID_INPUT",
        "thickness must be positive, not 0 - a thickness of zero or less "
        + "builds nothing",
        ("Pass a thickness greater than zero; a typical wall is 0.1-0.3 cm.",),
    ),
    (
        "extrude",
        {"height": 1.0, "operation": "frobnicate"},
        "INVALID_INPUT",
        "Unknown operation 'frobnicate' — use new_body/join/cut/intersect",
        (
            "Fusion has no operation by that name; nothing was written.",
            "Features take new_body/join/cut/intersect, booleans join/cut/intersect.",
        ),
    ),
    (
        "revolve",
        {"angle": 90, "operation": "frobnicate"},
        "INVALID_INPUT",
        "Unknown operation 'frobnicate' — use new_body/join/cut/intersect",
        (
            "Fusion has no operation by that name; nothing was written.",
            "Features take new_body/join/cut/intersect, booleans join/cut/intersect.",
        ),
    ),
    (
        "sweep",
        {
            "profile_index": 0,
            "path_sketch_name": "Path",
            "operation": "frobnicate",
        },
        "INVALID_INPUT",
        "Unknown operation 'frobnicate' — use new_body/join/cut/intersect",
        (
            "Fusion has no operation by that name; nothing was written.",
            "Features take new_body/join/cut/intersect, booleans join/cut/intersect.",
        ),
    ),
    (
        "loft",
        {"profile_sketch_names": ["Sketch1", "Sketch2"], "operation": "frobnicate"},
        "INVALID_INPUT",
        "Unknown operation 'frobnicate' — use new_body/join/cut/intersect",
        (
            "Fusion has no operation by that name; nothing was written.",
            "Features take new_body/join/cut/intersect, booleans join/cut/intersect.",
        ),
    ),
    (
        "boolean_operation",
        {"target_body": "NoSuch", "tool_body": "Cutter", "operation": "frobnicate"},
        "INVALID_INPUT",
        "Unknown boolean op 'frobnicate' — use join/cut/intersect",
        (
            "Fusion has no operation by that name; nothing was written.",
            "Features take new_body/join/cut/intersect, booleans join/cut/intersect.",
        ),
    ),
    (
        "set_design_type",
        {"design_type": "hybrid"},
        "INVALID_INPUT",
        "Invalid design_type 'hybrid'. Use 'parametric' or 'direct'.",
        ("Pass design_type='parametric' or 'direct'.",),
    ),
]


@pytest.mark.parametrize(
    ("command", "params", "expected_kind", "expected_message", "expected_hints"),
    PARAMETER_REFUSALS,
    ids=[
        "components_differ",
        "joint_geometry",
        "as_built_geometry",
        "rigid_group_size",
        "construction_plane_angle",
        "construction_plane_angle_finite",
        "construction_plane_angle_type",
        "construction_plane_angle_range",
        "intersection_plane",
        "tangent_plane_body_name",
        "tangent_plane_face",
        "perpendicular_axis",
        "perpendicular_point",
        "body_name_required",
        "body_name_required_move",
        "body_name_required_color",
        "point3d_shape",
        "export_target",
        "export_unknown_format",
        "export_body_stl",
        "export_body_step",
        "symmetry_line",
        "cam_target",
        "trim_tool",
        "cam_stock_mode",
        "trim_keep_cells",
        "trim_keep_cells_empty",
        "trim_keep_cells_not_a_list",
        "trim_keep_cells_fractional",
        "trim_keep_cells_bool",
        "trim_keep_cells_negative",
        "trim_keep_cells_null",
        "trim_keep_cells_superscript",
        "trim_self",
        "import_step_path_blank",
        "import_step_not_a_step",
        "import_mesh_step_path",
        "move_component_name_blank",
        "move_component_axis",
        "move_component_x_finite",
        "move_component_angle_finite",
        "move_component_y_not_a_number",
        "move_component_z_overflow",
        "shell_thickness_type",
        "shell_thickness_range",
        "shell_thickness_range_negative",
        "shell_thickness_finite",
        "shell_thickness_positive",
        "thicken_surface_thickness_type",
        "thicken_surface_thickness_range",
        "thicken_surface_thickness_range_negative",
        "thicken_surface_thickness_finite",
        "thicken_surface_thickness_positive",
        "extrude_unknown_operation",
        "revolve_unknown_operation",
        "sweep_unknown_operation",
        "loft_unknown_operation",
        "boolean_unknown_operation",
        "set_design_type_unknown",
    ],
)
def test_the_validator_and_mock_agree(
    bound_handler,
    command,
    params,
    expected_kind,
    expected_message,
    expected_hints,
):
    """The handler raises and mock mode answers with the exact sentence and hints.

    The whole message is pinned, not a fragment: once these rows leave
    ``_UNCLASSIFIED_BASELINE``, a reflowed em dash or an added period would
    otherwise stay green.  The hints are pinned too, so a validator that drops its
    ``hints=`` tuple falls through to the kind default here instead of shipping
    boilerplate.
    """
    design = FakeDesign(features=0, bodies=[FakeBody("Surf1"), FakeBody("Cutter")])
    design.rootComponent.occurrences.add(FakeOccurrence(FakeComponent("A")))
    design.rootComponent.occurrences.add(FakeOccurrence(FakeComponent("B")))
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        getattr(handler, command)(**params)

    assert raised.value.error_kind == expected_kind
    assert str(raised.value) == expected_message
    assert list(raised.value.hints) == list(expected_hints)

    refused = mock.mock_command(command, params)

    assert refused["ok"] is False
    assert refused["error_kind"] == expected_kind
    assert refused["error_message"] == expected_message
    assert refused["hints"] == list(expected_hints)


def test_a_usable_trim_target_is_refused_by_neither_side():
    """The table above must not have turned a call Fusion accepts into a refusal."""
    assert rules.surface_tool_refusal({"tool_name": "Cutter"}) is None
    assert rules.surface_tool_refusal({"tool_plane": "xy"}) is None
    assert rules.keep_cells_refusal({"keep_cells": [0, 2]}) is None
    # No ``keep_cells`` at all is a different mistake - the schema requires it - and a
    # rule about cell indices has nothing to say about a missing argument.
    assert rules.keep_cells_refusal({}) is None


def test_a_usable_export_or_cam_target_is_refused_by_neither_side():
    """The table above must not have turned a call Fusion accepts into a refusal."""
    assert rules.import_step_refusal({"file_path": "part.step"}) is None
    assert rules.import_step_refusal({"file_path": "PART.STP"}) is None
    assert rules.import_mesh_step_refusal({"file_path": "part.stl"}) is None
    assert rules.move_component_refusal({"component_name": "A"}) is None
    assert (
        rules.move_component_refusal(
            {
                "component_name": "A:1",
                "x": 1.0,
                "y": 2.0,
                "z": 3.0,
                "rotation_axis": "z",
                "rotation_angle": 90.0,
            }
        )
        is None
    )
    assert rules.export_target_refusal({"format": "stl"}) is None
    assert rules.export_target_refusal({"file_path": "out.step"}) is None
    assert rules.export_body_refusal({"format": "stl", "body_name": "Body1"}) is None
    assert rules.export_body_refusal({"format": "f3d"}) is None
    assert rules.cam_target_refusal({"generate_all": True}) is None
    assert rules.cam_target_refusal({"setup_name": "Setup1"}) is None
    assert rules.cam_target_refusal({"operation_name": "Rough1"}) is None


@pytest.mark.parametrize("symmetry_line", [0, 2])
def test_a_symmetry_line_index_is_refused_by_neither_side(symmetry_line):
    """A line index is an index: 0 is the first line, not "unset".

    ``is not None`` is what keeps a falsy index usable, and nothing else pins it —
    the refusal row passes no line at all, and the handler test that adds one
    passes 2.
    """
    params = {"constraint_type": "symmetry", "symmetry_line": symmetry_line}

    assert rules.symmetry_line_refusal(params) is None
    refused = mock.mock_command(
        "add_constraint",
        {
            "constraint_type": "symmetry",
            "entity_one": 0,
            "entity_two": 1,
            "symmetry_line": symmetry_line,
        },
    )
    assert refused["ok"] is True


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({}, "Specify format (stl/step/f3d) or file_path with extension"),
        (
            {"file_path": "model.igs"},
            "Unknown format: igs. Expected: stl, step, f3d",
        ),
    ],
)
def test_the_export_target_refusal_keeps_both_sentences(params, message):
    """D2: a named-but-unsupported format reads as the raise it replaced.

    ``export`` infers the format from ``file_path``, so ``model.igs`` reaches the
    validator without meeting the gate; the old final ``Unknown format`` raise is the
    sentence that answered it, and the plan freezes message text.  Only the call that
    names nothing keeps the older ``Specify format`` sentence.
    """
    refusal = rules.export_target_refusal(params)

    assert refusal is not None
    assert refusal.error_kind == "INVALID_INPUT"
    assert str(refusal) == message


def test_the_package_rules_carry_the_same_validation():
    """The package's ``_rules`` reaches the add-in's file; this pins the behaviour.

    The two module objects hold two ``Refusal`` classes, so only the text is
    comparable — and the text is what reaches the wire.  The identity of the wiring is
    ``tests/test_shared_tables.py``'s claim, not this one's.
    """
    params = {"edge_indices": [0], "edge_points": [[0, 0, 0]]}

    assert str(_rules.edge_selector_refusal(params)) == str(
        rules.edge_selector_refusal(params)
    )
    assert _rules.target_body_refusal({"target_body": "B"}, "new_body") is not None
    assert _rules.sketch_plane_z_note() == rules.sketch_plane_z_note()
    assert _rules.EDGE_SELECTIONS == rules.EDGE_SELECTIONS


# ── the joint selectors ──────────────────────────────────────────────


#: One unknown value per selector, each judged from the parameters alone.  The last
#: three are the shapes a direct caller can send and the schema never will: they must
#: be refused, not raised on.  ``value not in accepted`` is safe for them only because
#: ``accepted`` is a tuple - a set would raise ``TypeError: unhashable`` for the list.
BAD_JOINT_SELECTORS = [
    {"joint_type": "weld"},
    {"quadrant": "corner"},
    {"key_point": "tip"},
    {"quadrant": ["start"]},
    {"joint_type": None},
    {"key_point": 3},
]


@pytest.mark.parametrize("params", BAD_JOINT_SELECTORS)
def test_the_handler_and_the_mock_refuse_an_unknown_joint_selector_alike(
    bare_handler, params
):
    """A direct caller is not the schema, so an unknown selector reaches the handler.

    ``add_joint`` indexes two lookup tables with ``quadrant`` and ``key_point``, and
    ``joint_type`` through ``_JOINT_MOTION_SETTERS``; a value outside the enum used to
    raise a bare ``KeyError`` that classified as ``UNKNOWN`` with no advice.
    """
    call = {"component_one": "Comp1", "component_two": "Comp2", **params}

    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler.add_joint(**call)

    refused = mock._add_joint(call)

    assert refused is not None
    assert raised.value.error_kind == "INVALID_INPUT"
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


@pytest.mark.parametrize("params", BAD_JOINT_SELECTORS)
def test_the_as_built_joint_refuses_the_same_selectors_on_both_sides(
    bare_handler, params
):
    """``create_as_built_joint`` shares the three arguments, so it shares the check."""
    call = {
        "component_one": "Comp1",
        "component_two": "Comp2",
        "joint_type": "rigid",
        **params,
    }

    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler.create_as_built_joint(**call)

    refused = mock._create_as_built_joint(call)

    assert refused is not None
    assert raised.value.error_kind == "INVALID_INPUT"
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


def test_a_usable_joint_selector_is_refused_by_neither_side():
    """The defaults the schema advertises, and every value in it, stay usable."""
    assert rules.joint_selector_refusal({}) is None
    assert (
        rules.joint_selector_refusal(
            {"joint_type": "ball", "quadrant": "third_quarter", "key_point": "center"}
        )
        is None
    )
    # ``face_one``/``face_two`` are present so the *next* rule in the chain stays quiet:
    # this asserts the selector rule, not the geometry one.
    for name, accepted in (
        ("joint_type", rules.JOINT_TYPES),
        ("quadrant", rules.JOINT_QUADRANTS),
        ("key_point", rules.JOINT_KEY_POINTS),
    ):
        for value in accepted:
            params = {name: value, "face_one": 0, "face_two": 0}
            assert rules.joint_selector_refusal(params) is None, params
            assert mock._add_joint(params).get("error_kind") is None, params


def _joint_axis_design() -> FakeDesign:
    design = FakeDesign(features=0)
    for name in ("A", "B"):
        body = FakeBody(f"{name}Body", faces=FakeCollection([FakeFace()]))
        design.rootComponent.occurrences.add(
            FakeOccurrence(FakeComponent(name, [body]))
        )
    return design


JOINT_AXIS_CALLS = [
    (
        "add_joint",
        {
            "component_one": "A",
            "component_two": "B",
            "joint_type": "slider",
            "body_one": "ABody",
            "face_one": 0,
            "body_two": "BBody",
            "face_two": 0,
            "axis": "w",
        },
    ),
    (
        "add_joint",
        {
            "component_one": "A",
            "component_two": "B",
            "joint_type": "slider",
            "body_one": "ABody",
            "face_one": 0,
            "body_two": "BBody",
            "face_two": 0,
            "axis": ["x"],
        },
    ),
    (
        "add_joint",
        {
            "component_one": "A",
            "component_two": "B",
            "joint_type": "ball",
            "body_one": "ABody",
            "face_one": 0,
            "body_two": "BBody",
            "face_two": 0,
            "axis": "x",
            "second_axis": "w",
        },
    ),
    (
        "create_as_built_joint",
        {
            "component_one": "A",
            "component_two": "B",
            "joint_type": "slider",
            "body_one": "ABody",
            "face_one": 0,
            "body_two": "BBody",
            "face_two": 0,
            "axis": "w",
        },
    ),
    (
        "create_as_built_joint",
        {
            "component_one": "A",
            "component_two": "B",
            "joint_type": "slider",
            "body_one": "ABody",
            "face_one": 0,
            "body_two": "BBody",
            "face_two": 0,
            "axis": ["x"],
        },
    ),
]


@pytest.mark.parametrize(("method", "params"), JOINT_AXIS_CALLS)
def test_the_handler_and_mock_refuse_an_unknown_joint_axis_alike(
    bound_handler, method, params
):
    handler = bound_handler(_joint_axis_design())

    with pytest.raises(addon_hints.Refusal) as raised:
        getattr(handler, method)(**params)

    refused = (
        mock._add_joint(params)
        if method == "add_joint"
        else mock._create_as_built_joint(params)
    )

    assert refused["error_kind"] == raised.value.error_kind == "INVALID_INPUT"
    assert refused["error_message"] == str(raised.value)
    assert refused["hints"] == addon_hints.classify(raised.value)[1]


@pytest.mark.parametrize(
    ("method", "params"),
    [
        (
            "add_joint",
            {
                "component_one": "A",
                "component_two": "B",
                "joint_type": "planar",
                "body_one": "ABody",
                "face_one": 0,
                "body_two": "BBody",
                "face_two": 0,
                "axis": "x",
                "second_axis": "w",
            },
        ),
        (
            "create_as_built_joint",
            {
                "component_one": "A",
                "component_two": "B",
                "joint_type": "planar",
                "body_one": "ABody",
                "face_one": 0,
                "body_two": "BBody",
                "face_two": 0,
                "axis": "x",
                "second_axis": "w",
            },
        ),
        (
            "add_joint",
            {
                "component_one": "A",
                "component_two": "B",
                "joint_type": "pin_slot",
                "body_one": "ABody",
                "face_one": 0,
                "body_two": "BBody",
                "face_two": 0,
                "axis": "x",
                "second_axis": "",
            },
        ),
    ],
)
def test_a_second_axis_the_motion_ignores_or_treats_as_absent_is_accepted(
    bound_handler, method, params
):
    handler = bound_handler(_joint_axis_design())

    result = getattr(handler, method)(**params)
    assert result["joint_type"] == params["joint_type"]

    refused = mock.mock_command(method, params)
    assert refused["ok"] is True


def test_a_usable_joint_axis_is_refused_by_neither_side(bound_handler):
    assert set(mock._MOCK_WORLD_AXES) == set(rules.JOINT_AXES)
    handler = bound_handler(_joint_axis_design())
    for axis in rules.JOINT_AXES:
        assert rules.joint_axis_refusal(axis) is None
        params = {
            "joint_type": "slider",
            "axis": axis,
            "component_one": "A",
            "component_two": "B",
            "body_one": "ABody",
            "face_one": 0,
            "body_two": "BBody",
            "face_two": 0,
        }
        assert rules.joint_axes_refusal(params) is None
        assert handler.add_joint(**params)["joint_type"] == "slider"
        assert mock.mock_command("add_joint", params)["ok"] is True
    rigid = {
        "joint_type": "rigid",
        "axis": "w",
        "component_one": "A",
        "component_two": "B",
        "body_one": "ABody",
        "face_one": 0,
        "body_two": "BBody",
        "face_two": 0,
    }
    assert rules.joint_axes_refusal(rigid) is None
    assert handler.add_joint(**rigid)["joint_type"] == "rigid"
    assert mock.mock_command("add_joint", rigid)["ok"] is True


def test_a_usable_design_type_is_refused_by_neither_side(bound_handler):
    for design_type in rules.DESIGN_TYPES:
        assert rules.design_type_refusal(design_type) is None
        handler = bound_handler(FakeDesign(features=0))
        assert handler.set_design_type(design_type)["design_type"] == design_type
        reply = mock.mock_command("set_design_type", {"design_type": design_type})
        assert reply["ok"] is True


@pytest.mark.parametrize(
    ("method", "params"),
    [
        # Two faults at once: the answers must agree on which one wins, not only on
        # the kind - a caller that sees "components differ" from mock and "unknown
        # quadrant" from Fusion cannot tell which call it actually made.
        (
            "add_joint",
            {
                "component_one": "A",
                "component_two": "A",
                "quadrant": "corner",
                "face_one": 0,
                "face_two": 0,
            },
        ),
        (
            "add_joint",
            {"component_one": "A", "component_two": "A", "joint_type": "weld"},
        ),
        (
            "add_joint",
            {
                "component_one": "A",
                "component_two": "A",
                "joint_type": "slider",
                "face_one": 0,
                "face_two": 0,
                "axis": "w",
            },
        ),
        (
            "create_as_built_joint",
            {
                "component_one": "A",
                "component_two": "A",
                "joint_type": "rigid",
                "key_point": "tip",
            },
        ),
    ],
)
def test_two_faults_at_once_earn_the_same_refusal_on_both_sides(
    bare_handler, method, params
):
    """Precedence is part of the contract, so it is pinned where the two orders live.

    The handler raises the selector refusal first, then the joint axis refusal,
    before it reads a design; mock mode's chain has to list the rules in that same
    order.
    """
    with pytest.raises(addon_hints.Refusal) as raised:
        getattr(bare_handler, method)(**params)

    refused = (
        mock._add_joint(params)
        if method == "add_joint"
        else mock._create_as_built_joint(params)
    )

    assert refused is not None
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


# ── the CAM strategy and its geometry ─────────────────────────────────


def test_an_unknown_strategy_wins_over_an_unsupported_parameter(bare_handler):
    """Mock's chain has to be the handler's chain: strategy, then tool_diameter.

    Both are refusals, and a caller that gets "tool_diameter cannot be set" from mock
    and "Unknown strategy" from Fusion has rehearsed a different call.
    """
    call = {"setup_name": "Setup1", "strategy": "2d_contour", "tool_diameter": 0.6}

    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler.cam_create_operation(**call)

    refused = mock._cam_create_operation(call)

    assert refused is not None
    assert refused["error_message"] == str(raised.value)
    assert "Unknown strategy" in refused["error_message"]


def test_the_handler_and_the_mock_refuse_an_unknown_strategy_alike(bare_handler):
    """A direct caller is not the schema: an unknown strategy reaches ``createInput``.

    Measured on 2706.1.17: ten of the fifteen names this tool used to advertise were
    refused by Fusion itself (``3 : Unknown strategy: 2d_contour``), so the vocabulary
    is now Fusion's own - and a caller outside the schema must get a sentence, not a
    ``FUSION_REFUSED`` from deep inside the CAM product.
    """
    call = {"setup_name": "Setup1", "strategy": "2d_contour"}

    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler.cam_create_operation(**call)

    refused = mock._cam_create_operation(call)

    assert refused is not None
    assert raised.value.error_kind == "INVALID_INPUT"
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


@pytest.mark.parametrize(
    "params",
    [
        {"tool_diameter": 0},
        {"tool_diameter": -0.6},
        {"tool_diameter": 0.6, "tool_length": 0},
        {"tool_diameter": 0.6, "tool_flutes": 0},
        {"tool_diameter": 0.6, "tool_number": 0},
    ],
    ids=[
        "zero diameter",
        "negative diameter",
        "zero length",
        "zero flutes",
        "zero number",
    ],
)
def test_the_handler_and_the_mock_refuse_a_non_positive_tool_alike(
    bare_handler, params
):
    """A zero tool dimension is not in the schema, but a direct caller is not schema.

    It is refused from the parameters alone, so mock mode rehearses the same sentence -
    and it is refused before a tool object is built, because a malformed one has a
    measured crash history.
    """
    call = {"setup_name": "Setup1", "strategy": "pocket2d", **params}

    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler.cam_create_operation(**call)

    refused = mock._cam_create_operation(call)

    assert refused is not None
    assert raised.value.error_kind == "INVALID_INPUT"
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)
    assert "greater than 0" in refused["error_message"]


def test_face_indices_on_a_strategy_without_a_geometry_parameter_is_refused(
    bare_handler,
):
    """``bore`` exposes no selection this tool can write to - ``face`` used to be the
    example here, until it was measured to be aimable through its stock boundary."""
    call = {
        "setup_name": "Setup1",
        "strategy": "bore",
        "body_name": "Body1",
        "face_indices": [0],
    }

    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler.cam_create_operation(**call)

    refused = mock._cam_create_operation(call)

    assert refused is not None
    assert raised.value.error_kind == "INVALID_INPUT"
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)
    assert "takes no geometry selection" in refused["error_message"], (
        "the strategy branch, not the missing-name branch"
    )


#: Shapes a direct caller can send that must earn a sentence, not a ``TypeError``.
BAD_FACE_SELECTIONS = [
    {"strategy": "contour2d", "face_indices": [0]},
    {"strategy": "contour2d", "body_name": "Body1"},
    {"strategy": "contour2d", "body_name": "", "face_indices": [0]},
    {"strategy": "contour2d", "body_name": "Body1", "face_indices": []},
    {"strategy": "contour2d", "body_name": "Body1", "face_indices": "0"},
    {"strategy": "contour2d", "body_name": "Body1", "face_indices": [0.5]},
    {"strategy": "contour2d", "body_name": "Body1", "face_indices": [True]},
    {"strategy": "contour2d", "body_name": "Body1", "face_indices": ["0"]},
]


@pytest.mark.parametrize("params", BAD_FACE_SELECTIONS)
def test_every_bad_face_selection_is_refused_on_both_sides(bare_handler, params):
    """A direct caller is not the schema, and an index is compared with ``<``.

    Without this, a ``"0"`` or a ``True`` reached the range check as a ``TypeError`` -
    which classifies as ``UNKNOWN`` with no hints - and a lone ``body_name`` was
    ignored rather than refused.
    """
    call = {"setup_name": "Setup1", **params}

    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler.cam_create_operation(**call)

    refused = mock._cam_create_operation(call)

    assert refused is not None
    assert raised.value.error_kind == "INVALID_INPUT"
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


def test_a_face_operation_is_aimed_through_its_stock_boundary():
    """``face`` has no selection of its own, and the stock boundary is how it is aimed.

    Measured on 2706.1.17: a ``FaceContourSelection`` written into ``stockContours`` is
    accepted (``isValid: true``) and the operation regenerates with a toolpath.
    """
    params = {"strategy": "face", "body_name": "Body1", "face_indices": [0]}

    assert rules.cam_geometry_refusal(params) is None
    assert rules.CAM_GEOMETRY_PARAMETERS["face"] == "stockContours"

    operation = mock._cam_create_operation(params)

    assert "error_kind" not in operation, operation
    assert operation["geometry"] == {
        "parameter": "stockContours",
        "face_indices": [0],
    }


@pytest.mark.parametrize(
    "strategy,parameter", sorted(rules.CAM_GEOMETRY_PARAMETERS.items())
)
def test_mock_aims_every_mapped_strategy_at_its_measured_parameter(strategy, parameter):
    """One row per mapping: a rehearsal must name the parameter the add-in writes."""
    reply = mock._cam_create_operation(
        {"strategy": strategy, "body_name": "Body1", "face_indices": [0]}
    )

    assert "error_kind" not in reply, reply
    assert reply["geometry"] == {"parameter": parameter, "face_indices": [0]}


@pytest.mark.parametrize(
    "strategy", sorted(set(rules.CAM_STRATEGIES) - set(rules.CAM_GEOMETRY_PARAMETERS))
)
def test_a_strategy_without_a_geometry_parameter_keeps_the_generic_refusal(strategy):
    """One strategy - ``bore`` - exposes no selection this tool can write to.

    The parametrisation follows the table, so this keeps guarding the generic sentence
    rather than the one strategy: a mapping added without a probe lands here.
    """
    refused = rules.cam_geometry_refusal(
        {"strategy": strategy, "body_name": "Body1", "face_indices": [0]}
    )

    assert refused is not None
    assert "takes no geometry selection" in str(refused)
    assert ", ".join(rules.CAM_GEOMETRY_STRATEGIES) in str(refused)


def test_the_advertised_strategies_split_between_aimable_and_not():
    """The partition is the point: every advertised strategy is one or the other."""
    aimable = set(rules.CAM_GEOMETRY_PARAMETERS)
    refused = set(rules.CAM_STRATEGIES) - aimable

    assert aimable | refused == set(rules.CAM_STRATEGIES)
    assert aimable == {
        "contour2d",
        "pocket2d",
        "adaptive2d",
        "adaptive",
        "pocket_clearing",
        "face",
        "slot",
        "trace",
        "engrave",
    }
    assert refused == {"bore"}


def test_bore_is_refused_with_the_reason_it_cannot_be_aimed():
    """``bore`` finds its holes in the model; the generic sentence does not say so.

    Measured on 2707.1.23: of its 385 parameters the only contour value is
    ``containmentBoundary``, and a face selection written into that boundary generates
    "No machinable faces found" - a boundary is not geometry.
    """
    params = {"strategy": "bore", "body_name": "Body1", "face_indices": [0]}

    refused = rules.cam_geometry_refusal(params)

    assert refused is not None
    assert refused.error_kind == "INVALID_INPUT"
    assert "bore" in str(refused)
    assert "holes from the model" in " ".join(refused.hints or ())
    assert any("nothing was written" in hint.lower() for hint in refused.hints), (
        "a Refusal's own hints replace INVALID_INPUT's generic pair, so the reason "
        "has to carry the promise the generic one made"
    )

    mirrored = mock._cam_create_operation({"setup_name": "Setup1", **params})

    assert mirrored["error_kind"] == "INVALID_INPUT"
    assert mirrored["error_message"] == str(refused)
    assert any("holes from the model" in h for h in mirrored["hints"]), mirrored[
        "hints"
    ]
    assert any("nothing was written" in h.lower() for h in mirrored["hints"]), mirrored[
        "hints"
    ]


@pytest.mark.parametrize("strategy", ["slot", "trace", "engrave"])
def test_a_bad_index_is_still_judged_before_the_strategy(strategy):
    """The list's shape is refused first, so a newly mapped strategy inherits it."""
    empty = rules.cam_geometry_refusal(
        {"strategy": strategy, "body_name": "Body1", "face_indices": []}
    )
    not_an_int = rules.cam_geometry_refusal(
        {"strategy": strategy, "body_name": "Body1", "face_indices": ["0"]}
    )

    assert "face_indices is empty" in str(empty)
    assert "not a whole number" in str(not_an_int)


@pytest.mark.parametrize("strategy", ["slot", "trace", "engrave"])
def test_a_newly_mapped_strategy_still_requires_a_body_name(strategy):
    """Mapping these three made the body-name branch reachable for the first time.

    The sentence is the one ``body_name_required_refusal`` builds - "A body name is
    required" - not the strategy refusal, which is what a caller got until these three
    joined the map.
    """
    refused = rules.cam_geometry_refusal({"strategy": strategy, "face_indices": [0]})

    assert refused is not None
    assert str(refused) == "A body name is required"
    assert "takes no geometry selection" not in str(refused)


def test_the_handler_and_the_mock_refuse_an_unknown_axis_alike(bound_handler):
    """The angle plane resolves an axis name, and mock used to rehearse
    ``created: true`` for one the add-in refuses. One rule, one sentence, both sides."""
    # The plane is *invalid too*: a mock that judged the plane first would answer the
    # plane sentence, so this case is what pins the order, not just the rules.
    call = {"method": "angle", "plane": "zz", "angle": 30, "edge_name": "w"}
    handler = bound_handler(FakeDesign(bodies=[FakeBody("Body1")]))

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.create_construction_plane(**call)

    refused = mock._create_construction_plane(call)

    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)
    assert "Unknown axis 'w'" in refused["error_message"]


def test_the_handler_and_the_mock_refuse_an_unknown_pattern_axis_alike(bound_handler):
    """``circular_pattern`` names the same axis, from the same rule."""
    call = {"body_name": "Body1", "count": 3, "axis": "w"}
    handler = bound_handler(FakeDesign(bodies=[FakeBody("Body1")]))

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.circular_pattern(**call)

    refused = mock._circular_pattern(call)

    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


@pytest.mark.parametrize("axis", ["x", "Y", "Z"])
def test_a_usable_axis_is_refused_by_neither_side(axis):
    """The rule must not turn a call the add-in accepts into a refusal."""
    assert rules.construction_axis_name_refusal(axis) is None
    assert "error_kind" not in mock._create_construction_plane(
        {"method": "angle", "plane": "xy", "angle": 30, "edge_name": axis}
    )
    assert "error_kind" not in mock._circular_pattern(
        {"body_name": "Body1", "count": 3, "axis": axis}
    )


# ── offset_faces' distance, judged from the parameter ─────────────────


@pytest.mark.parametrize("distance", [0, 10**400])
def test_the_handler_and_the_mock_refuse_a_bad_distance_alike(bound_handler, distance):
    """0 moves no face, ``10**400`` cannot become a ``ValueInput``: both refuse alike.

    The body name does not exist on purpose: the rule is judged before the lookup, so
    a raise that moved below ``_body_by_name`` answers BODY_NOT_FOUND here instead of
    the rule's sentence - which is what a caller who typed the distance wrong sees.
    """
    call = {"body_name": "NoSuchBody", "distance": distance}
    handler = bound_handler(FakeDesign(bodies=[FakeBody("Body1")]))

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.offset_faces(**call)

    refused = mock._offset_faces(call)

    assert raised.value.error_kind == "INVALID_INPUT"
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)
    # Nothing was built: the refusal precedes the face selection and the feature.
    assert handler._root().features.offsetFacesFeatures.added == []


@pytest.mark.parametrize(
    "distance",
    [
        0,
        -0.0,
        0.0,
        True,
        "0.5",
        None,
        {},
        float("inf"),
        float("nan"),
        10**400,
        -(10**400),
    ],
)
def test_an_offset_distance_that_cannot_move_a_face_is_refused(distance):
    """Only a finite non-zero number can push a face, so nothing else is passed on.

    ``10**400`` is a valid JSON number, and ``float()`` raises on it - the branch that
    keeps real mode from answering an untyped ``OverflowError`` while mock rehearses
    success.  ``-0.0`` is here because a caller plausibly sends it meaning "no move".
    """
    refused = rules.offset_distance_refusal({"distance": distance})

    assert refused is not None, distance
    assert refused.error_kind == "INVALID_INPUT"
    assert "distance" in str(refused), "the sentence names the field"


def test_a_missing_offset_distance_is_refused_not_defaulted():
    """A ``null`` passed directly to the handler, and a direct mock call, are refused.

    An *absent* key never reaches the handler: ``execute_command`` binds the signature
    and answers for it, and through ``_send`` a declared property left ``null`` is
    dropped and the schema gate answers "distance is required" - in mock mode too.  So
    this rule covers the two paths that skip that gate: a direct handler call passing
    ``null``, and ``mock._offset_faces({})``, whose old default of 0.5 was a number
    nobody asked for.
    """
    assert rules.offset_distance_refusal({}) is not None
    assert mock._offset_faces({})["error_kind"] == "INVALID_INPUT"


@pytest.mark.parametrize(
    ("params", "missing"),
    [
        ({}, "body_name"),
        ({"angle": 2}, "body_name"),
        ({"body_name": "Block"}, "angle"),
    ],
    ids=["empty", "angle-only", "body-only"],
)
def test_a_missing_draft_argument_is_refused_like_the_bind_guard(
    bound_handler, params, missing
):
    """A direct mock call omitting a required argument answers the bind rejection.

    ``execute_command``'s bind guard refuses absent arguments in signature order
    (``body_name`` before ``angle``) and the schema gate refuses them on the shipped
    path; mock must answer that refusal rather than invent or misname the missing
    argument.  The hint text is pinned literally too: both sides read one constant
    after the refactor, so comparing them alone would not catch a reworded or emptied
    tuple.
    """
    handler = bound_handler(FakeDesign(bodies=[]))

    add_in = handler.execute_command({"type": "draft_faces", "params": params})[
        "result"
    ]

    refused = mock._draft_faces(params)

    assert refused["ok"] is False
    assert refused["error_kind"] == add_in["error_kind"]
    assert refused["error_message"] == (
        f"draft_faces: missing a required argument: '{missing}'"
    )
    assert refused["error_message"] == add_in["error_message"]
    assert add_in["hints"] == [
        "An argument is missing, or is not one this tool declares.",
        "Compare the call against the tool's inputSchema (list_tools) or its row in "
        + "docs/TOOLS.md.",
    ]
    assert refused["hints"] == add_in["hints"]


@pytest.mark.parametrize("distance", [0.5, -0.25, 3])
def test_a_usable_offset_distance_is_refused_by_neither_side(distance):
    """The rule must not turn a call the add-in accepts into a refusal.

    Negative is usable: -0.25 pushes the face into the body, which is a shape a
    caller asks for on purpose. Only 0 of these moves nothing.
    """
    assert rules.offset_distance_refusal({"distance": distance}) is None
    assert "error_kind" not in mock._offset_faces(
        {"body_name": "Body1", "distance": distance}
    )


# ── shell and thicken_surface's thickness, judged from the parameter ──


@pytest.mark.parametrize("thickness", [0, -1, 10**400, -(10**400)])
@pytest.mark.parametrize("tool", ["shell", "thicken_surface"])
def test_the_handler_and_the_mock_refuse_a_bad_thickness_alike(
    bound_handler, tool, thickness
):
    """A thickness no feature can build is one sentence on both sides.

    ``10**400`` is the issue #242 case: a valid JSON number whose float conversion
    raises ``OverflowError``, which no hints rule matches, so real mode answered
    ``UNKNOWN`` while mock rehearsed ``ok: true``.  The body name does not exist on
    purpose - the rule is judged before the lookup, so a handler that moved it below
    the body lookup (``_body_or_index`` for ``shell``; ``_body_by_name`` for
    ``thicken_surface``) would answer BODY_NOT_FOUND here instead of the rule's
    sentence.
    """
    call = {"body_name": "NoSuchBody", "thickness": thickness}
    design = FakeDesign(bodies=[FakeBody("Body1")])
    handler = bound_handler(design)
    method = handler.shell if tool == "shell" else handler.thicken_surface

    with pytest.raises(addon_hints.Refusal) as raised:
        method(**call)

    refused = getattr(mock, f"_{tool}")(call)

    assert raised.value.error_kind == "INVALID_INPUT"
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)
    # Nothing was built: the refusal precedes the body lookup and the feature.
    features = design.rootComponent.features
    collection = features.shellFeatures if tool == "shell" else features.thickenFeatures
    assert collection.inputs == []


@pytest.mark.parametrize(
    "thickness",
    [
        0,
        -0.0,
        0.0,
        -1,
        True,
        "0.5",
        None,
        {},
        float("inf"),
        float("nan"),
        10**400,
        -(10**400),
    ],
)
def test_a_thickness_no_feature_can_build_is_refused(thickness):
    """Only a finite positive number is a wall, so nothing else is passed on.

    ``10**400`` is a valid JSON number and ``float()`` raises on it - the branch that
    keeps real mode from answering an untyped ``OverflowError`` while mock rehearses
    success.  ``-10**400`` is the same conversion overflow on the other sign.
    """
    refused = rules.thickness_refusal({"thickness": thickness})

    assert refused is not None, thickness
    assert refused.error_kind == "INVALID_INPUT"
    assert "thickness" in str(refused), "the sentence names the field"


def test_a_missing_thickness_is_refused_not_defaulted():
    """A ``null`` passed directly to the handler and a direct mock call are refused.

    An *absent* key never reaches this rule in real mode: ``execute_command`` binds
    the signature and answers for it, and through ``_send`` the schema gate answers
    "thickness is required" in both modes.  So the rule covers the two paths that skip
    that gate: a direct handler call passing ``null``, and a direct ``mock._shell({})``
    or ``mock._thicken_surface`` call, whose old default of 0.1 was a wall nobody sent.
    """
    assert rules.thickness_refusal({}) is not None
    assert mock._shell({})["error_kind"] == "INVALID_INPUT"
    assert (
        mock._thicken_surface({"body_name": "Surface"})["error_kind"] == "INVALID_INPUT"
    )


@pytest.mark.parametrize("thickness", [0.001, 0.2, 1, 3])
def test_a_usable_thickness_is_refused_by_neither_side(thickness):
    """The rule must not turn a call the add-in accepts into a refusal.

    The schema's floor is 0.001 and Fusion stores every one of these; zero, negative,
    non-finite and unconvertible values are what the rule refuses.
    """
    assert rules.thickness_refusal({"thickness": thickness}) is None
    assert "error_kind" not in mock._shell({"thickness": thickness})
    assert "error_kind" not in mock._thicken_surface(
        {"body_name": "Surface", "thickness": thickness}
    )


# ── the divergences mock keeps, on purpose ────────────────────────────

#: Pinned by name: a divergence is deliberate only while it is listed here with a
#: reason, and the axis rehearsal this item removed was the one that was not.
_DIVERGENCES = {
    "execute_code_runs_nothing",
    "import_path_not_checked",
    "mock_object_info_shape",
    "no_design_model",
    "no_op_warning_shape",
    "parameters_failed",
    "revolve_axis_snap",
    "save_document_state",
    "scene_info_summary",
    "timeline_mock_note",
    "trim_keep_cells_default",
}


def test_the_mock_divergences_are_exactly_these():
    assert set(rules.MOCK_DIVERGENCES) == _DIVERGENCES


def test_every_divergence_carries_a_reason():
    for name, reason in rules.MOCK_DIVERGENCES.items():
        assert reason.strip(), f"{name} is listed with no reason"


def test_mock_cannot_answer_the_parameters_failed_divergence():
    """Fusion decides which parameter names it refuses; mock has no Fusion, so the key
    never appears - the divergence is recorded rather than rehearsed."""
    reply = mock.mock_command(
        "cam_create_operation",
        {
            "setup_name": "Setup1",
            "strategy": "face",
            "tool_diameter": 0.6,
            "stepdown": 0.1,
        },
    )

    # What mock assumes: every parameter it is given lands.
    assert reply["parameters_applied"]["maximumStepdown"] == 0.1
    # What only Fusion can say: whether it refused a name.
    assert "parameters_failed" not in reply


def test_mock_echoes_a_name_it_never_resolved():
    """The second divergence, demonstrated: a name that exists nowhere still answers."""
    reply = mock.mock_command("get_object_info", {"name": "NoSuchBody"})

    assert reply["ok"] is True
    assert reply["name"] == "NoSuchBody"
    assert "no_design_model" in rules.MOCK_DIVERGENCES


def test_mock_scene_info_summary_is_a_recorded_divergence():
    """The summary is deliberate, so it is named in the table rather than a comment."""
    reply = mock.mock_command("get_scene_info")

    assert "design_type" not in reply
    assert "features" in reply and "components" in reply
    assert "scene_info_summary" in rules.MOCK_DIVERGENCES


def test_mock_timeline_note_is_a_recorded_divergence():
    """A mock-only note key is a divergence, not parity."""
    for command, params in [
        ("get_timeline", {}),
        ("set_timeline_position", {"position": 2}),
        ("delete_feature", {"feature_name": "Feature1", "allow_cascade": True}),
    ]:
        assert "note" in mock.mock_command(command, params)
    assert "timeline_mock_note" in rules.MOCK_DIVERGENCES


def test_a_usable_strategy_and_selection_is_refused_by_neither_side():
    """Every advertised strategy passes; a selection passes where one exists."""
    assert (
        mock._cam_create_operation({"strategy": "contour2d"}).get("error_kind") is None
    )
    for strategy in rules.CAM_STRATEGIES:
        assert rules.cam_strategy_refusal({"strategy": strategy}) is None
    assert set(rules.CAM_GEOMETRY_PARAMETERS) <= set(rules.CAM_STRATEGIES), (
        "a parameter map key that is not an advertised strategy is refused one rule "
        "earlier, so the geometry rule could never accept it"
    )
    for strategy in rules.CAM_GEOMETRY_STRATEGIES:
        params = {"strategy": strategy, "body_name": "Body1", "face_indices": [0]}
        assert rules.cam_geometry_refusal(params) is None
    assert rules.cam_geometry_refusal({"strategy": "contour2d"}) is None


@pytest.mark.parametrize(
    "params",
    [
        {"tool_diameter": 0.6},
        {"tool_length": 2.0},
        {"tool_flutes": 3},
        {"tool_number": 2},
    ],
    ids=["diameter", "length", "flutes", "number"],
)
def test_the_handler_and_the_mock_refuse_two_tool_sources_alike(bare_handler, params):
    """One tool, one source - and ``tool_number`` is a source *inside* the JSON.

    It lives in the tool's ``post-process`` block, so a number passed beside
    ``tool_json`` would be dropped silently: the builder is the only consumer of the
    argument, and it does not run when the caller supplied the JSON.
    """
    call = {
        "setup_name": "Setup1",
        "strategy": "pocket2d",
        "tool_json": build_tool_json(tool_diameter=0.6, description="mine"),
        **params,
    }

    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler.cam_create_operation(**call)

    refused = mock._cam_create_operation(call)

    assert refused is not None
    assert raised.value.error_kind == "INVALID_INPUT"
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)
    assert "tool_json defines the whole tool" in refused["error_message"]


@pytest.mark.parametrize(
    "value",
    ["", "not json", "[]", "{}", 3],
    ids=["empty string", "not json", "array", "empty object", "not a string"],
)
def test_the_handler_and_the_mock_refuse_a_tool_json_that_cannot_be_a_tool(
    bare_handler, value
):
    """The one call with a measured crash history gets a shape check first.

    ``Tool.createFromJson`` exited Fusion 2706.1.17 on a partial object, so a string it
    cannot parse, or JSON that is not a tool, is refused from the parameters alone -
    which is also what mock mode can answer.
    """
    call = {"setup_name": "Setup1", "strategy": "pocket2d", "tool_json": value}

    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler.cam_create_operation(**call)

    refused = mock._cam_create_operation(call)

    assert refused is not None
    assert raised.value.error_kind == "INVALID_INPUT"
    assert refused["error_message"] == str(raised.value)


def test_the_handler_and_the_mock_refuse_a_non_number_tool_argument(bare_handler):
    """``require_finite`` leaves a non-number alone on purpose, so this is the guard.

    Both sides answer it now: mock used to echo ``diameter_cm: '6mm'`` back as success,
    which is a rehearsal for a call the add-in refuses.
    """
    call = {"setup_name": "Setup1", "strategy": "pocket2d", "tool_diameter": "6mm"}

    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler.cam_create_operation(**call)

    refused = mock._cam_create_operation(call)

    assert refused is not None
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)
    assert "must be a number" in refused["error_message"]


@pytest.mark.parametrize(
    "params",
    [
        {"tool_diameter": 0.6, "tool_flutes": 2.5},
        {"tool_diameter": 0.6, "tool_number": 1.5},
        {"tool_diameter": 10**400},
        {"tool_flutes": 10**400},
        {"tool_diameter": 1e308},
        {"tool_diameter": 1e303},
        {"tool_diameter": 0.6, "tool_length": 1e308},
        {"tool_diameter": 0.6, "tool_flutes": 10**308},
        {"tool_diameter": 1001},
        {"tool_diameter": 0.6, "tool_flutes": 1001},
        {"tool_diameter": 0.6, "tool_number": 100001},
    ],
    ids=[
        "fractional flutes",
        "fractional number",
        "huge diameter",
        "huge flutes",
        "above the ceiling (was a scale overflow)",
        "above the ceiling (surface speed)",
        "length above the ceiling",
        "flutes above the ceiling",
        "diameter above the ceiling",
        "flutes above the ceiling",
        "number above the ceiling",
    ],
)
def test_the_handler_and_the_mock_refuse_a_count_that_is_not_usable(
    bare_handler, params
):
    """A count is whole, and an int too large for a float is nobody's diameter.

    ``require_finite`` skips an int on purpose, so a 401-digit value used to reach the
    builder and raise ``OverflowError`` (``UNKNOWN``, no hints) on the handler while
    mock answered success. Both sides refuse it here.
    """
    call = {"setup_name": "Setup1", "strategy": "pocket2d", **params}

    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler.cam_create_operation(**call)

    refused = mock._cam_create_operation(call)

    assert refused is not None
    assert raised.value.error_kind == "INVALID_INPUT"
    assert refused["error_message"] == str(raised.value)


def test_a_tool_object_without_a_holder_is_accepted(bare_handler):
    """Measured: 257 of Fusion's own 807 sample tools carry no ``holder`` at all.

    Key *presence* therefore cannot be a refusal here, even though the object that
    crashed Fusion 2706.1.17 was partial: 75 shipped tools carry no ``geometry`` and 72
    no ``start-values.presets``, so requiring the blocks would refuse tools Fusion
    ships. The guard stays structural (string, JSON, one non-empty object), and the
    advice points at ``tool_diameter`` - the builder measured to produce a shape Fusion
    accepts.
    """
    value = '{"geometry": {}, "start-values": {"presets": [{"name": "p"}]}}'
    call = {"setup_name": "Setup1", "strategy": "pocket2d", "tool_json": value}

    assert rules.cam_tool_refusal(call) is None
    assert mock._cam_create_operation(call).get("error_kind") is None


def test_the_stock_mode_table_is_the_measured_one():
    """Literally, and no test above could do this job.

    Those parametrize over the table, so their only oracle is the table itself: rename
    an id there and every one of them still passes, which is the exact class of bug this
    change exists to fix (an invented id swept a real one aside for two releases). These
    five pairs are what Fusion 2706.1.17 answered when ``job_stockMode`` was written one
    candidate at a time.
    """
    assert rules.CAM_STOCK_MODES == {
        "relative_box": "default",
        "fixed_box": "fixedbox",
        "relative_cylinder": "relativecylinder",
        "fixed_cylinder": "fixedcylinder",
        "from_solid": "solid",
    }


@pytest.mark.parametrize("mode", sorted(rules.CAM_STOCK_MODES))
def test_every_measured_stock_mode_is_accepted_by_both_sides(mode):
    """The five ids measured on Fusion 2706.1.17, and nothing else.

    The schema used to advertise ``from_body``, which is not an id Fusion knows: the
    handler passed it through verbatim and Fusion answered "Invalid enumeration value",
    which the caller read as ``stock_failed``. ``relative_cylinder``,
    ``fixed_cylinder`` and ``from_solid`` were unreachable meanwhile.
    """
    assert rules.cam_stock_mode_refusal({"stock_mode": mode}) is None
    assert (
        mock._cam_create_setup({"body_name": "Body1", "stock_mode": mode}).get(
            "error_kind"
        )
        is None
    )


def test_a_blank_body_does_not_outrank_an_unknown_stock_mode(bare_handler):
    """Both faults at once, and the vocabulary wins on both sides.

    Without this pair, moving mock's stock check below ``_body_name_required_error``
    ships green while the two modes answer different sentences for the same call.
    """
    call = {"body_name": "", "stock_mode": "from_body"}

    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler.cam_create_setup(**call)

    refused = mock._cam_create_setup(call)

    assert raised.value.error_kind == "INVALID_INPUT"
    assert "stock_mode" in str(raised.value)
    assert refused["error_message"] == str(raised.value)


@pytest.mark.parametrize(
    "mode",
    [
        "from_body",
        "bogus",
        "",
        ["relative_box"],
        {"relative_box": 1},
        # Fusion's own ids are refused deliberately: the old code passed an unmapped
        # value through, so a direct-wire caller could send `solid` and have it work.
        # One vocabulary means the name, and the name is what the schema advertises.
        "solid",
        "default",
    ],
    ids=[
        "old name",
        "typo",
        "empty",
        "a list",
        "an object",
        "fusion id solid",
        "fusion id default",
    ],
)
def test_the_handler_and_the_mock_refuse_an_unknown_stock_mode(bare_handler, mode):
    """Refused before anything is created, so a typo cannot leave a stockless setup."""
    call = {"body_name": "Body1", "stock_mode": mode}

    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler.cam_create_setup(**call)

    refused = mock._cam_create_setup(call)

    assert raised.value.error_kind == "INVALID_INPUT"
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)
    assert "from_solid" in " ".join(raised.value.hints)


# ── the tangent construction plane ───────────────────────────────────────────
#
# Fusion ships two calls behind one advertised `tangent` value:
# `setByTangent(face, angle, referencePlane)` for a cylindrical face at an angle -
# measured: a cone is refused by every reference plane, whatever the docstring says -
# and `setByTangentAtPoint(face, point)` for a plane through a point, on any face.
# Which one runs is decided by the parameters, so mock mode can judge it without a
# design.


@pytest.mark.parametrize(
    ("params", "message"),
    [
        # Every absent argument in one sentence, so a shape-less call is one retry.
        (
            {"method": "tangent", "body_name": "Body1"},
            "tangent needs face_index and plane",
        ),
        # Both definitions at once: one plane, one way to define it.
        (
            {
                "method": "tangent",
                "body_name": "Body1",
                "face_index": 1,
                "point_one": [0.0, 0.0, 0.0],
                "plane": "xy",
            },
            "is built one way",
        ),
        # An angle is measured from a plane, so the angle form has no zero without one.
        (
            {"method": "tangent", "body_name": "Body1", "face_index": 1},
            "tangent needs plane",
        ),
    ],
)
def test_the_tangent_plane_refusal_names_what_is_missing(params, message):
    refusal = rules.construction_plane_tangent_refusal(params)

    assert refusal is not None, params
    assert refusal.error_kind == "INVALID_INPUT"
    assert message in str(refusal), str(refusal)
    assert refusal.hints, "a refusal always ships with a next step"


@pytest.mark.parametrize(
    "params",
    [
        {"method": "tangent", "body_name": "B", "face_index": 0, "plane": "xy"},
        {
            "method": "tangent",
            "body_name": "B",
            "face_index": 0,
            "angle": 45,
            "plane": "yz",
        },
        {
            "method": "tangent",
            "body_name": "B",
            "face_index": 0,
            "point_one": [1, 2, 3],
        },
        # Every other method is untouched by this rule.
        {"method": "offset", "plane": "xy", "offset": 1.0},
        {"method": "three_points"},
    ],
)
def test_a_buildable_construction_plane_request_earns_no_refusal(params):
    assert rules.construction_plane_tangent_refusal(params) is None


def test_a_tangent_point_is_shape_checked_like_every_other_point():
    refusal = rules.construction_plane_tangent_refusal(
        {"method": "tangent", "body_name": "B", "face_index": 0, "point_one": [1, 2]}
    )

    assert refusal is not None
    assert "point_one must be [x, y, z]" in str(refusal)


def test_the_handler_and_the_mock_refuse_a_tangent_plane_alike(bare_handler):
    """Judged before a design is read, so the sentinel handler is enough."""
    params = {"method": "tangent", "body_name": "Body1"}

    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler.create_construction_plane(**params)

    refused = mock._create_construction_plane(params)

    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


@pytest.mark.parametrize(
    ("params", "message"),
    [
        # An empty string is not a plane, and `_construction_plane` refuses it.
        (
            {"method": "tangent", "body_name": "B", "face_index": 0, "plane": ""},
            "tangent needs plane",
        ),
        # Nor is a name outside the three, on either side of the wire.
        (
            {"method": "tangent", "body_name": "B", "face_index": 0, "plane": "zz"},
            "Unknown plane 'zz'",
        ),
        ({"method": "offset", "plane": ""}, "Unknown plane ''"),
        # The lookup lowercases and does not strip, so neither does the rule: one
        # table, one behaviour.
        ({"method": "offset", "plane": " YZ "}, "Unknown plane ' YZ '"),
    ],
)
def test_the_plane_name_is_judged_from_the_parameters(params, message):
    """Mock answered `created: true` for `plane="zz"`: a value Fusion is never shown,
    because the add-in refuses it first. The name is a parameter, so the table owns it
    and both sides answer one sentence."""
    if params["method"] == "tangent":
        refusal = rules.construction_plane_tangent_refusal(params)
        if refusal is None:
            refusal = rules.construction_plane_name_refusal(params["plane"])
    else:
        refusal = rules.construction_plane_name_refusal(params["plane"])

    assert refusal is not None, params
    assert refusal.error_kind == "INVALID_INPUT"
    assert message in str(refusal)

    # And mock mode, which is the half a caller actually rehearses: the same sentence,
    # from the same table, for the same call.
    refused = mock._create_construction_plane(params)
    assert refused["error_kind"] == refusal.error_kind
    assert refused["error_message"] == str(refusal)


def test_a_tangent_call_with_two_faults_orders_them_alike_on_both_sides(
    bound_handler,
):
    """A bad plane name *and* a face that cannot take an angle.

    Mock has no faces, so it can never judge the surface - which is why the handler
    resolves the reference before the surface check. Both then name the plane, and a
    caller rehearsing a two-fault call reads the same sentence in either mode.
    """
    body = FakeBody(name="Plate", faces=FakeCollection([FakeFace()]))
    params = {"method": "tangent", "body_name": "Plate", "face_index": 0, "plane": "zz"}

    with pytest.raises(addon_hints.Refusal) as raised:
        bound_handler(FakeDesign(bodies=[body])).create_construction_plane(**params)

    refused = mock._create_construction_plane(params)

    assert "Unknown plane 'zz'" in str(raised.value)
    assert refused["error_message"] == str(raised.value)


@pytest.mark.parametrize("plane", ["xy", "yz", "xz", "XZ"])
def test_a_plane_name_the_lookup_accepts_is_refused_by_neither_side(plane):
    """The lookup lowercases; the schema's enum is advisory for a direct caller."""
    assert rules.construction_plane_name_refusal(plane) is None


def test_a_program_number_below_one_is_refused_on_both_sides(bare_handler):
    """A program number is judged from the parameter alone, like the stock mode.

    Measured on 2706.1.17: a post that wants an integer program name parses what it
    is given, so ``"Setup1"`` became ``NaN`` and every post of the setup failed with
    "Program number 'NaN' is out of range". The number is the caller's now, and a
    value no program number can be refuses before the CAM product is touched.
    """
    call = {"setup_name": "Setup1", "program_number": 0}

    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler.cam_post_process(**call)

    refused = mock._cam_post_process(call)

    assert raised.value.error_kind == "INVALID_INPUT"
    assert "program_number" in str(raised.value)
    assert refused["error_message"] == str(raised.value)


#: Refused from the parameters alone, so neither side needs a design to judge them.
BAD_TIMELINE_SELECTORS = [
    {},  # neither selector
    {"position": 1, "feature_name": "Feature1"},  # both
    {"position": True},  # a bool is an int in Python, not a timeline position
    {"position": "2"},
    {"position": 1.5},
]


@pytest.mark.parametrize("params", BAD_TIMELINE_SELECTORS)
def test_the_handler_and_the_mock_refuse_a_timeline_selector_alike(
    bare_handler, params
):
    """The selector is judged before any design is read, so a bare handler can answer.

    ``set_timeline_position`` takes a position or a name and never both; mock mode has
    no timeline to move, but the *choice* is the caller's argument, so echoing an
    accepted call here would rehearse a call the add-in refuses.
    """
    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler.set_timeline_position(**params)

    refused = mock._timeline_selector_error(params)

    assert refused is not None
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


def test_a_usable_timeline_selector_is_refused_by_neither_side():
    for params in ({"position": 0}, {"position": 2}, {"feature_name": "Feature1"}):
        assert rules.timeline_selector_refusal(params) is None
        assert mock._timeline_selector_error(params) is None


#: Refused from the parameters alone, exactly like the timeline selector above.
BAD_DELETE_SELECTORS = [
    {},  # neither selector
    {"index": 1, "feature_name": "Feature1"},  # both
    {"index": True},  # a bool is an int in Python, not an entry index
    {"index": "1"},
]


@pytest.mark.parametrize("params", BAD_DELETE_SELECTORS)
def test_the_handler_and_the_mock_refuse_a_delete_selector_alike(bare_handler, params):
    """``delete_feature`` names one entry, by name or by index, and never both."""
    with pytest.raises(addon_hints.Refusal) as raised:
        bare_handler.delete_feature(**params)

    refused = mock._delete_selector_error(params)

    assert refused is not None
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


def test_the_delete_range_refusal_is_one_message_for_both_sides():
    refusal = rules.delete_index_refusal(3, 3)
    refused = mock._delete_index_error({"index": 3}, 3)

    assert refusal is not None
    assert refused is not None
    assert refused["error_kind"] == refusal.error_kind
    assert refused["error_message"] == str(refusal)
    assert rules.delete_index_refusal(2, 3) is None
    assert mock._delete_index_error({"index": 2}, 3) is None


def test_an_empty_timeline_is_refused_with_a_message_that_makes_sense():
    """``0..-1`` is not a range, and mock mode cannot reach this branch.

    ``_MOCK_TIMELINE`` is fixed at four entries, so this one is rules-only — which is
    why the message itself is asserted rather than compared across the two sides.
    """
    refusal = rules.delete_index_refusal(0, 0)

    assert refusal is not None
    assert refusal.error_kind == "INVALID_INPUT"
    assert "empty" in str(refusal)
    assert "0..-1" not in str(refusal)


def test_the_timeline_range_refusal_is_one_message_for_both_sides():
    """The range depends on the design, so the count is passed in, not looked up."""
    refusal = rules.timeline_position_refusal(4, 3)
    refused = mock._timeline_position_error({"position": 4}, 3)

    assert refusal is not None
    assert refused is not None
    assert refused["error_kind"] == refusal.error_kind
    assert refused["error_message"] == str(refusal)
    assert rules.timeline_position_refusal(3, 3) is None
    assert mock._timeline_position_error({"position": 3}, 3) is None


@pytest.mark.parametrize("name", ["/Body1", "Sopra/", "/", "  ", "", None])
def test_the_body_name_refusal_is_one_message_for_both_sides(name):
    """A malformed qualifier is judged from the parameter alone.

    ``_body_by_name`` is the one resolver every body command goes through, and mock
    mode has no bodies to look up — so the half a caller can get wrong without the
    design (an empty one either side of the separator) is refused before Fusion is
    asked, and both modes say the same sentence.
    """
    refusal = rules.body_name_refusal({"body_name": name})
    refused = mock._body_name_error({"body_name": name})

    assert refusal is not None
    assert refused is not None
    assert refused["error_kind"] == refusal.error_kind
    assert refused["error_message"] == str(refusal)


@pytest.mark.parametrize("name", [5, 0.5, ["Body1"], {"a": 1}])
def test_a_body_name_that_is_not_a_string_is_refused_in_both_modes(name):
    """``name.partition`` on a non-string is an AttributeError, and UNKNOWN is wrong."""
    refusal = rules.body_name_refusal({"body_name": name})
    refused = mock._body_name_error({"body_name": name})

    assert refusal is not None
    assert refused is not None
    assert refused["error_kind"] == refusal.error_kind == "INVALID_INPUT"
    assert "must be a string" in str(refusal)


@pytest.mark.parametrize("name", ["/Body1", "Sopra/"])
def test_a_name_that_starts_or_ends_with_the_separator_is_refused(name):
    refusal = rules.body_name_refusal({"body_name": name})

    assert refusal is not None
    assert refusal.error_kind == "INVALID_INPUT"


def test_a_doubled_separator_is_left_to_the_resolver():
    """``A//B`` may be a body's real name, and the whole string is tried first."""
    assert rules.body_name_refusal({"body_name": "A//B"}) is None
    assert rules.body_name_refusal({"body_name": "Comp/A//B"}) is None


@pytest.mark.parametrize("name", ["Body1", "Sopra/Body1", "Sopra/Body 1", "A/B/C"])
def test_a_usable_body_name_is_not_refused(name):
    assert rules.body_name_refusal({"body_name": name}) is None
    assert mock._body_name_error({"body_name": name}) is None


#: Scripts that cannot modify a design, and the shapes that make one read-only.
READ_ONLY_SCRIPTS = [
    "design.rootComponent.bRepBodies.count",
    "[(o.name, o.fullPathName) for o in design.rootComponent.allOccurrences]",
    "[b.name for b in design.rootComponent.bRepBodies]",
    "print(len(design.rootComponent.bRepBodies))",
    "x = design.rootComponent.bRepBodies\nx.count",
    "design.rootComponent.bRepBodies.item(0).name",
    "getattr(design, 'designType')",
    "[(k, v) for k, v in {'a': 1}.items()]",
    "x = 1\ndel x",
    "count = 1\nprint(count)",
    "for b in design.rootComponent.bRepBodies:\n    print(b.name)",
    "for item in design.rootComponent.bRepBodies:\n    print(item.name)",
    "type(design)",
]

#: Scripts that could write.  ``open`` writes a file, not a design, and the gate answers
#: "may write" for anything it cannot classify - that is the conservative direction.
MAY_WRITE_SCRIPTS = [
    "body.name = 'x'",
    "design.rootComponent.bRepBodies.item(0).name = 'x'",
    "d = {}\nd['k'] = 1",
    "del design.rootComponent.bRepBodies",
    "feats.add(inp)",
    "body.deleteMe()",
    "app.documents.add(design.designType)",
    "[b.deleteMe() for b in design.rootComponent.bRepBodies]",
    "open('a.txt', 'w')",
    # A store through an attribute needs no assignment statement: a ``for`` target is
    # one too, and every call below is a read-only name.
    "for design.rootComponent.bRepBodies.item(0).name in ['X']:\n    pass",
    "setattr(design.rootComponent.bRepBodies.item(0), 'name', 'X')",
    "exec(\"design.rootComponent.bRepBodies.item(0).name = 'X'\")",
    # No trailing call: the Store inside the ``def`` is what this row isolates.
    "def rename(b):\n    b.name = 'X'",
    # Keyword and star arguments: a keyword can hand the callee a callback, a star
    # argument can carry anything.
    "sorted([False], key=app.documents.add)",
    "max(['/tmp/x'], key=app.activeDocument.saveAs)",
    "print('x', end='')",
    "print(*[design])",
    "max([1], **{'key': app.documents.add})",
    # Decorators are calls too, and their expression is not a call node of its own.
    "@app.activeDocument.close\ndef f():\n    pass",
    "@app.activeDocument.close\nclass C:\n    pass",
    # Imports run module code.
    "import math",
    "from math import pi",
    # Aliases, shadowed builtins and read-only names read as values.
    "get = app.activeDocument.deleteMe\nget()",
    "item = design.rootComponent.bRepBodies.item\nitem(0)",
    "sorted = app.activeDocument.deleteMe\nsorted([False])",
    "def f(print):\n    print(1)",
    "def f():\n    get = app.activeDocument.deleteMe\n    get()",
    "print(sorted)",
    "x = len",
    # Class bodies and the three-argument type() bind a write method under an
    # allowlisted attribute name (``get``), which the attribute-call check alone
    # would accept.
    (
        "class C:\n    get = type(app.activeDocument).saveAs\n"
        "C.get(app.activeDocument, 'x')"
    ),
    (
        "type('C', (), {'get': type(app.activeDocument).saveAs})"
        ".get(app.activeDocument, 'x')"
    ),
    "type('C', (), {})",
    "design.type('C', (), {})",
    # Binding constructs in _bound_names - def, del, except, match and global - shadow
    # a callable name.
    "def sorted():\n    pass\nsorted([1])",
    "async def sorted():\n    pass\nsorted([1])",
    "del sorted\nsorted([1])",
    "try:\n    pass\nexcept Exception as sorted:\n    sorted([1])",
    "match [1]:\n    case [sorted]:\n        sorted([1])",
    "match [1]:\n    case [*sorted]:\n        sorted([1])",
    "match {}:\n    case {**sorted}:\n        sorted([1])",
    "def f():\n    global sorted\n    sorted([1])",
]


@pytest.mark.parametrize("code", READ_ONLY_SCRIPTS)
def test_a_script_that_cannot_write_is_recognised_as_read_only(code):
    assert rules.script_may_write(code) is False


@pytest.mark.parametrize("code", MAY_WRITE_SCRIPTS)
def test_a_script_that_could_write_is_not_called_read_only(code):
    assert rules.script_may_write(code) is True


def test_an_empty_script_is_read_only():
    """Nothing to run cannot have written; ``ast.parse`` of "" is an empty module."""
    assert rules.script_may_write("") is False


def test_the_read_only_builtin_set_is_the_real_builtins():
    """The set is derived by subtraction, so a non-builtin name added to the allowlist
    without being listed as a collection accessor would become an accepted bare call."""
    real_builtins = {n for n in rules.READ_ONLY_CALLS if hasattr(builtins, n)}
    accessors = {n for n in rules.READ_ONLY_CALLS if not hasattr(builtins, n)}

    assert real_builtins == set(rules._READ_ONLY_BUILTINS)
    assert accessors == set(rules._COLLECTION_ACCESSORS)


def test_an_unparseable_script_is_refused_by_both_modes_with_one_sentence(
    bound_handler,
):
    """Mock runs nothing, and answering ok for a script the add-in refuses is the
    divergence ``MOCK_DIVERGENCES`` exists to prevent - so the refusal is shared."""
    code = "def broken(:"

    reply = mock.mock_command("execute_code", {"code": code})

    # The add-in's sentence, not the rule's object: mock calls that rule too, so
    # comparing against it would only say "mock agrees with itself".
    with pytest.raises(addon_hints.Refusal) as raised:
        bound_handler(FakeDesign()).execute_code(code)

    assert raised.value.error_kind == "SCRIPT_ERROR"
    assert reply["ok"] is False
    assert reply["error_kind"] == "SCRIPT_ERROR"
    assert reply["error_message"] == str(raised.value)


def _raised_under_mcp(code: str) -> Exception:
    """The exception *code* raises when it runs as a script does, or an assertion.

    Compiled with the same filename ``execute_code`` uses, because that name is the
    whole discriminator: outside it the rule declines and the message table answers.
    """
    try:
        exec(compile(code, rules.SCRIPT_FILENAME, "exec"), {})
    except Exception as exc:
        return exc
    raise AssertionError("the script did not raise")


def test_a_runtime_refusal_names_the_line_and_the_seed_namespace():
    """The advice a caller cannot rebuild: which line, what ran there, what it had."""
    exc = _raised_under_mcp("value = 1\nfailed = 1 / 0")
    seed = ("adsk", "app", "component", "design", "math", "ui")

    refusal = rules.script_runtime_refusal(exc, seed, "value = 1\nfailed = 1 / 0")

    assert refusal is not None
    assert refusal.error_kind == "SCRIPT_ERROR"
    assert refusal.hints == (
        "The script raised this at its line 2: failed = 1 / 0",
        "The namespace is rebuilt on every call, so nothing local survives a retry.",
        "The namespace held: adsk, app, component, design, math, ui.",
    )


def test_a_script_that_could_have_written_earns_the_partial_write_advice():
    """Local assignments are read-only by the gate's own definition, so this needs a
    store the gate counts: an attribute write before the line that raised."""
    code = (
        "body = design.rootComponent.bRepBodies.item(0)\nbody.name = 'x'\nfail = 1 / 0"
    )

    refusal = rules.script_runtime_refusal(_raised_under_mcp(code), None, code)

    assert refusal is not None
    assert rules.script_may_write(code) is True
    assert refusal.hints[-1] == (
        "Whatever the script did before it failed is already done - check with "
        "get_scene_info."
    )


def test_a_read_only_script_earns_no_advice_about_partial_writes():
    """A probe cannot have written, so the hint would point at nothing."""
    code = "'x'.no_such_attribute"
    refusal = rules.script_runtime_refusal(_raised_under_mcp(code), None, code)

    assert refusal is not None
    assert rules.script_may_write(code) is False
    assert not any("already done" in hint for hint in refusal.hints)


@pytest.mark.parametrize(
    ("code", "line"),
    [
        # CRLF: pins the line count, not the normalisation - ``.strip()`` would absorb a
        # stray "\r" either way, so only the lone-CR case below catches a missing
        # ``\r`` replace.
        ("first = 1\r\nsecond = 2\r\nthird = 1 / 0\r\n", "third = 1 / 0"),
        # Lone CR: the tokenizer counts it as a line break, ``split("\n")`` does not, so
        # an unnormalised slice finds one line where there are three.
        ("first = 1\rsecond = 2\rthird = 1 / 0", "third = 1 / 0"),
        # A separator ``str.splitlines`` honours and the tokenizer does not, inside the
        # string on line 2: ``splitlines`` would slice to "y'" instead of the raise.
        ("a = 1\nb = 'x\x0cy'\nc = 1 / 0", "c = 1 / 0"),
    ],
)
def test_a_runtime_refusal_slices_the_line_the_tokenizer_counts(code, line):
    """The slice counts lines as the compiler did, not as ``str.splitlines`` does."""
    refusal = rules.script_runtime_refusal(_raised_under_mcp(code), None, code)

    assert refusal is not None
    assert f"at its line 3: {line}" in refusal.hints[0]


def test_a_runtime_refusal_with_no_message_is_not_a_dangling_colon():
    """``raise ValueError()`` has an empty message; ``ValueError: `` reads as a bug."""
    code = "raise ValueError()"

    refusal = rules.script_runtime_refusal(_raised_under_mcp(code), None, code)

    assert refusal is not None
    assert str(refusal) == "ValueError"


def test_a_failure_raised_outside_the_script_is_left_to_the_message_table():
    """The fence declines, so Fusion's own rules - not this one - answer for it."""
    try:
        int("not a number")
    except ValueError as exc:
        assert rules.script_runtime_refusal(exc, None, "") is None


@pytest.mark.parametrize(
    ("exc", "message"),
    [
        (SystemExit(3), "SystemExit: 3"),
        (SystemExit(), "SystemExit"),
        (GeneratorExit(), "GeneratorExit"),
        (KeyboardInterrupt(), "KeyboardInterrupt"),
    ],
)
def test_a_terminal_base_exception_is_refused_as_a_script_error(exc, message):
    """``SystemExit`` and friends are not ``Exception``; they still answer typed.

    The direct constructors have no frame, which is exactly when
    ``script_runtime_refusal`` declines and the termination rule must convert.
    """
    assert rules.script_runtime_refusal(exc, None, "") is None

    refusal = rules.script_termination_refusal(exc)

    assert refusal is not None
    assert refusal.error_kind == "SCRIPT_ERROR"
    assert str(refusal) == message


def test_a_termination_refusal_keeps_namespace_and_partial_write_advice():
    """Same advice as the runtime rule, for a script that wrote before exiting."""
    code = (
        "body = design.rootComponent.bRepBodies.item(0)\n"
        "body.name = 'x'\n"
        "raise SystemExit(3)"
    )

    refusal = rules.script_termination_refusal(SystemExit(3), ("adsk", "design"), code)

    assert refusal is not None
    assert refusal.hints == (
        "The script cannot exit or interrupt the add-in; return a value instead.",
        "The namespace is rebuilt on every call, so nothing local survives a retry.",
        "The namespace held: adsk, design.",
        "Whatever the script did before it failed is already done - check with "
        "get_scene_info.",
    )


def test_a_non_terminal_exception_is_not_claimed_by_the_termination_rule():
    assert rules.script_termination_refusal(ValueError("boom")) is None


def test_a_script_with_a_lone_nul_is_refused_rather_than_escaping():
    """``ast.parse`` raises ValueError for it, not SyntaxError: uncaught, that was
    ``UNKNOWN`` in real mode and an escaped exception in mock."""
    refusal = rules.script_syntax_refusal("\x00")

    assert refusal is not None
    assert refusal.error_kind == "SCRIPT_ERROR"


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        # Absent, not False: the key means "this script cannot write", and a script the
        # gate cannot prove read-only says nothing.
        ("design.rootComponent.bRepBodies.item(0).name = 'x'", None),
        ("design.rootComponent.bRepBodies.count", True),
        # Bypasses the gate used to classify read-only.
        ("sorted([False], key=app.documents.add)", None),
        ("get = app.activeDocument.deleteMe\nget()", None),
        ("@app.activeDocument.close\ndef f():\n    pass", None),
        ("import math", None),
    ],
)
def test_mock_answers_read_only_from_the_shared_classifier(code, expected):
    """Mock sits on the same classifier as the add-in, so its rehearsal matches.

    The add-in path through ``execute_command`` is pinned in ``test_addon_no_op.py``.
    """
    reply = mock.mock_command("execute_code", {"code": code})

    assert reply.get("read_only") is expected


def test_a_non_string_strategy_is_refused_rather_than_raising():
    """``rules`` is called directly by tests and by direct callers with payloads.

    Both wire entry points run ``cam_strategy_refusal`` first, whose ``in`` on a tuple
    refuses an unhashable strategy - so the guard here has to be judged, not merely
    present, or a list reaches the dict lookup and raises ``TypeError`` as ``UNKNOWN``.
    """
    refused = rules.cam_geometry_refusal({"strategy": ["slot"], "face_indices": [0]})

    assert refused is not None
    assert refused.error_kind == "INVALID_INPUT"
    assert "must be a string" in str(refused)
