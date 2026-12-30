"""
Mock responses for every Fusion MCP command.

Used when the server is started with ``--mode mock`` so the full
tool→response pipeline can be tested without a running Fusion instance.
Every response includes ``"mode": "mock"`` so callers know it's simulated.

The envelope matches the real addon: success results carry ``ok: True``,
mutation results carry a ``deltas`` sub-dict, and an ``__mock_error__``
sentinel in params forces a classified error response for tests.  A refusal --
invalid input, or a value the addon itself refuses -- is that same classified
error envelope and carries no ``deltas``: nothing changed, so a failed mutation
must not read as work done.
"""

import math
import os
from typing import Any

from . import reporting
from ._mutation_commands import MUTATION_COMMANDS, no_op_warning
from ._rules import (
    CAM_GEOMETRY_PARAMETERS,
    CAM_NO_TOOL_WARNING,
    CAM_STOCK_MODES,
    DEFAULT_PROGRAM_NUMBER,
    FACE_SELECTIONS,
    as_built_geometry_refusal,
    body_name_refusal,
    boolean_operation_refusal,
    cam_geometry_refusal,
    cam_library_tool_refusal,
    cam_program_number_refusal,
    cam_stock_mode_refusal,
    cam_strategy_refusal,
    cam_target_refusal,
    cam_tool_refusal,
    cell_index,
    components_differ_refusal,
    construction_axis_name_refusal,
    construction_plane_angle_refusal,
    construction_plane_name_refusal,
    construction_plane_tangent_refusal,
    delete_index_refusal,
    delete_selector_refusal,
    design_type_refusal,
    direction_refusal,
    document_untitled_refusal,
    edge_selector_refusal,
    export_body_refusal,
    export_target_refusal,
    face_selector_refusal,
    import_mesh_step_refusal,
    import_step_refusal,
    joint_axes_refusal,
    joint_geometry_refusal,
    joint_selector_refusal,
    keep_cells_refusal,
    loft_profiles_refusal,
    missing_argument_refusal,
    move_component_refusal,
    offset_distance_refusal,
    operation_refusal,
    perpendicular_axis_refusal,
    point3d_refusal,
    revolve_axis_refusal,
    rigid_group_size_refusal,
    rule_type_refusal,
    save_document_argument_refusal,
    script_may_write,
    script_syntax_refusal,
    sketch_plane_z_note,
    surface_tool_refusal,
    symmetry_line_refusal,
    target_body_refusal,
    thickness_refusal,
    timeline_position_refusal,
    timeline_selector_refusal,
    trim_self_refusal,
)
from .hints import Refusal
from .hints import classify as _classify

# Mutation commands that get a synthetic deltas payload in mock mode.  The set is
# the add-in's, imported by the package, so mock mode cannot attach deltas to a
# command real mode treats as read-only.
_MUTATION_MOCKS = MUTATION_COMMANDS

#: Mutations whose answer *removes* something, so the synthetic "body appeared" deltas
#: would claim the opposite of what happened: ``undo`` and ``set_timeline_position``
#: roll the timeline back, which can hide every body, and ``delete_feature`` removes
#: one.  A caller reading growth here would learn the reverse of the truth.
_NO_SYNTHETIC_DELTAS: frozenset[str] = frozenset(
    {"undo", "set_timeline_position", "delete_feature"}
)

#: The box mock's one body occupies - ``_MOCK_DELTAS`` grows into it, and the unchanged
#: deltas below sit on it.
_MOCK_BOX = {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]}

#: What mock's one body weighs, in grams: a centimetre of steel, which is the volume and
#: the density ``get_physical_properties`` answers for it.  The synthetic deltas below
#: carry it from the same constant so the two replies cannot drift apart again - they
#: said 10 g here and 0.785 kg there until #222, neither of them consistent with the
#: other's density.
_MOCK_BODY_MASS_G = 7.85

_MOCK_DELTAS = {
    "body_count_before": 0,
    "body_count_after": 1,
    "body_count_delta": 1,
    "mass_g_before": 0.0,
    "mass_g_after": _MOCK_BODY_MASS_G,
    "mass_g_delta": _MOCK_BODY_MASS_G,
    "bbox_before": None,
    "bbox_after": _MOCK_BOX,
}

#: The deltas for a mutation mock *ran nothing* for.  ``execute_code`` is the one: mock
#: executes no Python, so claiming the synthetic "a body appeared" would report a build
#: that never happened.  The numbers are mock's own scene - one body of
#: ``_MOCK_BODY_MASS_G``, that box - unchanged, which is why the judgement adds its
#: warning, as the add-in does for a script that touched nothing.  What mock cannot know
#: is what the script *would* have built; that is a divergence no reply can close, and
#: not one this table can fix.
_NO_CHANGE_DELTAS = {
    "body_count_before": 1,
    "body_count_after": 1,
    "body_count_delta": 0,
    "mass_g_before": _MOCK_BODY_MASS_G,
    "mass_g_after": _MOCK_BODY_MASS_G,
    "mass_g_delta": 0.0,
    "bbox_before": _MOCK_BOX,
    "bbox_after": _MOCK_BOX,
}


def _error_envelope(error_kind: str, hints: list[str], message: str) -> dict:
    """The envelope the addon returns when a command fails."""
    return {
        "ok": False,
        "error_kind": error_kind,
        "error_message": message,
        "hints": hints,
        "traceback": f"MockError: {message}",
        "mode": "mock",
    }


def _mock_error(message: str) -> dict:
    """The envelope for a failure mock mode reports by its message.

    ``error_kind`` and ``hints`` come from the same rules the addon classifies
    with, so mock mode reports a failure the way real mode would.
    """
    error_kind, hints = _classify(message)
    return _error_envelope(error_kind, hints, message)


def _refusal_error(refusal: Refusal) -> dict:
    """The envelope for a refusal ``rules`` already named.

    ``classify`` reads the kind off the refusal rather than matching its message
    again, so mock mode reports what the add-in decided instead of a guess at it.
    """
    error_kind, hints = _classify(refusal)
    return _error_envelope(error_kind, hints, str(refusal))


def _non_finite_error(value: Any) -> dict | None:
    """The addon's refusal of Infinity/NaN, or None for a usable value.

    ``math.isfinite`` is only meaningful for a number; a schema-invalid
    non-number is left alone here rather than guessed at.
    """
    # Mirrors parameter_units.require_finite: an int is always finite (and a huge
    # one raises OverflowError if converted to float), a non-number is left alone.
    if isinstance(value, int):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return _mock_error(f"invalid parameter value: {value} is not finite")
    return None


def mock_command(command_type: str, params: dict[str, Any] | None = None) -> dict:
    """Return a plausible mock response for *command_type*.

    If *params* contains ``__mock_error__`` (a string message), the response
    simulates an addon-side failure: ``ok: False`` plus a classified
    ``error_kind`` and contextual ``hints``.
    """
    params = params or {}

    forced = params.get("__mock_error__")
    if forced is not None:
        return _mock_error(str(forced))

    handler = _DISPATCH.get(command_type, _default_mock)
    result = handler(params)
    result.setdefault("ok", True)
    # A refusal carries no deltas: nothing changed, and the synthetic "body
    # appeared" numbers would claim otherwise.  ``_NO_SYNTHETIC_DELTAS`` lists the
    # mutations whose answer *removes* work, where the same growth-shaped deltas
    # would be the opposite of what happened — see the set's own comment.
    if (
        result["ok"]
        and command_type in _MUTATION_MOCKS
        and "deltas" not in result
        # A script the add-in proves cannot write answers ``read_only`` and neither of
        # the two keys below.  Answering them here would rehearse the noise issue #209
        # removed, in the mode a caller rehearses in.
        and not result.get("read_only")
        and command_type not in _NO_SYNTHETIC_DELTAS
    ):
        deltas = dict(
            _NO_CHANGE_DELTAS if command_type == "execute_code" else _MOCK_DELTAS
        )
        result["deltas"] = deltas
        # The same judgement the add-in makes, from the same table: a mock rehearsal
        # that changed nothing must say so, or an agent rehearsing here learns the
        # opposite of what real mode reports.  ``setdefault`` for the same reason as
        # there: a handler's own warning outranks this one.
        if (warning := no_op_warning(command_type, deltas)) is not None:
            result.setdefault("warning", warning)
    result["mode"] = "mock"
    return result


# ── individual mock handlers ──────────────────────────────────────────


def _ping(_p: dict) -> dict:
    return {"status": "pong"}


def _health(_p: dict) -> dict:
    # Mock has no Fusion to ask and no queue to measure, so the version is the one this
    # repo measures against and the depth is null rather than a fabricated zero - the
    # reply still says what it could not know.
    return {
        "app_version": "2706.1.17",
        "active_document": "MockDesign",
        "queue_depth": None,
        "busy": False,
        "main_thread_answered": True,
    }


def _get_scene_info(_p: dict) -> dict:
    # A summary on purpose: mock mode has no bodies to measure, so it reports names and
    # a count instead of the per-body rows real mode builds from the model tree.  The
    # keys that differ from real mode, named so a rehearsal is not surprised:
    # ``bodies`` and ``sketches`` are lists of names (real mode: rows of dicts, with
    # ``component``); ``design_type``, ``sketches_count``, ``features_count``,
    # ``timeline_count`` and ``camera`` are absent; and ``features`` and ``components``
    # are mock-only — real mode reports a count for the first and names the second
    # through each body's ``component``.  The whole summary is a recorded divergence
    # (``MOCK_DIVERGENCES["scene_info_summary"]``).
    return {
        "design_name": "MockDesign",
        "bodies": ["Body1"],
        "bodies_count": 1,
        "sketches": ["Sketch1"],
        "features": ["Extrude1"],
        "components": ["RootComponent"],
    }


def _get_object_info(p: dict) -> dict:
    if refused := _body_name_error(p, "name"):
        return refused
    name = p.get("name", "Unknown")
    return {
        "found": True,
        "name": name,
        # No design model: which component holds the body is what mock cannot know, and
        # the count keys below are the mock's own shape (``MOCK_DIVERGENCES``).
        "component": None,
        "occurrence": None,
        "type": "BRepBody",
        "faces": 6,
        "edges": 12,
        "vertices": 8,
        "bounding_box": {"min": [0, 0, 0], "max": [1, 1, 1]},
    }


def _list_edges(p: dict) -> dict:
    """Two edges of a plate, in the shape the handler returns.

    ``limit`` is honoured here too: a mock that ignored it would report a
    truncated list as complete, which is the one thing the real response exists
    to make impossible.
    """
    edges = [
        {
            "index": 0,
            "start": [0.0, 0.0, 0.0],
            "end": [4.0, 0.0, 0.0],
            "midpoint": [2.0, 0.0, 0.0],
            "length": 4.0,
            "curve_type": "Line3D",
            "is_degenerate": False,
        },
        {
            "index": 1,
            "start": [4.0, 0.0, 0.0],
            "end": [4.0, 2.0, 0.0],
            "midpoint": [4.0, 1.0, 0.0],
            "length": 2.0,
            "curve_type": "Line3D",
        },
    ]
    requested = p.get("limit")
    limit = 200 if requested is None else max(1, int(requested))
    return {
        "body_name": p.get("body_name") or "Body1",
        # The key real mode sends.  None, not a guess: mock has no design model, so
        # which component a name resolved to is exactly what it cannot know.
        "component": None,
        "occurrence": None,
        "count": len(edges),
        "truncated": len(edges) > limit,
        "edges": edges[:limit],
    }


def _list_faces(p: dict) -> dict:
    """Two faces of a plate, in the shape the handler returns.

    One planar and one not, because the shape differs: only a planar face carries a
    ``normal``, and a mock that always emitted one would rehearse a key Fusion does not
    send. ``limit`` is honoured for the reason ``_list_edges`` honours it - a mock that
    reported a clipped list as complete would hide the one thing ``count``/``truncated``
    exist to say.
    """
    faces = [
        {
            "index": 0,
            "surface_type": "Plane",
            "is_planar": True,
            "area": 20.0,
            "centroid": [0.0, 0.0, 0.5],
            "normal": [0.0, 0.0, 1.0],
        },
        {
            "index": 1,
            "surface_type": "Cylinder",
            "is_planar": False,
            "area": 5.0,
            "centroid": [0.0, -2.5, 0.0],
        },
    ]
    requested = p.get("limit")
    limit = 200 if requested is None else max(1, int(requested))
    return {
        "body_name": p.get("body_name") or "Body1",
        "component": None,
        "occurrence": None,
        "count": len(faces),
        "truncated": len(faces) > limit,
        "faces": faces[:limit],
    }


def _get_bounding_box(p: dict) -> dict:
    if refused := _body_name_error(p, "name"):
        return refused
    name = p.get("name", "Unknown")
    return {
        "found": True,
        "type": "body",
        "name": name,
        "component": None,
        "occurrence": None,
        "min": [0.0, 0.0, 0.0],
        "max": [50.0, 30.0, 15.0],
        "size": [50.0, 30.0, 15.0],
        "center": [25.0, 15.0, 7.5],
    }


def _create_sketch(p: dict) -> dict:
    plane = p.get("plane", "xy")
    return {
        "sketch_name": f"Sketch_mock_{plane}",
        "plane": plane,
        "z_offset": p.get("z_offset"),
    }


def _sketch_plane_fields(z_values: list) -> dict:
    """Mirror the add-in: a non-zero z is dropped, and saying so is not optional.

    Mock mode has no sketch plane, so the model position is the sketch position
    with z flattened — the point is that the same keys arrive as from Fusion.
    """
    dropped = [z for z in z_values if z]
    if not dropped:
        return {}
    return {
        "ignored_z": dropped[0] if len(dropped) == 1 else dropped,
        "note": sketch_plane_z_note(),
    }


def _draw_rectangle(p: dict) -> dict:
    x, y = p.get("origin_x", 0), p.get("origin_y", 0)
    return {
        "sketch": p.get("sketch_name") or "Sketch_mock_xy",
        "width": p.get("width", 1),
        "height": p.get("height", 1),
        "model_origin": [x, y, 0.0],
        **_sketch_plane_fields([p.get("origin_z", 0)]),
    }


def _draw_circle(p: dict) -> dict:
    x, y = p.get("center_x", 0), p.get("center_y", 0)
    z = p.get("center_z", 0)
    return {
        "sketch": p.get("sketch_name") or "Sketch_mock_xy",
        "radius": p.get("radius", 1),
        "center": [x, y, z],
        "model_center": [x, y, 0.0],
        **_sketch_plane_fields([z]),
    }


def _draw_line(p: dict) -> dict:
    start = [p.get("start_x", 0), p.get("start_y", 0), p.get("start_z", 0)]
    end = [p.get("end_x", 1), p.get("end_y", 1), p.get("end_z", 0)]
    return {
        "sketch": p.get("sketch_name") or "Sketch_mock_xy",
        "start": start,
        "end": end,
        "model_start": [start[0], start[1], 0.0],
        "model_end": [end[0], end[1], 0.0],
        **_sketch_plane_fields([start[2], end[2]]),
    }


def _body_name_error(p: dict, field: str = "body_name") -> dict | None:
    """The add-in's refusal of a body lookup's name, or None.

    ``handler_base._resolve_body`` refuses a name that cannot name anything - an empty
    one, or a qualifier with an empty half - before Fusion is asked, and
    ``body_name_refusal`` is that same check, so mock mode answers it instead of
    reporting work a nameless lookup cannot do.  ``field`` names the tool parameter
    the handler passes in; the validator's own key is always ``body_name``, because the
    refusal's sentence is the same whichever parameter was short.
    """
    refusal = body_name_refusal({"body_name": p.get(field)})
    return None if refusal is None else _refusal_error(refusal)


def _target_body_error(p: dict) -> dict | None:
    """The add-in's refusal of ``target_body`` on a new body, or None.

    ``target_body_refusal`` is the handler's own check, wording included, because
    the hint rule matches on it.  An unknown body name is *not* refused here:
    mock mode has no design to look it up in — but an *empty* one is, because
    ``_resolve_target_body`` looks it up and ``_body_by_name`` refuses it.  A missing
    ``target_body`` is not refused: that is a new body, and the handler returns early.
    """
    refusal = target_body_refusal(p, p.get("operation", "new_body"))
    if refusal is not None:
        return _refusal_error(refusal)
    if p.get("target_body") == "":
        return _body_name_error(p, "target_body")
    return None


def _extrude(p: dict) -> dict:
    # The operation first, then the direction, the order the handler raises in: both
    # are judged from the parameters alone before the sketch is looked up.
    operation = p.get("operation", "new_body")
    if refusal := operation_refusal(operation):
        return _refusal_error(refusal)
    direction = p.get("direction", "positive")
    if refusal := direction_refusal(direction):
        return _refusal_error(refusal)
    refused = _target_body_error(p)
    if refused is not None:
        return refused
    return {
        "feature_name": "Extrude1",
        "sketch": p.get("sketch_name") or "Sketch_mock_xy",
        "height": p.get("height", 1),
        "operation": operation,
        "direction": direction,
        "target_body": p.get("target_body"),
    }


def _revolve(p: dict) -> dict:
    # The operation is judged first, then the axis values, as the handler judges them:
    # all are parameter-only, and the operation is the earlier check there.
    operation = p.get("operation", "new_body")
    if refusal := operation_refusal(operation):
        return _refusal_error(refusal)
    if refusal := revolve_axis_refusal(p):
        return _refusal_error(refusal)
    refused = _target_body_error(p)
    if refused is not None:
        return refused
    origin = [
        float(p.get("axis_origin_x", 0)),
        float(p.get("axis_origin_y", 0)),
        float(p.get("axis_origin_z", 0)),
    ]
    direction = [
        float(p.get("axis_direction_x", 1)),
        float(p.get("axis_direction_y", 0)),
        float(p.get("axis_direction_z", 0)),
    ]
    # hypot scales before squaring, so extreme finite magnitudes (1e-200, 1e200)
    # normalise without underflow, overflow or a zero division.
    length = math.hypot(*direction)
    unit = [component / length for component in direction]
    return {
        "feature_name": "Revolve1",
        "sketch": p.get("sketch_name") or "Sketch_mock_xy",
        "angle": p.get("angle", 360),
        "operation": operation,
        "target_body": p.get("target_body"),
        # The requested axis in model space. The add-in also snaps it to the
        # profile's sketch plane and adds axis_snapped_to_sketch_plane and note
        # when the origin is off that plane; that depends on the sketch's frame,
        # which mock has no model of (MOCK_DIVERGENCES["revolve_axis_snap"]).
        "axis_model_start": origin,
        "axis_model_end": [o + u * 10 for o, u in zip(origin, unit, strict=True)],
    }


def _edge_selector_error(p: dict) -> dict | None:
    """The add-in's refusals of an edge-selector combination, or None.

    Mock mode cannot search a body, so it cannot tell which edges a selection
    matches — but the *combination* rules, the element types and the four
    ``edge_selection`` values are pure parameter checks that ``_select_edges`` makes
    before it examines an edge, and ``edge_selector_refusal`` is where both sides
    make them: mock mode refuses a fifth value because it is the same check.
    Echoing an accepted call here would teach a sequence Fusion refuses.

    These fire inside ``_select_edges``, not before the body lookup: ``fillet``
    resolves ``body_name`` first, so a call with both a bad body and a bad selector
    answers ``BODY_NOT_FOUND`` in real mode and ``INVALID_INPUT`` here.  Mock mode
    has no bodies to look up, so that difference cannot be removed.
    """
    refusal = edge_selector_refusal(p)
    return None if refusal is None else _refusal_error(refusal)


def _face_selector_error(p: dict) -> dict | None:
    """The add-in's refusals of a face-selector combination, or None.

    Mock mode cannot count a body's faces, but the selector conflict and the list
    shape are pure parameter checks that ``face_selector_refusal`` owns for both
    sides.  Echoing an accepted call here would teach a sequence Fusion refuses.

    What mock cannot know is the range: an index past ``body.faces.count`` - or a
    negative one - answers ``ok`` here where the add-in refuses it, exactly as
    ``edge_indices`` does.  The tool's schema owns the negative case on the shipped
    path; the range check needs the live body.  As with ``_edge_selector_error`` the
    combination fires inside the handler after a body lookup for most tools, so mock
    has no bodies to look up and a bad body plus a bad selector reports the selector.
    The unknown-selection check in ``draft_faces``/``offset_faces`` fires after the
    body lookup too, so a bad body plus an unknown selection answers BODY_NOT_FOUND
    live and INVALID_INPUT here.
    """
    refusal = face_selector_refusal(p)
    return None if refusal is None else _refusal_error(refusal)


def _selected_edge_count(p: dict) -> int:
    """How many edges the call named, so the echo matches the real response.

    Mock mode cannot search a body, but it must not report "all edges" for a
    call that named three: ``edges_count`` is what a caller checks its own
    sequence against.  A refused call never reaches here — see
    ``_edge_selector_error``.
    """
    indices = p.get("edge_indices")
    if indices is not None:
        return len(dict.fromkeys(int(i) for i in indices))
    points = p.get("edge_points")
    if points is not None:
        return len(points)
    return 12  # a plausible whole-body count for edge_selection "all"


def _fillet(p: dict) -> dict:
    refusal = _edge_selector_error(p)
    if refusal is not None:
        return refusal
    return {
        "feature_name": "Fillet1",
        "radius": p.get("radius", 0.1),
        "edges_count": _selected_edge_count(p),
    }


def _chamfer(p: dict) -> dict:
    refusal = _edge_selector_error(p)
    if refusal is not None:
        return refusal
    return {
        "feature_name": "Chamfer1",
        "distance": p.get("distance", 0.1),
        "edges_count": _selected_edge_count(p),
    }


_SHELL_SELECTIONS = ("top", "bottom")


def _shell(p: dict) -> dict:
    # Same order as the handler: the wall is judged before the selection, so a call
    # wrong in both ways reports the same first error here as in Fusion.  The rule is
    # the add-in's, so the sentence matches - including the 10**400 int the old type
    # guard here admitted, which mock echoed as a success while the add-in's float
    # conversion raised.
    if refusal := thickness_refusal(p):
        return _refusal_error(refusal)

    if refused := _face_selector_error(p):
        return refused

    face_indices = p.get("face_indices")
    if face_indices is not None:
        faces_removed = len(dict.fromkeys(face_indices))
    else:
        selection = p.get("face_selection")
        if selection is None:
            selection = "top"
        if selection not in _SHELL_SELECTIONS:
            return _mock_error(f"Unknown face_selection '{selection}' — use top/bottom")
        faces_removed = 1
    return {
        "feature_name": "Shell1",
        "thickness": p.get("thickness"),
        "faces_removed": faces_removed,
    }


def _mirror(p: dict) -> dict:
    return {
        "feature_name": "Mirror1",
        "mirror_plane": p.get("mirror_plane", "yz"),
    }


def _rename_body(p: dict) -> dict:
    if refused := _body_name_error(p):
        return refused
    return {
        "renamed": True,
        "old_name": p.get("body_name", "Body1"),
        "new_name": p.get("new_name", "RenamedBody"),
    }


def _move_body(p: dict) -> dict:
    if refused := _body_name_error(p):
        return refused
    return {
        # The add-in's keys.  The name is echoed because mock resolves no bodies
        # (``MOCK_DIVERGENCES["no_design_model"]``), not because the shape differs.
        "feature_name": "Move1",
        "body": p.get("body_name", "Body1"),
        "translation": [p.get("x", 0), p.get("y", 0), p.get("z", 0)],
    }


def _move_component(p: dict) -> dict:
    if refused := move_component_refusal(p):
        return _refusal_error(refused)
    name = p["component_name"].strip()
    return {
        # The add-in's keys.  Name, occurrence and bodies are echoed placeholders -
        # mock has no design to resolve them in
        # (``MOCK_DIVERGENCES["no_design_model"]``).
        "feature_name": "Move1",
        "component": name,
        "occurrence": name,
        "bodies": ["Body1"],
        "body_count": 1,
        "translation": [p.get("x", 0), p.get("y", 0), p.get("z", 0)],
        "rotation_axis": p.get("rotation_axis", "z"),
        "rotation_angle": p.get("rotation_angle", 0),
        "bounding_box": {
            "min": [0.0, 0.0, 0.0],
            "max": [1.0, 1.0, 1.0],
            "size": [1.0, 1.0, 1.0],
        },
    }


def _export_stl(p: dict) -> dict:
    if refused := _body_name_error(p):
        return refused
    name = p.get("body_name", "Body1")
    path = p.get("file_path", f"~/Desktop/{name}.stl")
    return {"body_name": name, "file_path": path}


def _boolean_operation(p: dict) -> dict:
    operation = p.get("operation", "join")
    if refusal := boolean_operation_refusal(operation):
        return _refusal_error(refusal)
    # Both names go straight into ``_body_by_name``, target first as the handler does.
    for field in ("target_body", "tool_body"):
        refused = _body_name_error(p, field)
        if refused is not None:
            return refused
    return {
        "feature_name": "Combine1",
        "operation": operation,
        "target": p.get("target_body", "Body1"),
        "tool": p.get("tool_body", "Body2"),
        # Echoed raw, like the add-in: coercing here would report ``True`` for a
        # malformed ``"false"`` that Fusion would reject.
        "keep_tool": p.get("keep_tool", False),
    }


def _delete_all(_p: dict) -> dict:
    # Mock's scene is one body and one sketch; sweeping it leaves nothing, which is
    # the one command whose real effect the synthetic "a body appeared" would invert.
    return {
        "deleted": {
            "timeline": 0,
            "joints": 0,
            "occurrences": 0,
            "construction": 0,
            "bodies": 1,
            "sketches": 1,
        },
        "remaining": {
            "bodies": 0,
            "sketches": 0,
            "occurrences": 0,
            "joints": 0,
            "construction": 0,
            "timeline": 0,
        },
        "errors": [],
        "deltas": {
            "body_count_before": 1,
            "body_count_after": 0,
            "body_count_delta": -1,
            "mass_g_before": _MOCK_BODY_MASS_G,
            "mass_g_after": 0.0,
            "mass_g_delta": -_MOCK_BODY_MASS_G,
            "bbox_before": _MOCK_BOX,
            "bbox_after": None,
        },
    }


def _undo(_p: dict) -> dict:
    return {
        "undone": "issued",
        "verified": False,
        "design_type": "direct",
        "note": (
            "Mock mode has no timeline, so this mirrors the direct-design path: "
            "the real add-in steps a parametric design's timeline marker back "
            "and reports verified: true."
        ),
        "hints": ["Fusion's undo is asynchronous; confirm with get_scene_info."],
    }


def _execute_code(p: dict) -> dict:
    code = p.get("code", "")
    result = {
        "executed": True,
        "code": code,
        "result": "None",
        "output": "",
    }
    # A script that will not parse is refused, as the add-in refuses it - not called
    # read-only, and never answered ``ok: true``, the success an unattended run would
    # act on.  ``read_only`` itself is a property of the script, not of the run, so mock
    # answers it from the same rule and a rehearsal sees the key a real call sends.
    #
    # A script that parses but *raises* is not refused here: mock runs nothing, so it
    # cannot see the failure.  That is
    # ``MOCK_DIVERGENCES["execute_code_runs_nothing"]``, and it is the one class of
    # script failure the add-in can type from a frame or a terminal BaseException
    # (#188).
    if refusal := script_syntax_refusal(code):
        return _refusal_error(refusal)
    if not script_may_write(code):
        result["read_only"] = True
    if p.get("checkpoint"):
        # Mock has no document to save; the shape is the handler's, and the reason is
        # mock's own rather than a fabricated "saved".
        result.update(
            {
                "saved_before": False,
                "checkpoint_skipped": "mock has no document to save",
            }
        )
    return result


def _save_document(p: dict) -> dict:
    name = p.get("name")
    as_name = p.get("as_name")
    if refusal := save_document_argument_refusal(name, as_name):
        # Shared with the handler from the parameters alone, so a rehearsal of a
        # malformed branch reads the same sentence as the real call.
        return _refusal_error(refusal)
    target = as_name if as_name is not None else name
    if not isinstance(target, str) or not target.strip():
        # One factory, shared with the handler: a caller rehearsing this reads the same
        # sentence as one that calls Fusion.  Mock has no document to save, so an
        # already-saved one is the divergence `MOCK_DIVERGENCES` records.
        return _refusal_error(document_untitled_refusal())
    return {
        "saved": True,
        "name": target.strip(),
        "folder": "MockFolder",
        "saved_as": True,
        "is_modified": False,
    }


# ── design type safety ───────────────────────────────────────────────


def _get_design_type(_p: dict) -> dict:
    return {"design_type": "parametric", "design_type_id": 1}


def _set_design_type(p: dict) -> dict:
    dt = p.get("design_type", "parametric")
    if refusal := design_type_refusal(dt):
        return _refusal_error(refusal)
    if dt == "parametric":
        return {
            "changed": False,
            "design_type": "parametric",
            "message": "Already in parametric mode",
        }
    return {"changed": True, "design_type": dt}


# ── new geometry tools ────────────────────────────────────────────────


def _sweep(p: dict) -> dict:
    operation = p.get("operation", "new_body")
    if refusal := operation_refusal(operation):
        return _refusal_error(refusal)
    refused = _target_body_error(p) or _curve_index_error(p, ("path_curve_index",))
    if refused is not None:
        return refused
    return {
        "feature_name": "Sweep1",
        "sketch": p.get("sketch_name") or "Sketch_mock_xy",
        "operation": operation,
        "target_body": p.get("target_body"),
    }


def _loft(p: dict) -> dict:
    operation = p.get("operation", "new_body")
    if refusal := operation_refusal(operation):
        return _refusal_error(refusal)
    if refusal := loft_profiles_refusal(p):
        return _refusal_error(refusal)
    names = p.get("profile_sketch_names")
    refused = _target_body_error(p)
    if refused is not None:
        return refused
    return {
        "feature_name": "Loft1",
        "operation": operation,
        "profile_count": len(names or []),
        "target_body": p.get("target_body"),
    }


def _create_polygon(p: dict) -> dict:
    x, y = p.get("center_x", 0), p.get("center_y", 0)
    return {
        "sketch": p.get("sketch_name") or "Sketch_mock_xy",
        "sides": p.get("sides", 6),
        "radius": p.get("radius", 1),
        "model_center": [x, y, 0.0],
        **_sketch_plane_fields([p.get("center_z", 0)]),
    }


def _draw_circles(p: dict) -> dict:
    count = p.get("count", 1)
    return {
        "sketch": p.get("sketch_name") or "Sketch_mock_xy",
        "added": count,
        "total_curves": count,
        "radius": p.get("radius", 1),
        "spacing": p.get("spacing", 1),
        "axis": p.get("axis", "x"),
    }


def _draw_arc(p: dict) -> dict:
    return {
        "sketch": p.get("sketch_name") or "Sketch_mock_xy",
        "sweep_angle": p.get("sweep_angle", 90),
        "model_center": [p.get("center_x", 0), p.get("center_y", 0), 0.0],
        **_sketch_plane_fields([p.get("center_z", 0), p.get("start_z", 0)]),
    }


def _create_hole(p: dict) -> dict:
    diameter = p.get("diameter", 0.5)
    return {
        "feature_name": "Hole1",
        "diameter": diameter,
        "depth": p.get("depth", 1),
        "actual_diameter": diameter,
        # z is mock's placeholder, not solved from the chosen face as the add-in does.
        "resolved_center": [p.get("center_x", 0), p.get("center_y", 0), 0.0],
    }


def _rectangular_pattern(p: dict) -> dict:
    if refused := _body_name_error(p):
        return refused
    # The handler answers `feature_name`, `x_count` and `y_count` - not the body name or
    # a body count it never computes, which an agent would read back as a fact.
    return {
        "feature_name": "RectangularPattern_mock",
        "x_count": p.get("x_count", 1),
        "y_count": p.get("y_count", 1),
    }


def _circular_pattern(p: dict) -> dict:
    if refused := _body_name_error(p):
        return refused
    # "z" mirrors circular_pattern's own default in handler_features.
    axis_refusal = construction_axis_name_refusal(p.get("axis", "z"))
    if axis_refusal is not None:
        return _refusal_error(axis_refusal)
    # The handler answers `feature_name`, `count` and `total_angle` - not the body name
    # or the axis it was given, which an agent would then read back as a fact.
    return {
        "feature_name": "CircularPattern_mock",
        "count": p.get("count", 3),
        "total_angle": p.get("total_angle", 360),
    }


# ── assembly tools ────────────────────────────────────────────────────


def _create_component(p: dict) -> dict:
    return {"created": True, "name": p.get("name", "Component1")}


#: The motion class and direction keys each joint type exposes, matching the
#: per-motion sets measured in ``handler_assembly`` and pinned by
#: ``tests/test_addon_joint_frame.py`` and the all-types parity test in
#: ``tests/test_mock.py``.  Mock has no geometry, so it fabricates the directions
#: from the requested axis rather than resolving a joint frame.
_MOCK_JOINT_MOTIONS: dict[str, tuple[str, tuple[str, ...]]] = {
    "rigid": ("RigidJointMotion", ()),
    "revolute": ("RevoluteJointMotion", ("rotationAxis",)),
    "slider": ("SliderJointMotion", ("slideDirection",)),
    "cylindrical": ("CylindricalJointMotion", ("rotationAxis",)),
    "pin_slot": ("PinSlotJointMotion", ("rotationAxis", "slideDirection")),
    "planar": (
        "PlanarJointMotion",
        ("normalDirection", "primarySlideDirection", "secondarySlideDirection"),
    ),
    "ball": ("BallJointMotion", ("pitchDirection", "yawDirection", "rollDirection")),
}
_MOCK_WORLD_AXES = {
    "x": [1.0, 0.0, 0.0],
    "y": [0.0, 1.0, 0.0],
    "z": [0.0, 0.0, 1.0],
}


def _add_joint(p: dict) -> dict:
    # The order is the handler's: the selector and axis refusals are raised before
    # anything reads the design, so a call with two faults earns the same sentence on
    # both sides.
    refusal = (
        joint_selector_refusal(p)
        or joint_axes_refusal(p)
        or components_differ_refusal(p)
        or joint_geometry_refusal(p)
    )
    if refusal is not None:
        return _refusal_error(refusal)
    joint_type = p.get("joint_type", "rigid")
    motion, direction_keys = _MOCK_JOINT_MOTIONS[joint_type]
    axis = (
        _MOCK_WORLD_AXES[p.get("axis", "x").lower()]
        if direction_keys
        else [1.0, 0.0, 0.0]
    )
    return {
        "created": True,
        "joint_name": "Joint_mock",
        "joint_type": joint_type,
        "motion": motion,
        "snapped": False,
        "moved_components": {},
        "joint_origin": [0.0, 0.0, 0.0],
        "primary_axis": [0.0, 0.0, 1.0],
        "axis_world": None if joint_type == "rigid" else list(axis),
        "directions": {key: list(axis) for key in direction_keys},
    }


# value_kind -> (motion, attribute, unit), mirroring what the add-in resolves
# from the joint's motion type. The mock holds no design, so it resolves from the
# kind; a rotationValue/degrees pair for every kind would give the slide values,
# which are lengths in centimetres, the wrong unit.
_MOCK_JOINT_VALUES: dict[str, tuple[str, str, str]] = {
    "rotation": ("RevoluteJointMotion", "rotationValue", "deg"),
    "slide": ("SliderJointMotion", "slideValue", "cm"),
    "primary_slide": ("PlanarJointMotion", "primarySlideValue", "cm"),
    "secondary_slide": ("PlanarJointMotion", "secondarySlideValue", "cm"),
    "pitch": ("BallJointMotion", "pitchValue", "deg"),
    "yaw": ("BallJointMotion", "yawValue", "deg"),
    "roll": ("BallJointMotion", "rollValue", "deg"),
}
_MOCK_JOINT_DEFAULT = ("RevoluteJointMotion", "rotationValue", "deg")


def _set_joint_value(p: dict) -> dict:
    value_kind = p.get("value_kind")
    motion, attribute, unit = _MOCK_JOINT_VALUES.get(
        value_kind or "", _MOCK_JOINT_DEFAULT
    )
    return {
        "joint_name": p.get("joint_name", "Joint_mock"),
        "motion": motion,
        "value_kind": value_kind,
        "attribute": attribute,
        "value": p.get("value", 0),
        "units": unit if unit == "cm" else p.get("units", "deg"),
        "read_back": p.get("value", 0),
        "applied": True,
    }


def _list_components(_p: dict) -> dict:
    """The add-in's rows, without its design: names come from the mock scene.

    ``occurrence`` is the qualifier a component placed twice needs, so it is modelled
    here even though mock resolves no bodies - the refusal that sends a caller to this
    call has to name something this call reports.
    """
    components = [
        {
            "name": "RootComponent",
            "occurrence": None,
            "is_root": True,
            "is_visible": True,
        },
        {
            "name": "SubComponent1",
            "occurrence": "SubComponent1:1",
            "is_root": False,
            "is_visible": True,
        },
    ]
    return {"components": components, "count": len(components)}


# ── export tools ──────────────────────────────────────────────────────


def _export_step(p: dict) -> dict:
    if refused := _body_name_error(p):
        return refused
    name = p.get("body_name", "Body1")
    path = p.get("file_path", f"~/Desktop/{name}.step")
    return {"body_name": name, "file_path": path}


def _export_f3d(p: dict) -> dict:
    path = p.get("file_path", "~/Desktop/MockDesign.f3d")
    return {"exported": True, "file_path": path}


def _export_view_sheet(p: dict) -> dict:
    views = p.get("views") or ["iso", "front", "top", "right"]
    size = p.get("image_size") or [1200, 900]
    out = p.get("output_dir", "~/Desktop/MockDesign_views_mock")
    title = p.get("title", "MockDesign")
    return {
        "html_path": f"{out}/view_sheet.html",
        "output_dir": out,
        "title": title,
        "image_size": list(size),
        "views": [{"view": v, "path": f"{out}/{v}.png"} for v in views],
    }


def _export(p: dict) -> dict:
    # Both checks are the add-in's, in its order: no usable format is judged before
    # the body the format would need.  ``export_stl``/``export_step`` refuse an empty
    # body name themselves, through ``_body_by_name``.
    for refusal in (export_target_refusal(p), export_body_refusal(p)):
        if refusal is not None:
            return _refusal_error(refusal)
    fmt = (p.get("format") or "").lower()
    path = p.get("file_path", "")
    if not fmt and path:
        fmt = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    name = p.get("body_name", "Body1")
    return {
        "exported": True,
        "format": fmt or "f3d",
        "body": name,
        "file_path": path or f"~/Desktop/{name}.{fmt or 'f3d'}",
    }


def _import_mesh(p: dict) -> dict:
    if refused := import_mesh_step_refusal(p):
        return _refusal_error(refused)
    path = p.get("file_path", "/tmp/mesh.stl")
    units = p.get("units", "mm")
    component = p.get("component_name") or "RootComponent"
    return {
        "imported": True,
        "file_path": path,
        "mesh_name": "MeshBody_mock",
        "component": component,
        "units": units,
        "bounding_box": {
            "min": [0.0, 0.0, 0.0],
            "max": [10.0, 5.0, 2.0],
            "size": [10.0, 5.0, 2.0],
        },
    }


def _import_step(p: dict) -> dict:
    """The handler's keys, with placeholder names for what only Fusion can report.

    Mock looks at no file: the shared rule judges the path's shape (blank or wrong
    extension), the existence check is real mode's alone - see
    ``MOCK_DIVERGENCES["import_path_not_checked"]``.
    """
    if refused := import_step_refusal(p):
        return _refusal_error(refused)
    target = p.get("component_name") or "RootComponent"
    return {
        "imported": True,
        "file_path": p["file_path"].strip(),
        "target_component": target,
        "component": "Imported1",
        "occurrence": "Imported1:1",
        "bodies": ["Body1"],
        "body_count": 1,
        "bounding_box": {
            "min": [0.0, 0.0, 0.0],
            "max": [1.0, 1.0, 1.0],
            "size": [1.0, 1.0, 1.0],
        },
    }


def _create_box_parametric(p: dict) -> dict:
    # The add-in refuses a non-finite dimension or extent at method entry, so
    # mock mode must not report success for a value Fusion would never accept.
    for key in ("length", "width", "height", "origin_x", "origin_y", "origin_z"):
        refusal = _non_finite_error(p.get(key, 0))
        if refusal is not None:
            return refusal
    return {
        "created": True,
        "body_name": p.get("body_name") or "BoxParametric_mock",
        "feature_name": "Extrude_mock",
        "sketch_name": "Sketch_mock",
        "length": p.get("length", 1),
        "width": p.get("width", 1),
        "height": p.get("height", 1),
        "origin": [
            p.get("origin_x", 0),
            p.get("origin_y", 0),
            p.get("origin_z", 0),
        ],
        "plane": p.get("plane", "xy"),
        "component": p.get("component_name") or "RootComponent",
    }


# ── parameter tools ───────────────────────────────────────────────────


def _get_parameters(_p: dict) -> dict:
    parameters = [
        {
            "name": "width",
            "value": 1.0,
            "expression": "10.0 mm",
            "unit": "mm",
            "comment": "",
        },
        {
            "name": "height",
            "value": 0.5,
            "expression": "5.0 mm",
            "unit": "mm",
            "comment": "",
        },
    ]
    return {"parameters": parameters, "count": len(parameters)}


def _create_parameter(p: dict) -> dict:
    value = p.get("value", 0)
    # The addon refuses Infinity/NaN before either ValueInput factory, so mock
    # mode refuses them too instead of returning an "inf mm" expression.
    error = _non_finite_error(value)
    if error is not None:
        return error
    # The addon trims the unit and treats blank as unitless; mirror both so
    # mock and real modes agree. "unit" is required by the schema, so the
    # default only covers a caller that omitted it entirely.
    unit = ("mm" if p.get("unit") is None else p["unit"]).strip()
    return {
        "created": True,
        "name": p.get("name", "param1"),
        "value": value,
        "unit": unit,
        "expression": f"{value} {unit}" if unit else f"{value}",
    }


def _set_parameter(p: dict) -> dict:
    error = _non_finite_error(p.get("value", 0))
    if error is not None:
        return error
    # The real handler reports the unit the target parameter already declares
    # and the expression Fusion stored. Mock mode holds no design, so it
    # cannot know either -- report null rather than invent "mm".
    return {
        "updated": True,
        "name": p.get("name", "param1"),
        "value": p.get("value", 0),
        "unit": None,
        "expression": None,
    }


def _delete_parameter(p: dict) -> dict:
    return {"name": p.get("name", "param1"), "deleted": True}


# ── sketch constraints & dimensions ───────────────────────────────────


def _point_index_error(p: dict, field: str) -> dict | None:
    """The point-index check mock mode can make without a sketch, or None.

    A point index names ``sketch.sketchPoints``, not the curves.  Mock mode has no
    sketch to count either, so only the shapes that are invalid in every sketch are
    refused - a fractional, boolean or negative index.  The message says "point
    index" so the point hints rule answers it; the negative form also matches the
    curve rule, which the point rule precedes.
    """
    index = p.get(field)
    if index is None:
        return None
    if isinstance(index, bool) or not isinstance(index, int):
        return _mock_error(f"{field} must be a whole-number point index, got {index!r}")
    if index < 0:
        return _mock_error(
            f"{field} {index} is outside sketch '{p.get('sketch_name', 'Sketch1')}'"
            " - point indices are 0-based, and a negative one is refused rather "
            "than wrapped"
        )
    return None


def _curve_index_error(p: dict, fields: tuple[str, ...]) -> dict | None:
    """The index checks the add-in makes before it reads a sketch, or None.

    Mock mode has no sketch, so it cannot know whether an index is past the end -
    but a negative index, a fractional one and a boolean are invalid in *every*
    sketch, and the handler refuses them before it touches geometry.  Echoing one
    would teach a sequence Fusion answers differently: ``-1`` wraps to the last
    curve, so a caller of ``-1`` dimensioned the last curve and got ``ok: true``
    (measured live).

    Every mock handler that takes a curve index calls this - the six the add-in
    guards - so mock mode cannot answer ``ok`` for an index real mode refuses.
    """
    for field in fields:
        index = p.get(field)
        if index is None:
            continue
        if isinstance(index, bool) or not isinstance(index, int):
            return _mock_error(
                f"{field} must be a whole-number curve index, got {index!r}"
            )
        if index < 0:
            return _mock_error(
                f"{field} {index} is outside sketch '{p.get('sketch_name', 'Sketch1')}'"
                " - curve indices are 0-based, and a negative one is refused "
                "rather than wrapped"
            )
    return None


def _add_constraint(p: dict) -> dict:
    # First, because the handler refuses it before it reads a sketch: a symmetry call
    # short of its mirror line is a parameter problem, not a sketch one.
    if symmetry := symmetry_line_refusal(p):
        return _refusal_error(symmetry)
    refused = _entity_shape_error(
        p, "constraint", _CONSTRAINT_NEEDS_TWO, "constraint_type"
    )
    if refused is not None:
        return refused
    kind = p.get("constraint_type")
    if isinstance(kind, str) and kind in _CONSTRAINT_POINT_FIRST:
        refused = _point_index_error(p, "entity_one")
        if refused is None:
            refused = _curve_index_error(p, ("entity_two", "symmetry_line"))
    else:
        refused = _curve_index_error(p, ("entity_one", "entity_two", "symmetry_line"))
    if refused is not None:
        return refused
    return {
        "sketch": p.get("sketch_name") or "Sketch1",
        "constraint_type": p.get("constraint_type", "coincident"),
    }


def _auto_constrain(p: dict) -> dict:
    return {
        "sketch": p.get("sketch_name", "Sketch1"),
        "is_fully_constrained": True,
        "constraints_added": 4,
        "dimensions_added": 2,
        "entities_moved": 0,
        "result_option": p.get("result_option", 1),
    }


#: Which entities each dimension type needs.  The add-in's table, mirrored: mock
#: mode is where an agent develops the sequence it replays, so a shape real mode
#: refuses must not come back ``ok`` here.  A parity test drives both.
_DIMENSION_NEEDS_TWO: dict[str, bool] = {
    "distance": True,
    "horizontal": True,
    "vertical": True,
    "angular": True,
    "radial": False,
    "diameter": False,
}

#: The constraints whose ``entity_one`` indexes the sketch's POINTS rather than its
#: curves, mirroring the handler's ``_CONSTRAINT_ENTITIES``; a parity test keeps
#: the two in step.
_CONSTRAINT_POINT_FIRST: tuple[str, ...] = ("midpoint", "coincident")

#: The same for constraints: every type needs ``entity_two`` except these three.
_CONSTRAINT_NEEDS_TWO: dict[str, bool] = {
    "coincident": True,
    "parallel": True,
    "perpendicular": True,
    "tangent": True,
    "equal": True,
    "fix": False,
    "horizontal": False,
    "vertical": False,
    "concentric": True,
    "collinear": True,
    "smooth": True,
    "midpoint": True,
    "symmetry": True,
}


def _entity_shape_error(
    p: dict, tool: str, table: dict[str, bool], type_field: str
) -> dict | None:
    """The entity-count check the add-in makes per type, or None.

    Mock mode has no sketch, so it cannot know an index is past the end - but it
    does know which types take one entity and which take two, and that is a shape
    check, not a geometry one.  ``addParallel(e1, None)`` reaches Fusion and reports
    success; mock mode should not teach the same call.
    """
    kind = p.get(type_field)
    needs_two = table.get(kind) if isinstance(kind, str) else None
    if needs_two is None:
        return {
            "ok": False,
            "error_kind": "INVALID_INPUT",
            "error_message": (
                f"Unknown {type_field.replace('_type', '')} type: {kind} "
                f"(expected one of {', '.join(sorted(table))})"
            ),
            "hints": [f"Choose one of: {', '.join(sorted(table))}."],
        }
    if p.get("entity_one") is None:
        return {
            "ok": False,
            "error_kind": "INVALID_INPUT",
            "error_message": (
                f"a {kind} {tool} needs entity_one - mock mode has no sketch, so "
                "the index itself is not checked here"
            ),
            "hints": ["Pass entity_one: every type takes a first entity."],
        }
    if needs_two and p.get("entity_two") is None:
        return {
            "ok": False,
            "error_kind": "INVALID_INPUT",
            "error_message": (
                f"a {kind} {tool} needs entity_two - mock mode has no sketch, so "
                "the index itself is not checked here"
            ),
            "hints": ["Pass entity_two: this type takes two entities."],
        }
    return None


def _add_dimension(p: dict) -> dict:
    refusal = _entity_shape_error(
        p, "dimension", _DIMENSION_NEEDS_TWO, "dimension_type"
    ) or _curve_index_error(p, ("entity_one", "entity_two"))
    if refusal is not None:
        return refusal
    return {
        "sketch": p.get("sketch_name") or "Sketch1",
        "dimension_type": p.get("dimension_type", "distance"),
        "value": p.get("value", 1.0),
    }


# ── construction geometry ─────────────────────────────────────────────


def _create_construction_plane(p: dict) -> dict:
    refusal = construction_plane_tangent_refusal(p)
    if refusal is None:
        # Judged for every method, as the handler does: the angle and tangent branches
        # both interpolate `angle` into a "deg" expression.
        refusal = construction_plane_angle_refusal(p)
    if refusal is None and p.get("method") == "three_points":
        # The add-in builds a Point3D per point on this branch only, so the points an
        # offset or midplane call leaves unset are not judged.
        refusal = point3d_refusal(
            {
                "point_one": p.get("point_one"),
                "point_two": p.get("point_two"),
                "point_three": p.get("point_three"),
            }
        )
    if refusal is not None:
        return _refusal_error(refusal)
    if p.get("method") == "tangent":
        # The tangent branches name a body, and `_body_by_name` refuses an empty name
        # before Fusion is asked - and *before* the plane is resolved, which is the
        # handler's order too.  The same split the axis makes for its body branches.
        refused = _body_name_error(p)
        if refused is not None:
            return refused
    # Only the names the chosen branch resolves, in the handler's order: an unset one
    # is refused by the add-in ('' and None alike) and a name belonging to another
    # branch was never looked up.  A tangent call with a point never reads `plane` -
    # the point form takes none - so asking here would invent a fault.
    by_method: dict[str, tuple[str, ...]] = {
        "offset": ("plane",),
        "angle": ("plane",),
        "midplane": ("plane_one", "plane_two"),
        "tangent": () if p.get("point_one") is not None else ("plane",),
    }
    if p.get("method") == "angle":
        # The handler judges the same three names in this order: the angle (already
        # judged above, for every method), then the axis ``setByAngle`` resolves first,
        # then the plane.  A call carrying two faults must get the *same* sentence from
        # both sides - the order, not just the rules, is part of the contract.
        # `or "x"` mirrors the handler's fallback (handler_assembly, the angle branch).
        axis_refusal = construction_axis_name_refusal(p.get("edge_name") or "x")
        if axis_refusal is not None:
            return _refusal_error(axis_refusal)
    resolved = by_method.get(str(p.get("method")), ())
    for field in resolved:
        name_refusal = construction_plane_name_refusal(p.get(field))
        if name_refusal is not None:
            return _refusal_error(name_refusal)
    # The handler's keys, as for the axis: `plane_name` was never one of them.
    return {
        "created": True,
        "name": "ConstructionPlane_mock",
        "method": p.get("method", "offset"),
    }


def _create_construction_axis(p: dict) -> dict:
    if p.get("method") == "intersection":
        # The handler resolves both names through `_construction_plane`, so an unknown
        # one is refused before anything is created.
        for field in ("plane_one", "plane_two"):
            name_refusal = construction_plane_name_refusal(p.get(field))
            if name_refusal is not None:
                return _refusal_error(name_refusal)
    refusal = perpendicular_axis_refusal(p)
    if refusal is None and p.get("method") == "two_points":
        refusal = point3d_refusal(
            {
                "point_one": p.get("point_one"),
                "point_two": p.get("point_two"),
            }
        )
    if refusal is None and p.get("method") == "perpendicular_at_point":
        # One point, not two: the axis passes through it, normal to the face.
        refusal = point3d_refusal({"point_one": p.get("point_one")})
    if refusal is not None:
        return _refusal_error(refusal)
    if p.get("method") in ("edge", "perpendicular_at_point"):
        # The branches that name a body: the other two build from points or planes.
        refused = _body_name_error(p)
        if refused is not None:
            return refused
    # The handler's keys: `created`, the axis `name`, and the `method` it built from.
    # `axis_name` was a key no call ever returned.
    return {
        "created": True,
        "name": "ConstructionAxis_mock",
        "method": p.get("method", "two_points"),
    }


# ── splines ───────────────────────────────────────────────────────────


def _draw_spline(p: dict) -> dict:
    points = p.get("points", [])
    return {
        "sketch": p.get("sketch_name") or "Sketch_mock_xy",
        "spline_type": p.get("spline_type", "fit_points"),
        "points_count": len(points),
        "model_points": [[pt[0], pt[1], 0.0] for pt in points],
        **_sketch_plane_fields([pt[2] for pt in points if len(pt) > 2 and pt[2]]),
    }


# ── sketch curve operations ──────────────────────────────────────────


def _offset_curve(p: dict) -> dict:
    refused = _curve_index_error(p, ("curve_index",))
    if refused is not None:
        return refused
    return {
        "sketch": p.get("sketch_name") or "Sketch1",
        "offset_distance": p.get("offset_distance", 0.5),
    }


def _trim_curve(p: dict) -> dict:
    refused = _curve_index_error(p, ("curve_index",))
    if refused is not None:
        return refused
    return {"sketch": p.get("sketch_name") or "Sketch1", "trimmed": True}


def _extend_curve(p: dict) -> dict:
    refused = _curve_index_error(p, ("curve_index",))
    if refused is not None:
        return refused
    return {"sketch": p.get("sketch_name") or "Sketch1", "extended": True}


# ── advanced features ─────────────────────────────────────────────────


def _create_thread(p: dict) -> dict:
    if refused := _body_name_error(p):
        return refused
    is_internal = p.get("is_internal", False)
    requested_class = p.get("thread_class")
    return {
        "feature_name": "Thread1",
        "thread_type": p.get("thread_type", "ISO Metric profile"),
        "thread_designation": p.get("thread_designation", "M10x1.5"),
        # The same conditional default the handler applies: ISO 965 gives internal
        # threads 6H and external ones 6g.
        "thread_class": (
            requested_class
            if requested_class is not None
            else ("6H" if is_internal else "6g")
        ),
        "is_internal": is_internal,
        # Mock has no face to measure, so both diameters are unknown - null, not a
        # fabricated measurement (the add-in reads them off the face and ThreadInfo).
        "face_diameter_cm": None,
        "thread_diameter_cm": None,
    }


def _draft_faces(p: dict) -> dict:
    # The bind guard refuses a missing required argument in signature order:
    # body_name before angle.  Through ``_send`` the schema gate answers first in both
    # modes; a direct mock call answers the bind guard's sentence.  Of the bind guard's
    # checks, only key absence is mirrored here - a present non-number is the schema
    # gate's to refuse.  The split tools keep body_name_required_refusal for an absent
    # name, as other body commands do; this tool mirrors bind order because its
    # required angle already had to.
    if "body_name" not in p:
        return _refusal_error(missing_argument_refusal("draft_faces", "body_name"))
    if "angle" not in p:
        return _refusal_error(missing_argument_refusal("draft_faces", "angle"))
    if refused := _body_name_error(p):
        return refused
    if refused := _face_selector_error(p):
        return refused
    face_indices = p.get("face_indices")
    if face_indices is None:
        selection = p.get("face_selection")
        if selection is None:
            selection = "vertical"
        if selection not in FACE_SELECTIONS:
            return _mock_error(
                f"Unknown face_selection '{selection}' — use all/top/bottom/vertical"
            )
    plane_refusal = construction_plane_name_refusal(p.get("pull_direction_plane", "xy"))
    if plane_refusal is not None:
        return _refusal_error(plane_refusal)
    return {
        # The add-in's keys (handler_features.py::draft_faces): the feature it
        # created, not the body it was handed.  The name is fabricated because mock
        # resolves no features, the same shape as _move_body's Move1.
        "feature_name": "Draft1",
        "angle": p["angle"],
        # Mock resolves no faces for a coarse selection, so 4 is still the placeholder.
        "face_count": (
            len(dict.fromkeys(face_indices)) if face_indices is not None else 4
        ),
    }


def _split_body(p: dict) -> dict:
    # The handler treats an empty ``splitting_body`` as unset: it cuts with the plane.
    # The add-in's keys: the feature it created plus whichever of ``splitting_plane``
    # or ``splitting_body`` was used.  The name is fabricated, the same shape as
    # _move_body's Move1.
    if refused := _body_name_error(p):
        return refused
    reply = {"feature_name": "Split1"}
    splitting_body = p.get("splitting_body")
    if splitting_body:
        if refused := _body_name_error(p, "splitting_body"):
            return refused
        reply["splitting_body"] = splitting_body
        return reply
    splitting_plane = p.get("splitting_plane", "xy")
    plane_refusal = construction_plane_name_refusal(splitting_plane)
    if plane_refusal is not None:
        return _refusal_error(plane_refusal)
    reply["splitting_plane"] = splitting_plane
    return reply


def _split_face(p: dict) -> dict:
    # The add-in answers ``feature_name`` only; the name is fabricated because mock
    # resolves no features, the same shape as _move_body's Move1.
    if refused := _body_name_error(p):
        return refused
    # No face_selection argument on this tool, so a stray key must not earn the
    # conflict sentence the handler's bind would refuse as undeclared.
    if refused := _face_selector_error({"face_indices": p.get("face_indices")}):
        return refused
    plane_refusal = construction_plane_name_refusal(p.get("splitting_plane", "xy"))
    if plane_refusal is not None:
        return _refusal_error(plane_refusal)
    return {"feature_name": "SplitFace1"}


def _offset_faces(p: dict) -> dict:
    # The distance first, the order the handler raises in, and the sentence is the
    # rule's so a rehearsal reads what the add-in would say - except for a *direct*
    # call without the key, which the add-in refuses at the signature bind and only
    # this path reaches here; through ``_send`` the schema gate answers first, in both
    # modes.  `distance` is required by the schema, so 0.5 as a default was a number
    # nobody sent.  ``draft_faces`` answers the bind guard's sentence for an absent
    # ``body_name`` or ``angle`` (``missing_argument_refusal``); this older rule keeps
    # its own sentence for ``distance``.
    if refusal := offset_distance_refusal(p):
        return _refusal_error(refusal)
    if refused := _body_name_error(p):
        return refused
    if refused := _face_selector_error(p):
        return refused
    if p.get("face_indices") is None:
        selection = p.get("face_selection")
        if selection is None:
            selection = "top"
        if selection not in FACE_SELECTIONS:
            return _mock_error(
                f"Unknown face_selection '{selection}' — use all/top/bottom/vertical"
            )
    return {
        # The add-in's keys: it answers the feature it created, not the body it was
        # handed.  The name is fabricated because mock resolves no features, the same
        # shape as _move_body's Move1 - a key to read, not a name the timeline holds.
        "feature_name": "Offset1",
        "distance": p.get("distance"),
    }


def _scale_body(p: dict) -> dict:
    if refused := _body_name_error(p):
        return refused
    anchor = [p.get("anchor_x", 0), p.get("anchor_y", 0), p.get("anchor_z", 0)]
    # Both branches of the add-in: three factors switch it to non-uniform and the
    # reply names those instead of the unused uniform factor.
    factors = (p.get("scale_x"), p.get("scale_y"), p.get("scale_z"))
    if all(factor is not None for factor in factors):
        return {
            "feature_name": "Scale1",
            "scale_x": factors[0],
            "scale_y": factors[1],
            "scale_z": factors[2],
            "anchor": anchor,
            "reference_sketch": "ReferenceSketch_mock",
        }
    return {
        "feature_name": "Scale1",
        "scale": p.get("scale", 1.0),
        "anchor": anchor,
        "reference_sketch": "ReferenceSketch_mock",
    }


# ── direct primitives ────────────────────────────────────────────────


def _create_box(p: dict) -> dict:
    return {
        "created": True,
        "length": p.get("length", 1),
        "width": p.get("width", 1),
        "height": p.get("height", 1),
    }


def _create_cylinder(p: dict) -> dict:
    return {
        "created": True,
        "radius": p.get("radius", 1),
        "height": p.get("height", 1),
    }


def _create_sphere(p: dict) -> dict:
    return {
        "created": True,
        "radius": p.get("radius", 1),
    }


def _create_torus(p: dict) -> dict:
    return {
        "created": True,
        "major_radius": p.get("major_radius", 2),
        "minor_radius": p.get("minor_radius", 0.5),
    }


# ── assembly (extended) ──────────────────────────────────────────────


def _create_as_built_joint(p: dict) -> dict:
    # Order matches the handler's, as above.
    refusal = (
        joint_selector_refusal(p)
        or joint_axes_refusal(p)
        or components_differ_refusal(p)
        or as_built_geometry_refusal(p)
    )
    if refusal is not None:
        return _refusal_error(refusal)
    joint_type = p.get("joint_type", "rigid")
    motion = _MOCK_JOINT_MOTIONS[joint_type][0]
    return {
        "created": True,
        "joint_name": "AsBuiltJoint_mock",
        "joint_type": joint_type,
        "motion": motion,
        "kept_current_positions": True,
    }


def _create_rigid_group(p: dict) -> dict:
    refusal = rigid_group_size_refusal(p)
    if refusal is not None:
        return _refusal_error(refusal)
    names = p.get("component_names") or []
    return {"created": True, "component_count": len(names)}


# ── inspection / analysis ────────────────────────────────────────────


def _measure_distance(_p: dict) -> dict:
    return {
        "distance": 2.54,
        "point_one": [0, 0, 0],
        "point_two": [2.54, 0, 0],
    }


def _measure_angle(_p: dict) -> dict:
    return {"angle_degrees": 90.0}


def _get_physical_properties(p: dict) -> dict:
    if refused := _body_name_error(p):
        return refused
    return {
        "body_name": p.get("body_name", "Body1"),
        "component": None,
        "occurrence": None,
        # Mock's scene is one 1 cm^3 steel body, so its mass is
        # ``_MOCK_BODY_MASS_G`` in kilograms - the unit Fusion reports - and the
        # density is what that mass over that volume comes to.  This reply said
        # 0.785 beside the same density until #222.
        "mass": _MOCK_BODY_MASS_G / 1000.0,
        "volume": 1.0,
        "area": 6.0,
        "density": _MOCK_BODY_MASS_G / 1000.0,
        "center_of_mass": [0.5, 0.5, 0.5],
    }


def _create_section_analysis(p: dict) -> dict:
    return {
        "created": True,
        "analysis_name": "SectionAnalysis_mock",
        "plane": p.get("plane", "yz"),
        "offset": p.get("offset", 0),
    }


def _check_interference(_p: dict) -> dict:
    return {"interferences": [], "count": 0}


def _compare_meshes(p: dict) -> dict:
    return {
        "mesh_a": p.get("mesh_name_a", "Mesh1"),
        "mesh_b": p.get("mesh_name_b", "Mesh2"),
        "node_count": 1200,
        "min_deviation": -0.004,
        "max_deviation": 0.006,
        "mean_abs_deviation": 0.001,
        "rms_deviation": 0.0015,
        "max_abs_deviation": 0.006,
        "units": "cm",
    }


def _create_ucs(p: dict) -> dict:
    name = p.get("name", "UCS1")
    return {
        "name": name,
        "origin": [p.get("x", 0), p.get("y", 0), p.get("z", 0)],
        "angles_deg": [
            p.get("angle_x", 0),
            p.get("angle_y", 0),
            p.get("angle_z", 0),
        ],
        "reference_sketch": f"UCS_{name}_ref",
    }


def _set_color(p: dict) -> dict:
    if refused := _body_name_error(p):
        return refused
    r, g, b = p.get("red", 255), p.get("green", 0), p.get("blue", 0)
    alpha = round(p.get("opacity", 1.0) * 255)
    return {
        "body": p.get("body_name", "Body1"),
        "color": [r, g, b],
        "opacity": p.get("opacity", 1.0),
        "appearance": f"MCP_{r}_{g}_{b}_{alpha}",
    }


# ── appearance ────────────────────────────────────────────────────────


def _set_appearance(p: dict) -> dict:
    # A component name is resolved by ``_component_by_name``, not this lookup, so only
    # the two body-shaped targets are judged here.
    body_target = p.get("target_type", "body") in ("body", "face")
    if body_target and (refused := _body_name_error(p, "target_name")):
        return refused
    return {
        "applied": True,
        "target": p.get("target_name", "Body1"),
        "appearance": p.get("appearance_name", "Steel - Satin"),
    }


# ── project geometry ─────────────────────────────────────────────────


def _project_geometry(p: dict) -> dict:
    if refused := _body_name_error(p, "source_name"):
        return refused
    return {
        "sketch": p.get("sketch_name", "Sketch1"),
        "source": p.get("source_name", "Body1"),
        "projected_curves": 4,
        "is_linked": p.get("is_linked", True),
    }


# ── timeline control ─────────────────────────────────────────────────


#: The timeline mock mode rehearses against: four entries, the marker at the end.
_MOCK_TIMELINE = [f"Feature{index + 1}" for index in range(4)]


def _get_timeline(p: dict) -> dict:
    """The envelope ``get_timeline`` answers, over the mock's four entries."""
    limit = p.get("limit", 200)
    # Same expression as the handler's: 0 or None means "at least one", never a
    # different default, so a rehearsal cannot read a limit this call ignores.
    limit = 200 if limit is None else max(1, int(limit))
    items = [
        {
            "index": index,
            "name": name,
            "type": "ExtrudeFeature",
            "applied": True,
            "is_suppressed": False,
            "health": "healthy",
        }
        for index, name in enumerate(_MOCK_TIMELINE)
    ]
    return {
        "design_type": "parametric",
        "timeline_count": len(_MOCK_TIMELINE),
        "marker_position": len(_MOCK_TIMELINE),
        "marker_feature": _MOCK_TIMELINE[-1],
        "truncated": len(_MOCK_TIMELINE) > limit,
        "items": items[:limit],
        "note": (
            "mock mode keeps no marker state: this marker is always the end of the "
            "four-entry timeline, so a rehearsal of set_timeline_position is not "
            "visible here afterwards"
        ),
    }


def _timeline_selector_error(p: dict) -> dict | None:
    """The add-in's refusal of a ``set_timeline_position`` selector, or None.

    The choice is the caller's argument, not something Fusion decides, so mock mode
    judges it with the same function the handler does: echoing an accepted call here
    would rehearse a call the add-in refuses.
    """
    refusal = timeline_selector_refusal(p)
    if refusal is None:
        return None
    return _refusal_error(refusal)


def _timeline_position_error(p: dict, count: int) -> dict | None:
    """The add-in's refusal of a marker position outside ``0..count``, or None.

    A non-integer position is the selector rule's to refuse, so it answers None here
    rather than comparing a string against a range.
    """
    position = p.get("position")
    if isinstance(position, bool) or not isinstance(position, int):
        return None
    refusal = timeline_position_refusal(position, count)
    if refusal is None:
        return None
    return _refusal_error(refusal)


def _set_timeline_position(p: dict) -> dict:
    """The envelope ``set_timeline_position`` answers, over the mock's four entries."""
    if refused := _timeline_selector_error(p):
        return refused
    count = len(_MOCK_TIMELINE)
    name = p.get("feature_name")
    if name is not None:
        if name not in _MOCK_TIMELINE:
            return _refusal_error(
                Refusal(
                    "NAME_NOT_FOUND",
                    f"Feature '{name}' not found in timeline",
                    hints=(
                        "Call get_timeline for the timeline names and their indexes.",
                    ),
                )
            )
        # A name places the marker *after* the entry, so the entry stays applied.
        marker = _MOCK_TIMELINE.index(name) + 1
    else:
        if refused := _timeline_position_error(p, count):
            return refused
        asked = p.get("position")
        # The selector rule refused a non-integer position and the range rule above
        # refused one outside 0..count, so what is left is a whole number in range.
        assert isinstance(asked, int) and not isinstance(asked, bool)
        marker = asked
    previous = count
    return {
        "moved": marker != previous,
        "previous_marker_position": previous,
        "marker_position": marker,
        "direction": (
            "none" if marker == previous else "back" if marker < previous else "forward"
        ),
        "timeline_count": count,
        "index": marker - 1 if marker else None,
        "feature_at_cursor": _MOCK_TIMELINE[marker - 1] if marker else None,
        "bodies_visible": 1 if marker else 0,
        "note": (
            "mock mode keeps no marker state: previous_marker_position is always the "
            "end of its four-entry timeline, and a repeated call is not modelled"
        ),
    }


def _delete_selector_error(p: dict) -> dict | None:
    """The add-in's refusal of a ``delete_feature`` selector, or None."""
    refusal = delete_selector_refusal(p)
    if refusal is None:
        return None
    return _refusal_error(refusal)


def _delete_index_error(p: dict, count: int) -> dict | None:
    """The add-in's refusal of a delete index outside ``0..count - 1``, or None."""
    index = p.get("index")
    if isinstance(index, bool) or not isinstance(index, int):
        return None
    refusal = delete_index_refusal(index, count)
    if refusal is None:
        return None
    return _refusal_error(refusal)


def _delete_feature(p: dict) -> dict:
    """The envelope ``delete_feature`` answers, over the mock's four entries.

    Mock mode keeps no state, so what it reports is the *judgement* the add-in makes
    plus the counts a last-entry delete produces.  A cascade is not simulated - the
    refusal is, because that is the branch a caller rehearses not to hit.
    """
    if refused := _delete_selector_error(p):
        return refused
    count = len(_MOCK_TIMELINE)
    name = p.get("feature_name")
    if name is not None:
        if name not in _MOCK_TIMELINE:
            return _refusal_error(
                Refusal(
                    "NAME_NOT_FOUND",
                    f"Feature '{name}' not found in timeline",
                    hints=(
                        "Call get_timeline for the timeline names and their indexes.",
                    ),
                )
            )
        # The add-in takes the first entry carrying the name; these are unique.
        target = _MOCK_TIMELINE.index(name)
    else:
        if refused := _delete_index_error(p, count):
            return refused
        asked = p.get("index")
        # The selector rule refused a non-integer index and the range rule above
        # refused one outside 0..count - 1, so what is left is an index in range.
        assert isinstance(asked, int) and not isinstance(asked, bool)
        target = asked
    followers = count - 1 - target
    if followers and not p.get("allow_cascade"):
        plural = "entry" if followers == 1 else "entries"
        return _refusal_error(
            Refusal(
                "INVALID_INPUT",
                f"'{_MOCK_TIMELINE[target]}' is followed by {followers} timeline "
                f"{plural}: deleting it can delete them too, which Fusion does "
                "silently and cannot undo.",
                hints=(
                    "delete_feature(allow_cascade=True) accepts that.",
                    "suppress_feature(feature_name) disables it reversibly instead.",
                    "get_timeline names the entries after it.",
                ),
            )
        )
    result = {
        "deleted": True,
        "feature": _MOCK_TIMELINE[target],
        "index": target,
        "timeline_count_before": count,
        "timeline_count_after": count - 1,
        "also_deleted": [],
    }
    if not followers:
        # Only a last-entry delete is modelled: the marker sits at the end of the mock
        # timeline, so deleting the entry it follows pulls it back — measured on
        # 2706.1.17, 5 -> 4 on a 5-entry timeline.
        result["previous_marker_position"] = count
        result["marker_position"] = count - 1
        result["bodies_visible"] = 1 if count - 1 else 0
    else:
        # A cascade is not simulated, so say which of these numbers are fictions rather
        # than inventing them silently: the marker fields are omitted, and the counts
        # below are the last-entry ones, not what a cascade would leave.
        result["note"] = (
            "mock mode does not simulate a cascade: also_deleted is empty and "
            "timeline_count_after is what deleting the last entry would give"
        )
    return result


def _suppress_feature(p: dict) -> dict:
    return {
        "suppressed": True,
        "feature": p.get("feature_name", "Feature1"),
    }


def _unsuppress_feature(p: dict) -> dict:
    return {
        "unsuppressed": True,
        "feature": p.get("feature_name", "Feature1"),
    }


# ── surface operations ──────────────────────────────────────────────


def _patch_surface(p: dict) -> dict:
    return {
        "feature_name": "SurfacePatch1",
        "continuity": p.get("continuity", "connected"),
    }


def _stitch_surfaces(p: dict) -> dict:
    # Every name is looked up, so one empty entry refuses the call.
    for name in p.get("body_names") or []:
        if refused := _body_name_error({"body_name": name}):
            return refused
    return {
        "feature_name": "SurfaceStitch1",
        "body_count": len(p.get("body_names") or []),
    }


def _thicken_surface(p: dict) -> dict:
    # The thickness first, the order the handler raises in, and the sentence is the
    # shared rule's - a 10**400 int is refused here where it used to echo back as a
    # success the add-in could not convert.  The body name follows, and only its shape
    # is judged here: a name Fusion would refuse is `BODY_NOT_FOUND` in real mode.  The
    # direction is judged after the name check, the order the handler's body lookup
    # gives it: a name the mock cannot answer for wins over the direction.
    if refusal := thickness_refusal(p):
        return _refusal_error(refusal)
    if refused := _body_name_error(p):
        return refused
    direction = p.get("direction", "symmetric")
    refusal = direction_refusal(direction)
    if refusal is not None:
        return _refusal_error(refusal)
    return {
        "feature_name": "Thicken1",
        "thickness": p.get("thickness"),
        "direction": direction,
    }


def _ruled_surface(p: dict) -> dict:
    # The body is looked up before the rule_type is judged, so that refusal wins.
    if refused := _body_name_error(p):
        return refused
    # The handler refuses an unknown rule_type; a mock that echoed it with ok:true
    # would let an agent rehearse a call Fusion rejects (mock.py's own rule).
    rule_type = p.get("rule_type", "normal")
    refusal = rule_type_refusal(rule_type)
    if refusal is not None:
        return _refusal_error(refusal)
    return {
        "feature_name": "SurfaceRuled1",
        "distance": p.get("distance", 1.0),
        "rule_type": rule_type,
    }


def _trim_surface(p: dict) -> dict:
    # The handler looks the body up before it judges the tool, so an empty name
    # refuses here too; the tool choice and the cell selector are parameter-only.
    if refused := _body_name_error(p):
        return refused
    if tool_refusal := surface_tool_refusal(
        {"tool_name": p.get("tool_name"), "tool_plane": p.get("tool_plane")}
    ):
        return _refusal_error(tool_refusal)
    if self_refusal := trim_self_refusal(
        {"body_name": p.get("body_name"), "tool_name": p.get("tool_name")}
    ):
        return _refusal_error(self_refusal)
    # ``p``, not a rebuilt dict: an absent ``keep_cells`` is not a ``null`` one.
    if cells_refusal := keep_cells_refusal(p):
        return _refusal_error(cells_refusal)
    # The rule above admitted these, so ``cell_index`` cannot answer None here.  The
    # set and the sort are the add-in's: it replies ``sorted(kept)``, where ``kept``
    # is a set, so a repeated or reversed index answers once and in order on both
    # sides.  The conversion is what makes mock's reply carry ints as the add-in's does.
    # ``keep_cells_refusal`` refused every value ``cell_index`` cannot read, so the
    # filter only narrows the type.
    kept = sorted(
        {
            index
            for index in map(cell_index, p.get("keep_cells") or [0])
            if index is not None
        }
    )
    return {
        "feature_name": "SurfaceTrim1",
        "body_name": p.get("body_name", "Surface1"),
        # Mock has no geometry to split, so the count is a shape, not a claim: one
        # cell survives per index plus the one a trim has to remove.
        "cells": len(kept) + 1,
        "kept_cells": kept,
    }


# ── sheet metal ─────────────────────────────────────────────────────


def _create_base_flange(p: dict) -> dict:
    return {
        "feature_name": "BaseFlange1",
        "body": "Body1",
        "is_sheet_metal": True,
        "sheet_metal_rule": "Steel",
        "sketch": p.get("sketch_name") or "Sketch_mock_xy",
    }


def _create_flange(p: dict) -> dict:
    if refused := _body_name_error(p):
        return refused
    return {
        "feature_name": "Flange1",
        "distance": p.get("distance", 1.0),
        "angle": p.get("angle", 90),
    }


def _create_bend(p: dict) -> dict:
    if refused := _body_name_error(p):
        return refused
    return {
        "feature_name": "Bend1",
        "angle": p.get("angle", 90),
        "line_position": p.get("line_position", "center"),
    }


def _flat_pattern(p: dict) -> dict:
    if refused := _body_name_error(p):
        return refused
    return {
        "feature_name": "FlatPattern1",
    }


def _unfold(p: dict) -> dict:
    if refused := _body_name_error(p):
        return refused
    return {
        "feature_name": "Unfold1",
    }


# ── CAM / manufacturing ─────────────────────────────────────────────


def _cam_create_setup(p: dict) -> dict:
    # The add-in calls require_finite on all three offsets before it looks up the
    # body or touches the CAM tree, so mock mode must not report a setup Fusion
    # would refuse.  Mock mode is where an agent develops the sequence it replays.
    for key in ("stock_offset_sides", "stock_offset_top", "stock_offset_bottom"):
        refusal = _non_finite_error(p.get(key, 0))
        if refusal is not None:
            return refusal
    # The stock vocabulary is judged before the body, as the handler does: it is a
    # pure enum, and a typo must not describe a setup Fusion would never create. Its own
    # name, because a ``Refusal`` and the envelope below are different types.
    if stock_refusal := cam_stock_mode_refusal(p):
        return _refusal_error(stock_refusal)
    # The body is looked up before the operation type is mapped, so that wins.
    if refused := _body_name_error(p):
        return refused
    # The handler maps the string onto adsk.cam.OperationTypes and refuses
    # anything it does not know, before an operation object exists.  Echoing an
    # arbitrary string described a setup Fusion would never create.
    operation_type = p.get("operation_type", "milling")
    if operation_type not in ("milling", "turning", "cutting"):
        return _mock_error(
            f"Unknown operation_type '{operation_type}' — use milling/turning/cutting"
        )
    # The handler's keys, and the handler's *values*: Fusion's id for the mode
    # (`from_solid` -> `solid`), and the three offsets under Fusion's own parameter
    # names - but only when they are non-zero, which is the handler's own guard.
    stock: dict = {"stock_mode": CAM_STOCK_MODES[p.get("stock_mode", "relative_box")]}
    for argument, parameter in (
        ("stock_offset_sides", "job_stockOffset"),
        ("stock_offset_top", "job_stockOffsetTop"),
        ("stock_offset_bottom", "job_stockOffsetBottom"),
    ):
        if p.get(argument):
            stock[parameter] = p[argument]
    return {
        "name": p.get("name", "Setup1"),
        "body": p.get("body_name", "Body1"),
        "operation_type": operation_type,
        "stock_applied": stock,
    }


#: The tool numbers mock mode's document library holds.  One tool, because a fake
#: cannot model what a caller's Fusion document holds - and a number it does not hold is
#: answered with the sentence the handler would give for that same list.
DOCUMENT_TOOL_LIBRARY = (1,)


def _cam_create_operation(p: dict) -> dict:
    # Same order as the handler: the numeric guards fire before the refusals, and every
    # refusal fires before an operation exists.  Tool arguments are judged from the
    # parameters alone, so a mock rehearsal refuses what Fusion demands rather than
    # describing an operation the add-in would never create.
    for key in (
        "tool_number",
        "tool_diameter",
        "tool_length",
        "tool_flutes",
        "stepdown",
        "stepover",
        "feed_rate",
        "spindle_speed",
    ):
        refusal = _non_finite_error(p.get(key))
        if refusal is not None:
            return refusal
    selector_refusal = (
        cam_strategy_refusal(p) or cam_geometry_refusal(p) or cam_tool_refusal(p)
    )
    if selector_refusal is not None:
        return _refusal_error(selector_refusal)
    # A number alone selects from the document library, so a miss is the library's
    # answer and not a shape fault.
    if p.get("tool_diameter") is None and p.get("tool_json") is None:
        library_refusal = cam_library_tool_refusal(
            p.get("tool_number"), DOCUMENT_TOOL_LIBRARY
        )
        if library_refusal is not None:
            return _refusal_error(library_refusal)
    result = {
        "name": p.get("name", "Operation1"),
        "setup": p.get("setup_name", "Setup1"),
        "strategy": p.get("strategy", "contour2d"),
    }
    if p.get("checkpoint"):
        # The handler's keys, with mock's own reason: it has no document to save, and
        # a checkpoint that refused would be a new way for the call to fail.
        result.update(
            {
                "saved_before": False,
                "checkpoint_skipped": "mock has no document to save",
            }
        )
    if p.get("face_indices"):
        strategy = p.get("strategy")
        result["geometry"] = {
            "parameter": (
                CAM_GEOMETRY_PARAMETERS.get(strategy)
                if isinstance(strategy, str)
                else None
            ),
            "face_indices": list(p["face_indices"]),
        }
    # The tool keys use the handler's spelling, because that is what an agent rehearses
    # here and then reads against Fusion.
    if p.get("tool_diameter") is not None:
        # Only the key the handler always answers: its description is a read-back
        # from Fusion, so live it may be absent - and the string would not match this
        # placeholder anyway (``#1 Ø6mm Flat Endmill``).
        result["tool"] = {"diameter_cm": p["tool_diameter"]}
    elif p.get("tool_json") is not None:
        # The handler reads the created tool back for its description and may answer
        # this same empty object, so mock mode promises nothing it cannot know: a
        # rehearsal that indexed ``result["tool"]["description"]`` here would break
        # live for a JSON Fusion declines to describe.
        result["tool"] = {}
    elif p.get("tool_number") is not None:
        # A number on its own selects a library tool. The handler also answers its
        # description, read back from Fusion - which a fake cannot know, so this
        # promises only the two keys the call itself settles.
        result["tool"] = {"number": p["tool_number"], "from_library": True}
    else:
        result["tool"] = None
        result["tool_warning"] = CAM_NO_TOOL_WARNING
    # The handler answers these under Fusion's own parameter names, and only for the
    # values it was given - so an agent that rehearses ``parameters_applied`` reads the
    # same keys live. ``coolant`` defaults to flood in both, so a live success carries
    # ``tool_coolant`` too.
    applied: dict = {}
    for argument, parameter in (
        ("stepdown", "maximumStepdown"),
        ("stepover", "maximumStepover"),
        ("feed_rate", "tool_feedCutting"),
        ("spindle_speed", "tool_spindleSpeed"),
    ):
        if p.get(argument) is not None:
            applied[parameter] = p[argument]
    coolant = p.get("coolant", "flood")
    if coolant is not None:
        applied["tool_coolant"] = coolant
    if applied:
        result["parameters_applied"] = applied
    return result


def _cam_generate_toolpath(p: dict) -> dict:
    # The add-in refuses a call with no target before it looks up the CAM product, so
    # mock mode must not report a toolpath a call never asked for.
    if refusal := cam_target_refusal(p):
        return _refusal_error(refusal)
    # The handler answers `generated` and `scope`, naming the setup (and the operation
    # when one was named). `toolpath_count` was never a handler key: an agent reading it
    # here got a KeyError live.
    if p.get("generate_all"):
        return {"generated": True, "scope": "all"}
    # When the caller named no setup but did name an operation, the handler resolves the
    # owning setup from the design. Mock has no design, so it answers the caller's name
    # or this placeholder - the *keys* are what a rehearsal reads.
    setup = p.get("setup_name", "Setup1")
    if p.get("operation_name"):
        return {
            "generated": True,
            "scope": "operation",
            "setup": setup,
            "operation": p["operation_name"],
        }
    return {"generated": True, "scope": "setup", "setup": setup}


def _cam_post_process(p: dict) -> dict:
    # Judged before the setup is named, as the handler judges it: a number no program
    # can carry is a pure parameter, and the post is never reached.
    if number_refusal := cam_program_number_refusal(p):
        return _refusal_error(number_refusal)
    setup = p.get("setup_name", "Setup1")
    post = p.get("post_processor", "fanuc")
    # The handler answers the folder (`output_folder`), the unit word (`units`) and the
    # program number the post will read; `output_file`/`output_units` were keys no call
    # ever returned. The default folder is resolved the way the handler resolves it, so
    # a rehearsal prints a real path.
    return {
        "setup": setup,
        "post_processor": post,
        "output_folder": p.get("output_folder")
        or os.path.join(os.path.expanduser("~"), "Desktop"),
        "units": p.get("output_units", "mm"),
        "program_number": p.get("program_number", DEFAULT_PROGRAM_NUMBER),
    }


def _cam_list_setups(_p: dict) -> dict:
    # `{name, operations, is_valid}` per setup and a top-level `count`, as the handler.
    return {
        "setups": [
            {
                "name": "Setup1",
                "operations": ["Face1", "2D Contour1"],
                "is_valid": True,
            },
        ],
        "count": 1,
    }


def _cam_list_operations(p: dict) -> dict:
    # `setup` (not `setup_name`), and each operation with the three keys the handler
    # reports - `strategy` was never one of them.
    operations = [
        {"name": "Face1", "has_toolpath": True, "is_valid": True},
        {"name": "2D Contour1", "has_toolpath": False, "is_valid": True},
    ]
    return {
        "setup": p.get("setup_name", "Setup1"),
        "operations": operations,
        "count": len(operations),
    }


def _cam_get_operation_info(p: dict) -> dict:
    # The handler's keys: `name`, the two validity flags, the tool (a read-back, so a
    # description) and the operation's own parameter map. The last two are *conditional*
    # live - an operation with no tool, or a shape without `parameters`, reports neither
    # - and mock cannot model that absence, so it always answers both.
    return {
        "name": p.get("operation_name", "Face1"),
        "is_valid": True,
        "has_toolpath": True,
        "tool": {"description": "Ø6mm flat (mock)"},
        # The parameter names measured on 2706 (roadmap item 6) and the feed ones the
        # handler writes. `strategy` is an Operation *property* live, not a parameter,
        # so it is not in here.
        "parameters": {
            "tool_diameter": "6.",
            "maximumStepdown": "0.1",
            "tool_feedCutting": "100.",
            "tool_spindleSpeed": "10000.",
        },
    }


# ── perception (viewport render) ─────────────────────────────────────

# 1x1 transparent PNG, enough to exercise the image-content code path.
_MOCK_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0l"
    "EQVR42mNkAAIAAAoAAv/lxKUAAAAASUVORK5CYII="
)


def _render_view(p: dict) -> dict:
    return {
        "view": p.get("view", "current"),
        "width": int(p.get("width", 1024)),
        "height": int(p.get("height", 768)),
        "image_format": "png",
        "image_base64": _MOCK_PNG_B64,
        "bytes": len(_MOCK_PNG_B64),
    }


def _report_issue(p: dict) -> dict:
    """Delegate to the real two-phase gate, in mock mode.

    ``_send`` intercepts ``report_issue`` before the mode split, so this entry
    serves a caller that goes straight to ``mock_command``.  It calls
    ``reporting.handle`` rather than answering a canned draft: the draft and the
    draft-id refusal are the feature, and a second copy of them in this module could
    disagree with the one an MCP client gets.  Mock mode files nothing real — the
    confirmed phase answers ``via: "mock"``.
    """
    return reporting.handle(p, mode="mock")


# ── default fallback ─────────────────────────────────────────────────


def _default_mock(p: dict) -> dict:
    return {"warning": "no mock handler for this command", "params_received": p}


# ── dispatch table ────────────────────────────────────────────────────


def _new_document(p: dict) -> dict:
    return {
        "created": True,
        "document": p.get("name", "Untitled"),
        "design_type": "parametric",
        "component": "Component1",
    }


_DISPATCH: dict[str, Any] = {
    "ping": _ping,
    "health": _health,
    "new_document": _new_document,
    "get_scene_info": _get_scene_info,
    "get_object_info": _get_object_info,
    "list_edges": _list_edges,
    "list_faces": _list_faces,
    "get_bounding_box": _get_bounding_box,
    "create_sketch": _create_sketch,
    "draw_rectangle": _draw_rectangle,
    "draw_circle": _draw_circle,
    "draw_line": _draw_line,
    "extrude": _extrude,
    "revolve": _revolve,
    "fillet": _fillet,
    "chamfer": _chamfer,
    "shell": _shell,
    "mirror": _mirror,
    "rename_body": _rename_body,
    "move_body": _move_body,
    "move_component": _move_component,
    "export_stl": _export_stl,
    "boolean_operation": _boolean_operation,
    "delete_all": _delete_all,
    "undo": _undo,
    "execute_code": _execute_code,
    "save_document": _save_document,
    "sweep": _sweep,
    "loft": _loft,
    "create_polygon": _create_polygon,
    "draw_circles": _draw_circles,
    "draw_arc": _draw_arc,
    "create_hole": _create_hole,
    "rectangular_pattern": _rectangular_pattern,
    "circular_pattern": _circular_pattern,
    "create_component": _create_component,
    "add_joint": _add_joint,
    "set_joint_value": _set_joint_value,
    "list_components": _list_components,
    "export_step": _export_step,
    "export_f3d": _export_f3d,
    "export_view_sheet": _export_view_sheet,
    "export": _export,
    "import_mesh": _import_mesh,
    "import_step": _import_step,
    "create_box_parametric": _create_box_parametric,
    "get_parameters": _get_parameters,
    "create_parameter": _create_parameter,
    "set_parameter": _set_parameter,
    "delete_parameter": _delete_parameter,
    # sketch constraints & dimensions
    "add_constraint": _add_constraint,
    "auto_constrain": _auto_constrain,
    "add_dimension": _add_dimension,
    # construction geometry
    "create_construction_plane": _create_construction_plane,
    "create_construction_axis": _create_construction_axis,
    # splines
    "draw_spline": _draw_spline,
    # sketch curve operations
    "offset_curve": _offset_curve,
    "trim_curve": _trim_curve,
    "extend_curve": _extend_curve,
    # advanced features
    "create_thread": _create_thread,
    "draft_faces": _draft_faces,
    "split_body": _split_body,
    "split_face": _split_face,
    "offset_faces": _offset_faces,
    "scale_body": _scale_body,
    # direct primitives
    "create_box": _create_box,
    "create_cylinder": _create_cylinder,
    "create_sphere": _create_sphere,
    "create_torus": _create_torus,
    # assembly (extended)
    "create_as_built_joint": _create_as_built_joint,
    "create_rigid_group": _create_rigid_group,
    # inspection / analysis
    "measure_distance": _measure_distance,
    "measure_angle": _measure_angle,
    "get_physical_properties": _get_physical_properties,
    "create_section_analysis": _create_section_analysis,
    "check_interference": _check_interference,
    "compare_meshes": _compare_meshes,
    "create_ucs": _create_ucs,
    "set_color": _set_color,
    # appearance
    "set_appearance": _set_appearance,
    # project geometry
    "project_geometry": _project_geometry,
    # timeline control
    "get_timeline": _get_timeline,
    "set_timeline_position": _set_timeline_position,
    "delete_feature": _delete_feature,
    "suppress_feature": _suppress_feature,
    "unsuppress_feature": _unsuppress_feature,
    # surface operations
    "patch_surface": _patch_surface,
    "stitch_surfaces": _stitch_surfaces,
    "thicken_surface": _thicken_surface,
    "ruled_surface": _ruled_surface,
    "trim_surface": _trim_surface,
    # sheet metal
    "create_base_flange": _create_base_flange,
    "create_flange": _create_flange,
    "create_bend": _create_bend,
    "flat_pattern": _flat_pattern,
    "unfold": _unfold,
    # CAM / manufacturing
    "cam_create_setup": _cam_create_setup,
    "cam_create_operation": _cam_create_operation,
    "cam_generate_toolpath": _cam_generate_toolpath,
    "cam_post_process": _cam_post_process,
    "cam_list_setups": _cam_list_setups,
    "cam_list_operations": _cam_list_operations,
    "cam_get_operation_info": _cam_get_operation_info,
    # design type safety
    "get_design_type": _get_design_type,
    "set_design_type": _set_design_type,
    # perception
    "render_view": _render_view,
    # diagnostics
    "report_issue": _report_issue,
}
