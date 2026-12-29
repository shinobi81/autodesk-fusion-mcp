"""Sheet metal: ``create_base_flange``, ``flat_pattern``, ``unfold``,
``create_flange`` and ``create_bend``.

Each command resolves a name to an entity and then fills a feature input, so the
fakes here model the input surface the handler writes to, not the geometry Fusion
builds from it.

``create_base_flange``, ``create_flange`` and ``create_bend`` reach Fusion through
APIs that do not look like the ones the handlers first used -
``createBaseFlangeInput(profiles)``, ``createEdgeFlangeInput(edges, distance)``, not
`FlangeFeatures.createInput`, and ``foldFeatures`` rather than
``features.bendFeatures`` - which is why the fakes beside them
(`FakeBaseFlangeInput`, `FakeEdgeFlangeInput`, `FakeFoldFeatureInput`) declare those
signatures and not the handlers'.
"""

from __future__ import annotations

import pytest

from addon.server import hints as addon_hints
from tests.fakes.bodies import FakeBody, FakeEdges, FakeFace
from tests.fakes.collection import FakeCollection
from tests.fakes.design import FakeDesign
from tests.fakes.features import FakeFeature, FakeSheetMetalRule
from tests.fakes.runtime import FakePoint3D
from tests.fakes.sketch import FakeSketch


def _sheet_metal_design() -> tuple[FakeDesign, FakeBody, list[FakeFace]]:
    """A strip whose **first** face is a bend wall, not a flat one.

    The decoy body is first in the root, and the faces are ordered so nothing but
    the planar test can pick the stationary face: index 0 is cylindrical, so a scan
    that took the first face, or a handler that passed the collection it built,
    hands over the wrong entity.  Faces 1 and 2 are the two flat faces this body
    has, and the bend tests ask for index 2 **before** index 0, so a collection
    that kept the body's order, or sorted the indices, is caught.

    ``Sketch1`` carries one line, because a fold needs a bend line that already
    exists - the handler refuses a sketch with none rather than inventing one.
    """
    faces = [FakeFace(planar=False), FakeFace(planar=True), FakeFace(planar=True)]
    body = FakeBody("Bracket", faces=FakeCollection(faces))
    sketch = FakeSketch(name="Sketch1")
    sketch.sketchCurves.sketchLines.addByTwoPoints(
        FakePoint3D(4, 0, 0), FakePoint3D(4, 4, 0)
    )
    design = FakeDesign(bodies=[FakeBody("DecoyBody"), body], sketches=[sketch])
    return design, body, faces


def test_an_unfold_takes_the_largest_planar_face_as_stationary(bound_handler):
    """The stationary face is a flat face of the named body, not the leading wall.

    ``UnfoldFeatureInput`` keeps this face fixed while the sheet unfolds, and
    ``createInput`` takes it as its only argument, so handing over a bend's
    cylindrical wall would fold the part about something that is not a face of it.
    The two flat faces here tie on area, so the tie rule - first among the largest -
    is what picks ``faces[1]``.
    """
    design, _body, faces = _sheet_metal_design()
    handler = bound_handler(design)

    handler.unfold("Bracket", bend_indices=[2])

    created = design.rootComponent.features.unfoldFeatures.inputs[0]
    assert created.stationaryFace is faces[1]
    assert created.stationaryFace is not faces[0]


def test_an_unfold_of_named_bends_hands_over_those_faces_in_order(bound_handler):
    """The two indices asked for, in that order, and every-bend left off.

    ``bendFaces`` is a vector, so the order reaches Fusion; ``isUnfoldAllBends``
    true would make Fusion ignore the vector entirely, which is why it is asserted
    false in the same breath.
    """
    design, _body, faces = _sheet_metal_design()
    handler = bound_handler(design)

    handler.unfold("Bracket", bend_indices=[2, 0])

    created = design.rootComponent.features.unfoldFeatures.inputs[0]
    assert created.bendFaces == [faces[2], faces[0]]
    assert created.isUnfoldAllBends is False


def test_an_unfold_without_bend_indices_asks_for_every_bend(bound_handler):
    """No indices means the flag, and no face list: they are not both sent."""
    design, _body, _faces = _sheet_metal_design()
    handler = bound_handler(design)

    handler.unfold("Bracket")

    created = design.rootComponent.features.unfoldFeatures.inputs[0]
    assert created.isUnfoldAllBends is True
    assert created.bendFaces == []


def test_an_unfold_of_a_body_with_no_flat_face_builds_no_input(bound_handler):
    """The refusal happens before anything is handed to Fusion.

    The body has no planar face to stay fixed, so the arguments are fine and the
    body lacks the geometry: ``GEOMETRY_UNSUPPORTED``.
    """
    faces = FakeCollection([FakeFace(planar=False), FakeFace(planar=False)])
    design = FakeDesign(
        bodies=[FakeBody("DecoyBody"), FakeBody("Tube", faces=faces)],
    )
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.unfold("Tube")

    assert raised.value.error_kind == "GEOMETRY_UNSUPPORTED"
    assert str(raised.value) == "No planar face found for stationary face"
    assert raised.value.hints == (
        "Pick a body with a planar face to use as the stationary face.",
    )
    assert design.rootComponent.features.unfoldFeatures.inputs == []


def test_a_flat_pattern_is_built_from_a_flat_face_of_the_named_body(bound_handler):
    """The component is handed a flat face of the named body.

    The leading face is a bend wall and the decoy body comes first in the root, so
    a scan that took the first face, or a lookup that took the first body, hands
    over something that is not a face of this part.
    """
    design, _body, faces = _sheet_metal_design()
    handler = bound_handler(design)

    handler.flat_pattern("Bracket")

    root = design.rootComponent
    assert root.flat_pattern_faces == [faces[1]]
    assert root.flat_pattern_faces[0] is not faces[0]


def test_a_flat_pattern_reports_the_name_of_the_flat_pattern_it_created(bound_handler):
    """``feature_name`` is the returned ``FlatPattern``'s name, not a made-up one."""
    design, _body, _faces = _sheet_metal_design()
    root = design.rootComponent
    handler = bound_handler(design)

    out = handler.flat_pattern("Bracket")

    assert len(root.flat_patterns) == 1
    assert out == {"feature_name": root.flat_patterns[0].name}


def test_the_stationary_face_is_the_largest_flat_one_not_the_first(bound_handler):
    """A side wall can be planar and still be the wrong face to pin.

    Measured on 2706.1.17: a 10x10x0.25 cm base flange's first planar face is a
    0.37 cm2 side wall, and ``createFlatPattern`` refused it with ``stationaryFace
    is not valid, a side face may have been selected``. The faces that work are the
    100 cm2 top and bottom, so the rule is the largest planar face.
    """
    side = FakeFace(planar=True, area=0.37)
    top = FakeFace(planar=True, area=100.0)
    bottom = FakeFace(planar=True, area=100.0)
    body = FakeBody("Sheet", faces=FakeCollection([side, top, bottom]))
    design = FakeDesign(bodies=[body])
    handler = bound_handler(design)

    handler.flat_pattern("Sheet")

    assert design.rootComponent.flat_pattern_faces == [top]
    assert design.rootComponent.flat_pattern_faces[0] is not side


def test_a_flat_pattern_of_a_body_with_no_flat_face_creates_nothing(bound_handler):
    """The refusal happens before the component is asked for a flat pattern."""
    faces = FakeCollection([FakeFace(planar=False), FakeFace(planar=False)])
    design = FakeDesign(
        bodies=[FakeBody("DecoyBody"), FakeBody("Tube", faces=faces)],
    )
    handler = bound_handler(design)

    with pytest.raises(RuntimeError):
        handler.flat_pattern("Tube")

    assert design.rootComponent.flat_patterns == []


# ── create_flange ──────────────────────────────────────────────────────


class _Edge:
    """An edge, by identity - the handler only ever passes it through."""


def _flange_design():
    """Two edges on the plate, a decoy body first, and a body with no edges last.

    The decoy matters twice: the second body must not be read, and the edge list
    must reach Fusion with **one** member - the one at the index asked for, not
    every edge the body has.
    """
    first, second = _Edge(), _Edge()
    body = FakeBody("Bracket", edges=FakeEdges([first, second]))
    design = FakeDesign(bodies=[FakeBody("DecoyBody"), body])
    return design, body, first, second


def test_a_flange_offers_the_named_edge_as_a_list_and_the_distance(bound_handler):
    """``createEdgeFlangeInput(edges, distance)``: a *list*, and the length.

    The shipped signature takes ``std::vector<Ptr<BRepEdge>>``, so a handler that
    passed the edge alone hands Fusion a ``BRepEdge`` where a vector belongs.
    """
    design, _body, first, second = _flange_design()
    handler = bound_handler(design)

    handler.create_flange("Bracket", edge_index=1, distance=2.5)

    created = design.rootComponent.features.flangeFeatures.edge_inputs[0]
    assert created.edges == [second]
    assert created.edges != [first]
    assert created.distance.value == 2.5


def test_a_flange_sets_the_angle_as_degrees_and_the_radius_as_an_override(
    bound_handler,
):
    """``angle`` is a ``ValueInput`` in degrees; the radius is an override.

    ``EdgeFlangeInput.bendRadiusOverride`` is a *BendRadiusOverride*, not a
    settable property - measured on 2706, assigning to it raises.  So the radius
    must arrive through ``setOverride``, and the fake has no setter to hide it.
    """
    design, _body, _first, _second = _flange_design()
    handler = bound_handler(design)

    handler.create_flange(
        "Bracket", edge_index=0, distance=1.0, angle=45, bend_radius_override=0.2
    )

    created = design.rootComponent.features.flangeFeatures.edge_inputs[0]
    assert created.angle is not None
    assert created.angle.kind == "string"
    assert created.angle.value == "45 deg"
    assert created.bendRadiusOverride.value is not None
    assert created.bendRadiusOverride.value.value == 0.2


def test_a_flange_without_a_radius_leaves_the_override_unset(bound_handler):
    """No radius means no override, not an override of zero."""
    design, _body, _first, _second = _flange_design()
    handler = bound_handler(design)

    handler.create_flange("Bracket", edge_index=0, distance=1.0)

    created = design.rootComponent.features.flangeFeatures.edge_inputs[0]
    assert created.bendRadiusOverride.value is None


# ── create_bend ────────────────────────────────────────────────────────


def test_a_bend_folds_about_the_face_it_was_given_not_the_first(bound_handler):
    """``createInput(stationaryFace)``: the named face, not the leading bend wall."""
    design, _body, faces = _sheet_metal_design()
    handler = bound_handler(design)

    handler.create_bend("Bracket", stationary_face_index=2, bend_line_sketch="Sketch1")

    created = design.rootComponent.features.foldFeatures.inputs[0]
    assert created.stationaryFace is faces[2]
    assert created.stationaryFace is not faces[0]


def test_a_bend_adds_one_bend_line_with_its_angle_and_position(bound_handler):
    """One ``bendLines.add(line, angle, position, relief)``, as the header spells it."""
    design, _body, _faces = _sheet_metal_design()
    handler = bound_handler(design)

    handler.create_bend(
        "Bracket",
        stationary_face_index=1,
        bend_line_sketch="Sketch1",
        angle=30,
        line_position="start",
        allow_bend_relief=False,
    )

    created = design.rootComponent.features.foldFeatures.inputs[0]
    definitions = created.bendLines.added
    assert len(definitions) == 1
    assert definitions[0].bendAngle.value == "30 deg"
    assert definitions[0].linePosition == "Start"
    assert definitions[0].allowBendRelief is False


def test_a_bend_refuses_a_sketch_with_no_line_before_touching_fusion(
    bound_handler,
):
    """A fold needs a line to bend along, and the refusal names the sketch."""
    body = FakeBody("Bracket", faces=FakeCollection([FakeFace(planar=True)]))
    design = FakeDesign(
        bodies=[FakeBody("DecoyBody"), body],
        sketches=[FakeSketch(name="Blank")],
    )
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.create_bend(
            "Bracket", stationary_face_index=0, bend_line_sketch="Blank"
        )

    assert raised.value.error_kind == "GEOMETRY_UNSUPPORTED"
    assert str(raised.value) == "Blank has no line to bend along"
    assert raised.value.hints == ("Bend along a sketch line that crosses the face.",)
    assert design.rootComponent.features.foldFeatures.inputs == []


def test_a_bend_defaults_to_the_mid_line_and_allows_relief(bound_handler):
    """The defaults are Fusion's centre position and relief on, and they are sent."""
    design, _body, _faces = _sheet_metal_design()
    handler = bound_handler(design)

    handler.create_bend("Bracket", stationary_face_index=1, bend_line_sketch="Sketch1")

    definition = design.rootComponent.features.foldFeatures.inputs[0].bendLines.added[0]
    assert definition.linePosition == "Center"
    assert definition.allowBendRelief is True


# ── create_base_flange ─────────────────────────────────────────────────


def _base_flange_design() -> tuple[FakeDesign, FakeSketch]:
    """Two sketches; the first is a decoy with its own profiles, not read.

    The chosen sketch's profile count is 2 so an index of 2 is out of range and
    the handler's range refusal is a real one, and the profile proxy's sketch is
    what tells the item apart from the decoy's.  The component starts with no
    active rule: the fake flange's ``add`` assigns Fusion's default, as Fusion does.
    """
    decoy = FakeSketch(name="Decoy", profile_count=4)
    profile_sketch = FakeSketch(name="Profile", profile_count=2)
    design = FakeDesign(features=0, sketches=[decoy, profile_sketch])
    return design, profile_sketch


def _base_input_count(design: FakeDesign) -> int:
    """How many base-flange inputs the handler handed Fusion."""
    return len(design.rootComponent.features.flangeFeatures.base_inputs)


def test_a_base_flange_offers_the_named_profile_as_a_list(bound_handler):
    """``createBaseFlangeInput(profiles)``: a *list*, as the binding's vector.

    The profile is read from the sketch named, at the index asked for, not the
    first sketch or the first profile.
    """
    design, sketch = _base_flange_design()
    handler = bound_handler(design)

    handler.create_base_flange("Profile", profile_index=1)

    created = design.rootComponent.features.flangeFeatures.base_inputs[0]
    assert sketch.profiles.requested == [1]
    assert len(created.profiles) == 1
    assert created.profiles[0].sketch is sketch


def test_a_base_flange_reports_the_feature_body_rule_and_sketch(bound_handler):
    """The reply names the body Fusion made so the next call can reference it."""
    design, _sketch = _base_flange_design()
    assert design.rootComponent.activeSheetMetalRule is None

    out = bound_handler(design).create_base_flange("Profile")

    assert out == {
        "feature_name": "BaseFlange1",
        "body": "Body1",
        "is_sheet_metal": True,
        "sheet_metal_rule": "Steel",
        "sketch": "Profile",
    }


def test_a_base_flange_reports_the_active_rule_it_reads(bound_handler):
    """A preset rule is reported, not a hardcoded name."""
    design, _sketch = _base_flange_design()
    design.rootComponent.activeSheetMetalRule = FakeSheetMetalRule("Aluminum")

    out = bound_handler(design).create_base_flange("Profile")

    assert out["sheet_metal_rule"] == "Aluminum"


def test_a_base_flange_uses_the_most_recent_sketch_when_not_named(bound_handler):
    """A falsy ``sketch_name`` means the last sketch, matching ``extrude``."""
    design = FakeDesign(
        features=0,
        sketches=[FakeSketch(name="First"), FakeSketch(name="Second")],
    )

    out = bound_handler(design).create_base_flange()

    assert out["sketch"] == "Second"
    assert _base_input_count(design) == 1


def test_a_base_flange_refuses_a_sketch_with_no_closed_profile(bound_handler):
    """An open sketch has no profile to flange, and Fusion is never asked."""
    design = FakeDesign(
        features=0,
        sketches=[FakeSketch(name="Open", profile_count=0)],
    )
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.create_base_flange("Open")

    assert raised.value.error_kind == "PROFILE_NOT_CLOSED"
    assert str(raised.value) == "Sketch 'Open' has no closed profile to flange"
    assert raised.value.hints == (
        "Draw a closed loop in the sketch first, for example draw_rectangle.",
        "get_scene_info reports each sketch's profile_count.",
    )
    assert _base_input_count(design) == 0


def test_a_base_flange_refuses_a_profile_index_out_of_range(bound_handler):
    """A profile index past the count names the sketch's range before Fusion."""
    design, _sketch = _base_flange_design()
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.create_base_flange("Profile", profile_index=2)

    assert raised.value.error_kind == "INVALID_INPUT"
    assert str(raised.value) == (
        "Profile index 2 is out of range for sketch 'Profile' (2 profiles)"
    )
    assert raised.value.hints == (
        "Profile indices are 0-based; get_scene_info reports each sketch's "
        "profile_count.",
    )
    assert _base_input_count(design) == 0


def test_a_base_flange_refusal_says_one_profile_for_a_single_profile(bound_handler):
    """The range message pluralises: one profile is not '1 profiles'."""
    design = FakeDesign(
        features=0,
        sketches=[FakeSketch(name="One", profile_count=1)],
    )
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.create_base_flange("One", profile_index=1)

    assert raised.value.error_kind == "INVALID_INPUT"
    assert str(raised.value) == (
        "Profile index 1 is out of range for sketch 'One' (1 profile)"
    )
    assert _base_input_count(design) == 0


def test_a_base_flange_with_no_body_in_the_feature_reports_no_body(bound_handler):
    """A feature with no bodies (not something Fusion measured doing) is safe."""
    design, _sketch = _base_flange_design()
    flanges = design.rootComponent.features.flangeFeatures
    flanges.add = lambda inp: FakeFeature("BaseFlange1")

    out = bound_handler(design).create_base_flange("Profile")

    assert out == {
        "feature_name": "BaseFlange1",
        "body": None,
        "is_sheet_metal": False,
        "sheet_metal_rule": None,
        "sketch": "Profile",
    }
