"""``move_component``: one persistent Move feature over a component's bodies.

Measured on Fusion 2707.1.23: ``Occurrence.transform2`` and
``Component.transformOccurrences`` are reset to identity by every design recompute,
and ``MoveFeatures`` refuses an ``Occurrence`` as an input entity; a
``MoveFeatures`` feature over the occurrence's BRep bodies persists across
``computeAll`` and the timeline records it.  So the handler moves geometry, not the
occurrence transform, and these tests pin that: one Move feature, the bodies of the
occurrence and its nested occurrences in one collection, and a Matrix3D carrying
rotation then translation.
"""

from __future__ import annotations

import math
from typing import cast

import pytest

from addon.server import hints as addon_hints
from tests.fakes.bodies import FakeBody, FakeBoundingBox
from tests.fakes.design import FakeComponent, FakeDesign, FakeOccurrence
from tests.fakes.runtime import FakeMatrix3D


def _box(name: str, lo=(0.0, 0.0, 0.0), hi=(1.0, 2.0, 0.5)) -> FakeBody:
    return FakeBody(name, bounding_box=FakeBoundingBox(lo, hi))


def _place(
    design: FakeDesign,
    name: str,
    bodies=(),
    label: str | None = None,
) -> FakeOccurrence:
    component = FakeComponent(name, bodies=list(bodies))
    occurrence = FakeOccurrence(component)
    if label is not None:
        occurrence.fullPathName = label
    return cast(FakeOccurrence, design.rootComponent.occurrences.add(occurrence))


class TestMoveComponent:
    def test_translates_the_component_through_one_move_feature(self, bound_handler):
        design = FakeDesign(features=0)
        _place(design, "A", [_box("Box")], label="A:1")
        root = design.rootComponent

        result = bound_handler(design).move_component("A:1", x=5.0, y=0.5, z=-1.0)

        inp = root.features.moveFeatures.added[0]
        assert [body.name for body in inp.inputEntities] == ["Box"]
        assert isinstance(inp.transform, FakeMatrix3D)
        assert inp.transform.translation is not None
        assert inp.transform.translation.coords() == (5.0, 0.5, -1.0)
        # A zero angle never calls setToRotation: identity rotation by construction.
        assert inp.transform.rotation_angle is None
        assert result == {
            "feature_name": "Move1",
            "component": "A",
            "occurrence": "A:1",
            "bodies": ["Box"],
            "body_count": 1,
            "translation": [5.0, 0.5, -1.0],
            "rotation_axis": "z",
            "rotation_angle": 0.0,
            "bounding_box": {
                "min": [0.0, 0.0, 0.0],
                "max": [1.0, 2.0, 0.5],
                "size": [1.0, 2.0, 0.5],
            },
        }

    def test_rotates_in_radians_about_the_named_world_axis_through_the_origin(
        self, bound_handler
    ):
        design = FakeDesign(features=0)
        _place(design, "A", [_box("Box")], label="A:1")
        root = design.rootComponent

        result = bound_handler(design).move_component(
            "A", x=1.0, rotation_axis="x", rotation_angle=90.0
        )

        matrix = root.features.moveFeatures.added[0].transform
        assert isinstance(matrix, FakeMatrix3D)
        assert matrix.rotation_angle == pytest.approx(math.pi / 2)
        assert matrix.rotation_axis is not None
        assert matrix.rotation_axis.coords() == (1.0, 0.0, 0.0)
        assert matrix.rotation_origin is not None
        assert matrix.rotation_origin.coords() == (0.0, 0.0, 0.0)
        assert matrix.translation is not None
        assert matrix.translation.coords() == (1.0, 0.0, 0.0)
        assert result["rotation_axis"] == "x"
        assert result["rotation_angle"] == 90.0

    def test_moves_the_bodies_of_nested_occurrences_too(self, bound_handler):
        design = FakeDesign(features=0)
        parent = _place(design, "A", [_box("PA")], label="A:1")
        child_component = FakeComponent("Child", bodies=[_box("CB")])
        child = FakeOccurrence(child_component)
        child.fullPathName = "A:1+Child:1"
        parent.component.occurrences.add(child)
        root = design.rootComponent

        result = bound_handler(design).move_component("A:1", x=2.0)

        inp = root.features.moveFeatures.added[0]
        assert [body.name for body in inp.inputEntities] == ["PA", "CB"]
        assert result["bodies"] == ["PA", "CB"]
        assert result["body_count"] == 2
        # The union box is over both bodies, in cm.
        assert result["bounding_box"] == {
            "min": [0.0, 0.0, 0.0],
            "max": [1.0, 2.0, 0.5],
            "size": [1.0, 2.0, 0.5],
        }

    def test_resolves_a_unique_component_name_to_its_occurrence(self, bound_handler):
        design = FakeDesign(features=0)
        _place(design, "Holder", [_box("Box")], label="Holder:1")

        result = bound_handler(design).move_component("Holder", x=1.0)

        assert result["component"] == "Holder"
        assert result["occurrence"] == "Holder:1"

    def test_a_move_feature_that_fusion_does_not_record_still_succeeds(
        self, bound_handler
    ):
        """A direct design returns no Move feature; nothing about the move changes."""
        design = FakeDesign(features=0)
        _place(design, "A", [_box("Box")], label="A:1")
        design.rootComponent.features.moveFeatures.return_none = True

        result = bound_handler(design).move_component("A:1", x=1.0)

        assert result["feature_name"] is None
        assert result["body_count"] == 1


class TestMoveComponentRefusals:
    def test_an_ambiguous_component_name_is_refused_with_every_occurrence(
        self, bound_handler
    ):
        design = FakeDesign(features=0)
        _place(design, "Bolt", [_box("B1")], label="Bolt:1")
        _place(design, "Bolt", [_box("B2")], label="Bolt:2")

        with pytest.raises(addon_hints.Refusal) as raised:
            bound_handler(design).move_component("Bolt", x=1.0)

        assert raised.value.error_kind == "INVALID_INPUT"
        assert str(raised.value) == (
            "Component 'Bolt' is placed 2 times: Bolt:1, Bolt:2 — "
            "pass the occurrence label"
        )
        assert raised.value.hints == (
            "Pass one of: Bolt:1, Bolt:2",
            "list_components reports every occurrence label.",
        )
        assert design.rootComponent.features.moveFeatures.inputs == []

    def test_an_unknown_name_is_name_not_found(self, bound_handler):
        design = FakeDesign(features=0)

        with pytest.raises(addon_hints.Refusal) as raised:
            bound_handler(design).move_component("Nope", x=1.0)

        assert raised.value.error_kind == "NAME_NOT_FOUND"
        assert str(raised.value) == "Component or occurrence 'Nope' not found"
        assert raised.value.hints == (
            "Call list_components for the component names and occurrence labels.",
        )

    def test_the_root_component_has_no_occurrence_to_move(self, bound_handler):
        design = FakeDesign(features=0)
        root_name = design.rootComponent.name

        with pytest.raises(addon_hints.Refusal) as raised:
            bound_handler(design).move_component(root_name, x=1.0)

        assert raised.value.error_kind == "INVALID_INPUT"
        assert str(raised.value) == (
            f"Cannot move the root component '{root_name}' — name an occurrence "
            "under it"
        )
        assert raised.value.hints == ("list_components lists each occurrence label.",)

    def test_an_occurrence_holding_no_bodies_is_refused(self, bound_handler):
        design = FakeDesign(features=0)
        _place(design, "Empty", [], label="Empty:1")

        with pytest.raises(addon_hints.Refusal) as raised:
            bound_handler(design).move_component("Empty:1", x=1.0)

        assert raised.value.error_kind == "INVALID_INPUT"
        assert str(raised.value) == (
            "Component occurrence 'Empty:1' holds no bodies to move"
        )
        assert raised.value.hints == (
            "Name an occurrence whose component or children hold bodies; "
            "get_scene_info lists them.",
        )
        assert design.rootComponent.features.moveFeatures.inputs == []
