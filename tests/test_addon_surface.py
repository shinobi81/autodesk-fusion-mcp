"""The surface family, and ``project_geometry``: the calls that did not reach Fusion as
written, and the one that built the wrong solid.

Two separate defects, one shape.  ``ruled_surface`` passed a raw edge and two
arguments to ``RuledSurfaceFeatures.createInput``, whose shipped signature is::

    createInput(profile, distance, angle, ruledSurfaceType)

with a **Profile** first — ``TypeError: Wrong number or type of arguments`` on
every call, so the tool had never created a surface.  ``project_geometry`` called
``Sketch.project``, which the SDK marks retired precisely because it cannot
express linkage, so its ``is_linked`` argument was dropped.

The fakes below declare Fusion's arity and input types, and refuse anything else
the way Fusion does, which is what makes these tests fail on the old code instead
of passing for the wrong reason.

``trim_surface`` is here for three more.  ``TrimFeatures.createInput`` computes cells
for every sheet the tool crosses, not only the body named, so the handler selected
other bodies' cells for removal and a two-sheet call deleted the sheet nobody named
(#225).  The input's ``bRepCells`` is invalidated by ``add``, so a count read afterwards
printed 1 for a two-cell trim.  And three Fusion refusals - a tool that crosses nothing,
misses the named body, or leaves it in one cell - reached the caller untyped.

``thicken_surface`` is here for two other shapes of defect.  The argument names were
right but the values were crossed, so ``direction`` never reached ``isSymmetric``.
``ThickenFeatures.createInput`` ships
``(inputFaces, thickness, isSymmetric, operation, isChainSelection=True)``, and
``ThickenFeatureInput`` has no direction member - ``thickenType`` chooses a ``Sharp``
or ``Rounded`` wall - so the tool's ``positive`` and ``negative`` are the same
one-sided thicken, which the tests pin rather than paper over.  Then the values were
right and the geometry was not: ``isSymmetric`` builds four times the thickness it
is handed, which the handler compensates for, and which the test that pins the
quarter measures and names.
"""

from __future__ import annotations

import pytest

from addon.server import hints as addon_hints
from tests.fakes.bodies import FakeBody, FakeFace, body_with_edges
from tests.fakes.collection import FakeCollection
from tests.fakes.design import FakeComponent, FakeDesign, FakeOccurrence
from tests.fakes.features import FakeBRepCell
from tests.fakes.runtime import PARAMETRIC
from tests.fakes.sketch import FakeSketch


def _design_with_a_sketch() -> tuple[FakeDesign, FakeSketch]:
    sketch = FakeSketch(name="Sketch1")
    body = body_with_edges(
        "Body1",
        [
            ((0.0, 0.0, 0.0), (0.0, 10.0, 0.0)),
            ((0.0, 10.0, 0.0), (10.0, 10.0, 0.0)),
        ],
    )
    return FakeDesign(bodies=[body], sketches=[sketch], design_type=PARAMETRIC), sketch


def test_a_ruled_surface_is_built_from_a_profile_and_carries_its_rule(
    bound_handler,
):
    design, _ = _design_with_a_sketch()
    handler = bound_handler(design)

    out = handler.ruled_surface(
        "Body1", edge_index=0, distance=2.5, rule_type="tangent"
    )

    created = design.rootComponent.features.ruledSurfaceFeatures.inputs[0]
    assert created.ruleType == "TangentRuledSurfaceType"
    assert created.distance.value == 2.5
    assert created.profile.chainEdges is True
    assert out["feature_name"] == "Ruled Surface1"


def test_the_default_rule_is_normal_not_the_query_default(bound_handler):
    design, _ = _design_with_a_sketch()
    handler = bound_handler(design)

    handler.ruled_surface("Body1", edge_index=1)

    created = design.rootComponent.features.ruledSurfaceFeatures.inputs[0]
    assert created.ruleType == "NormalRuledSurfaceType"
    assert created.distance.value == 1.0


def test_projection_is_unlinked_when_the_caller_asks(bound_handler):
    design, sketch = _design_with_a_sketch()
    handler = bound_handler(design)

    handler.project_geometry("Body1", is_linked=False, sketch_name="Sketch1")

    assert sketch.projected, "nothing was projected at all"
    assert [is_linked for _, is_linked in sketch.projected] == [False, False]


def test_projection_is_linked_by_default(bound_handler):
    design, sketch = _design_with_a_sketch()
    handler = bound_handler(design)

    out = handler.project_geometry("Body1")

    assert [is_linked for _, is_linked in sketch.projected] == [True, True]
    assert out["projected_curves"] == 2


def test_a_patch_of_a_sketch_profile_hands_that_profile_to_the_feature(bound_handler):
    """The requested sketch's profile at the requested index is the boundary.

    The decoy sketch is listed first, and the chosen sketch holds two profiles, so
    a lookup that took the first of either would hand over a different boundary.
    """
    decoy = FakeSketch(name="Decoy")
    boundary = FakeSketch(name="Boundary", profile_count=2)
    design = FakeDesign(bodies=[FakeBody("Body1")], sketches=[decoy, boundary])
    handler = bound_handler(design)

    out = handler.patch_surface("Boundary", profile_index=1)

    created = design.rootComponent.features.patchFeatures.inputs[0]
    assert created.boundaryCurve.sketch is boundary
    assert boundary.profiles.requested == [1]
    assert created.operation == "new_body"
    assert created.groupContinuity == "ConnectedSurfaceContinuityType"
    assert out == {"feature_name": "Patch1", "continuity": "connected"}


def test_a_patch_takes_the_continuity_the_caller_asked_for(bound_handler):
    """``continuity="tangent"`` reaches ``groupContinuity``, the shipped member.

    The handler used to write ``boundaryContinuity``, which is not a member: the
    write did nothing, the reply said ``tangent`` and Fusion patched with the
    connected default.
    """
    design, _ = _design_with_a_sketch()
    handler = bound_handler(design)

    out = handler.patch_surface("Sketch1", continuity="tangent")

    created = design.rootComponent.features.patchFeatures.inputs[0]
    assert created.groupContinuity == "TangentSurfaceContinuityType"
    assert out["continuity"] == "tangent"


def test_a_stitch_of_bodies_that_do_not_touch_still_hands_over_both(bound_handler):
    """Whether two surfaces meet is Fusion's judgement, so both are forwarded.

    The decoy body is in the root and must not join the collection, and the two
    named bodies are requested out of root order, so the reply's count cannot
    come from the collection's length by accident.
    """
    first, second, decoy = FakeBody("SurfaceA"), FakeBody("SurfaceB"), FakeBody("Decoy")
    design = FakeDesign(bodies=[first, second, decoy])
    handler = bound_handler(design)

    out = handler.stitch_surfaces(["SurfaceB", "SurfaceA"], tolerance=0.05)

    created = design.rootComponent.features.stitchFeatures.inputs[0]
    assert list(created.stitchSurfaces) == [second, first]
    assert created.tolerance.kind == "real"
    assert created.tolerance.value == 0.05
    assert created.operation == "new_body"
    assert out == {"feature_name": "Stitch1", "body_count": 2}


def _thicken_design() -> tuple[FakeDesign, FakeBody]:
    """A decoy body first; the named surface carries two faces in a known order."""
    faces = FakeCollection([FakeFace(planar=True), FakeFace(planar=False)])
    surface = FakeBody("Surface", faces=faces)
    return FakeDesign(bodies=[FakeBody("DecoyBody"), surface]), surface


def test_a_symmetric_thicken_hands_fusion_a_quarter_of_the_thickness(bound_handler):
    """``direction="symmetric"`` reaches ``isSymmetric`` with a quarter of the argument.

    Fusion builds a symmetric thicken four times the thickness it is handed - two on
    each side of the sheet, measured on 2707.1.23 on a planar patch (0.2 -> 0.80,
    0.33 -> 1.32, 0.05 -> 0.20, linear in the argument) and on a ruled cylinder sheet
    (0.2 -> 0.80 by the volume over its area) - so handing the caller's value straight
    through built four times the wall asked for.  The quarter is what makes
    ``thickness`` mean the solid's thickness, centred on the sheet; the one-sided test
    below pins that no compensation is applied there.

    The decoy body is first in the root, so a lookup that took the first body would
    thicken the wrong one.  Only four arguments are passed, so the fifth stays at the
    fake's shipped default of ``True`` - which pins the call site's arity rather than
    Fusion's default, since a fake cannot observe the latter.
    """
    design, surface = _thicken_design()
    handler = bound_handler(design)

    out = handler.thicken_surface("Surface", thickness=0.2)

    created = design.rootComponent.features.thickenFeatures.inputs[0]
    assert list(created.inputFaces) == list(surface.faces)
    assert created.isSymmetric is True
    assert created.isChainSelection is True
    assert (created.thickness.kind, created.thickness.value) == ("real", 0.05)
    assert created.operation == "new_body"
    assert out == {
        "feature_name": "Thicken1",
        "thickness": 0.2,
        "direction": "symmetric",
    }


def test_both_one_sided_directions_are_indistinguishable_at_the_api(bound_handler):
    """``positive`` and ``negative`` reach Fusion as the same one-sided thicken.

    The shipped ``ThickenFeatureInput`` has no direction or flip member, so the
    tool's three direction names describe two behaviours: symmetric or not.
    Nothing here models a direction, so a handler that wrote a property of its
    own would not be caught by this fake; what the test proves is that the two
    directions reach the five modelled members identically - and that the reply
    still says which one was asked for, since Fusion's input cannot.
    """
    design, _surface = _thicken_design()
    handler = bound_handler(design)

    out = [
        handler.thicken_surface("Surface", thickness=0.2, direction=direction)
        for direction in ("positive", "negative")
    ]

    first, second = design.rootComponent.features.thickenFeatures.inputs
    assert (first.isSymmetric, second.isSymmetric) == (False, False)
    assert (first.isChainSelection, second.isChainSelection) == (True, True)
    assert first.thickness.value == second.thickness.value == 0.2
    assert [reply["direction"] for reply in out] == ["positive", "negative"]


def test_an_unknown_direction_is_refused_before_fusion_is_called(bound_handler):
    """A direction the handler cannot read is refused, not built on one side.

    ``symmetric = direction == "symmetric"`` makes every unknown value mean one-sided,
    so a raw HTTP caller - which is not the schema, and so never met the enum - got a
    quiet solid half the size of the one it asked for, and an ``ok: true`` reply.  The
    rule classifies it, which is what the caller branches on.
    """
    design, _surface = _thicken_design()
    handler = bound_handler(design)

    for direction in ("both", "Symmetric", ""):
        with pytest.raises(addon_hints.Refusal) as caught:
            handler.thicken_surface("Surface", thickness=0.2, direction=direction)
        assert caught.value.error_kind == "INVALID_INPUT"
        assert "symmetric" in str(caught.value)

    assert design.rootComponent.features.thickenFeatures.inputs == []


def test_the_direction_refusal_carries_the_hints_the_rule_adds(bound_handler):
    """The rule in ``hints.py`` must be reached, not merely present.

    The two walks in ``test_addon_refusals`` judge kinds and never hints - an assertion
    there could not fail, as that module's own note says - and the parity test compares
    kind and message, so a deleted rule leaves all of them green while the caller loses
    the advice the table exists to give.  This is the place that reads it.
    """
    design, _surface = _thicken_design()
    handler = bound_handler(design)

    with pytest.raises(RuntimeError) as raised:
        handler.thicken_surface("Surface", thickness=0.2, direction="both")

    kind, hints = addon_hints.classify(str(raised.value))
    assert kind == "INVALID_INPUT"
    assert any("positive, negative or symmetric" in hint for hint in hints), hints


def test_an_unknown_rule_type_is_refused_as_invalid_input(bound_handler):
    """The refusal must classify, not fall through to UNKNOWN.

    The handler names both accepted values; without a rule in ``hints.py`` (both
    mirrors) the message matched nothing and the caller got a traceback and no
    advice, which is the failure mode every rule in that table exists to stop.
    """
    from addon.server.hints import classify

    design, _sketch = _design_with_a_sketch()
    handler = bound_handler(design)

    with pytest.raises(RuntimeError) as raised:
        handler.ruled_surface("Body1", edge_index=0, rule_type="Tangent")

    kind, hints = classify(str(raised.value))
    assert kind == "INVALID_INPUT"
    assert any("normal or tangent" in hint for hint in hints), hints


# ── trim_surface ───────────────────────────────────────────────────────


def _cells_of(design) -> list:
    """The cells the last trim input carries, with the input proven to exist.

    The pre-add list: ``bRepCells.count`` reports the stale 1 once ``add`` has
    invalidated the collection (measured on 2707.1.23, for a 2-cell and a 4-cell
    trim alike), so the count a reply must not read is not what tells a test which
    cells the call saw.
    """
    created = design.rootComponent.features.trimFeatures.last_input
    assert created is not None
    return created.bRepCells.cells


def _trim_design(cells):
    """A target surface, a patch tool, and the cells Fusion computed for it."""
    tool = FakeBody("Cutter")
    surf = FakeBody("Surf1")
    design = FakeDesign(bodies=[FakeBody("DecoyBody"), surf, tool])
    design.rootComponent.features.trimFeatures.cell_bodies = [
        FakeBRepCell(cell, owner=surf) for cell in cells
    ]
    return design, tool, surf


def _two_body_trim(other_first: bool = False):
    """A tool crossing two sheets, with each cell owned by the sheet it came from.

    What ``TrimFeatures.createInput`` reports for a tool that crosses two bodies:
    measured on 2707.1.23, four cells, ``sourceTools`` naming the tool and the body,
    and the cells of each body contiguous.
    """
    tool = FakeBody("Cutter")
    surf = FakeBody("Surf1")
    other = FakeBody("Other")
    design = FakeDesign(bodies=[FakeBody("DecoyBody"), surf, other, tool])
    mine = [FakeBRepCell(FakeBody(f"Cell{i}"), owner=surf) for i in range(2)]
    theirs = [FakeBRepCell(FakeBody(f"OtherCell{i}"), owner=other) for i in range(2)]
    cells = theirs + mine if other_first else mine + theirs
    design.rootComponent.features.trimFeatures.cell_bodies = cells
    return design, tool, mine, theirs


def test_a_trim_removes_every_cell_it_was_not_asked_to_keep(bound_handler):
    """``isSelected`` means *remove* for a trim, so the kept cells are unselected.

    Measured on 2706: both cells of a patch report ``centerOfMass`` as
    ``(0, 0, 0)``, so a side cannot be computed - the caller names the cells and
    every other one is selected for removal (``Features/BRepCell.h:40-45``).
    """
    design, _tool, _surf = _trim_design([FakeBody("Cell0"), FakeBody("Cell1")])
    handler = bound_handler(design)

    handler.trim_surface("Surf1", keep_cells=[0], tool_name="Cutter")

    cells = _cells_of(design)
    assert cells[0].isSelected is False
    assert cells[1].isSelected is True


def test_a_trim_keeping_the_other_cell_moves_the_selection(bound_handler):
    """The mirror image: same two cells, the opposite selection."""
    design, _tool, _surf = _trim_design([FakeBody("Cell0"), FakeBody("Cell1")])
    handler = bound_handler(design)

    handler.trim_surface("Surf1", keep_cells=[1], tool_name="Cutter")

    cells = _cells_of(design)
    assert cells[0].isSelected is True
    assert cells[1].isSelected is False


def test_a_trim_refuses_a_negative_cell_index(bound_handler):
    """A negative index names no cell, and the rule judges it before Fusion is asked.

    Judged from the parameters alone so mock mode answers the same sentence; the
    schema's minimum is not the direct wire, which is where one arrives from.
    """
    design, _tool, _surf = _trim_design([FakeBody("Cell0"), FakeBody("Cell1")])
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.trim_surface("Surf1", keep_cells=[-1], tool_name="Cutter")

    assert raised.value.error_kind == "INVALID_INPUT"
    assert str(raised.value) == (
        "keep_cells counts from 0, so a cell index is 0 or more"
    )
    assert raised.value.hints == (
        "Cell 0 is the first; the reply's cells is the last plus one.",
    )
    assert design.rootComponent.features.trimFeatures.inputs == []


def test_a_trim_refuses_a_cell_whose_body_fusion_did_not_name(bound_handler):
    """No measured call reaches this, so it refuses rather than skipping the cell.

    A skipped cell could be one the caller asked to remove, and the reply would still
    print a count that reads as if the whole body had been accounted for.
    """
    design, _tool, _surf = _trim_design([FakeBody("Cell0"), FakeBody("Cell1")])
    design.rootComponent.features.trimFeatures.cell_bodies[0].sourceTools = []
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.trim_surface("Surf1", keep_cells=[0], tool_name="Cutter")

    assert raised.value.error_kind == "GEOMETRY_UNSUPPORTED"
    assert str(raised.value) == "Fusion did not say which body cell 0 of 2 came from"
    assert raised.value.hints == (
        "Pass a tool that crosses the sheet away from its edge.",
    )
    created = design.rootComponent.features.trimFeatures.last_input
    assert created is not None
    assert created.cancelled is True


def test_a_trim_refuses_a_solid_target(bound_handler):
    """A solid target fails Fusion's partial compute with the crossing error.

    Measured on 2707.1.23: ``create_box`` then ``trim_surface`` on it raised ``2 :
    InternalValidationError : this->executeStep(…)`` - the same sentence a tool that
    crosses nothing gives - so the target has to be judged before Fusion is asked.
    """
    design, _tool, surf = _trim_design([FakeBody("Cell0"), FakeBody("Cell1")])
    surf.isSolid = True
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.trim_surface("Surf1", keep_cells=[0], tool_name="Cutter")

    assert raised.value.error_kind == "INVALID_INPUT"
    assert str(raised.value) == (
        "trim_surface takes a surface target - 'Surf1' is a solid body"
    )
    assert raised.value.hints == ("Pass body_name naming a surface body.",)
    assert design.rootComponent.features.trimFeatures.inputs == []


def test_a_trim_refuses_a_cell_index_past_the_end_before_fusion_adds(
    bound_handler,
):
    """An out-of-range index is refused by us, and the transaction is cancelled.

    ``INVALID_INPUT``, not ``GEOMETRY_UNSUPPORTED``: the arguments are the mistake,
    and an out-of-range index already answers that way at eleven other sites.
    """
    design, _tool, _surf = _trim_design([FakeBody("Cell0"), FakeBody("Cell1")])
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.trim_surface("Surf1", keep_cells=[2], tool_name="Cutter")

    assert raised.value.error_kind == "INVALID_INPUT"
    assert str(raised.value) == (
        "keep_cells [2] is out of range - this trim produced 2 cell(s) of 'Surf1', "
        "indexed from 0"
    )
    assert raised.value.hints == (
        "keep_cells counts from 0; 'Surf1' was split into 2 cells.",
    )
    created = design.rootComponent.features.trimFeatures.last_input
    assert created is not None
    assert created.cancelled is True
    assert design.rootComponent.features.trimFeatures.created == []


def test_a_trim_cancels_the_transaction_when_it_cannot_remove_a_cell(bound_handler):
    """One cell of the target means the tool touches the sheet without crossing it.

    Correctness first, and the transaction second: ``createInput`` opens a trim
    transaction that ``add`` closes, and the header says leaving it open leaves
    Fusion in a bad state and can crash it.  Fusion's own answer to this call was
    untyped - ``3 : No cells are selected.`` - and the caller got a generic hint.
    """
    design, _tool, _surf = _trim_design([FakeBody("Cell0")])
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.trim_surface("Surf1", keep_cells=[0], tool_name="Cutter")

    assert raised.value.error_kind == "GEOMETRY_UNSUPPORTED"
    assert "one cell" in str(raised.value)
    created = design.rootComponent.features.trimFeatures.last_input
    assert created is not None
    assert created.cancelled is True
    assert design.rootComponent.features.trimFeatures.created == []


def test_a_trim_takes_either_a_body_or_a_plane_and_refuses_both(bound_handler):
    """Two tools, or none, is a refusal before Fusion is asked for anything."""
    design, _tool, _surf = _trim_design([])
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.trim_surface(
            "Surf1", keep_cells=[0], tool_name="Cutter", tool_plane="xy"
        )

    assert raised.value.error_kind == "INVALID_INPUT"
    assert str(raised.value) == (
        "trim_surface needs exactly one of tool_name (a body) or tool_plane "
        "(xy, xz or yz)"
    )
    assert raised.value.hints == (
        "Pass tool_name (a body), or tool_plane (xy, xz or yz), but not both.",
    )
    assert design.rootComponent.features.trimFeatures.inputs == []


def test_a_trim_refuses_a_cell_name_that_is_not_an_index(bound_handler):
    """A cell is named by its index; a word is refused before the input exists."""
    design, _tool, _surf = _trim_design([FakeBody("Cell0")])
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.trim_surface("Surf1", keep_cells=["left"], tool_name="Cutter")

    assert raised.value.error_kind == "INVALID_INPUT"
    assert str(raised.value) == "keep_cells takes cell indices, not 'left'"
    assert raised.value.hints == ("Pass whole-number cell indices, counted from 0.",)
    assert design.rootComponent.features.trimFeatures.inputs == []


def test_a_trim_reads_the_cells_of_a_plane_tool_too(bound_handler):
    """A construction plane is a valid tool, and the cells come back the same."""
    design, _tool, _surf = _trim_design([FakeBody("Cell0"), FakeBody("Cell1")])
    handler = bound_handler(design)

    handler.trim_surface("Surf1", keep_cells=[0], tool_plane="xy")

    created = design.rootComponent.features.trimFeatures.last_input
    assert created is not None
    assert created.trimTool is design.rootComponent.xYConstructionPlane


def test_a_body_tool_is_not_mistaken_for_the_body_it_trims(bound_handler):
    """A body tool leads every cell's ``sourceTools``, and it is a ``BRepBody`` too.

    Measured on 2707.1.23: ``[the tool body, the target body]``, both B-Rep bodies.
    Reading the first of them reported "the trim tool does not cross 'Surf1'" for a
    trim that crosses the sheet twice, which is how this was found live.
    """
    design, _tool, _surf = _trim_design([FakeBody("Cell0"), FakeBody("Cell1")])
    handler = bound_handler(design)

    out = handler.trim_surface("Surf1", keep_cells=[0], tool_name="Cutter")

    assert out["cells"] == 2
    cells = _cells_of(design)
    assert cells[0].isSelected is False
    assert cells[1].isSelected is True


def test_a_trim_leaves_a_body_the_tool_also_crosses_untouched(bound_handler):
    """``body_name`` names the target; the input lists every body the tool crosses.

    Measured on 2707.1.23: two sheets at z 5 and z 5.5 crossed by the yz plane give
    four cells, and the handler selected every cell not in ``keep_cells`` across that
    whole collection - ``keep_cells: [0]`` removed half of the named sheet and *all*
    of a body the caller never named.  Only the target's cells may be selected.
    """
    design, _tool, mine, theirs = _two_body_trim()
    handler = bound_handler(design)

    out = handler.trim_surface("Surf1", keep_cells=[0], tool_name="Cutter")

    assert mine[0].isSelected is False
    assert mine[1].isSelected is True
    assert [cell.isSelected for cell in theirs] == [False, False]
    assert out["cells"] == 2


def test_keep_cells_indexes_the_named_bodys_cells_not_the_inputs(bound_handler):
    """The indices count from the body named, whatever order Fusion lists the cells.

    Two cells of another body come first in the collection here, the way a tool that
    crosses one sheet before the other lists them.
    """
    design, _tool, mine, theirs = _two_body_trim(other_first=True)
    handler = bound_handler(design)

    handler.trim_surface("Surf1", keep_cells=[0], tool_name="Cutter")

    assert [cell.isSelected for cell in theirs] == [False, False]
    assert mine[0].isSelected is False
    assert mine[1].isSelected is True


def test_the_reply_counts_the_cells_the_input_had_before_the_add(bound_handler):
    """Fusion invalidates the input's cells on ``add``; the reply must not read them.

    Measured on 2707.1.23: a 2-cell input answered ``cells: 1`` after the add, and
    #218's probe recorded that 1 for a two-cell trim - while the out-of-range check
    had counted two before.  One reply carried both numbers.
    """
    design, _tool, _surf = _trim_design([FakeBody("Cell0"), FakeBody("Cell1")])
    handler = bound_handler(design)

    out = handler.trim_surface("Surf1", keep_cells=[1], tool_name="Cutter")

    assert out["cells"] == 2
    assert out["kept_cells"] == [1]


def test_a_trim_refuses_when_the_tool_crosses_no_surface_body(bound_handler):
    """A plane that misses the sheet cannot trim with it, and Fusion's answer is raw.

    Measured on 2707.1.23: ``bRepCells.count`` raises ``2 :
    InternalValidationError : this->executeStep(editingFeature_.target(), false)``,
    which reached the caller as ``FUSION_REFUSED`` with a generic hint.  The geometry
    is the problem, so the kind is ``GEOMETRY_UNSUPPORTED`` and the hint names the fix.
    """
    design, _tool, _surf = _trim_design([FakeBody("Cell0"), FakeBody("Cell1")])
    design.rootComponent.features.trimFeatures.count_error = (
        "2 : InternalValidationError : this->executeStep("
        "editingFeature_.target(), false)"
    )
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.trim_surface("Surf1", keep_cells=[0], tool_plane="xy")

    assert raised.value.error_kind == "GEOMETRY_UNSUPPORTED"
    assert str(raised.value) == (
        "Fusion could not compute this trim's cells: 2 : InternalValidationError : "
        "this->executeStep(editingFeature_.target(), false)"
    )
    assert "crosses 'Surf1'" in raised.value.hints[0]
    created = design.rootComponent.features.trimFeatures.last_input
    assert created is not None
    assert created.cancelled is True


def test_a_trim_refuses_when_the_tool_misses_the_named_body(bound_handler):
    """Cells exist, none the named body's: name the bodies the tool did cross."""
    design, _tool, _mine, _theirs = _two_body_trim()
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.trim_surface("DecoyBody", keep_cells=[0], tool_name="Cutter")

    assert raised.value.error_kind == "GEOMETRY_UNSUPPORTED"
    assert "DecoyBody" in str(raised.value)
    assert any("Other" in hint for hint in raised.value.hints), raised.value.hints
    created = design.rootComponent.features.trimFeatures.last_input
    assert created is not None
    assert created.cancelled is True


def test_a_trim_refuses_keep_cells_that_keeps_every_cell(bound_handler):
    """Keeping every cell removes nothing; Fusion answers ``No cells are selected``."""
    design, _tool, _surf = _trim_design([FakeBody("Cell0"), FakeBody("Cell1")])
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.trim_surface("Surf1", keep_cells=[0, 1], tool_name="Cutter")

    assert raised.value.error_kind == "INVALID_INPUT"
    assert "keeps every cell" in str(raised.value)
    created = design.rootComponent.features.trimFeatures.last_input
    assert created is not None
    assert created.cancelled is True
    assert design.rootComponent.features.trimFeatures.created == []


def test_a_trim_refuses_a_solid_tool(bound_handler):
    """Fusion refuses a solid tool with ``!body->isSolid_raw()``; say so in one."""
    design, tool, _surf = _trim_design([FakeBody("Cell0"), FakeBody("Cell1")])
    tool.isSolid = True
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.trim_surface("Surf1", keep_cells=[0], tool_name="Cutter")

    assert raised.value.error_kind == "INVALID_INPUT"
    assert "solid" in str(raised.value)
    assert design.rootComponent.features.trimFeatures.inputs == []


def test_a_trim_refuses_the_same_body_as_target_and_tool(bound_handler):
    """``body_name == tool_name`` is judged from the two names, before Fusion.

    The rule answers it, so mock mode refuses it too; the handler keeps an
    ``entityToken`` comparison for one body under two spellings, which the names
    cannot catch.
    """
    design, _tool, _surf = _trim_design([FakeBody("Cell0"), FakeBody("Cell1")])
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.trim_surface("Surf1", keep_cells=[0], tool_name="Surf1")

    assert raised.value.error_kind == "INVALID_INPUT"
    assert str(raised.value) == "trim_surface cannot trim a body with itself"
    assert raised.value.hints == ("Pass a plane or a different body.",)
    assert design.rootComponent.features.trimFeatures.inputs == []


def test_a_failing_cancel_does_not_replace_the_refusal(bound_handler):
    """The refusal is the answer; a cancel that raises must not become the reply."""
    design, _tool, _surf = _trim_design([FakeBody("Cell0"), FakeBody("Cell1")])
    features = design.rootComponent.features.trimFeatures
    features.count_error = "2 : InternalValidationError : this->executeStep(...)"
    features.cancel_error = "3 : the cancel failed too"
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.trim_surface("Surf1", keep_cells=[0], tool_name="Cutter")

    assert raised.value.error_kind == "GEOMETRY_UNSUPPORTED"
    assert "could not compute this trim's cells" in str(raised.value)


def test_two_trims_on_one_fixture_do_not_list_the_tool_twice(bound_handler):
    """The fixture's dedupe, not Fusion's: the same cell objects serve every input.

    ``FakeTrimFeatures.createInput`` reuses the fixture's ``FakeBRepCell`` objects, so
    without the fake's guard the tool would be prepended once per call.  Nothing here
    claims what Fusion lists on a second trim - that was not measured.
    """
    design, _tool, _surf = _trim_design([FakeBody("Cell0"), FakeBody("Cell1")])
    handler = bound_handler(design)

    handler.trim_surface("Surf1", keep_cells=[0], tool_name="Cutter")
    handler.trim_surface("Surf1", keep_cells=[1], tool_name="Cutter")

    for cell in _cells_of(design):
        assert [source.name for source in cell.sourceTools] == ["Cutter", "Surf1"]


def test_the_reply_sorts_and_deduplicates_kept_cells(bound_handler):
    """The reply is ``sorted(kept)`` over a set, as mock's is."""
    design, _tool, _surf = _trim_design(
        [FakeBody("Cell0"), FakeBody("Cell1"), FakeBody("Cell2")]
    )
    handler = bound_handler(design)

    out = handler.trim_surface("Surf1", keep_cells=[2, 0, 2], tool_name="Cutter")

    assert out["kept_cells"] == [0, 2]
    assert out["cells"] == 3


def test_two_spellings_of_one_body_are_the_same_trim_target(bound_handler):
    """``Comp1/Surf1`` and ``Surf1`` resolve to one body; the backstop sees it.

    The rule compares the two names and cannot, so this is the path the ``entityToken``
    comparison exists for.  Live on 2707.1.23, ``Component1/Body1`` against ``Body1``
    answered the same sentence.
    """
    surf = FakeBody("Surf1")
    design = FakeDesign(bodies=[FakeBody("DecoyBody"), FakeBody("Cutter")])
    design.rootComponent.occurrences.add(
        FakeOccurrence(FakeComponent("Comp1", bodies=[surf]))
    )
    design.rootComponent.features.trimFeatures.cell_bodies = [
        FakeBRepCell(FakeBody("Cell0"), owner=surf)
    ]
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.trim_surface("Comp1/Surf1", keep_cells=[0], tool_name="Surf1")

    assert raised.value.error_kind == "INVALID_INPUT"
    assert str(raised.value) == "trim_surface cannot trim a body with itself"
    assert raised.value.hints == ("Pass a plane or a different body.",)
    assert design.rootComponent.features.trimFeatures.inputs == []


def test_a_trim_refuses_an_empty_keep_list(bound_handler):
    """Removing every cell cannot build a feature, so the parameters refuse first."""
    design, _tool, _surf = _trim_design([FakeBody("Cell0"), FakeBody("Cell1")])
    handler = bound_handler(design)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.trim_surface("Surf1", keep_cells=[], tool_name="Cutter")

    assert raised.value.error_kind == "INVALID_INPUT"
    assert str(raised.value) == "keep_cells must name at least one cell to keep"
    assert design.rootComponent.features.trimFeatures.inputs == []
