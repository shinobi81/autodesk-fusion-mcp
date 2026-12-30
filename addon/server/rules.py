"""
Validation both the add-in and mock mode apply before Fusion sees a parameter.

The handler refuses an input it can judge from the parameters alone — two edge
selectors at once, an index that is not a whole number, a ``target_body`` on a call
that builds a new body — and mock mode has no Fusion to refuse anything, so it has to
apply the same checks to answer with what the add-in would.  The messages live here
once, with the ``error_kind`` each one already carried.

Pure by design: no ``adsk``, no I/O, no import of the handler or of mock mode, so the
server package can import this file directly.

This file is canonical — the addon is installed into Fusion's AddIns folder at deploy
time and cannot import from the MCP server package, so
``src/autodesk_fusion_mcp/_rules.py`` imports this file by path (see
``src/autodesk_fusion_mcp/_canonical.py``) instead of copying it.
"""

from __future__ import annotations

import ast
import json
import math
import os
import traceback
from collections.abc import Collection, Iterable, Mapping
from typing import Any

# ``_hints.Refusal``, not ``from .hints import Refusal``: the add-in reloads these
# modules in place, and a by-name import would keep the class object that was
# imported first.  ``hints.classify`` tests ``isinstance(exc, Refusal)`` against the
# fresh class, so every refusal built here would fall back to the regex table - and
# that table answers the same today, so nothing would report the drift.
from . import hints as _hints

#: The four edge selectors ``fillet`` and ``chamfer`` accept.  ``tools.py`` advertises
#: this tuple as the schema enum and refuses nothing itself, so the validator owns the
#: set: a fifth selector is one edit here plus the branch that handles it.
EDGE_SELECTIONS = ("all", "top", "bottom", "vertical")

#: The four face selectors ``_select_faces`` accepts for ``draft_faces`` and
#: ``offset_faces``; ``shell`` takes top/bottom only.  ``tools.py`` advertises this
#: tuple as the schema enum for both tools, and ``test_schema_gate`` pins them to it,
#: so the schema enum and mock's accepted set name one set.
FACE_SELECTIONS = ("all", "top", "bottom", "vertical")

#: The formats ``export`` dispatches to, in the order ``tools.py`` advertises them.
#: ``stp`` is STEP's other extension; ``test_schema_gate`` pins the schema enum to this
#: tuple, so the gate and the validator refuse one set, not two.
EXPORT_FORMATS = ("stl", "step", "stp", "f3d")

#: The two extensions a STEP file carries.  ``import_step`` accepts both, and
#: ``import_mesh`` refuses both with the hint that names ``import_step`` - one tuple so
#: the two tools cannot disagree about what a STEP path looks like.
STEP_EXTENSIONS = (".step", ".stp")

#: The world axes ``move_component`` rotates about, in the order the schema advertises
#: them; ``tests/test_schema_gate.py`` pins the enum to this tuple.
COMPONENT_ROTATION_AXES = ("x", "y", "z")

#: The feature operations ``extrude``, ``revolve``, ``sweep`` and ``loft`` accept, in
#: the order ``tools.py`` advertises them.  ``tests/test_schema_gate.py`` pins the
#: shared ``_OPERATION`` enum to this tuple, and ``operation_refusal`` tests membership
#: against it - one set, not two - because the enum is a JSON literal that cannot
#: import this.
OPERATION_NAMES = ("new_body", "join", "cut", "intersect")

#: The operations ``boolean_operation`` accepts, in the order ``tools.py`` advertises.
BOOLEAN_OPERATIONS = ("join", "cut", "intersect")

#: The world axes both joint tools accept for ``axis`` and ``second_axis``.
JOINT_AXES = ("x", "y", "z")

#: The joint motions whose setter takes a second direction argument.
JOINT_SECOND_AXIS_TYPES = ("pin_slot", "ball")

#: The design types ``set_design_type`` accepts.
DESIGN_TYPES = ("parametric", "direct")

#: The directions ``extrude`` and ``thicken_surface`` accept, in the order ``tools.py``
#: advertises them.  ``test_schema_gate`` pins **both** schema enums to this one tuple
#: and ``direction_refusal`` tests membership against it, so the gate and the refusal
#: hold one set, not two - the enum is a JSON literal that cannot import this.
DIRECTION_NAMES = ("positive", "negative", "symmetric")

#: The joint types both joint tools accept: ``add_joint`` defaults an omitted one to
#: ``rigid``, ``create_as_built_joint`` requires it.  ``tools.py`` advertises this tuple
#: as the schema enum, and ``tests/test_addon_joints.py`` pins this tuple, that enum and
#: the handler's own ``_JOINT_MOTION_SETTERS`` to each other - so the gate and this
#: validator refuse one set, not one each.
JOINT_TYPES = (
    "rigid",
    "revolute",
    "slider",
    "cylindrical",
    "pin_slot",
    "planar",
    "ball",
)

#: The angular positions a joint origin takes on a cylindrical face.
JOINT_QUADRANTS = ("start", "quarter", "middle", "third_quarter")

#: The axial positions a joint origin takes on a cylindrical face.
JOINT_KEY_POINTS = ("start", "middle", "center", "end")


#: The CAM strategies ``cam_create_operation`` advertises, in Fusion's own spelling.
#: Measured on 2706.1.17 against ``setup.operations.compatibleStrategies`` (56 names).
#: Of the **fifteen** names this schema used to carry, **five** were Fusion's own -
#: ``face``, ``bore``, ``slot``, ``trace``, ``engrave`` - and ten were invented
#: (``2d_contour``, ``2d_pocket``, ``2d_adaptive``, ``3d_adaptive``, ``3d_pocket``,
#: ``3d_contour``, ``3d_scallop``, ``3d_parallel``, ``drilling``, ``thread_milling``),
#: which Fusion refused with ``3 : Unknown strategy``.  The five 2D/3D names here are
#: the ones this tool now drives geometry for; a caller that needs one of the other 46
#: can name it through ``execute_code``, and the refusal says so.
CAM_STRATEGIES = (
    "face",
    "bore",
    "slot",
    "trace",
    "engrave",
    "contour2d",
    "pocket2d",
    "adaptive2d",
    "adaptive",
    "pocket_clearing",
)

#: The parameter ``face_indices`` is written into, per strategy, measured one operation
#: at a time; each entry's note names the build it came from (2706.1.17 for the first
#: six, 2707.1.23 for ``slot``/``trace``/``engrave``).  ``face`` has no selection of its
#: own, so its entry is the stock boundary, which accepts a ``FaceContourSelection`` -
#: see the note on its entry.  The handler reads this table first and falls back to
#: discovery only when a build spells a mapped parameter differently - the discovery
#: skips the stock boundary by name, so it cannot serve ``face``.  Mock mode answers
#: from this table.
CAM_GEOMETRY_PARAMETERS = {
    "contour2d": "contours",
    "pocket2d": "pockets",
    "adaptive2d": "pockets",
    "adaptive": "machiningBoundarySel",
    "pocket_clearing": "machiningBoundarySel",
    # `face` has no geometry parameter of its own: measured on 2706.1.17, its only
    # CAD-contour value is the stock boundary, and a `FaceContourSelection` written into
    # it is accepted (`isValid: true`, `hasError: false`) and the operation regenerates
    # with `has_toolpath: true`.  So `face_indices` aims it through that boundary, which
    # Fusion honours while `useStockContours` is true - its default.
    "face": "stockContours",
    # Measured on 2707.1.23, one operation per strategy, reading every parameter whose
    # value carries a selection: `slot` exposes `pockets`, `trace` `curves`, `engrave`
    # `contours`.  None of the three exposes a `stockContours`, so each has exactly one
    # contour parameter and the table names it.  `slot` and `trace` were then proved end
    # to end - a `FaceContourSelection` written into the named parameter, a flat end
    # mill attached, `has_toolpath: true` after generating.  `engrave` took the same
    # selection and Fusion refused the *tool* for the strategy, not the geometry.
    "slot": "pockets",
    "trace": "curves",
    "engrave": "contours",
}

#: The strategies ``face_indices`` can be given to: the map's keys, in one place.
CAM_GEOMETRY_STRATEGIES = tuple(CAM_GEOMETRY_PARAMETERS)

#: Why a strategy exposes no parameter ``face_indices`` can write, where the reason is
#: known and saves the caller a probe of their own.  One sentence, read by the refusal
#: that mock mode answers too.  ``bore`` is measured on 2707.1.23: of its 385 parameters
#: the only contour value is ``containmentBoundary``, and a face selection written into
#: that boundary generates "No machinable faces found" - a bore takes its holes from the
#: model, so no face can aim it.
CAM_NO_GEOMETRY_REASONS = {
    "bore": (
        "bore takes its holes from the model, not from a face selection - model the "
        "holes, then create the operation without face_indices"
    ),
}

#: What a refusal built from ``CAM_NO_GEOMETRY_REASONS`` carries beside the reason.
#: A ``Refusal``'s own hints replace the generic pair ``INVALID_INPUT`` would otherwise
#: supply, so without this the caller loses the one promise that pair makes.
CAM_NO_GEOMETRY_NOTE = (
    "Nothing was written - the operation is refused before it exists."
)


def cam_strategy_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal an unknown CAM strategy earns, or None when it is usable.

    The schema's enum is advisory: a direct caller is not the schema, and the name
    goes straight into ``Operations.createInput``, where Fusion answers
    ``Unknown strategy``
    from inside the CAM product - a ``FUSION_REFUSED`` that names no fix.  Judged from
    the parameter alone, so mock mode refuses it too.
    """
    strategy = params.get("strategy")
    if strategy in CAM_STRATEGIES:
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        f"Unknown strategy {strategy!r} - use one of: {', '.join(CAM_STRATEGIES)}",
        hints=(
            "Fusion names 56 strategies; for one outside this set, create the "
            "operation through execute_code.",
        ),
    )


def cam_geometry_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a face selection earns when it cannot be applied, or None.

    Judged on the parameters alone, in the order a caller gets wrong first: a
    ``body_name`` with no ``face_indices`` (silently ignoring a supplied name is the
    shape this repo keeps out of the wire), then the list's shape (a direct caller can
    send anything), then the strategy, and last that a name was given at all.
    """
    faces = params.get("face_indices")
    body_name = params.get("body_name")
    strategy = params.get("strategy")

    if faces is None:
        if body_name is not None:
            return _hints.Refusal(
                "INVALID_INPUT",
                "body_name names the body face_indices select from - pass face_indices "
                "too, or omit body_name",
            )
        return None
    if not isinstance(faces, list):
        return _hints.Refusal(
            "INVALID_INPUT",
            f"face_indices must be a list of face indices, not {type(faces).__name__}",
        )
    if not faces:
        return _hints.Refusal(
            "INVALID_INPUT",
            "face_indices is empty - name at least one face, or omit it",
        )
    for index in faces:
        if isinstance(index, bool) or not isinstance(index, int):
            return _hints.Refusal(
                "INVALID_INPUT",
                f"Face index {index!r} is not a whole number - faces are indexed "
                "0-based in the body's own order",
            )
    if not isinstance(strategy, str):
        # Judged, not merely guarded: ``strategy not in CAM_GEOMETRY_PARAMETERS`` raises
        # ``TypeError: unhashable type`` for a list before any dict lookup, so a direct
        # handler call reaching here would arrive as ``UNKNOWN`` with no hints.
        return _hints.Refusal(
            "INVALID_INPUT",
            f"strategy must be a string, not {type(strategy).__name__} - "
            f"use one of: {', '.join(CAM_STRATEGIES)}",
        )
    if strategy not in CAM_GEOMETRY_PARAMETERS:
        reason = CAM_NO_GEOMETRY_REASONS.get(strategy)
        return _hints.Refusal(
            "INVALID_INPUT",
            f"Strategy {strategy!r} takes no geometry selection - use face_indices "
            f"with one of: {', '.join(CAM_GEOMETRY_STRATEGIES)}",
            hints=(reason, CAM_NO_GEOMETRY_NOTE) if reason else (),
        )
    if not body_name:
        # The same sentence ``_body_by_name`` would raise, from the parameters alone -
        # an empty name is not a name, and mock mode must answer what the add-in does.
        return body_name_required_refusal({"body_name": body_name})
    return None


def save_document_argument_refusal(
    name: object, as_name: object
) -> _hints.Refusal | None:
    """The argument rules ``save_document`` answers before reading the document.

    ``as_name`` must be a non-blank string: a blank value would otherwise be handed
    to ``Document.saveAs`` as the copy name (the binding says an empty name uses the
    document's default name), while mock answered the untitled refusal - so both
    refuse it with one shared sentence instead.  ``name`` must be a string when
    given: a non-string reached ``.strip()`` and escaped as ``UNKNOWN``, while mock
    already refused it.  A non-blank ``name`` beside ``as_name`` is a second intent -
    one names an untitled save, the other a branch - so the call is refused rather
    than ranking them.  All are judged from the parameters alone, which is why mock
    mode answers the same sentence through ``_rules``.
    """
    if as_name is not None and (
        not isinstance(as_name, str) or not as_name.strip()
    ):
        return _hints.Refusal(
            "INVALID_INPUT",
            "as_name must be a non-blank string: the name the copy is saved under",
            hints=("Omit as_name to save the document without branching.",),
        )
    if name is not None and not isinstance(name, str):
        return _hints.Refusal(
            "INVALID_INPUT",
            "name must be a string: the name an untitled document is saved under",
            hints=("Pass a string name, or as_name to save a copy under a name.",),
        )
    if as_name is None:
        return None
    if name is not None and name.strip():
        return _hints.Refusal(
            "INVALID_INPUT",
            "Pass name or as_name, not both - name saves an untitled document and "
            "as_name saves a copy under a new name",
            hints=(
                "Pass as_name alone to branch a copy, or drop as_name to save an "
                "untitled document by name.",
            ),
        )
    return None


def document_untitled_refusal() -> _hints.Refusal:
    """The refusal an untitled document with no name earns.

    One factory rather than a literal at each site: the handler raises it and mock
    mode returns it, so a caller rehearsing ``save_document()`` reads the same sentence
    as one that calls Fusion.  Mock has no saveable document, so it answers this for a
    nameless call and a fabricated folder for a named one - the divergence
    ``MOCK_DIVERGENCES["save_document_state"]`` records.
    """
    return _hints.Refusal(
        "INVALID_INPUT",
        "This document has never been saved: pass name or as_name to save it into "
        "Fusion's active data folder, or save it in Fusion first",
        hints=(
            "The tool will not choose a name or a folder for you.",
            "Fusion's active data folder is the target; there is no local-file save in "
            "this API.",
        ),
    )


#: The divergences that change a *refusal* or a reply key, and why each is deliberate
#: or the issue that removes it.
#:
#: A divergence belongs here when it is either a call mock answers *successfully* that
#: the add-in refuses - what an unattended rehearsal would act on - or a reply key one
#: side sends and the other does not.  The axis rehearsal the new rule replaced was the
#: first kind and was not listed, which is why the table exists.  Deliberate
#: divergences that live outside it say so in their own code: ``undo`` always answers
#: the direct-design shape, ``execute_code`` reports zero deltas because mock runs
#: nothing - the same root cause as ``execute_code_runs_nothing`` below, which also
#: echoes the script as ``code`` and answers ``result: "None"`` as a string - and the
#: two checkpoint tools answer ``saved_before: false`` with
#: ``checkpoint_skipped`` because mock has no document to save - the same root cause as
#: ``save_document_state``.
MOCK_DIVERGENCES: dict[str, str] = {
    "import_path_not_checked": (
        "mock never looks at the filesystem: import_step answers ok for a .step "
        "path that does not exist, where the add-in refuses it as INVALID_INPUT "
        "'STEP file not found' - the path's shape (blank, wrong extension) is shared "
        "through rules.py, the file itself is only read in real mode (import_mesh's "
        "mock has behaved the same since #164)"
    ),
    "execute_code_runs_nothing": (
        "mock never runs the script, so a script that would raise answers executed: "
        "true where the add-in answers SCRIPT_ERROR - it refuses the one class it can "
        "read from the source alone, a syntax error, and the rest is the class only a "
        "traceback frame or a terminal BaseException type can type (#188)"
    ),
    "parameters_failed": (
        "mock applies every parameter it is given; Fusion refuses some names, and only "
        "Fusion can say which, so mock never answers that key"
    ),
    "save_document_state": (
        "mock has no document to save, so it answers the untitled refusal for a call "
        "without a name and a fabricated folder for one with - real mode knows whether "
        "the document was already saved and, when as_name branches it, which folder "
        "the document already lives in; mock also always answers saved_as: true and "
        "never name_ignored, where real mode saves a saved document in place for a "
        "non-blank name and echoes name_ignored"
    ),
    "scene_info_summary": (
        "mock answers a summary of its one-body scene rather than get_scene_info's "
        "real rows: bodies and sketches are lists of names, features and components "
        "are mock-only lists, and design_type, sketches_count, features_count, "
        "timeline_count and camera are absent"
    ),
    "timeline_mock_note": (
        "get_timeline, set_timeline_position and delete_feature answer a mock-only "
        "note key because mock keeps no marker state, and delete_feature's cascade "
        "branch omits the marker fields it does not simulate and answers note where "
        "the add-in answers warning"
    ),
    "mock_object_info_shape": (
        "mock answers counts as faces/edges/vertices where the add-in answers "
        "faces_count/edges_count/vertices_count with volume, area and material too, "
        "it sends no is_visible, and it answers type 'BRepBody' where the add-in "
        "answers 'body' or 'sketch' - mock has no body to measure, so it reports the "
        "shape of a mock body rather than invent numbers for keys it cannot fill"
    ),
    "trim_keep_cells_default": (
        "mock defaults a missing keep_cells to [0] and answers ok, where the add-in's "
        "signature has no default and its bind guard refuses the call as a missing "
        "required argument - the default is what lets a rehearsal name only the tool"
    ),
    "no_design_model": (
        "mock has no design, body, face or setup, so a name it is handed is echoed "
        "rather than resolved - a name that exists nowhere still answers ok, and a "
        "bare name several components share answers ok where the add-in refuses it "
        "as BODY_AMBIGUOUS (that takes the live bodies to see); an index range or "
        "body_index (edge, face or body) needs the live body too, so mock answers "
        "ok for a stale index; mock also has no design-type state, so a direct "
        "set_design_type does not change what get_design_type answers"
    ),
    "revolve_axis_snap": (
        "mock echoes the requested axis; the add-in snaps it to the profile's "
        "sketch plane and adds axis_snapped_to_sketch_plane and note when the "
        "requested origin is off that plane, which depends on the sketch's frame - "
        "mock has no sketch model to snap against; for the same reason mock "
        "answers ok for an axis leaving the sketch plane where the add-in "
        "refuses AXIS_OUT_OF_PLANE"
    ),
    "no_op_warning_shape": (
        "the synthetic deltas mock attaches to ordinary mutations always report a "
        "body added, so the add-in's 'nothing changed in the snapshot' warning "
        "never fires for them even when the real call moved nothing measurable; "
        "execute_code is the reverse case: mock answers its own unchanged scene's "
        "deltas and raises the warning for any script that may write and parses, "
        "where the add-in raises it only when the snapshot really did not move (a "
        "read-only script gets neither on either side)"
    ),
}


#: What a reply says for an operation created without a tool.  Fusion's own sentence
#: (measured on 2706.1.17) is quoted rather than paraphrased, because it is what the
#: caller's *next* call answers - and one string, imported by ``src``, is what keeps
#: mock mode and the handler from drifting apart on it.
CAM_NO_TOOL_WARNING = (
    "No tool attached — generation answers 'Toolpath requires tool to be selected.' "
    "Pass tool_diameter (cm) or tool_json."
)


def _tool_json_shape_refusal(value: Any) -> _hints.Refusal | None:
    """The refusal a ``tool_json`` that cannot be a tool object earns, or None.

    Shape only: whether the object is a *valid* tool is Fusion's to say, and one
    measured answer is that a partial object crashes rather than refusing - which is
    why the add-in's own builder emits the whole shape and why a caller supplying JSON
    is told to bring a complete one.  A string that is not JSON, or JSON that is not a
    non-empty object, never reaches Fusion.
    """
    if not isinstance(value, str):
        return _hints.Refusal(
            "INVALID_INPUT",
            f"tool_json must be a JSON string, not {type(value).__name__}",
        )
    try:
        parsed = json.loads(value)
    except ValueError as exc:
        return _hints.Refusal(
            "INVALID_INPUT",
            f"tool_json is not valid JSON: {exc}",
            hints=("Copy one complete entry from a Fusion tool library's data array.",),
        )
    if not isinstance(parsed, dict):
        return _hints.Refusal(
            "INVALID_INPUT",
            f"tool_json must be one tool object, not {type(parsed).__name__}",
            hints=("One entry of a Fusion tool library's data array is the shape.",),
        )
    if not parsed:
        return _hints.Refusal(
            "INVALID_INPUT",
            "tool_json is an empty object - it must describe a complete tool",
            hints=(
                "A partial tool object crashed Fusion 2706.1.17; send the whole one.",
            ),
        )
    # Key *presence* is deliberately not enforced. Measured across Fusion's own 15
    # sample libraries (807 tools): 257 carry no ``holder``, 75 no ``geometry`` and 72
    # no ``start-values`` with a preset - so requiring the three blocks would refuse
    # tools Fusion ships itself. The crashed probe was a partial object, but it omitted
    # several things at once and this guard cannot tell which omission was fatal, so it
    # stays structural and the advice points at the builder measured to work.
    return None


#: Ceilings for the tool arguments, and they exist for one reason: the emitted tool is
#: JSON, ``Infinity`` is not JSON, and ``json.dumps`` writes it without complaint - so
#: a value large enough to overflow the numbers the builder derives from it would reach
#: ``Tool.createFromJson`` as invalid input, on the one call here with a measured
#: Fusion-exit history. Enumerating the builder's scaling factors was tried and was a
#: constant short (a diameter is multiplied by 10, by 3 for the flute length, and by
#: ``pi * n / 1000`` for the surface speed); a ceiling cannot be short. Every maximum
#: below leaves the derived numbers finite with room to spare - a 10 m cutter, a
#: 1000-flute tool and a tool number of 100000 are far past anything this contract
#: describes.
_TOOL_MAXIMUM = {
    "tool_diameter": 1000,  # cm
    "tool_length": 1000,  # cm
    "tool_flutes": 1000,
    "tool_number": 100000,
}


#: The ``stock_mode`` vocabulary, and the Fusion id each name maps to - measured on
#: 2706.1.17 by writing ``job_stockMode`` on a live setup. ``default``, ``fixedbox``,
#: ``relativecylinder``, ``fixedcylinder`` and ``solid`` are accepted; ``from_body`` -
#: what this schema used to advertise - and a nonsense string were both refused by
#: Fusion with ``3 : Invalid enumeration value.`` (two probes, not "every other
#: string"), which the handler could only report as
#: ``stock_failed``. One table, so the schema, the handler and mock mode cannot drift.
CAM_STOCK_MODES = {
    "relative_box": "default",
    "fixed_box": "fixedbox",
    "relative_cylinder": "relativecylinder",
    "fixed_cylinder": "fixedcylinder",
    # Fusion's UI calls this "From solid". The old spelling ``from_body`` never worked:
    # it is not an id Fusion knows, and it reached Fusion verbatim as that string.
    "from_solid": "solid",
}


#: The program number a post receives when the caller names none. Fusion's own post
#: dialog offers 1001 for the first program, and a post that wants an integer parses
#: this one - "Setup1" parsed to NaN and failed every post of the setup (measured on
#: 2706.1.17: "3 : Program number 'NaN' is out of range").
DEFAULT_PROGRAM_NUMBER = 1001


def cam_program_number_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a ``program_number`` that is not a whole number earns.

    Judged from the parameter alone, so mock mode refuses exactly what the handler
    refuses and before the CAM product is touched. A bool is refused although
    ``True == 1``: it is not a program number, and a post reading ``"True"`` is back
    to the NaN this parameter exists to stop.
    """
    value = params.get("program_number", DEFAULT_PROGRAM_NUMBER)
    if isinstance(value, bool) or not isinstance(value, int):
        return _hints.Refusal(
            "INVALID_INPUT",
            f"program_number must be a whole number, not {type(value).__name__}",
            hints=("Pass a positive whole number, e.g. 1001.",),
        )
    if value < 1:
        return _hints.Refusal(
            "INVALID_INPUT",
            f"program_number must be at least 1, not {value}",
            hints=("Pass a positive whole number, e.g. 1001.",),
        )
    return None


def cam_stock_mode_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal an unknown ``stock_mode`` earns, or None when it is one of the five.

    Judged from the parameter alone, so mock mode refuses exactly what the handler
    refuses - and before a setup exists, so a typo cannot leave one behind with no stock
    applied. The alternative the code used to take was passing the string through to
    Fusion, which answers ``Invalid enumeration value`` and leaves the caller reading
    ``stock_failed`` with no idea which values work.
    """
    mode = params.get("stock_mode", "relative_box")
    # A table lookup hashes the key, so a list or an object - which a direct caller
    # can send and no schema can stop - would raise TypeError out of a refusal
    # function and reach the caller as UNKNOWN with no hints.
    if not isinstance(mode, str):
        return _hints.Refusal(
            "INVALID_INPUT",
            f"stock_mode must be a string, not {type(mode).__name__}",
            hints=("Pass one of: " + ", ".join(CAM_STOCK_MODES),),
        )
    if mode in CAM_STOCK_MODES:
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        f"Unknown stock_mode {mode!r} - use one of: {', '.join(CAM_STOCK_MODES)}",
        hints=(
            "Fusion's own ids, measured: " + ", ".join(CAM_STOCK_MODES.values()) + ".",
            "`from_body` was advertised before this was measured and never worked; "
            "the working name for that mode is `from_solid`.",
        ),
    )


def cam_tool_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a contradictory tool request earns, or None when it is usable.

    ``cam_create_operation`` can end up with a tool four ways and only one at a time: a
    ``tool_json`` the caller measured, a ``tool_diameter`` the add-in turns into one, a
    ``tool_number`` selecting one the document library holds, or no tool at all (a bare
    operation, which cannot generate).  Judged from the parameters alone, so mock mode
    refuses exactly what the handler refuses - and so a caller learns the combination
    without a design, or an operation left behind.

    ``tool_number`` beside ``tool_diameter`` *numbers* the tool that call builds.
    Beside ``tool_json`` it is a contradiction, because the number lives inside that
    JSON and passing both would drop the argument the caller sent.  On its own it
    selects a tool the document tool library already holds, which is a lookup
    (``cam_library_tool_refusal`` answers a miss), not a shape check.

    ``tool_json`` is checked for *shape* here as well, because it is forwarded verbatim
    to ``Tool.createFromJson`` - the one call in this path with a measured crash history
    (a partial object exited Fusion 2706.1.17).  A string Fusion will not parse is
    answerable from the parameters alone, so mock mode answers it too.
    """
    tool_json = params.get("tool_json")
    shape_given = [
        name
        for name in ("tool_diameter", "tool_length", "tool_flutes")
        if params.get(name) is not None
    ]
    if tool_json is not None:
        if refusal := _tool_json_shape_refusal(tool_json):
            return refusal
        # ``tool_number`` is in the conflict list because the number lives inside the
        # JSON's ``post-process`` block: passing both would drop the argument the
        # caller sent, and a supplied-but-ignored value is not something this wire
        # does.
        conflicts = list(shape_given)
        if params.get("tool_number") is not None:
            conflicts.append("tool_number")
        if conflicts:
            return _hints.Refusal(
                "INVALID_INPUT",
                "tool_json defines the whole tool - drop "
                f"{', '.join(conflicts)} or the tool_json",
                hints=(
                    "tool_json is for a complete tool object taken from a Fusion "
                    "tool library; its post-process number is the tool number.",
                ),
            )
        return None
    # The schema's ``minimum`` and ``type`` are advice to a client, not a guard: a
    # direct caller is not the schema, and a malformed value either serialises
    # ``Infinity`` into the tool JSON or builds a zero-diameter tool - and a malformed
    # tool object is the shape with a measured crash history.  Both sides answer from
    # here, so mock mode cannot accept what Fusion would be asked to swallow.
    for name in ("tool_diameter", "tool_length", "tool_flutes", "tool_number"):
        value = params.get(name)
        if value is None:
            continue
        whole = name in ("tool_flutes", "tool_number")
        if isinstance(value, bool) or not isinstance(value, int | float):
            return _hints.Refusal(
                "INVALID_INPUT",
                f"{name} must be a number, got {value!r}",
                hints=("Lengths are centimetres; a count is a whole number.",),
            )
        try:
            # ``require_finite`` skips an int on purpose, and an int too large for a
            # float raises OverflowError - which in the builder would reach a caller as
            # ``UNKNOWN`` and in mock mode as success. Judged here, both sides refuse.
            magnitude = float(value)
        except OverflowError:
            return _hints.Refusal(
                "INVALID_INPUT",
                f"{name} is outside the numeric range Fusion can store, got {value!r}",
                hints=("Send a value in Fusion's numeric range.",),
            )
        if magnitude > _TOOL_MAXIMUM[name]:
            return _hints.Refusal(
                "INVALID_INPUT",
                f"{name} must be at most {_TOOL_MAXIMUM[name]}, got {value!r}",
                hints=(
                    "Lengths are centimetres: a real cutter is a few of them, not "
                    "hundreds.",
                ),
            )
        if magnitude <= 0:
            return _hints.Refusal(
                "INVALID_INPUT",
                f"{name} must be greater than 0, got {value!r}",
                hints=(
                    "tool_diameter and tool_length are centimetres; tool_number is "
                    "the number the post writes.",
                ),
            )
        if whole and not isinstance(value, int):
            return _hints.Refusal(
                "INVALID_INPUT",
                f"{name} must be passed as an integer, got {value!r}",
                hints=("A flute count and a tool number are counts, not lengths.",),
            )
    if params.get("tool_diameter") is None and shape_given:
        return _hints.Refusal(
            "INVALID_INPUT",
            f"{', '.join(shape_given)} shapes the tool tool_diameter creates - "
            "pass tool_diameter too",
            hints=("tool_diameter is in centimetres, like every other length.",),
        )
    return None


def cam_library_tool_refusal(
    tool_number: int | None,
    available: Iterable[int],
) -> _hints.Refusal | None:
    """The refusal a ``tool_number`` no library tool carries earns, or None.

    ``tool_number`` alone selects a tool the document's library already holds - measured
    on 2706.1.17: ``documentToolLibrary.item(i)``, then the tool's own ``tool_number``
    parameter, then ``Operation.tool`` takes it (the library count does not change, so
    nothing is registered twice).

    The numbers come from whatever the caller can see: the handler passes the live
    library's, mock mode the ones it declares.  Both then answer one sentence for one
    call, and the sentence names the numbers that would have worked instead of leaving
    the caller to guess - the same shape ``NAME_NOT_FOUND`` takes everywhere else.
    """
    if tool_number is None:
        return None
    # The caller's order is the caller's: the handler hands over a sorted, de-duplicated
    # list, and re-sorting here would hide which side is responsible for it.
    numbers = list(available)
    if tool_number in numbers:
        return None
    listed = ", ".join(str(number) for number in numbers)
    where = f"the numbers it holds are {listed}" if numbers else "it is empty"
    return _hints.Refusal(
        "NAME_NOT_FOUND",
        f"No tool numbered {tool_number} in the document tool library - {where}",
        hints=(
            "cam_create_operation(tool_diameter=...) creates a tool and registers it.",
            "Then pass tool_number alone to reuse one the library already holds.",
        ),
    )


def joint_selector_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal an unknown joint type, quadrant or key point earns, or None.

    The schema's enum is advisory: a direct caller is not the schema, so an unknown
    value reaches the handler - and both joint commands index a table with it, which
    used to raise a bare ``KeyError`` classified as ``UNKNOWN``.  ``joint_type`` reached
    ``_JOINT_MOTION_SETTERS`` the same way.  Judged from the parameters alone, so mock
    mode refuses it too, and so a caller learns the accepted set without a design.
    """
    for name, accepted, default in (
        ("joint_type", JOINT_TYPES, "rigid"),
        ("quadrant", JOINT_QUADRANTS, "middle"),
        ("key_point", JOINT_KEY_POINTS, "end"),
    ):
        value = params.get(name, default)
        if value not in accepted:
            return _hints.Refusal(
                "INVALID_INPUT",
                f"Unknown {name} {value!r} - use one of: {', '.join(accepted)}",
            )
    return None


def edge_selector_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal an edge selector's parameters earn, or None when they are usable.

    ``params`` carries ``edge_selection``, ``edge_indices`` and ``edge_points`` as the
    caller sent them, ``None`` meaning unset.  Only the parameters are judged: whether
    the body has any edges, and which edges a selection matches, needs Fusion.

    One selector at a time.  A caller that passes two has not decided which edges it
    means, and picking one would silently round whatever the other happened to match.
    ``all`` is the default, so it is the one selection that means "unset".  Indices are
    positional, so a stale one and an empty list are both caller mistakes Fusion cannot
    detect — the message names the selector to use instead.
    """
    indices = params.get("edge_indices")
    points = params.get("edge_points")
    selection = params.get("edge_selection", "all")

    if indices is not None and points is not None:
        return _hints.Refusal(
            "INVALID_INPUT",
            "Pass only one of edge_indices and edge_points — they name the same "
            "edges two ways, so one would be ignored",
        )
    if (indices is not None or points is not None) and selection != "all":
        return _hints.Refusal(
            "INVALID_INPUT",
            f"edge_selection '{selection}' cannot be combined with edge_indices "
            "or edge_points — pass one selector, not two",
        )
    if indices is not None and not isinstance(indices, (list, tuple)):
        return _hints.Refusal(
            "INVALID_INPUT",
            f"edge_indices needs a list of whole numbers, got {indices!r}",
        )
    if points is not None and not isinstance(points, (list, tuple)):
        return _hints.Refusal(
            "INVALID_INPUT",
            f"edge_points needs a list of three-number points, got {points!r}",
        )
    if indices is not None and not indices:
        return _hints.Refusal(
            "INVALID_INPUT",
            "edge_indices was empty — name at least one edge, or omit it to use "
            "edge_selection",
        )
    if points is not None and not points:
        return _hints.Refusal(
            "INVALID_INPUT",
            "edge_points was empty — name at least one point, or omit it to use "
            "edge_selection",
        )
    for index in indices or []:
        if isinstance(index, bool) or not isinstance(index, int):
            return _hints.Refusal(
                "INVALID_INPUT",
                f"Edge index {index!r} is out of range — indices are whole numbers "
                "from list_edges",
            )
    for point in points or []:
        # Shape before count: a bare number is not a point, and ``len`` of one is a
        # TypeError — so ``3`` must not read as "three coordinates".
        if not isinstance(point, (list, tuple)) or len(point) != 3:
            got = len(point) if isinstance(point, (list, tuple)) else repr(point)
            return _hints.Refusal(
                "INVALID_INPUT",
                f"Each edge point needs three coordinates, got {got}",
            )
    if selection not in EDGE_SELECTIONS:
        return _hints.Refusal(
            "INVALID_INPUT",
            f"Unknown edge_selection '{selection}' — use all/top/bottom/vertical",
        )
    return None


def face_selector_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a face selector's parameters earn, or None when they are usable.

    ``params`` carries ``face_selection`` and ``face_indices`` as the caller sent them,
    ``None`` meaning unset.  Only the parameters are judged: whether the body has that
    many faces needs Fusion, and is checked where the body is (``_faces_by_index``).

    A face selection and an index list name the same faces two ways, so passing both
    leaves the caller undecided and one would be ignored.  Unlike ``edge_selection``,
    no face default means "unset" - ``top`` and ``vertical`` are real selections - so
    the handler's ``None`` default is what tells silence from an explicit choice.
    """
    selection = params.get("face_selection")
    indices = params.get("face_indices")

    if selection is not None and indices is not None:
        return _hints.Refusal(
            "INVALID_INPUT",
            f"face_selection '{selection}' cannot be combined with face_indices — "
            "pass one selector, not two",
        )
    if indices is None:
        return None
    if not isinstance(indices, (list, tuple)):
        return _hints.Refusal(
            "INVALID_INPUT",
            f"face_indices needs a list of whole numbers, got {indices!r}",
        )
    if not indices:
        return _hints.Refusal(
            "INVALID_INPUT",
            "face_indices was empty — name at least one face, or omit it to use "
            "the default selection",
        )
    for index in indices:
        if isinstance(index, bool) or not isinstance(index, int):
            return _hints.Refusal(
                "INVALID_INPUT",
                f"Face index {index!r} is not a whole number — indices are whole "
                "numbers from list_faces",
            )
    return None


def operation_refusal(name: Any) -> _hints.Refusal | None:
    """The refusal an unknown feature ``operation`` earns, or None for the four.

    ``extrude``, ``revolve``, ``sweep`` and ``loft`` all judge ``operation`` before
    touching the design, and mock mode has nothing to judge it against, so one rule
    carries the sentence both sides answer.  Membership against a tuple compares and
    does not hash, so a non-string from a direct caller reaches this refusal instead
    of raising ``TypeError``.
    """
    if name in OPERATION_NAMES:
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        f"Unknown operation '{name}' — use new_body/join/cut/intersect",
        hints=_hints.OPERATION_HINTS,
    )


def boolean_operation_refusal(name: Any) -> _hints.Refusal | None:
    """The refusal an unknown ``boolean_operation`` earns, or None for the three."""
    if name in BOOLEAN_OPERATIONS:
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        f"Unknown boolean op '{name}' — use join/cut/intersect",
        hints=_hints.OPERATION_HINTS,
    )


def joint_axis_refusal(axis: Any) -> _hints.Refusal | None:
    """The refusal an unknown joint ``axis``/``second_axis`` earns, or None.

    The handler lowercases a string axis, so ``X`` is accepted; a non-string from a
    direct caller is refused rather than raising ``AttributeError``/``TypeError``.
    """
    key = axis.lower() if isinstance(axis, str) else axis
    if key in JOINT_AXES:
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        f"Unknown axis: {axis}. Use one of {sorted(JOINT_AXES)}",
        hints=("Pass x, y or z; the axis is resolved against the joint's own axes.",),
    )


def joint_axes_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The axis refusals a joint call earns, judged from its parameters alone.

    Only a motion that takes a direction reads ``axis`` (rigid reads neither), and
    only ``pin_slot`` and ``ball`` read ``second_axis``; the handler uses
    ``second_axis or self._perpendicular(axis)``, so a falsy second axis is absent.
    """
    joint_type = params.get("joint_type", "rigid")
    if joint_type == "rigid":
        return None
    if refusal := joint_axis_refusal(params.get("axis", "x")):
        return refusal
    if joint_type in JOINT_SECOND_AXIS_TYPES:
        second = params.get("second_axis")
        if second:
            return joint_axis_refusal(second)
    return None


def loft_profiles_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a loft with fewer than two profile sketches earns, or None.

    A missing list is left to the dispatch bind guard: real mode rejects it before
    the handler sees it, and refusing here would invent a failure it cannot produce.
    """
    names = params.get("profile_sketch_names")
    if names is None or len(names) >= 2:
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        f"Invalid input: a loft needs at least two profiles — got {len(names)}",
    )


def design_type_refusal(design_type: Any) -> _hints.Refusal | None:
    """The refusal a ``design_type`` outside the two earns, or None."""
    if design_type in DESIGN_TYPES:
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        f"Invalid design_type '{design_type}'. Use 'parametric' or 'direct'.",
        hints=("Pass design_type='parametric' or 'direct'.",),
    )


def target_body_refusal(
    params: Mapping[str, Any], operation: str
) -> _hints.Refusal | None:
    """The refusal a ``target_body`` beside a new body earns, or None.

    ``operation`` decides it, not the body: a new body is the feature's output, so
    there is nothing to target, and Fusion is never asked.  An unknown *name* is not
    judged here — that takes the design, which mock mode does not have.
    """
    if params.get("target_body") is None or operation != "new_body":
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        "Invalid input: target_body applies only to cut, join or intersect — "
        "new_body builds a body of its own, so there is nothing to target",
    )


def components_differ_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a joint between one component and itself earns, or None.

    Two occurrences of the same component have no relative motion, so Fusion is
    never asked.  The names are compared, not the occurrences: a handler has
    already resolved them, and mock mode has no design to resolve them in.
    """
    component_one = params.get("component_one")
    component_two = params.get("component_two")
    if component_one is None or component_two is None or component_one != component_two:
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        "component_one and component_two must differ",
        hints=("Pass two different components; a joint needs two.",),
    )


def joint_geometry_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal an ``add_joint`` without a face pair earns, or None.

    A joint cannot be built from the components' origin points: a bare point
    carries no component association, so ``JointGeometry.createByPoint`` rejects
    it.  Whether the named face exists needs Fusion; that it was named does not.
    The tool's schema also requires ``face_one`` and ``face_two``, so the gate
    refuses a missing pair first for MCP callers; this sentence answers a caller
    that reached the add-in directly.
    """
    if params.get("face_one") is not None and params.get("face_two") is not None:
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        "add_joint needs joint geometry: pass face_one/face_two "
        "(and body_one/body_two when a component holds more than one body). "
        "Component origin points are not valid joint geometry.",
        hints=(
            "Pass face_one and face_two.",
            "Add body_one/body_two when the component holds more than one body.",
        ),
    )


def as_built_geometry_refusal(
    params: Mapping[str, Any],
) -> _hints.Refusal | None:
    """The refusal a non-rigid as-built joint without a face pair earns, or None.

    Fusion refuses the input with "Geometry should not be null if joint motion is
    not rigid", so only ``rigid`` works without geometry.  ``joint_type`` decides
    it: ``add_joint`` defaults it to ``rigid``; ``create_as_built_joint`` requires
    it, and the parameter bind refuses the omission first.
    """
    joint_type = params.get("joint_type", "rigid")
    if joint_type == "rigid":
        return None
    if params.get("face_one") is not None and params.get("face_two") is not None:
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        f"A {joint_type} as-built joint needs geometry: pass face_one/face_two "
        "(and body_one/body_two when a component holds more than one body). "
        "Only 'rigid' works without it.",
        hints=("Pass face_one and face_two, or use joint_type='rigid'.",),
    )


def rigid_group_size_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a rigid group of fewer than two components earns, or None.

    ``params`` carries the names that resolved to occurrences, so this is what the
    add-in checks before ``rigidGroups.add``; mock mode judges the names it was
    given, which is all it has.  A group of one holds nothing together.  The
    schema's ``minItems: 2`` makes the gate refuse a shorter list first for MCP
    callers; this sentence is the direct-wire answer.
    """
    names = params.get("component_names") or ()
    if len(names) >= 2:
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        "Need at least 2 components for rigid group",
        hints=("Pass at least two component names.",),
    )


#: The base construction planes, by the name a caller passes.  One table, read by the
#: refusal below and by the handler's lookup, so a name cannot be accepted by one and
#: refused by the other.
_CONSTRUCTION_PLANES: frozenset[str] = frozenset({"xy", "yz", "xz"})


def construction_plane_name_refusal(plane: Any) -> _hints.Refusal | None:
    """The refusal an unusable ``plane`` name earns, or None when it is one of the 3.

    ``_construction_plane`` resolved the name against a table and refused a miss itself,
    which meant mock mode answered ``created: true`` for ``plane="zz"``: a value Fusion
    is never asked about, because the add-in refuses it first.  A parameter the add-in
    can refuse from the parameters alone belongs here, so both sides answer one
    sentence.  A ``tangent`` call reaches it once its own shape rule has passed.
    """
    if str(plane or "").lower() in _CONSTRUCTION_PLANES:
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        f"Unknown plane {plane!r} — use xy, yz, or xz",
        hints=("Pass xy, yz or xz; the plane is lowercased, so XZ works.",),
    )


#: The construction axes by name, lowercased.  The rule guards the *name*; the handler
#: still resolves the object from its own map, which must hold exactly these keys - a
#: name only here would index past that map and raise ``KeyError``.
_CONSTRUCTION_AXES: frozenset[str] = frozenset({"x", "y", "z"})


def construction_axis_name_refusal(axis: Any) -> _hints.Refusal | None:
    """The refusal an unusable axis name earns, or None when it is one of the 3.

    ``_construction_axis`` refused a miss itself, so mock mode answered ``created:
    true`` for ``create_construction_plane(method="angle", plane="xy", angle=30,
    edge_name="w")`` - a value the add-in refuses before Fusion is asked.  The axis is
    named by two callers (``circular_pattern`` and the angle plane), so the sentence
    lives here and both sides answer it.
    """
    if str(axis or "").lower() in _CONSTRUCTION_AXES:
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        f"Unknown axis {axis!r} — use x, y, or z",
        hints=("Pass x, y or z; the axis is lowercased, so Y works.",),
    )


def construction_plane_angle_refusal(
    params: Mapping[str, Any],
) -> _hints.Refusal | None:
    """The refusal an unusable ``angle`` earns, or None.

    Four shapes of fault, one rule.  The ``angle`` method requires a number: the handler
    build ``ValueInput.createByString(f"{angle} deg")`` whatever it was given, so a
    missing angle reached Fusion and came back as ``3 : invalid expression`` - a
    refusal nobody could act on.  Any method that is given an angle at all gets it
    judged, because the ``tangent`` branch interpolates that value too.

    A numeric *string* is refused as well, and it is not a units question: the value is
    interpolated verbatim, so ``"45"`` would have reached Fusion as ``"45 deg"`` and
    ``"45 deg"`` as ``"45 deg deg"``.  The schema types ``angle`` as a number, so a
    string is a caller who meant one.
    """
    angle = params.get("angle")
    if angle is None:
        if params.get("method") != "angle":
            return None
        return _hints.Refusal(
            "INVALID_INPUT",
            "method='angle' needs an angle in degrees, not None",
            hints=("Pass angle (degrees) with method='angle'.",),
        )
    if isinstance(angle, bool) or not isinstance(angle, (int, float)):
        return _hints.Refusal(
            "INVALID_INPUT",
            f"angle must be a number of degrees, not {angle!r}",
            hints=("Pass a number; it is interpolated into a 'deg' expression.",),
        )
    try:
        magnitude = float(angle)
    except OverflowError:
        # An int too large for a float: ``float()`` raises here, and it would otherwise
        # escape ``math.isfinite`` as an untyped error.  The value is not echoed - a
        # 400-digit integer is not advice.
        return _hints.Refusal(
            "INVALID_INPUT",
            "angle is outside the range Fusion can store",
            hints=("Send a value in Fusion's numeric range.",),
        )
    if not math.isfinite(magnitude):
        return _hints.Refusal(
            "INVALID_INPUT",
            f"angle must be finite, not {angle!r}",
            hints=("Pass a finite number of degrees.",),
        )
    return None


def construction_plane_tangent_refusal(
    params: Mapping[str, Any],
) -> _hints.Refusal | None:
    """The refusal a ``tangent`` construction plane earns, or None when buildable.

    Fusion ships **two** definitions behind the one advertised value, and the parameters
    decide which runs: ``point_one`` selects ``setByTangentAtPoint(face, point)``,
    otherwise ``angle`` (default 0, degrees) and ``plane`` select
    ``setByTangent(face, angle, referencePlane)``, which is a cylinder's - measured on
    2706.1.17: a cone is refused however the reference plane is chosen.
    Judged from the parameters alone, so mock mode refuses exactly what the add-in
    refuses and a caller learns the shape without a design - and so the one method that
    was advertised and refused outright (one of two enum values a caller could send and
    never satisfy) can finally be built.

    ``face_index``'s *range* is not judged here: that needs the body, and the handler
    names it against the body it resolved, as ``perpendicular_at_point`` does.
    """
    if params.get("method") != "tangent":
        return None
    point = params.get("point_one")
    if point is not None and (params.get("plane") or params.get("angle") is not None):
        return _hints.Refusal(
            "INVALID_INPUT",
            "A tangent plane is built one way: pass point_one, or angle and plane - "
            "not both",
            hints=(
                "point_one builds the plane through that point.",
                "angle and plane build it at an angle measured from a reference plane.",
            ),
        )
    # Every absent argument in ONE sentence, so a shape-less call costs one retry and
    # not one per argument.  ``body_name`` is deliberately absent from this list: an
    # empty or missing one earns the shared "A body name is required" every other tool
    # answers, so one fault keeps one sentence - the same split the axis rule makes.
    # An empty string is not a plane: ``_construction_plane`` refuses it, so the rule
    # does too rather than letting mock mode build one.
    missing = []
    if params.get("face_index") is None:
        missing.append("face_index")
    if point is None and not params.get("plane"):
        missing.append("plane")
    if missing:
        joined = " and ".join(missing)
        return _hints.Refusal(
            "INVALID_INPUT",
            f"tangent needs {joined}",
            hints=(
                "list_faces reports every face's index and surface_type.",
                "plane is xy, yz or xz, and angle defaults to 0 degrees.",
            ),
        )
    if point is not None:
        return point3d_refusal({"point_one": point})
    return None


def perpendicular_axis_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a ``perpendicular_at_point`` axis earns, or None when buildable.

    Fusion's ``setByPerpendicularAtPoint(face, pointEntity)`` takes a B-Rep face, and
    until this tool had ``face_index`` the method was advertised and refused outright.
    Both enum values a caller could send and never satisfy are closed now: this one,
    and ``create_construction_plane``'s ``tangent`` (with ``face_index`` too). The
    three arguments it needs are judged from the parameters alone, so mock mode
    refuses the same call and names the same missing ones.
    """
    if params.get("method") != "perpendicular_at_point":
        return None
    # `body_name` is deliberately not here: an empty or absent one earns the shared
    # "A body name is required" every other tool answers, so one fault has one sentence.
    # An empty list is not a point, and `is None` for the index - face 0 is a face.
    missing = ["point_one"] if not params.get("point_one") else []
    if params.get("face_index") is None:
        missing.insert(0, "face_index")
    if not missing:
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        f"perpendicular_at_point needs {', '.join(missing)} - it builds an axis normal "
        "to a face at a point",
        hints=(
            "list_faces reports a body's face indices; point_one is [x, y, z] in cm.",
        ),
    )


#: The bind guard's advice: an unknown or missing argument is a caller mistake.
SIGNATURE_REFUSAL_HINTS = (
    "An argument is missing, or is not one this tool declares.",
    "Compare the call against the tool's inputSchema "
    "(list_tools) or its row in docs/TOOLS.md.",
)


def missing_argument_refusal(command: str, argument: str) -> _hints.Refusal:
    """The bind guard's refusal for a required argument the caller omitted.

    ``execute_command`` refuses an absent argument through
    ``inspect.signature(...).bind``; mock mode has no signature bind, so a direct
    mock call that skips the schema gate answers the same sentence.  Mock-side
    mirror of the dispatch bind guard: the add-in's message is produced by
    ``Signature.bind``.  The wording mirrors CPython's bind message and is pinned
    against a live bind by ``tests/test_rules.py``; a call missing several arguments
    answers the first in signature order, as bind does.
    """
    return _hints.Refusal(
        "INVALID_INPUT",
        f"{command}: missing a required argument: '{argument}'",
        hints=SIGNATURE_REFUSAL_HINTS,
    )


def body_name_required_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a body-naming call with no name earns, or None when one was given.

    ``handler_base._body_by_name`` takes the name every body command was handed, and
    an empty one names nothing: Fusion would be given ``""`` and answer about the
    argument, without saying which call was short.  Whether a body *of* that name
    exists needs the design; that a name was given does not, so mock mode judges it
    too.
    """
    if params.get("body_name"):
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        "A body name is required",
        hints=("Pass a body name; get_scene_info lists the bodies in this design.",),
    )


#: The calls a script can make without writing: Fusion's collection accessors, plus the
#: Python builtins that only read.  Everything else counts as "may write" - the
#: direction that keeps the no-op warning's meaning, because a suppressed warning on a
#: script that really did nothing is the failure that warning exists to prevent.
READ_ONLY_CALLS: frozenset[str] = frozenset(
    {
        # Fusion collections: a read of one goes through these.
        "count",
        "get",
        "item",
        "itemByName",
        "items",
        "keys",
        "values",
        # Python builtins that cannot write anything.
        "abs",
        "all",
        "any",
        "bool",
        "dict",
        "enumerate",
        "float",
        "format",
        "getattr",
        "hasattr",
        "int",
        "isinstance",
        "len",
        "list",
        "max",
        "min",
        "print",
        "range",
        "repr",
        "round",
        "set",
        "sorted",
        "str",
        "sum",
        "tuple",
        "type",
        "zip",
    }
)


#: The filename every script is compiled under.  ``execute_code`` passes it to
#: ``ast.parse``/``compile`` and reads it back off a traceback, and that shared string
#: is what makes "the script raised this" decidable: no file the add-in loads carries
#: that name (the angle brackets are illegal in a Windows path), so the frame names the
#: source rather than the interpreter.
SCRIPT_FILENAME: str = "<mcp>"


def script_syntax_refusal(code: str) -> _hints.Refusal | None:
    """The refusal a script that does not parse earns, or None.

    One message, both modes.  ``execute_code`` refuses the script before it runs, and
    mock - which runs nothing - answers the same sentence instead of a success an
    unattended rehearsal would act on.  ``ValueError`` is the same class of failure:
    ``ast.parse`` raises it for a string holding a lone NUL, and uncaught it reached a
    caller as ``UNKNOWN`` with no advice at all.
    """
    try:
        # The same filename the handler compiles under, so the diagnostic's own
        # "File ..." line names the script rather than "<unknown>".
        ast.parse(code, SCRIPT_FILENAME)
    except (SyntaxError, ValueError) as exc:
        detail = "".join(traceback.format_exception_only(exc)).rstrip()
        prefix = f"{type(exc).__name__}:"
        # Drop the rendering's own leading "<Class>: ..." line: the message already
        # names it, and the agent should not read the same sentence twice.
        annotated = "\n".join(
            line for line in detail.splitlines() if not line.startswith(prefix)
        )
        return _hints.Refusal(
            "SCRIPT_ERROR",
            f"{prefix} {exc}" + (f"\n{annotated}" if annotated else ""),
            hints=("Fix the script's syntax; the namespace is rebuilt per call.",),
        )
    return None


def _script_advice(namespace: Collection[str] | None, code: str) -> list[str]:
    """The namespace and may-write advice both script refusal rules carry.

    Kept in one place so the frame rule and the termination fallback cannot drift:
    both describe the same failed script, whichever decided its kind.
    """
    hints: list[str] = []
    if namespace:
        hints.append(f"The namespace held: {', '.join(namespace)}.")
    if script_may_write(code):
        # Only when the gate proves the script could have written: telling a read-only
        # probe's caller to go and look at the scene points them at nothing.
        hints.append(
            "Whatever the script did before it failed is already done - check with "
            "get_scene_info."
        )
    return hints


def script_runtime_refusal(
    exc: BaseException,
    namespace: Collection[str] | None = None,
    code: str = "",
) -> _hints.Refusal | None:
    """The ``SCRIPT_ERROR`` a failure the *script* raised earns, or None.

    The discriminator is the innermost frame, not the message.  ``<mcp>`` is the name
    the script is compiled under, so a traceback whose last frame carries it was raised
    by the script itself - a ``NameError``, a ``ZeroDivisionError``, a bad attribute on
    a namespace name, a builtin refusing its argument - and is the caller's to fix.  One
    whose last frame is anywhere else was raised outside the script's own source: the
    add-in, ``adsk``, or a module the script called.

    That second case is deliberately not ``SCRIPT_ERROR`` even where the script is at
    fault in substance - ``json.loads("{")`` raises inside ``json/decoder.py``, and a
    nested ``exec("1/0")`` raises under ``"<string>"`` - because the fence exists to
    keep Fusion's own refusals typed, and relabelling one of those as a script error is
    the failure this rule must not have.  Off the fence the message table still has
    its say: most stdlib failures land ``UNKNOWN`` with no hints, but a bare
    ``TimeoutError`` from ``concurrent.futures`` still answers ``TIMEOUT``.  The one
    exception at the ``execute_code`` level is ``script_termination_refusal``: the
    terminal ``BaseException`` types this function declines are still converted to
    ``SCRIPT_ERROR`` there.

    Measured on 2707.1.23: ``bRepBodies.item(999)`` inside a script answers
    ``FUSION_REFUSED`` (``3 : Bad index parameter``), ``extrudeFeatures.add(None)``
    answers ``INVALID_INPUT``, and an ``adsk`` ``TypeError`` with no rule stays
    ``UNKNOWN``.  Those three raise from ``adsk``'s own frame; nothing here proves every
    ``adsk`` call does, so re-measure before trusting the fence on a new build.

    A message rule cannot make that distinction.  ``name 'x' is not defined`` and
    ``3 : invalid ref point`` both arrive as bare strings, and the table is matched by
    pattern - which is why the syntax path types its refusal at the raise site too, and
    why this one reads a frame instead of guessing from text.

    ``code`` is read for the offending line: ``<mcp>`` is not a file, so
    ``traceback.extract_tb`` cannot recover the source text on its own, and the line is
    the part of the advice an agent cannot reconstruct from the error.  The message is
    already the traceback's last line (``Type: message``), so no hint repeats it.

    ``namespace`` is the names the script *started* with, not its locals as they stood
    when it failed - the handler passes the seed, so the advice cannot read as "these
    survive the retry".
    """
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames or frames[-1].filename != SCRIPT_FILENAME:
        return None
    where = frames[-1]
    lineno = where.lineno or 0
    if not lineno:
        # A frame with no line has nothing to point at, so the rules table knows as much
        # as this rule does; leave the exception to it.
        return None
    # Split the way the tokenizer counts lines: ``splitlines`` also breaks on \f, \v,
    # \x1c, \x85, \u2028 and three more separators, any of which would shift the slice
    # off the line that raised.
    lines = code.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    source = lines[lineno - 1].strip() if 0 < lineno <= len(lines) else ""
    detail = str(exc).strip()
    hints = [
        f"The script raised this at its line {lineno}"
        + (f": {source}" if source else ""),
        "The namespace is rebuilt on every call, so nothing local survives a retry.",
    ]
    hints.extend(_script_advice(namespace, code))
    return _hints.Refusal(
        "SCRIPT_ERROR",
        f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__,
        hints=tuple(hints),
    )


#: The ``BaseException`` types a script must not unwind the add-in with.
#: ``except Exception`` caught none of them, so ``sys.exit()`` escaped
#: ``execute_code``, ``execute_command`` and the bridge's ``drain_queue``, unwinding
#: Fusion's main-thread custom-event callback.
SCRIPT_TERMINATIONS = (SystemExit, GeneratorExit, KeyboardInterrupt)


def script_termination_refusal(
    exc: BaseException,
    namespace: Collection[str] | None = None,
    code: str = "",
) -> _hints.Refusal | None:
    """The ``SCRIPT_ERROR`` a terminating script earns, or None for anything else.

    ``execute_code`` catches ``BaseException`` so none of these can leave the main
    thread, and converts each into a refusal.  ``script_runtime_refusal`` already
    answers one when the innermost frame is ``<mcp>``; this covers a ``SystemExit``
    raised by a module the script called (``argparse --help`` calls ``sys.exit``) or a
    ``KeyboardInterrupt`` from anywhere, where that frame check declines and
    re-raising would escape ``execute_code`` and ``execute_command``.

    ``namespace`` and ``code`` carry the same advice ``script_runtime_refusal`` gives:
    the seed names the script started with, and the static read-only gate that decides
    whether "whatever the script did before it failed is already done" applies.
    """
    if not isinstance(exc, SCRIPT_TERMINATIONS):
        return None
    name = type(exc).__name__
    detail = str(exc).strip()
    hints = [
        "The script cannot exit or interrupt the add-in; return a value instead.",
        "The namespace is rebuilt on every call, so nothing local survives a retry.",
    ]
    hints.extend(_script_advice(namespace, code))
    return _hints.Refusal(
        "SCRIPT_ERROR",
        f"{name}: {detail}" if detail else name,
        hints=tuple(hints),
    )


#: The ``READ_ONLY_CALLS`` names that are collection accessors and so are safe only
#: as attributes, never as bare calls: ``get`` is not a Python builtin.
_COLLECTION_ACCESSORS: frozenset[str] = frozenset(
    {"count", "get", "item", "itemByName", "items", "keys", "values"}
)

#: The read-only calls that are real Python builtins.  A bare ``ast.Name`` call is
#: accepted only when the name is one of these and the script never binds it.
_READ_ONLY_BUILTINS: frozenset[str] = READ_ONLY_CALLS - _COLLECTION_ACCESSORS


def _bound_names(tree: ast.AST) -> set[str]:
    """Every name *tree* binds, defines, imports or shadows.

    A bare ``ast.Name`` call is only safe when the name still means its builtin, so
    any name the script binds anywhere disqualifies it - a shadowed builtin like
    ``sorted = app.activeDocument.deleteMe`` must not be matched against the allowlist.
    Imports and class definitions are included for the contract's sake even though
    ``script_may_write`` rejects both before ``bound`` is consulted.
    """
    bound: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bound.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, ast.alias):
            # ``import x.y`` binds ``x``; ``import x.y as z`` binds ``z``.
            bound.add((node.asname or node.name).split(".")[0])
        elif (
            isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar))
            and node.name
        ):
            bound.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            bound.add(node.rest)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bound.update(node.names)
    return bound


def _read_only_call(node: ast.Call, bound: set[str]) -> bool:
    """Whether *node* is a call this classifier can prove read-only.

    An attribute is judged by its name as before.  A bare name must be a Python
    builtin from ``_READ_ONLY_BUILTINS`` that the script never bound or shadowed -
    ``get`` and ``item`` are collection accessors, not bare builtins.  A call that
    passes keywords (including ``**kwargs``), ``*args`` or another star argument is
    refused: ``key=app.activeDocument.saveAs`` hands a write method to
    ``sorted``/``max``/``min``, which then calls it.  ``type`` is accepted only in its
    one-argument form; the three-argument form builds a class.
    """
    func = node.func
    if isinstance(func, ast.Attribute):
        callee = func.attr
        callee_ok = callee in READ_ONLY_CALLS
    elif isinstance(func, ast.Name):
        callee = func.id
        callee_ok = callee in _READ_ONLY_BUILTINS and callee not in bound
    else:
        # A call on an expression - a factory's result, a subscript - is not
        # classifiable.
        return False
    if callee_ok and callee == "type" and len(node.args) != 1:
        callee_ok = False
    return (
        callee_ok
        and not node.keywords
        and not any(isinstance(arg, ast.Starred) for arg in node.args)
    )


def script_may_write(code: str) -> bool:
    """Whether *code* could modify the design, judged from its text alone.

    ``execute_code`` sits in ``MUTATION_COMMANDS``, so a script got the same no-op
    warning a tool call gets - including a script that only read, because a read leaves
    body count, mass and bbox identical.  Measured on 2707.1.23, a session's twenty
    reads carried the warning textually identical to one on a cut that quietly removed
    the wrong material, so the warning could not be told from the noise.

    Fusion offers nothing better to gate on, both measured on that build:
    ``Document.isModified`` is already ``True`` in a working session and has **no
    setter**, and the API exposes no transaction counter to a script.

    So it is judged statically and **fails closed**.  Anything this cannot classify
    answers "may write" and keeps the warning: a store or delete through an attribute
    or subscript; a call whose callee is not a read-only name; a call with a keyword
    (including ``**kwargs``) or star argument (``key=`` hands a callback to the
    callee); a decorator (the decorator expression is itself called, with the function
    as its argument); a class definition (its body can bind arbitrary callables under
    allowlisted attribute names); an import (module code runs); a call whose bare-name
    callee is not an untouched builtin (a shadowed name such as
    ``sorted = app.activeDocument.deleteMe`` does not call the builtin); and an unbound
    read-only name that appears as a value rather than the callee of a safe call (so it
    was passed around or captured).
    A ``del`` of a *local name* is read-only, and a local name read back is just a
    local: neither can reach the design.

    ``code`` must parse.  ``execute_code`` refuses a broken script before it asks, so
    the SyntaxError this would raise never reaches a caller.
    """
    tree = ast.parse(code)
    bound = _bound_names(tree)
    # A read-only builtin is accepted only in callee position of a call.  An unbound
    # Name node anywhere else is a value - passed as a callback argument, captured in
    # a list, or an alias of a builtin - so it answers "may write".
    call_names = {
        id(node.func)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    for node in ast.walk(tree):
        # Importing a module runs its top-level code, which may do anything.
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            return True
        # Defining a class executes its body, which can bind a write callable under an
        # allowlisted attribute name; the three-argument type() form does the same.
        if isinstance(node, ast.ClassDef):
            return True
        # Applying a decorator calls it with the decorated object.
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.decorator_list
        ):
            return True
        # A store or a delete *through an attribute or a subscript*, in any position: an
        # assignment statement, and also a ``for``/``with``/comprehension target, which
        # Python lets be ``for b.name in [...]``.  Matching the target node rather than
        # the statement is what closes that form.
        if isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(
            node.ctx, (ast.Store, ast.Del)
        ):
            return True
        # A read-only name read as a value that the script did not bind is an alias or
        # a callback argument, not proof of a read.  Locals like ``count = 1`` and
        # loop targets like ``item`` stay read-only; calling a bound name later hits
        # the bound-name check in ``_read_only_call``.
        if (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Load)
            and node.id in READ_ONLY_CALLS
            and id(node) not in call_names
            and node.id not in bound
        ):
            return True
        if isinstance(node, ast.Call) and not _read_only_call(node, bound):
            return True
    return False


def body_name_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a body name that cannot name anything earns, or None.

    ``handler_base._resolve_body`` accepts ``"Component/Body"`` as well as a bare name,
    and a qualifier with an empty half (``"/Body1"``, ``"Sopra/"``, ``"/"``) names no
    component or no body whatever the design holds.  That is judged from the parameter
    alone, so it is refused here and mock mode - which has no bodies to look up -
    answers the same sentence instead of echoing a success.

    A whitespace-only name is the empty name: it is what a caller sends when a template
    left the field unset; it reads as a missing argument, not a malformed one.
    """
    if refusal := body_name_required_refusal(params):
        return refusal
    raw = params.get("body_name")
    if not isinstance(raw, str):
        # ``str(int)`` would reach the resolver as a name nothing has; Fusion was
        # never handed it, so the refusal says what was wrong instead.
        return _hints.Refusal(
            "INVALID_INPUT",
            f"body_name must be a string, not {type(raw).__name__}",
            hints=(
                "Pass a body name; get_scene_info lists the bodies in this design.",
            ),
        )
    if not raw.strip():
        return body_name_required_refusal({"body_name": ""})
    if raw.startswith("/") or raw.endswith("/"):
        # Only the ends: ``A//B`` may be a body's real name, and the resolver tries
        # the whole string first, so refusing a doubled separator would lock it out.
        return _hints.Refusal(
            "INVALID_INPUT",
            f"Body name '{raw}' does not name a body: it starts or ends with '/'",
            hints=(
                "Qualify it as 'Component/Body', with both halves filled in.",
                "A bare body name works when no other component shares it.",
            ),
        )
    return None


def point3d_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a point that is not three numbers earns, or None when all are.

    ``params`` maps each point parameter's name to the value the caller sent, so the
    message names the one that is wrong: ``Point3D.create(*values)`` unpacked a short
    list inside Fusion's binding, and the caller read a ``TypeError`` instead.  Three
    numbers in the right shape is judged here; whether they describe a usable point
    is Fusion's.  ``_POINT3`` declares the same shape, so the gate refuses a
    non-point first for MCP callers; this sentence is the direct-wire answer.
    """
    for field, values in params.items():
        if isinstance(values, (list, tuple)) and len(values) == 3:
            continue
        return _hints.Refusal(
            "INVALID_INPUT",
            f"{field} must be [x, y, z] in centimetres",
            hints=("Pass three numbers, in centimetres: [x, y, z].",),
        )
    return None


def rule_type_refusal(rule_type: str) -> _hints.Refusal | None:
    """The refusal a ``ruled_surface`` ``rule_type`` earns, or None when it is usable.

    The schema's enum is advisory: a direct caller is not the schema, so an unknown
    value reaches the handler, and a bare ``KeyError`` classified as ``UNKNOWN`` tells
    it nothing.  Judged from the parameter alone, so mock mode refuses it too instead
    of rehearsing a call Fusion rejects.
    """
    if rule_type in ("normal", "tangent"):
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        f"Unknown rule_type {rule_type!r} - use 'normal' or 'tangent'",
    )


def offset_distance_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a distance that cannot move a face earns, or None when it can.

    ``0`` is not a small move: measured on 2707.1.23, a 4x3x2 box with
    ``offset_faces distance 0 face_selection top`` answers ``3 : Invalid distance
    input`` and edits nothing - a ``FUSION_REFUSED`` that names no field, for a caller
    whose wrong argument is one character.  Judged from the parameter alone, so mock
    mode refuses what the add-in refuses instead of rehearsing an ``ok: true`` with
    synthetic deltas.

    ``True`` is refused although ``isinstance(True, int)``: a bool is not a distance,
    and it would otherwise reach Fusion as 1 cm.  A ``null`` from a direct caller
    reaches the handler and is refused, where an *absent* key does not:
    ``execute_command`` binds the signature and answers for it, and through ``_send`` a
    declared property left ``null`` is dropped and the schema gate answers ``distance
    is required`` - in mock mode too.  A direct ``mock._offset_faces({})`` call is the
    other path that skips that gate, which is why the check lives here.

    Four sentences, after `construction_plane_angle_refusal` above: not a number (a
    ``Decimal`` lands here too - the wire carries int and float, not a precision type),
    an int too large for a float, not finite, and zero.  ``int`` is tested through
    ``float()`` because ``10**400`` is a valid JSON number whose conversion raises
    ``OverflowError``, which would otherwise escape as an untyped error - mock mode
    would answer ``ok: true`` with synthetic deltas for a value real mode cannot even
    convert.
    """
    distance = params.get("distance")
    if isinstance(distance, bool) or not isinstance(distance, (int, float)):
        return _hints.Refusal(
            "INVALID_INPUT",
            f"Offset distance must be a number of cm, not {distance!r}",
        )
    try:
        magnitude = float(distance)
    except OverflowError:
        # Not echoed: a 400-digit integer is not advice.
        return _hints.Refusal(
            "INVALID_INPUT",
            "Offset distance is outside the range Fusion can store",
        )
    if not math.isfinite(magnitude):
        return _hints.Refusal(
            "INVALID_INPUT",
            f"Offset distance must be finite, not {distance!r}",
        )
    if magnitude == 0:
        return _hints.Refusal(
            "INVALID_INPUT",
            "Offset distance must be non-zero: a distance of 0 moves no face",
        )
    return None


def thickness_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a thickness no feature can build earns, or None when it can.

    Shared by ``shell`` and ``thicken_surface``: both hand a thickness to
    ``ValueInput.createByReal`` (a quarter of it for a symmetric thicken), and neither
    refused an int too large for a float - ``shell``'s type guard admitted it and
    ``thicken_surface`` had no guard at all.  ``10**400`` is a valid JSON number, its
    float conversion raises ``OverflowError``, and no hints rule matches "int too large
    to convert to float" - so real mode answered ``UNKNOWN`` with no hints while mock
    mode answered ``ok: true`` for the same call.

    Four sentences, mirroring ``offset_distance_refusal`` except that a thickness also
    refuses a negative value: not a number (a ``Decimal`` and a bool land here too -
    the wire carries int and float, and ``True`` is not a thickness), an int too large
    for a float, not finite, and zero or less.
    Each carries its own hints, so the caller is told which range or unit the value
    missed rather than the generic fallback.  A ``null`` from a direct caller and a
    direct mock call are refused, where an *absent* key is answered by the signature
    bind or the schema gate before this rule in real mode; mock refuses the absent key
    too rather than inventing a default.

    Judged from the parameter alone, so mock mode refuses what the add-in refuses
    instead of rehearsing success.
    """
    thickness = params.get("thickness")
    if isinstance(thickness, bool) or not isinstance(thickness, (int, float)):
        return _hints.Refusal(
            "INVALID_INPUT",
            f"thickness must be a number of cm, not {thickness!r}",
            hints=("Pass a thickness in cm; a string, bool or null is not one.",),
        )
    try:
        magnitude = float(thickness)
    except OverflowError:
        # Not echoed: a 400-digit integer is not advice.
        return _hints.Refusal(
            "INVALID_INPUT",
            "thickness is outside the range Fusion can store",
            hints=("Send a value in Fusion's numeric range.",),
        )
    if not math.isfinite(magnitude):
        return _hints.Refusal(
            "INVALID_INPUT",
            f"thickness must be finite, not {thickness!r}",
            hints=("Pass a finite number in cm.",),
        )
    if magnitude <= 0:
        return _hints.Refusal(
            "INVALID_INPUT",
            f"thickness must be positive, not {thickness!r} - a thickness of zero or "
            "less builds nothing",
            hints=(
                "Pass a thickness greater than zero; a typical wall is 0.1-0.3 cm.",
            ),
        )
    return None


def direction_refusal(direction: str) -> _hints.Refusal | None:
    """The refusal an unknown ``direction`` earns, or None when it is one of the three.

    Shared by ``extrude`` and ``thicken_surface``: their accepted sets are the same
    three spellings, so one rule answers both rather than two functions drifting apart.

    Judged from the parameter alone, so mock mode refuses the same value instead of
    rehearsing a call the add-in refuses.  The schema's enum is advisory and a direct
    caller is not the schema, which matters more here than for a name: a handler reads
    the direction by equality, so an unknown value - a capitalised one especially -
    would fall to a default side and answer ``ok: true``, which is silent wrong
    geometry.

    Membership against a tuple compares and does not hash, so a list or an object from
    a direct caller reaches this refusal instead of raising ``TypeError`` out of
    the rule.
    """
    if direction in DIRECTION_NAMES:
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        f"Unknown direction {direction!r} - use 'positive', 'negative' or "
        "'symmetric'",
    )


def revolve_axis_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a revolve axis value earns, or None.

    ``axis_origin_*`` default to 0 and ``axis_direction_*`` to (1, 0, 0), the
    handler's own defaults. Each value must be a number in Fusion's range and
    finite - a numeric string, an int too large for ``float()`` (``10**400`` is a
    valid JSON number) or NaN/Infinity would otherwise reach the handler's
    arithmetic as an untyped error and mock mode as a crash or a NaN reply. A
    direction whose length overflows (two components near DBL_MAX) is refused
    with its own sentence and a hint to scale it down. A zero direction has no
    axis to revolve about; the handler refuses it before it builds the
    construction line, and mock mode answers the same sentence rather than
    inventing a fallback axis.
    """
    values: dict[str, float] = {}
    for field, default in (
        ("axis_origin_x", 0),
        ("axis_origin_y", 0),
        ("axis_origin_z", 0),
        ("axis_direction_x", 1),
        ("axis_direction_y", 0),
        ("axis_direction_z", 0),
    ):
        value = params.get(field, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return _hints.Refusal(
                "INVALID_INPUT",
                f"Invalid input: {field} must be a number, got {value!r}",
            )
        try:
            magnitude = float(value)
        except OverflowError:
            return _hints.Refusal(
                "INVALID_INPUT",
                f"Invalid input: {field} is outside the range Fusion can store",
            )
        if not math.isfinite(magnitude):
            return _hints.Refusal(
                "INVALID_INPUT",
                f"Invalid input: {field} must be finite, got {value!r}",
            )
        values[field] = magnitude
    direction = (
        values["axis_direction_x"],
        values["axis_direction_y"],
        values["axis_direction_z"],
    )
    # Two components near DBL_MAX overflow hypot to inf, which would normalise to a
    # zero unit vector; the components themselves are storable, their length is not.
    if not math.isfinite(math.hypot(*direction)):
        return _hints.Refusal(
            "INVALID_INPUT",
            "Invalid input: axis_direction_x/y/z length overflows — scale the "
            "direction down",
            hints=(
                "Scale axis_direction_x/y/z down: only the direction matters, not "
                "the magnitude.",
            ),
        )
    if any(direction):
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        "Invalid input: revolve axis direction is zero-length — pass "
        "axis_direction_x/y/z",
    )


def timeline_selector_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a ``set_timeline_position`` selector earns, or None.

    Judged from the parameters alone, so mock mode refuses the same calls instead of
    rehearsing one the add-in answers with a refusal.  A bool is not a position:
    ``isinstance(True, int)`` is True in Python, and writing ``True`` would land on
    marker 1 while the caller thinks it asked for something else.
    """
    position = params.get("position")
    feature_name = params.get("feature_name")
    if position is None and feature_name is None:
        return _hints.Refusal(
            "INVALID_INPUT",
            "set_timeline_position needs position or feature_name",
            hints=("Call get_timeline for the timeline names and their indexes.",),
        )
    if position is not None and feature_name is not None:
        return _hints.Refusal(
            "INVALID_INPUT",
            "set_timeline_position takes position or feature_name, not both",
        )
    whole = not isinstance(position, bool) and isinstance(position, int)
    if position is not None and not whole:
        return _hints.Refusal(
            "INVALID_INPUT",
            "position must be a whole number of timeline entries",
        )
    return None


def timeline_position_refusal(position: int, count: int) -> _hints.Refusal | None:
    """The refusal a marker position outside ``0..count`` earns, or None.

    The range depends on the design, so the count is passed in rather than looked up:
    the handler hands over the real one and mock mode its own, and the message is the
    same sentence either way.
    """
    if 0 <= position <= count:
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        f"position {position} is outside this timeline: valid values are 0..{count}",
    )


def delete_selector_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a ``delete_feature`` selector earns, or None.

    Judged from the parameters alone, so mock mode refuses the same calls.  A bool is
    not an index: ``isinstance(True, int)`` is True in Python, and deleting entry 1
    when the caller meant "no index" would remove work nobody named.
    """
    index = params.get("index")
    feature_name = params.get("feature_name")
    if index is None and feature_name is None:
        return _hints.Refusal(
            "INVALID_INPUT",
            "delete_feature needs feature_name or index",
            hints=("Call get_timeline for the timeline names and their indexes.",),
        )
    if index is not None and feature_name is not None:
        return _hints.Refusal(
            "INVALID_INPUT",
            "delete_feature takes feature_name or index, not both",
        )
    whole = not isinstance(index, bool) and isinstance(index, int)
    if index is not None and not whole:
        return _hints.Refusal(
            "INVALID_INPUT",
            "index must be a whole number of timeline entries",
        )
    return None


def delete_index_refusal(index: int, count: int) -> _hints.Refusal | None:
    """The refusal an index outside ``0..count - 1`` earns, or None.

    The count is passed in for the same reason the marker range takes one: the handler
    knows the real timeline and mock mode its own, and neither can guess the other's.
    """
    if 0 <= index < count:
        return None
    if count == 0:
        # "valid values are 0..-1" is not a range, and a fresh parametric document —
        # or a timeline this tool just emptied — has nothing to delete.
        return _hints.Refusal(
            "INVALID_INPUT",
            "this timeline is empty: there is no entry to delete",
            hints=("get_timeline reports timeline_count; build something first.",),
        )
    return _hints.Refusal(
        "INVALID_INPUT",
        f"index {index} is outside this timeline: valid values are 0..{count - 1}",
    )


def surface_tool_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a ``trim_surface`` tool choice earns, or None when it has one.

    A trim takes exactly one tool, and the two parameters are alternatives; a call
    with both or neither has not said what to trim with, so Fusion is never asked.
    ``params`` carries ``tool_name`` and ``tool_plane`` as the caller sent them,
    ``None`` meaning unset.  Whether either names something that exists needs the
    design.
    """
    if bool(params.get("tool_name")) != bool(params.get("tool_plane")):
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        "trim_surface needs exactly one of tool_name (a body) or tool_plane "
        "(xy, xz or yz)",
        hints=("Pass tool_name (a body), or tool_plane (xy, xz or yz), but not both.",),
    )


def trim_self_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a trim that names one body as both target and tool earns.

    Judged from the two names, the way ``components_differ_refusal`` judges a joint
    between one component and itself: mock mode has no design to resolve them in, so
    the sentence has to come from the strings.  The handler also compares the resolved
    bodies' ``entityToken``s, which catches two spellings of one body
    (``Component/Body1`` and a bare ``Body1``) that the names cannot.
    """
    body_name = params.get("body_name")
    tool_name = params.get("tool_name")
    if body_name and tool_name and str(body_name) == str(tool_name):
        return _hints.Refusal(
            "INVALID_INPUT",
            "trim_surface cannot trim a body with itself",
            hints=("Pass a plane or a different body.",),
        )
    return None


def cell_index(value: Any) -> int | None:
    """The cell index *value* names, or None when it names none.

    A whole number, or a string of digits, is an index.  A signed string is not, and a
    negative number is left to ``keep_cells_refusal``, which refuses it as below zero -
    a sign check here would only move the mistake downstream.  A bool is not an index
    either, though it is an ``int`` in Python: ``True`` would reach Fusion as cell 1.
    A fractional float is out for the reason ``handler_base._body_or_index`` refuses
    one - truncating 1.9 would pick a cell nobody asked for.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        # ``isdecimal``, not ``isdigit``: some digit-valued characters ("²") pass
        # ``isdigit`` and raise in ``int()``, which would escape as an internal error.
        return int(text) if text.isdecimal() else None
    return None


def keep_cells_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a ``trim_surface`` cell selector earns, or None when it is usable.

    ``params`` carries ``keep_cells`` as the caller sent it.  A cell is named by its
    index, so a word is a caller mistake Fusion cannot report; the indices are
    converted here the way the handler converts them, which is why a numeric string
    is accepted.  Whether an index is in range needs the cells Fusion computes.
    The schema types each entry as an integer with a minimum of 0, so the gate
    refuses those first for MCP callers; this sentence is the direct-wire answer.
    An empty list is refused here too, and a negative index with it: the caller asked
    to keep no cell, or one that cannot exist, and no design makes either work - so
    mock mode answers the same sentence instead of rehearsing ``ok: true``.  Before
    this rule the empty list reached Fusion and came back ``2 :
    InternalValidationError``, which names nothing.  A *missing* ``keep_cells`` is not
    this rule's: the schema requires it, and what a caller that omitted it gets is the
    missing argument, not a sentence about cells.  An explicit ``null`` is not missing
    - it is a value that is not a list, and it is refused as one.
    """
    if "keep_cells" not in params:
        return None
    cells = params["keep_cells"]
    if not isinstance(cells, (list, tuple)):
        # A string is iterable, so ``keep_cells: "12"`` would otherwise be read as
        # cells 1 and 2 - two indices nobody sent.
        return _hints.Refusal(
            "INVALID_INPUT",
            "keep_cells takes a list of cell indices",
            hints=("Pass whole-number cell indices, counted from 0, as an array.",),
        )
    if not cells:
        return _hints.Refusal(
            "INVALID_INPUT",
            "keep_cells must name at least one cell to keep",
            hints=("A trim has to leave a cell behind; name the cells that survive.",),
        )
    for index in cells:
        value = cell_index(index)
        if value is None:
            return _hints.Refusal(
                "INVALID_INPUT",
                f"keep_cells takes cell indices, not {index!r}",
                hints=("Pass whole-number cell indices, counted from 0.",),
            )
        if value < 0:
            return _hints.Refusal(
                "INVALID_INPUT",
                "keep_cells counts from 0, so a cell index is 0 or more",
                hints=("Cell 0 is the first; the reply's cells is the last plus one.",),
            )
    return None


def _export_format(params: Mapping[str, Any]) -> str:
    """The format an ``export`` call names, from ``format`` or the path's extension.

    One spelling for the handler and mock mode: the handler dispatches on it, and the
    validators judge it, so it has to mean the same thing on both sides.
    """
    fmt = params.get("format")
    if fmt:
        return str(fmt).lower()
    path = str(params.get("file_path") or "")
    return os.path.splitext(path)[1].lstrip(".").lower()


def export_target_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal an ``export`` call with no usable format earns, or None.

    Two sentences, because they answer different mistakes.  A call that names nothing
    (``format`` empty, no ``file_path``) is told what to pass; a call that names a
    format the tool cannot write keeps the sentence the handler used to raise, which
    the plan freezes (D2).

    ``format`` is a schema enum, so the gate answers a mistyped one; a ``file_path``
    whose extension names no export is the one route around the enum, and without this
    check it would fall through to the F3D branch with ``obj`` in hand.
    """
    fmt = _export_format(params)
    if fmt in EXPORT_FORMATS:
        return None
    if fmt:
        message = f"Unknown format: {fmt}. Expected: stl, step, f3d"
    else:
        message = "Specify format (stl/step/f3d) or file_path with extension"
    return _hints.Refusal(
        "INVALID_INPUT",
        message,
        hints=(
            "Pass format='stl', 'step' or 'f3d', or a file_path that ends in one "
            "of those.",
        ),
    )


def export_body_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal an STL or STEP export without a body earns, or None.

    F3D exports the document, so it needs no body; the two messages differ only in
    the format they name, and are kept verbatim, which is why one validator answers
    both.
    """
    if params.get("body_name"):
        return None
    fmt = _export_format(params)
    if fmt == "stl":
        message = "body_name required for STL export"
    elif fmt in ("step", "stp"):
        message = "body_name required for STEP export"
    else:
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        message,
        hints=("Pass body_name naming the body to export.",),
    )


def import_step_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal an ``import_step`` call whose ``file_path`` cannot name a STEP file
    earns, or None.

    Judged from the parameter alone - blank, not a string, or an extension that is not
    ``.step``/``.stp`` - so the add-in and mock mode answer the same sentence.  Whether
    the file exists at that path is the handler's check (it reads the filesystem, which
    this module does not; ``MOCK_DIVERGENCES["import_path_not_checked"]`` records the
    mock side).
    """
    raw = params.get("file_path")
    if not isinstance(raw, str) or not raw.strip():
        return _hints.Refusal(
            "INVALID_INPUT",
            "import_step needs a file_path naming a STEP file",
            hints=("Pass the path to a .step or .stp file.",),
        )
    path = raw.strip()
    if os.path.splitext(path)[1].lower() not in STEP_EXTENSIONS:
        return _hints.Refusal(
            "INVALID_INPUT",
            f"Not a STEP file: {path}",
            hints=(
                "import_step takes a .step or .stp file.",
                "For a mesh (STL, OBJ, 3MF), call import_mesh.",
            ),
        )
    return None


def import_mesh_step_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a STEP path handed to ``import_mesh`` earns, or None.

    ``import_mesh`` takes STL, OBJ and 3MF only; a ``.step``/``.stp`` path is the
    common way a caller reaches the wrong import tool, so it is refused with the name
    of the right one instead of Fusion's mesh-reader failure.
    """
    raw = params.get("file_path")
    if (
        isinstance(raw, str)
        and os.path.splitext(raw.strip())[1].lower() in STEP_EXTENSIONS
    ):
        return _hints.Refusal(
            "INVALID_INPUT",
            f"Not a mesh file: {raw.strip()} — call import_step for a STEP file",
            hints=(
                "import_mesh takes STL, OBJ or 3MF; call import_step for a STEP file.",
            ),
        )
    return None


def move_component_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a ``move_component`` call with an unusable parameter earns, or None.

    Pure: the name is judged as a name and the four numbers as finite numbers; whether
    the name resolves to an occurrence, and whether that occurrence holds bodies, needs
    the design and is the handler's refusal.
    """
    raw = params.get("component_name")
    if not isinstance(raw, str) or not raw.strip():
        return _hints.Refusal(
            "INVALID_INPUT",
            "move_component needs a component_name naming an occurrence",
            hints=(
                "Pass a component name or occurrence label; list_components reports "
                "both.",
            ),
        )
    axis = params.get("rotation_axis", "z")
    if axis not in COMPONENT_ROTATION_AXES:
        return _hints.Refusal(
            "INVALID_INPUT",
            f"Unknown rotation_axis '{axis}' — use x, y or z",
            hints=("Pass rotation_axis as 'x', 'y' or 'z'.",),
        )
    for field in ("x", "y", "z", "rotation_angle"):
        value = params.get(field, 0)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return _hints.Refusal(
                "INVALID_INPUT",
                f"{field} must be a number, not {value!r}",
                hints=(
                    "Pass a finite number: x/y/z in cm, rotation_angle in degrees.",
                ),
            )
        try:
            magnitude = float(value)
        except OverflowError:
            # An int too large for a float: ``float()`` raises here, and it would
            # otherwise escape ``math.isfinite`` as an untyped error.
            return _hints.Refusal(
                "INVALID_INPUT",
                f"{field} is outside the range Fusion can store",
                hints=("Send a value in Fusion's numeric range.",),
            )
        if not math.isfinite(magnitude):
            return _hints.Refusal(
                "INVALID_INPUT",
                f"{field} must be finite, not {value!r}",
                hints=(
                    "Pass a finite number: x/y/z in cm, rotation_angle in degrees.",
                ),
            )
    return None


def cam_target_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a ``cam_generate_toolpath`` with nothing to generate earns, or None.

    ``operation_name`` alone is enough: the handler searches every setup for it,
    refuses a name held by more than one, and the narrowed search refuses a name held
    twice inside a setup as well.  Judged before the CAM product is looked up: the
    caller can fix this call without Fusion, and the add-in's other parameter checks
    come first too.
    """
    if (
        params.get("generate_all")
        or params.get("setup_name")
        or params.get("operation_name")
    ):
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        "Provide setup_name, operation_name, or generate_all=true",
        hints=(
            "Pass operation_name to generate that one operation, or setup_name "
            "for all of that setup's.",
            "generate_all=true generates every setup's toolpaths.",
        ),
    )


def symmetry_line_refusal(params: Mapping[str, Any]) -> _hints.Refusal | None:
    """The refusal a ``symmetry`` constraint with no mirror line earns, or None.

    ``symmetry`` is the one constraint type built from three entities: the two that
    are mirrored and the line they are mirrored about.  The line is its own
    parameter, so a call without it is short an argument — judged here, before a
    sketch is read, so mock mode (which has no sketch) answers it too.  Whether the
    index names a line needs Fusion; that one was given does not.
    """
    if params.get("constraint_type") != "symmetry":
        return None
    if params.get("symmetry_line") is not None:
        return None
    return _hints.Refusal(
        "INVALID_INPUT",
        "symmetry needs symmetry_line — the index of the sketch line the two "
        "entities are mirrored about",
        hints=("Pass symmetry_line: the index of a sketch line to mirror about.",),
    )


def sketch_plane_z_note() -> str:
    """What the caller is told when a ``z`` was projected away onto the sketch plane.

    A success note, never a refusal: the geometry exists, in the sketch plane, and the
    note is the only thing that says the ``z`` did not move it.  Mock mode reports it
    too, so it is one sentence rather than two copies of one.
    """
    return (
        "Sketch curves lie in the sketch plane, so the z component was "
        "dropped instead of being added to the plane's own offset. "
        "Use create_sketch(z_offset=...) to move the plane itself."
    )
