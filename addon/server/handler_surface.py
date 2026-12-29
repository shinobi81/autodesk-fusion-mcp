"""Surface and sheet metal: ``patch_surface``, ``stitch_surfaces``,
``thicken_surface``, ``ruled_surface``, ``trim_surface``, ``create_base_flange``,
``create_flange``, ``create_bend``, ``flat_pattern``, ``unfold``.

The commands and the helpers only they call.  A helper a second domain needs lives
in ``handler_base``; this module imports nothing from another domain and nothing
from ``command_handler``.  Mixed into ``command_handler.CommandHandler``.
"""

from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING

from . import fusion_api as adsk
from . import hints as _hints
from . import rules as _rules

if TYPE_CHECKING:  # pragma: no cover - the mixin's contract, for type checkers only
    # This module is one of the mixins ``CommandHandler`` composes over
    # ``HandlerBase``, so ``self._root`` and friends exist at call time and not by
    # inheritance.  Naming the base under ``TYPE_CHECKING`` is what lets a checker
    # see that contract without the runtime hierarchy changing at all.
    from .handler_base import HandlerBase as _Contract
else:  # pragma: no cover - unchanged runtime hierarchy: ``object``
    _Contract = object


#: Fusion's ``objectType`` for a B-Rep body.  A trim cell's ``sourceTools`` lists the
#: tool and then the body the cell came from - measured on 2707.1.23 as
#: ``[ConstructionPlane, BRepBody]`` - which is what lets the handler tell the named
#: body's cells from the other bodies' the same tool crosses.  ``cellBody`` cannot:
#: it is a transient body whose ``name`` reads ``""``.
_BREP_BODY = "adsk::fusion::BRepBody"


def _cell_owner(cell, tool_token):
    """The B-Rep body a trim cell came from, or None when its sources name none.

    A **body** used as the trim tool is a ``BRepBody`` too and leads the list -
    measured on 2707.1.23 as ``[the tool body, the target body]`` - so the body the
    cell came from is the one whose token is not the tool's.  A plane's token never
    equals a body's, so the same test covers both kinds of tool.
    """
    for source in cell.sourceTools:
        if source.objectType != _BREP_BODY or source.entityToken == tool_token:
            continue
        return source
    return None


class SurfaceCommands(_Contract):
    def patch_surface(
        self, sketch_name: str, profile_index: int = 0, continuity: str = "connected"
    ):
        root = self._root()
        sketch = self._sketch_by_name(sketch_name)

        if sketch.profiles.count == 0:
            raise RuntimeError("No profiles in sketch")
        profile = sketch.profiles.item(profile_index)

        patches = root.features.patchFeatures
        inp = patches.createInput(
            profile, adsk.fusion.FeatureOperations.NewBodyFeatureOperation
        )

        sct = adsk.fusion.SurfaceContinuityTypes
        cont_map = {
            "connected": sct.ConnectedSurfaceContinuityType,
            "tangent": sct.TangentSurfaceContinuityType,
            "curvature": sct.CurvatureSurfaceContinuityType,
        }
        # The shipped member is groupContinuity; the retired name is continuity.
        # Fusion accepts an unknown attribute name and ignores it, so a
        # misspelling here would be a silent no-op.
        inp.groupContinuity = cont_map.get(continuity, cont_map["connected"])

        feat = patches.add(inp)
        return {"feature_name": feat.name, "continuity": continuity}

    def stitch_surfaces(self, body_names: list, tolerance: float = 0.01):
        root = self._root()
        bodies = adsk.core.ObjectCollection.create()
        for name in body_names:
            bodies.add(self._body_by_name(name))

        stitches = root.features.stitchFeatures
        inp = stitches.createInput(
            bodies,
            adsk.core.ValueInput.createByReal(tolerance),
            adsk.fusion.FeatureOperations.NewBodyFeatureOperation,
        )
        feat = stitches.add(inp)
        return {"feature_name": feat.name, "body_count": len(body_names)}

    def thicken_surface(
        self, body_name: str, thickness: float, direction: str = "symmetric"
    ):
        """``ThickenFeatures.createInput``: four of its five arguments, and a quarter.

        The signature is declared at ``Features/ThickenFeatures.h:65``, documented from
        ``:54``: ``createInput(inputFaces, thickness, isSymmetric, operation,
        isChainSelection)``.  The fifth - every tangentially connected face included -
        defaults to true, so this call site passes four.  ``ThickenFeatureInput``
        (``Features/ThickenFeatureInput.h``) has no member that picks a side:
        ``thickenType`` chooses a ``Sharp`` or a ``Rounded`` wall, so ``positive`` and
        ``negative`` reach the same one-sided thicken - measured identical on
        2707.1.23, both ``volume 1.800`` in a box from ``z 5.000`` to ``5.200``.

        ``isSymmetric=True`` builds **four** times the thickness it is handed, two on
        each side of the sheet: measured on 2707.1.23 on a planar patch (0.2 -> 0.80,
        0.33 -> 1.32, 0.05 -> 0.20, linear in the argument) and on a ruled cylinder
        sheet (0.2 -> 0.80 by the volume over its area); ``isSymmetric=False`` builds
        exactly the argument, on one side.  The quarter below is what makes
        ``thickness`` the solid's thickness in both directions - centred on the sheet in
        symmetric mode.  docs/VERIFYING.md carries the measurement and the test pins the
        value.
        """
        # Judged before the body is looked up, as ``shell`` judges its wall: a value
        # no feature can build is the caller's, not the design's problem.  The rule is
        # shared with ``shell`` and mock answers the same sentence, so a 10**400 int
        # cannot reach ``thickness / 4.0`` as an untyped OverflowError while mock
        # rehearses success.
        if thickness_refusal := _rules.thickness_refusal({"thickness": thickness}):
            raise thickness_refusal
        root = self._root()
        body = self._body_by_name(body_name)
        if refusal := _rules.direction_refusal(direction):
            raise refusal

        faces = adsk.core.ObjectCollection.create()
        for face in body.faces:
            faces.add(face)

        thickens = root.features.thickenFeatures
        symmetric = direction == "symmetric"
        applied = thickness / 4.0 if symmetric else thickness
        inp = thickens.createInput(
            faces,
            adsk.core.ValueInput.createByReal(applied),
            symmetric,
            adsk.fusion.FeatureOperations.NewBodyFeatureOperation,
        )
        feat = thickens.add(inp)
        return {
            "feature_name": feat.name,
            "thickness": thickness,
            "direction": direction,
        }

    def ruled_surface(
        self,
        body_name: str,
        edge_index: int,
        distance: float = 1.0,
        rule_type: str = "normal",
    ):
        root = self._root()
        body = self._body_by_name(body_name)
        edge = body.edges.item(edge_index)

        ruled = root.features.ruledSurfaceFeatures
        # The shipped signature is createInput(profile, distance, angle, type) and
        # it takes a Profile, not an edge: the two-argument edge form raises "Wrong
        # number or type of arguments" on every invocation.  Measured on 2706: a
        # sketch profile does NOT work here - a closed rectangle answers
        # "3 : face profiles not supported" and a bare sketch line "3 : invalid
        # profile for Ruled Surface Feature", despite the SDK's wording ("defines the
        # sketch geometry or edges").  A sheet body's free edge is the only source.
        profile = root.createBRepEdgeProfile(edge, True)
        # The schema's enum is advisory: a raw HTTP caller is not the schema, and mock
        # mode applies the same check, so both sides refuse the same value.
        refusal = _rules.rule_type_refusal(rule_type)
        if refusal is not None:
            raise refusal
        # ``rule_type_refusal`` accepts these keys, so anything else is already refused.
        ruled_type = {
            "tangent": adsk.fusion.RuledSurfaceTypes.TangentRuledSurfaceType,
            "normal": adsk.fusion.RuledSurfaceTypes.NormalRuledSurfaceType,
        }[rule_type]
        inp = ruled.createInput(
            profile,
            adsk.core.ValueInput.createByReal(distance),
            adsk.core.ValueInput.createByReal(0.0),
            ruled_type,
        )
        feat = ruled.add(inp)
        return {
            "feature_name": feat.name,
            "distance": distance,
            "rule_type": rule_type,
        }

    def trim_surface(
        self,
        body_name: str,
        keep_cells: list,
        tool_name: str | None = None,
        tool_plane: str | None = None,
    ):
        """Trim a surface with a body or a base plane, keeping the named cells.

        ``TrimFeatures.createInput(trimTool)`` takes the tool alone
        (``Features/TrimFeatures.h:63``); the cells it computed are in
        ``bRepCells``, and for a trim a **selected** cell is *removed*
        (``Features/BRepCell.h:40-45``).  So ``keep_cells`` names the cells that
        survive and every other cell of the named body is selected for removal.

        What the input holds is not the named body's cells alone: ``createInput``
        computes cells for every surface body its tool crosses, so ``body_name`` is
        what picks the target out of that collection (see ``_trim_target_cells``).

        Why indices rather than a side: measured on 2706.1.17, both cells of a
        trimmed patch report ``cellBody.physicalProperties.centerOfMass`` as
        ``(0, 0, 0)``, so there is no geometry to test a side with.  Fusion's own
        interface asks the user to tick cells, and ``isSelected`` is that tick.

        A solid body is refused as either half: ``createInput``'s compute fails on a
        solid target with the same ``InternalValidationError`` a tool that crosses
        nothing gives (measured on 2707.1.23), and Fusion answers a solid tool with
        ``!body->isSolid_raw()``.

        ``createInput`` opens a transaction that ``add`` closes; the header says
        leaving it open leaves Fusion in a bad state and can crash it, so every
        failure path cancels before it re-raises.
        """
        root = self._root()
        target = self._body_by_name(body_name)
        # Measured on 2707.1.23: a solid target fails ``createInput``'s partial compute
        # with the same ``InternalValidationError`` a tool that crosses nothing gives,
        # so the caller would be told the tool missed when the target is the problem.
        if target.isSolid:
            raise _hints.Refusal(
                "INVALID_INPUT",
                f"trim_surface takes a surface target - '{body_name}' is a solid body",
                hints=("Pass body_name naming a surface body.",),
            )
        if tool_refusal := _rules.surface_tool_refusal(
            {"tool_name": tool_name, "tool_plane": tool_plane}
        ):
            raise tool_refusal
        if self_refusal := _rules.trim_self_refusal(
            {"body_name": body_name, "tool_name": tool_name}
        ):
            raise self_refusal
        if cells_refusal := _rules.keep_cells_refusal({"keep_cells": keep_cells}):
            raise cells_refusal
        # ``keep_cells_refusal`` refused every value ``cell_index`` cannot read, so
        # the filter only narrows the type: the set is whole numbers by here.
        kept = {
            index
            for index in map(_rules.cell_index, keep_cells)
            if index is not None
        }

        trims = root.features.trimFeatures
        tool = self._body_by_name(tool_name) if tool_name else None
        if tool is None:
            tool = self._construction_plane(tool_plane)
        # Fusion's own refusal for this is ``!body->isSolid_raw()``, which says
        # nothing a caller can act on; a trim tool has to be a surface.
        if tool_name and tool.isSolid:
            raise _hints.Refusal(
                "INVALID_INPUT",
                f"trim_surface takes a surface tool - '{tool_name}' is a solid body",
                hints=("Pass tool_name naming a surface body, or tool_plane.",),
            )
        # The rule catches two identical names; this catches one body under two
        # spellings (``Component/Body1`` and a bare ``Body1``), which then leaves no
        # cell attributable to the target.
        if tool.entityToken == target.entityToken:
            raise _hints.Refusal(
                "INVALID_INPUT",
                "trim_surface cannot trim a body with itself",
                hints=("Pass a plane or a different body.",),
            )

        inp = trims.createInput(tool)
        try:
            cells = inp.bRepCells
            count = self._trim_target_cells(
                cells, target, body_name, kept, tool.entityToken
            )
            feat = trims.add(inp)
        except Exception:
            # The refusal is the answer; a failed cancel must not replace it.
            with suppress(Exception):
                inp.cancel()
            raise
        return {
            "feature_name": feat.name,
            "body_name": target.name,
            "kept_cells": sorted(kept),
            "cells": count,
        }

    def _trim_target_cells(self, cells, target, body_name, kept, tool_token) -> int:
        """Validate and select the named body's cells; return how many there are.

        ``createInput`` computes cells for **every** surface body the trim tool
        crosses, and a selected cell is *removed*, so the collection is not the
        named body's cells alone: measured on 2707.1.23, a tool crossing two sheets
        returned four cells, and selecting across the whole collection deleted a
        body the caller never named.  A cell names its body in ``sourceTools``.

        ``add`` invalidates the collection - 2- and 4-cell inputs both answered 1
        afterwards, measured - so every count the caller is told is read here,
        before the add, and never from the invalidated collection.
        """
        try:
            total = cells.count
        except RuntimeError as exc:
            # Measured: ``2 : InternalValidationError : this->executeStep(
            # editingFeature_.target(), false)`` when the tool crosses nothing.  A
            # solid body is refused before this point, so the tool is what is left -
            # and Fusion's own text stays in the message rather than a guess.
            raise _hints.Refusal(
                "GEOMETRY_UNSUPPORTED",
                f"Fusion could not compute this trim's cells: {exc}",
                hints=(
                    f"Check that the tool crosses '{body_name}' away from its edge.",
                ),
            ) from None
        mine, crossed = [], []
        for index in range(total):
            owner = _cell_owner(cells.item(index), tool_token)
            if owner is None:
                # No measured call reaches this: every cell of a trim names its body.
                # Refusing rather than skipping keeps the reply's count true - a
                # skipped cell could be one the caller asked to remove.
                raise _hints.Refusal(
                    "GEOMETRY_UNSUPPORTED",
                    (
                        f"Fusion did not say which body cell {index} of {total} "
                        "came from"
                    ),
                    hints=("Pass a tool that crosses the sheet away from its edge.",),
                )
            if owner.entityToken == target.entityToken:
                mine.append(index)
            else:
                crossed.append(owner.name)
        if not mine:
            others = sorted(set(crossed))
            raise _hints.Refusal(
                "GEOMETRY_UNSUPPORTED",
                f"the trim tool does not cross '{body_name}'",
                hints=(
                    f"Pass a tool that crosses '{body_name}'"
                    + (f"; this one crosses {', '.join(others)}" if others else "")
                    + ".",
                ),
            )
        if len(mine) == 1:
            # One cell means the tool touches the sheet without crossing it, so a
            # trim has nothing to remove - the shape Fusion answered with
            # ``3 : No cells are selected.`` on 2707.1.23.
            raise _hints.Refusal(
                "GEOMETRY_UNSUPPORTED",
                f"the trim tool leaves '{body_name}' in one cell, so the trim "
                "would remove nothing",
                hints=(
                    "The tool touches the sheet without crossing it; pass a tool "
                    "that crosses it.",
                ),
            )
        if max(kept) >= len(mine):
            raise _hints.Refusal(
                "INVALID_INPUT",
                f"keep_cells {sorted(kept)} is out of range - this trim produced "
                f"{len(mine)} cell(s) of '{body_name}', indexed from 0",
                hints=(
                    f"keep_cells counts from 0; '{body_name}' was split into "
                    f"{len(mine)} cells.",
                ),
            )
        if kept == set(range(len(mine))):
            raise _hints.Refusal(
                "INVALID_INPUT",
                f"keep_cells {sorted(kept)} keeps every cell of '{body_name}', "
                "so the trim would remove nothing",
                hints=(
                    f"Name fewer cells: this trim produced {len(mine)} cells, and "
                    "at least one has to go.",
                ),
            )
        positions = {index: position for position, index in enumerate(mine)}
        for index in range(total):
            # Every other body's cell stays unselected: isSelected means removed,
            # so selecting one there would trim a body nobody named.
            position = positions.get(index)
            cells.item(index).isSelected = position is not None and position not in kept
        return len(mine)

    def create_base_flange(
        self, sketch_name: str | None = None, profile_index: int = 0
    ):
        """Base flange from a closed sketch profile: ``createBaseFlangeInput``.

        ``FlangeFeatures`` ships ``createBaseFlangeInput(profiles)`` where the
        profiles are a ``std::vector<Ptr<Profile>>`` - a list, not one profile
        (``SheetMetal/FlangeFeatures.h``).  ``Sketch.profiles`` holds only closed
        profiles, so an empty collection is an open sketch and gets the
        ``PROFILE_NOT_CLOSED`` refusal before Fusion is asked.  On a fresh design
        Fusion creates and assigns its default sheet-metal rule (measured on
        2707.1.38: ``root.activeSheetMetalRule`` became ``Steel``), so the body
        this builds is a sheet-metal body that ``create_flange`` and the other
        sheet-metal commands accept.
        """
        root = self._root()
        sketch = self._sketch(sketch_name)
        if sketch.profiles.count == 0:
            raise _hints.Refusal(
                "PROFILE_NOT_CLOSED",
                f"Sketch '{sketch.name}' has no closed profile to flange",
                hints=(
                    "Draw a closed loop in the sketch first, for example "
                    "draw_rectangle.",
                    "get_scene_info reports each sketch's profile_count.",
                ),
            )
        if not 0 <= profile_index < sketch.profiles.count:
            noun = "profile" if sketch.profiles.count == 1 else "profiles"
            raise _hints.Refusal(
                "INVALID_INPUT",
                f"Profile index {profile_index} is out of range for sketch "
                f"'{sketch.name}' ({sketch.profiles.count} {noun})",
                hints=(
                    "Profile indices are 0-based; get_scene_info reports each "
                    "sketch's profile_count.",
                ),
            )
        profile = sketch.profiles.item(profile_index)
        flanges = root.features.flangeFeatures
        inp = flanges.createBaseFlangeInput([profile])
        feat = flanges.add(inp)
        bodies = feat.bodies
        body = bodies.item(0) if bodies.count else None
        rule = root.activeSheetMetalRule
        return {
            "feature_name": feat.name,
            "body": body.name if body is not None else None,
            "is_sheet_metal": bool(body.isSheetMetal) if body is not None else False,
            "sheet_metal_rule": rule.name if rule is not None else None,
            "sketch": sketch.name,
        }

    def create_flange(
        self,
        body_name: str,
        edge_index: int,
        distance: float = 1.0,
        angle: float = 90,
        bend_radius_override: float | None = None,
    ):
        """Edge flange: ``createEdgeFlangeInput(edges, distance)``, then the overrides.

        ``FlangeFeatures`` ships no ``createInput`` - the three builders are
        ``createBaseFlangeInput``, ``createContourFlangeInput`` and
        ``createEdgeFlangeInput`` (``SheetMetal/FlangeFeatures.h``) - and the
        input's length is ``distance``, written by ``createEdgeFlangeInput``
        itself.  ``bendRadiusOverride`` is a ``BendRadiusOverride`` object, so the
        radius goes through ``setOverride``; assigning to it raises, measured on
        2706.
        """
        root = self._root()
        body = self._body_by_name(body_name)
        edge = body.edges.item(edge_index)

        flanges = root.features.flangeFeatures
        inp = flanges.createEdgeFlangeInput(
            [edge], adsk.core.ValueInput.createByReal(distance)
        )
        inp.angle = adsk.core.ValueInput.createByString(f"{angle} deg")
        if bend_radius_override:
            inp.bendRadiusOverride.setOverride(
                adsk.core.ValueInput.createByReal(bend_radius_override)
            )

        feat = flanges.add(inp)
        return {
            "feature_name": feat.name,
            "distance": distance,
            "angle": angle,
        }

    def create_bend(
        self,
        body_name: str,
        stationary_face_index: int,
        bend_line_sketch: str,
        angle: float = 90,
        bend_radius: float | None = None,
        line_position: str = "center",
        allow_bend_relief: bool = True,
    ):
        """Fold along a sketch line: the shipped API is ``FoldFeatures``.

        ``root.features.bendFeatures`` does not exist on 2706 - the sketch-line
        bend is ``FoldFeatures.createInput(stationaryFace)`` followed by
        ``inp.bendLines.add(line, angle, position, relief)``
        (``SheetMetal/FoldFeatures.h:64``, ``FoldBendLineDefinitions.h:60``).
        The stationary face is a caller decision here rather than a guess: a fold
        about the wrong face bends the part the wrong way.  ``line_position``'s
        three values are a schema enum, so the gate refuses a fourth before this
        runs; the mapping is indexed rather than defaulted, so a caller that reaches
        the add-in around the gate cannot fold at a silently chosen position.
        """
        root = self._root()
        body = self._body_by_name(body_name)
        sketch = self._sketch_by_name(bend_line_sketch)
        if sketch.sketchCurves.sketchLines.count == 0:
            raise _hints.Refusal(
                "GEOMETRY_UNSUPPORTED",
                f"{bend_line_sketch} has no line to bend along",
                hints=("Bend along a sketch line that crosses the face.",),
            )
        bend_line = sketch.sketchCurves.sketchLines.item(0)

        positions = {
            "start": adsk.fusion.FoldBendLinePositionTypes
            .StartFoldBendLinePositionType,
            "center": adsk.fusion.FoldBendLinePositionTypes
            .CenterFoldBendLinePositionType,
            "end": adsk.fusion.FoldBendLinePositionTypes
            .EndFoldBendLinePositionType,
        }
        position = positions[line_position]

        folds = root.features.foldFeatures
        inp = folds.createInput(body.faces.item(stationary_face_index))
        inp.bendLines.add(
            bend_line,
            adsk.core.ValueInput.createByString(f"{angle} deg"),
            position,
            allow_bend_relief,
        )
        if bend_radius:
            inp.bendRadiusOverride.setOverride(
                adsk.core.ValueInput.createByReal(bend_radius)
            )

        feat = folds.add(inp)
        return {
            "feature_name": feat.name,
            "angle": angle,
            "line_position": line_position,
        }

    def _stationary_face(self, body):
        """The face a flat pattern or an unfold stays fixed to: the largest planar one.

        Both commands need it and Fusion's rules are the same for both - a flat
        pattern wants "a planar face in the sheet metal body that is on the top or
        bottom of the part" (``Component.h:351-352``), and the unfold's stationary
        face is what ``createInput`` takes (``UnfoldFeatures.h:63``).  A body with
        no planar face has nothing to fix, so the refusal is shared too.

        The *first* planar face is not that face: measured on 2706.1.17, a
        10x10x0.25 cm base flange's first planar face is a 0.37 cm2 side wall, and
        ``createFlatPattern`` refused it with "stationaryFace is not valid, a side
        face may have been selected".  The top and bottom of a sheet metal part are
        its largest planar faces - here 100 cm2 - so area is the rule, and a tie
        keeps the first (a flat sheet whose two faces are equal).
        """
        best = None
        for face in body.faces:
            if face.geometry.surfaceType != adsk.core.SurfaceTypes.PlaneSurfaceType:
                continue
            if best is None or face.area > best.area:
                best = face
        if best is not None:
            return best
        raise _hints.Refusal(
            "GEOMETRY_UNSUPPORTED",
            "No planar face found for stationary face",
            hints=("Pick a body with a planar face to use as the stationary face.",),
        )

    def flat_pattern(self, body_name: str):
        root = self._root()
        body = self._body_by_name(body_name)

        # There is no flat-pattern feature collection: a component creates one.
        flat_pattern = root.createFlatPattern(self._stationary_face(body))
        return {"feature_name": flat_pattern.name}

    def unfold(self, body_name: str, bend_indices: list | None = None):
        root = self._root()
        body = self._body_by_name(body_name)

        unfolds = root.features.unfoldFeatures

        # createInput takes the stationary face alone; the bends go on the input.
        inp = unfolds.createInput(self._stationary_face(body))
        if bend_indices:
            inp.bendFaces = [body.faces.item(idx) for idx in bend_indices]
        else:
            inp.isUnfoldAllBends = True

        feat = unfolds.add(inp)
        return {"feature_name": feat.name}
