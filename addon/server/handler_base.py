"""The command handler's shared half: dispatch, the attribute tables, the helpers.

``__init__`` builds the dispatch table and ``execute_command`` runs it.  A helper
lives here when two or more domains call it, or when dispatch calls it directly:
one domain owning it would make that domain's module the dependency of another.
``command_handler.CommandHandler`` is this class plus one class per domain, so a
helper here cannot be unreachable, only under-sorted.
"""

import inspect
import time
import traceback
from collections.abc import Mapping
from contextlib import suppress
from typing import Any, Callable, ClassVar

from . import fusion_api as adsk
from . import get_logger
from . import hints as _hints
from . import rules as _rules
from .mutation_commands import MUTATION_COMMANDS, no_op_warning

log = get_logger("handler")

#: One row of ``_body_area``: the body, the component that holds it, the occurrence
#: label it sits in.  Both labels are ``None`` for the root's own bodies.
_BodyEntry = tuple[Any, str | None, str | None]


# Every ``*Commands`` class is a mixin: ``CommandHandler`` composes it with this one,
# so a mixin's body uses ``self._root()``, ``self.app`` and the shared helpers without
# inheriting them.  A mixin declares that contract to a type checker instead - it
# imports ``HandlerBase`` under ``TYPE_CHECKING`` as ``_Contract`` and binds
# ``_Contract = object`` at runtime - so a checker sees the members while the
# hierarchy ``CommandHandler`` builds is unchanged.  ``tests/test_addon_sources.py``
# enforces both halves: the declaration, and that the runtime base stays ``object``.
#: The advice an error Fusion recorded on an operation earns, wherever it is reported
#: from: the early raise and the one at the wait's bound answer the same two lines.
_GENERATION_HINTS = (
    "cam_get_operation_info shows the operation's parameters and tool.",
    "An operation with no tool cannot generate; give it one with "
    "cam_create_operation(tool_diameter=...) or tool_json.",
)

#: Execution-budget reserve kept free for the before/after ``_snapshot`` calls when
#: a CAM generation wait is scaled to the bridge's remaining budget.  Without it a
#: generation near the bridge timeout leaves the post-mutation snapshot no time and
#: turns an applied mutation into ``TIMEOUT_RUNNING``.
SNAPSHOT_RESERVE_S = 5.0


def _generation_bound_hint(timeout: float) -> str:
    """Hint naming the CAM wait bound actually passed to ``_wait_future``."""
    if timeout < 25.0:
        return (
            f"The wait is the add-in's own bound ({timeout:g}s), scaled to stay "
            "inside the bridge's execution budget minus the "
            f"{SNAPSHOT_RESERVE_S:g}s snapshot reserve."
        )
    return (
        f"The wait is the add-in's own bound ({timeout:g}s), keeping the "
        f"{SNAPSHOT_RESERVE_S:g}s snapshot reserve when a wait is scaled inside "
        "the bridge's execution budget."
    )


def _same_occurrence(stored: str, label: str) -> bool:
    """Whether *label* names the occurrence *stored* was taken from.

    Both the path and the leaf are accepted: the path is unique and is what a reply
    prints, and a caller who typed the short form the design showed them should not
    have to guess it grew a parent.
    """
    return stored == label or stored.endswith("+" + label)


def _script_read_only(params: Mapping[str, Any]) -> bool:
    """Whether ``execute_code``'s script provably cannot write.

    ``True`` when the script does not parse: it never runs, so it cannot write, and the
    handler refuses it with ``SCRIPT_ERROR`` - the snapshot a "may write" answer would
    take (it asks Fusion for the whole design's mass) buys nothing on a call about to
    fail.
    ``ValueError`` covers the strings ``ast.parse`` refuses for a reason that is not
    syntax, a lone NUL among them: uncaught, it would escape the dispatch envelope.
    The classifier fails closed: imports, decorators, class definitions, keyword/star
    call arguments and calls through aliases or shadowed names all answer "may write",
    so the snapshot and deltas stay on.
    """
    try:
        return not _rules.script_may_write(str(params.get("code") or ""))
    except (SyntaxError, ValueError):
        return True


class HandlerBase:
    @staticmethod
    def _occurrence_label(occ) -> str:
        """Fusion's unique name for an occurrence.

        Measured on 2707.1.23 with ``Child`` nested under ``Sopra``: ``name`` is
        ``Child:1`` and ``fullPathName`` is ``Sopra:1+Child:1``.  The leaf is not
        unique - two parents can each place a ``Child`` - so the path is what a reply
        reports and what a qualifier takes.
        """
        return occ.fullPathName or occ.name

    def __init__(self):
        self.app = adsk.core.Application.get()
        self.ui = self.app.userInterface
        #: Set by ``EventBridge`` (construction and reload); ``health`` reports the
        #: queue's depth from it.  None
        #: when a handler is built without a bridge (a unit test), which the command
        #: answers as an unknown depth rather than an error.  Annotated for a reader:
        #: no configured gate analyses ``addon/``, so nothing else would.
        self.bridge: Any = None
        self._commands: dict[str, Callable[..., Any]] = {
            name: getattr(self, name) for name in self._COMMAND_NAMES
        }

    # ------------------------------------------------------------------
    # Dispatch
    # ------------------------------------------------------------------
    # Canonical camera presets, (eye_dir, up_vec) in Fusion's Z-up world.
    # Shared by render_view and export_view_sheet.
    _VIEW_DIRS: ClassVar[dict[str, Any]] = {
        "iso": ((1.0, -1.0, 1.0), (0.0, 0.0, 1.0)),
        "iso_ne": ((1.0, 1.0, 1.0), (0.0, 0.0, 1.0)),
        "iso_nw": ((-1.0, 1.0, 1.0), (0.0, 0.0, 1.0)),
        "iso_sw": ((-1.0, -1.0, 1.0), (0.0, 0.0, 1.0)),
        "front": ((0.0, -1.0, 0.0), (0.0, 0.0, 1.0)),
        "back": ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
        "top": ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0)),
        "bottom": ((0.0, 0.0, -1.0), (0.0, 1.0, 0.0)),
        "right": ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
        "left": ((-1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
    }

    # Commands that can change body mass / bbox / body count.  Only these
    # get before/after snapshots so agents can sanity-check without a render.
    # The set itself is canonical in `mutation_commands.py`, which the server
    # package imports by path and mock mode reads through it.
    _MUTATION_COMMANDS = MUTATION_COMMANDS

    # The dispatch table: command name -> method of this class.  A class
    # attribute rather than a literal, so a name that has no method cannot be
    # listed (`__init__` resolves it) and a reloaded handler cannot inherit a
    # table built by another instance.
    _COMMAND_NAMES: ClassVar[frozenset[str]] = frozenset(
        {
            "new_document",
            "save_document",
            "get_scene_info",
            "get_object_info",
            "list_edges",
            "list_faces",
            "get_bounding_box",
            "list_components",
            # sketch
            "create_sketch",
            "draw_rectangle",
            "draw_circle",
            "draw_line",
            "draw_arc",
            "draw_spline",
            "create_polygon",
            "draw_circles",
            "add_constraint",
            "auto_constrain",
            "add_dimension",
            "offset_curve",
            "trim_curve",
            "extend_curve",
            "project_geometry",
            # features
            "extrude",
            "revolve",
            "sweep",
            "loft",
            "fillet",
            "chamfer",
            "shell",
            "mirror",
            "create_hole",
            "rectangular_pattern",
            "circular_pattern",
            "create_thread",
            "draft_faces",
            "split_body",
            "split_face",
            "offset_faces",
            "scale_body",
            "suppress_feature",
            "unsuppress_feature",
            "get_timeline",
            "set_timeline_position",
            "delete_feature",
            # body operations
            "move_body",
            "rename_body",
            "export_stl",
            "export_step",
            "export_f3d",
            "export_view_sheet",
            "export",
            "import_mesh",
            "import_step",
            "create_box_parametric",
            "boolean_operation",
            "delete_all",
            "undo",
            # direct primitives
            "create_box",
            "create_cylinder",
            "create_sphere",
            "create_torus",
            # construction geometry
            "create_construction_plane",
            "create_construction_axis",
            "create_ucs",
            # assembly
            "create_component",
            "move_component",
            "add_joint",
            "set_joint_value",
            "create_as_built_joint",
            "create_rigid_group",
            # inspection / analysis
            "measure_distance",
            "measure_angle",
            "get_physical_properties",
            "create_section_analysis",
            "check_interference",
            "compare_meshes",
            # appearance
            "set_appearance",
            "set_color",
            # parameters
            "get_parameters",
            "create_parameter",
            "set_parameter",
            "delete_parameter",
            # surface operations
            "patch_surface",
            "stitch_surfaces",
            "thicken_surface",
            "ruled_surface",
            "trim_surface",
            # sheet metal
            "create_base_flange",
            "create_flange",
            "create_bend",
            "flat_pattern",
            "unfold",
            # code execution
            "execute_code",
            # CAM
            "cam_list_setups",
            "cam_list_operations",
            "cam_get_operation_info",
            "cam_create_setup",
            "cam_create_operation",
            "cam_generate_toolpath",
            "cam_post_process",
            # health
            "ping",
            # Queued like every other command - never on the HTTP thread's fast path,
            # which is the whole point: an answer here proves the main thread ran.
            "health",
            # design type safety
            "get_design_type",
            "set_design_type",
            # perception
            "render_view",
        }
    )

    def execute_command(self, command: dict) -> dict:
        """Route *command* to the correct handler; return a response dict."""
        cmd_type = command.get("type")
        params = command.get("params", {})

        commands = self._commands
        handler = commands.get(cmd_type or "")
        if handler is None:
            # Infrastructure-level failure (not an application error) —
            # keep the legacy error envelope so the client raises.
            return {
                "status": "error",
                "error_kind": "UNKNOWN_COMMAND",
                "message": f"Unknown command: {cmd_type}",
            }

        is_mutation = cmd_type in self._MUTATION_COMMANDS
        if is_mutation and cmd_type == "execute_code" and _script_read_only(params):
            # A script that cannot write earns neither the snapshot nor the warning: the
            # snapshot is the expensive half (Fusion computes the mass of every body to
            # answer it), and a read's identical delta is the noise issue #209 is about.
            is_mutation = False
        snap_before = self._snapshot() if is_mutation else None

        try:
            # A direct handler caller can bypass the schema gate
            # (spec D12), so the handler's own signature is the last check: an
            # argument the tool does not declare - or a missing one - must arrive
            # as a typed refusal, not a bare TypeError that classifies as UNKNOWN.
            try:
                inspect.signature(handler).bind(**params)
            except TypeError as exc:
                raise _hints.Refusal(
                    "INVALID_INPUT",
                    f"{cmd_type}: {exc}",
                    hints=_rules.SIGNATURE_REFUSAL_HINTS,
                ) from None
            t0 = time.monotonic()
            result = handler(**params)
            elapsed = time.monotonic() - t0
            log.debug("%s completed in %.3fs", cmd_type, elapsed)
        except Exception as exc:
            log.error("%s raised: %s", cmd_type, exc)
            error_kind, hint_list = _hints.classify(exc)
            return {
                "status": "success",
                "result": {
                    "ok": False,
                    "error_kind": error_kind,
                    "error_message": str(exc) or exc.__class__.__name__,
                    "hints": hint_list,
                    "traceback": traceback.format_exc(),
                },
            }

        if not isinstance(result, dict):
            result = {"value": result}
        result.setdefault("ok", True)

        if is_mutation and snap_before is not None:
            snap_after = self._snapshot()
            if snap_after is not None:
                deltas = self._compute_deltas(snap_before, snap_after)
                result["deltas"] = deltas
                # A mutation whose snapshot did not move is a silent no-op: it answers
                # ok: true, and an agent that stops there has learned nothing.  A
                # refusal would be wrong - clipping nothing can be what was asked - so
                # it is reported instead, from the one table that says which commands'
                # success the snapshot cannot judge.  ``setdefault``: a handler's own
                # warning describes the call it just made and outranks this one.  ``or
                # ""`` is not reachable - the dispatch above matched on this key - and
                # only narrows the name for a checker.
                if (warning := no_op_warning(cmd_type or "", deltas)) is not None:
                    result.setdefault("warning", warning)

        return {"status": "success", "result": result}

    def _design(self):
        """The active document's Design product.

        Prefer the explicit DesignProductType lookup: when the Manufacture
        (or another) workspace is active, ``app.activeProduct`` returns the
        CAM product instead of the design, which breaks every handler that
        assumes a fusion.Design.
        """
        doc = self.app.activeDocument
        if doc is not None:
            with suppress(Exception):
                design = doc.products.itemByProductType("DesignProductType")
                if design is not None:
                    return design
        d = self.app.activeProduct
        if d is None or not hasattr(d, "rootComponent"):
            raise RuntimeError(
                "No active design — call new_document to create one "
                "(Fusion has no document open)"
            )
        return d

    def _root(self):
        return self._design().rootComponent

    def _last_sketch(self):
        root = self._root()
        if root.sketches.count == 0:
            raise RuntimeError("No sketch available — create one first")
        return root.sketches.item(root.sketches.count - 1)

    def _sketch(self, name: str | None = None):
        """The sketch called ``name``, or the most recent one when it is falsy.

        Seventeen handlers resolve the same way; the truthiness test is load-bearing
        (an empty string means "the last one", not a sketch called "").
        """
        return self._sketch_by_name(name) if name else self._last_sketch()

    def _sketch_by_name(self, name: str):
        root = self._root()
        for i in range(root.sketches.count):
            s = root.sketches.item(i)
            if s.name == name:
                return s
        raise RuntimeError(f"Sketch '{name}' not found")

    @staticmethod
    def _point3d(values, label: str):
        """``Point3D.create(*values)``, naming the parameter when it is unset.

        The construction tools take optional point lists; unpacking None raised
        TypeError from inside Fusion's binding, which said nothing a caller could
        act on.  The check is judged from the parameter alone, so it lives in
        ``rules`` and mock mode answers it identically.
        """
        if refusal := _rules.point3d_refusal({label: values}):
            raise refusal
        return adsk.core.Point3D.create(*values)

    def _body_area(self) -> list["_BodyEntry"]:
        """Every body in the design, in the order the resolver walks it.

        ``(body, component name, occurrence label)``, the root's own first.  A root body
        carries ``None`` for both labels: it belongs to no occurrence, and that ``None``
        is the ``component`` every read has always reported for one.  The occurrences'
        bodies are their *proxies*, in root coordinate space, which is what a boolean
        operation needs.  ``body_index`` counts along this list, so an index reaches a
        body in an assembly design - where ``rootComponent.bRepBodies`` is empty.
        """
        root = self._root()
        entries: list["_BodyEntry"] = [
            (root.bRepBodies.item(i), None, None) for i in range(root.bRepBodies.count)
        ]
        for occ in root.allOccurrences:
            entries.extend(
                (
                    occ.bRepBodies.item(i),
                    occ.component.name,
                    self._occurrence_label(occ),
                )
                for i in range(occ.bRepBodies.count)
            )
        return entries

    def _component_entries(self, label: str, area: list["_BodyEntry"] | None = None):
        """The bodies a component or occurrence name reaches, or ``None`` for no name.

        ``None`` - nobody answers to that name - is a different refusal from a component
        that exists and holds nothing, which is an empty list.  An occurrence name wins
        over a component name, because a component placed twice answers to one name
        twice while its occurrences are told apart by name.
        """
        root = self._root()
        # One walk per lookup: every ``bRepBodies.item(i)`` is a call into Fusion, and
        # a design assembled from components has the bodies to make that tell.
        area = self._body_area() if area is None else area
        # The occurrence first: it is the unique name, and a component may be *called*
        # what the root is called, which the root branch below would swallow.
        by_occurrence = []
        for entry in area:
            if entry[2] is not None and _same_occurrence(entry[2], label):
                by_occurrence.append(entry)
        if by_occurrence:
            return by_occurrence
        if label == root.name:
            return [entry for entry in area if entry[1] is None]
        by_component = [entry for entry in area if entry[1] == label]
        if by_component:
            return by_component
        if any(occ.component.name == label for occ in root.allOccurrences):
            return []
        return None

    def _resolve_body(self, name: str | None, *, shorthand: bool = True):
        """The body a name reaches, its component and its occurrence.

        Both labels are ``None`` for the root's own body.  The occurrence is the one
        name that always addresses the body it came from: a component placed twice
        answers to its component name twice, so a reply carrying only the component
        would hand back a string that is refused when it is passed in again.  For a
        nested occurrence it is Fusion's ``fullPathName`` (``Sopra:1+Child:1``),
        measured on 2707.1.23: ``name`` is only the leaf (``Child:1``), which two
        parents can share.

        A name is not an identity.  Fusion lets every component's first body be
        ``Body1``; measured on 2706.1.17, a design with three components holding one
        each answered every by-name call with ``Base``'s and made the other two
        unreachable, silently.  So the whole string is tried first - Fusion does not
        forbid ``/`` in a body name, and ``A/B`` must stay reachable - then
        ``Component/Body`` or ``Occurrence/Body``, then a component name that holds
        exactly one body.  A name several components share is refused with every
        candidate: a caller that meant one part must learn which one it got.

        ``shorthand=False`` leaves the last step out, for the command that also accepts
        a *component* name: ``get_bounding_box`` answers for the component, with the
        union its reply documents, and would otherwise report a single-body component
        as a body instead.
        """
        if refusal := _rules.body_name_refusal({"body_name": name}):
            raise refusal
        name = name or ""
        area = self._body_area()
        exact = [entry for entry in area if entry[0].name == name]
        if exact:
            return self._one_body(name, exact)
        if "/" in name:
            return self._qualified_body(name, area)
        entries = self._component_entries(name, area) if shorthand else None
        if entries is not None and len(entries) == 1:
            return entries[0]
        if entries:
            held = ", ".join(sorted({entry[0].name for entry in entries}))
            raise _hints.Refusal(
                "BODY_NOT_FOUND",
                f"'{name}' is a component holding {len(entries)} bodies: {held}",
                hints=(
                    f"Qualify one of them as '{name}/<body>'.",
                    "get_scene_info lists every body with the component that holds it.",
                ),
            )
        raise _hints.Refusal(
            "BODY_NOT_FOUND",
            f"Body '{name}' not found",
            hints=(
                "get_scene_info lists every body with the component that holds it.",
                "Qualify it as 'Component/Body' when several components share a name.",
            ),
        )

    def _qualified_body(self, name: str, area: list["_BodyEntry"] | None = None):
        """The body named after the qualifier in *name*, trying each separator.

        A name has no single sensible split: a body may be called ``A//B``, and a
        component or occurrence name may contain ``/`` of its own, so the qualifier is
        the longest left-hand side that names something.  The rightmost split is tried
        first, and an unknown-component refusal quotes the longest candidate - the one
        the caller most likely meant.
        """
        missing = None
        for index in range(len(name) - 1, -1, -1):
            if name[index] != "/":
                continue
            qualifier, wanted = name[:index].strip(), name[index + 1 :].strip()
            if not qualifier or not wanted:
                continue
            entries = self._component_entries(qualifier, area)
            if entries is None:
                missing = missing or qualifier
                continue
            return self._held_body(entries, qualifier, wanted, name)
        raise _hints.Refusal(
            "NAME_NOT_FOUND",
            f"Component '{missing or name}' not found",
            hints=(
                "list_components names every component and occurrence.",
                "A component placed twice is qualified by its occurrence name.",
            ),
        )

    def _held_body(
        self,
        entries: list["_BodyEntry"],
        qualifier: str,
        wanted: str,
        name: str,
    ):
        """The body *wanted* among *entries*, the bodies a qualifier reached."""
        matches = [entry for entry in entries if entry[0].name == wanted]
        if matches:
            return self._one_body(name, matches)
        held_names = sorted({entry[0].name for entry in entries})
        qualified = ", ".join(f"{qualifier}/{held_name}" for held_name in held_names)
        holds = f": {', '.join(held_names)}" if held_names else ""
        raise _hints.Refusal(
            "BODY_NOT_FOUND",
            f"Component '{qualifier}' holds no body named '{wanted}'{holds}",
            hints=(
                (f"Ask for one of: {qualified}",)
                if held_names
                else ("This component holds no bodies.",)
            ),
        )

    def _one_body(self, name: str, matches: list):
        """The body among *matches*, or a refusal naming every qualified candidate.

        More than one body of the name *inside one component* is not ambiguity this can
        settle: Fusion allows it, ``export_stl`` documents that a component holding two
        ``Body1`` still exports one, and no syntax says which - so the first is
        taken, the way it always was.  Matches that span components are the defect,
        and those are refused because the caller can qualify and has to.
        """
        holders = {(entry[1], entry[2]) for entry in matches}
        if len(holders) == 1:
            return matches[0]
        root_name = self._root().name
        placed: dict[str, int] = {}
        for occurrence in self._root().allOccurrences:
            name_ = occurrence.component.name
            placed[name_] = placed.get(name_, 0) + 1

        def label(entry):
            # The component name when it places one occurrence, because that is what
            # list_components and get_scene_info show; the occurrence name otherwise,
            # because it is the only thing that tells two instances apart.  A placed
            # component called what the root is called gets the same treatment: its
            # bare component name would read as the root's, a different body.
            if entry[2] is None:
                return root_name
            if placed.get(entry[1], 0) > 1 or entry[1] == root_name:
                return entry[2]
            return entry[1]

        candidates = [f"{label(entry)}/{entry[0].name}" for entry in matches]
        raise _hints.Refusal(
            "BODY_AMBIGUOUS",
            f"Body '{name}' is held by {len(matches)} bodies: "
            f"{', '.join(candidates)}",
            hints=(
                f"Qualify it: {candidates[0]}",
                "list_components names every component and occurrence.",
            ),
        )

    def _body_by_name(self, name: str | None):
        return self._resolve_body(name)[0]

    def _body_and_component(self, body_name: str | None, body_index: int):
        """The body a selector names, and the component that holds it (``None``: root).

        Six selectors take ``body_name``/``body_index`` in preference order; the
        truthiness test keeps "" meaning "use the index".  The index counts along the
        resolver's walk - the root's bodies, then every occurrence's - because
        ``rootComponent.bRepBodies`` is empty in an assembly design, so the old index
        reached nothing there at all.
        """
        if body_name:
            return self._resolve_body(body_name)
        area = self._body_area()
        index = 0 if body_index is None else body_index
        # ``True`` is an ``int`` in Python, a string is an index nobody meant, and a
        # fractional float used to reach Fusion, which answered with its own TypeError.
        # Truncating 1.9 to 1 would be worse than either: a silently wrong body.
        whole = not isinstance(index, bool) and (
            isinstance(index, int)
            or (isinstance(index, float) and index.is_integer())
        )
        if not whole:
            raise _hints.Refusal(
                "INVALID_INPUT",
                f"body_index {body_index!r} is not a whole number",
                hints=("Pass 0, 1, 2...; get_scene_info lists the bodies in order.",),
            )
        index = int(index)
        if not 0 <= index < len(area):
            raise _hints.Refusal(
                "INVALID_INPUT",
                f"body_index {index} is out of range: this design holds "
                f"{len(area)} bodies",
                hints=(
                    "get_scene_info lists every body with the component that holds it.",
                    "A body name survives a rebuild; a body_index does not.",
                ),
            )
        return area[index]

    def _body_or_index(self, body_name: str | None, body_index: int):
        return self._body_and_component(body_name, body_index)[0]

    @staticmethod
    def _surface_type_name(surface_type):
        """Fusion's own name for a ``SurfaceTypes`` member, keyed by the *member*.

        Two domains ask: ``list_faces`` reports it, and a refused tangent plane names
        the face's type.  Keying on the enum members rather than on numbers is what
        keeps the table from drifting from the enum: a build that lacks a member (the
        fakes declare three) simply does not offer that name, and an unknown value
        falls through as its raw form rather than being guessed at.
        """
        names = {
            getattr(adsk.core.SurfaceTypes, member): name
            for member, name in (
                ("PlaneSurfaceType", "Plane"),
                ("CylinderSurfaceType", "Cylinder"),
                ("ConeSurfaceType", "Cone"),
                ("SphereSurfaceType", "Sphere"),
                ("TorusSurfaceType", "Torus"),
                ("EllipticalCylinderSurfaceType", "EllipticalCylinder"),
                ("EllipticalConeSurfaceType", "EllipticalCone"),
                ("NurbsSurfaceType", "Nurbs"),
            )
            if hasattr(adsk.core.SurfaceTypes, member)
        }
        return names.get(surface_type, str(surface_type))

    @staticmethod
    def _face_by_index(body, face_index, hints=None):
        """The face at *face_index*, or a refusal naming the body's range.

        Three commands index a body's faces - a joint's face, the face an axis is
        normal to, and a CAM face selection - and the sentence a caller read was
        written three times with two hint sets. The message lives here; a caller may
        pass its own *hints* where the domain has more to say (a joint needs a
        cylindrical face), because that is advice about the *choice*, not the range.
        """
        if face_index is None or not 0 <= face_index < body.faces.count:
            raise _hints.Refusal(
                "INVALID_INPUT",
                f"Face index {face_index} is out of range for body "
                f"'{body.name}' ({body.faces.count} faces)",
                hints=hints
                or ("list_faces reports every face's index and surface_type.",),
            )
        return body.faces.item(face_index)

    def _component_by_name(self, name: str):
        root = self._root()
        if root.name == name:
            return root
        for occ in root.allOccurrences:
            if occ.component.name == name:
                return occ.component
        raise _hints.Refusal(
            "NAME_NOT_FOUND",
            f"Component '{name}' not found",
            hints=("Call list_components for the component names.",),
        )

    def _construction_plane(self, plane: str | None):
        root = self._root()
        m = {
            "xy": root.xYConstructionPlane,
            "yz": root.yZConstructionPlane,
            "xz": root.xZConstructionPlane,
        }
        # Still a refusal, and now one the rule table owns: an unset plane is a caller
        # mistake, defaulting to xy would build geometry nobody asked for, and mock
        # mode had no way to answer a name Fusion is never shown.
        if refusal := _rules.construction_plane_name_refusal(plane):
            raise refusal
        # The rule above refused every value that is not one of the three names, so
        # ``plane`` is set by here; ``or ""`` is only what lets a checker see that.
        return m[(plane or "").lower()]

    def _construction_axis(self, axis: str):
        root = self._root()
        m = {
            "x": root.xConstructionAxis,
            "y": root.yConstructionAxis,
            "z": root.zConstructionAxis,
        }
        # The name is judged by the rule table, so mock mode refuses the same call with
        # the same sentence - it used to rehearse `created: true` for `edge_name="w"`.
        if refusal := _rules.construction_axis_name_refusal(axis):
            raise refusal
        # Lowercased like _construction_plane, so "X" and "x" name the same axis.
        return m[(axis or "").lower()]

    @staticmethod
    def _timeline_count(design) -> int:
        """Timeline length, or 0 — ``design.timeline`` raises in direct mode.

        ``hasattr`` only swallows AttributeError, and Fusion raises RuntimeError
        ("3 : this is not a parametric design"), so the property has to be
        guarded rather than probed.
        """
        try:
            timeline = design.timeline
        except RuntimeError:
            return 0
        return timeline.count if timeline is not None else 0

    @staticmethod
    def _sketch_frame(sketch):
        """Origin and in-plane axes of the sketch.

        Read before any curve is added: if reading the transform failed after
        the mutation landed, the caller would see ``ok: false`` for geometry
        that was already created.
        """
        origin, x_axis, y_axis, _z_axis = sketch.transform.getAsCoordinateSystem()
        return origin, x_axis, y_axis

    @staticmethod
    def _model_point(frame, x: float, y: float):
        """Where a local ``(x, y)`` point on the sketch plane lands in model space."""
        origin, x_axis, y_axis = frame
        return [
            origin.x + x * x_axis.x + y * y_axis.x,
            origin.y + x * x_axis.y + y * y_axis.y,
            origin.z + x * x_axis.z + y * y_axis.z,
        ]

    @staticmethod
    def _report_dropped_z(result: dict, *z_values: float) -> dict:
        """Surface any z that was dropped, so the projection is never silent."""
        dropped = [z for z in z_values if z]
        if dropped:
            result["ignored_z"] = dropped[0] if len(dropped) == 1 else dropped
            result["note"] = _rules.sketch_plane_z_note()
        return result

    def _curve_by_index(self, sketch, curves, index, field: str):
        """The sketch curve *index* names, or a refusal that says which one missed.

        Every curve-taking tool used ``curves[index]`` with no guard, and three
        of Python's behaviours then decide what a caller sees - none of them an
        answer to the question asked: an index past the end raises ``IndexError``
        (``UNKNOWN``, no hints), a **negative** index silently wraps so
        ``curves[-1]`` constrains a curve nobody named (measured live:
        ``add_dimension(entity_one=-1, entity_two=-2)`` returned ``ok: true``),
        and ``True`` is an ``int`` in Python, so ``curves[True]`` is ``curves[1]``.
        """
        if isinstance(index, bool) or not isinstance(index, int):
            raise RuntimeError(
                f"{field} must be a whole-number curve index, got {index!r} - "
                f"sketch '{sketch.name}' has {len(curves)} curve(s)"
            )
        if not curves:
            raise RuntimeError(
                f"sketch '{sketch.name}' has no curves, so {field} {index} names "
                "nothing - draw the geometry first"
            )
        if index < 0 or index >= len(curves):
            raise RuntimeError(
                f"{field} {index} is outside sketch '{sketch.name}': it has "
                f"{len(curves)} curve(s), indexed 0..{len(curves) - 1}"
            )
        return curves[index]

    def _point_by_index(self, sketch, points, index, field: str):
        """The sketch point *index* names, or a refusal that says which one missed.

        ``midpoint`` and ``coincident`` resolve their first entity as a POINT, so
        it is read against the point collection: validated against the curve list,
        a point index that is also inside that list names the wrong item, and one
        past it is refused with advice about curves - a different collection.

        ``points`` is Fusion's collection (``count``/``item``), not a list: that is
        the surface it offers, and it is what the fake models.
        """
        count = points.count
        if isinstance(index, bool) or not isinstance(index, int):
            raise RuntimeError(
                f"{field} must be a whole-number point index, got {index!r} - "
                f"sketch '{sketch.name}' has {count} point(s)"
            )
        if count == 0:
            raise RuntimeError(
                f"sketch '{sketch.name}' has no points, so {field} {index} names "
                "nothing - draw the geometry first"
            )
        if index < 0 or index >= count:
            raise RuntimeError(
                f"{field} {index} is outside sketch '{sketch.name}': it has "
                f"{count} point(s), indexed 0..{count - 1}"
            )
        return points.item(index)

    def _set_suppressed(self, feature_name: str, suppressed: bool) -> dict:
        """Flip one timeline entry's ``isSuppressed``, by feature name.

        The entity check is the only guard here: an item can wrap no entity, and
        ``item.entity.name`` would raise.  A direct design has no timeline at all,
        and Fusion's own "this is not a parametric design" refusal is surfaced
        from ``design.timeline`` rather than swallowed - the caller needs to see
        that a suppress on a direct design is meaningless, not a silent no-op.
        """
        design = self._design()
        for i in range(design.timeline.count):
            item = design.timeline.item(i)
            has_entity = hasattr(item, "entity") and item.entity
            if has_entity and item.entity.name == feature_name:
                item.isSuppressed = suppressed
                key = "suppressed" if suppressed else "unsuppressed"
                return {key: True, "feature": feature_name}
        raise _hints.Refusal(
            "NAME_NOT_FOUND",
            f"Feature '{feature_name}' not found in timeline",
            hints=("Call get_scene_info for the timeline feature names.",),
        )

    @staticmethod
    def _operation_errors(operations) -> dict[int, str]:
        """Map each operation's position to the error Fusion recorded on it, if any.

        Keyed by position, not by name: a name is not unique - three CAM commands
        here refuse a duplicate rather than pick one, so duplicates exist - and a
        collision would let a stale sentence mask a fresh one of the same name. The
        snapshot and the wait are handed the same list in the same order, which is
        what makes the position stable across the comparison.

        The name goes in the *message* rather than the key, because ``generate_all`` has
        no target: without it a caller with several operations learns that something
        failed and not which. A deleted operation may refuse reads and a shape without
        ``hasError`` is not an error; both are skipped rather than reported.
        """
        errors: dict[int, str] = {}
        for index, operation in enumerate(operations):
            try:
                if not operation.hasError:
                    continue
                message = str(operation.error or "").strip()
                name = getattr(operation, "name", None)
            # Bracketed on purpose: `ruff format` rewrites this to the PEP 758
            # spelling, and `addon/` runs on Fusion's interpreter, which is not the
            # one `requires-python` describes. `tests/test_addon_sources.py` guards it.
            except (AttributeError, RuntimeError):
                continue
            if not message:
                message = (
                    f"Fusion reported an error on operation '{name}'"
                    if name
                    else "Fusion reported an error on an operation"
                )
            elif name:
                message = f"Operation '{name}': {message}"
            errors[index] = message
        return errors

    def _generation_wait_timeout(self) -> float:
        """Bound for a CAM generation wait: remaining bridge budget minus snapshots.

        The reserve keeps room for the before/after ``_snapshot`` calls after the
        generation returns or times out, so a large design's snapshot is not cut off
        by the bridge's execution bound.  When there is no current execution budget
        (a direct handler call or a test), the historical 25 s default applies.
        """
        bridge = getattr(self, "bridge", None)
        remaining_fn = getattr(bridge, "remaining_execution_s", None)
        if not callable(remaining_fn):
            return 25.0
        remaining = remaining_fn()
        if remaining is None:
            return 25.0
        if not isinstance(remaining, (int, float)):
            return 25.0
        return min(25.0, max(0.0, float(remaining) - SNAPSHOT_RESERVE_S))

    @staticmethod
    def _wait_future(future, timeout: float = 25.0, operations=(), prior_errors=None):
        """Wait for a CAM generation future, bounded so a runaway
        generation fails as a structured error instead of freezing the
        main thread past the bridge timeout.

        ``GenerateToolpathFuture`` documents ``isGenerationCompleted``; other
        futures may spell it ``isCompleted`` or expose only the completed/total
        counters, so probe those in order.  On 2706.1.17 the property *raises*
        ``RuntimeError("3 : Generation not started")`` until generation begins,
        rather than answering ``False``, so every read below is wrapped: "not
        started" means the field exists and is not complete, while any other
        ``RuntimeError`` is Fusion's own and is re-raised for the handler to
        classify.  The old fallback called ``future.wait()``, which the 2706
        build does not define, so every generation call raised
        ``AttributeError``.
        """

        def read_field(name: str) -> tuple[bool, Any]:
            """Return (field exists, value); "not started" is (True, None).

            ``AttributeError`` means this future does not spell the field that
            way, so probing can try the next spelling.  Fusion's own
            ``RuntimeError`` proves the field is there but cannot answer yet, so
            it is treated as present and not complete; a different RuntimeError
            is a real failure and must reach the caller.
            """
            try:
                return True, getattr(future, name)
            except AttributeError:
                return False, None
            except RuntimeError as exc:
                if "Generation not started" in str(exc):
                    return True, None
                raise

        flag = None
        for name in ("isGenerationCompleted", "isCompleted"):
            present, _value = read_field(name)
            if present:
                flag = name
                break
        if flag is not None:

            def is_done() -> bool:
                present, value = read_field(flag)
                return present and bool(value)

        elif all(
            read_field(name)[0] for name in ("numberOfCompleted", "numberOfOperations")
        ):

            def is_done() -> bool:
                completed_present, completed = read_field("numberOfCompleted")
                total_present, total = read_field("numberOfOperations")
                return (
                    completed_present
                    and total_present
                    and completed is not None
                    and total is not None
                    and completed >= total
                )

        else:
            # Returning success would report a generation nothing verified.  The
            # caller cannot make Fusion expose a completion field, so this is an
            # add-in defect; the advice points at the state it can check instead.
            raise _hints.Refusal(
                "INTERNAL_ERROR",
                f"Fusion exposed no completion flag on {type(future).__name__}; "
                "check cam_list_operations before regenerating.",
                hints=(
                    "Call cam_list_operations to see whether the toolpath was "
                    "generated anyway.",
                    "This is an add-in defect; report the Fusion build and the "
                    "future type.",
                ),
            )

        deadline = time.monotonic() + timeout

        #: The verdict Fusion already had *before* this call generated. Measured on
        #: 2706.1.17: a refused generation sets ``hasError`` and its message while the
        #: future never answers - "Generation not started" for ever - so a gate that
        #: waits for progress never opens and the bound answers ``TIMEOUT`` for a cause
        #: Fusion had already named. Waiting for a *change* instead keeps the retry
        #: this add-in supports working: fail for want of a tool, attach one, generate -
        #: the pre-existing sentence is not this call's failure.
        prior = dict(prior_errors or {})

        def new_error() -> str | None:
            """The first recorded error this call did not inherit, or None."""
            current = HandlerBase._operation_errors(operations)
            for key, message in current.items():
                if prior.get(key) != message:
                    return message
            return None

        def recorded_error() -> str | None:
            """The first error Fusion holds now, inherited or not."""
            return next(iter(HandlerBase._operation_errors(operations).values()), None)

        def operation_failure(message: str) -> _hints.Refusal:
            return _hints.Refusal("FUSION_REFUSED", message, hints=_GENERATION_HINTS)

        while not is_done():
            if error := new_error():
                raise operation_failure(error)
            if time.monotonic() > deadline:
                # A retried call that fails the same way produces the *same* sentence,
                # which the difference test above ignores by design. Rather than discard
                # a cause Fusion named, report it and say it predates this call.
                if inherited := recorded_error():
                    # Raised here rather than through ``operation_failure`` so the kind
                    # is a literal: the audit that keeps every raise typed reads this
                    # file, and a kind hidden inside a helper is not readable in it.
                    raise _hints.Refusal(
                        "FUSION_REFUSED",
                        f"{inherited} (Fusion recorded this before the call and did "
                        f"not change it; the {timeout:g}s wait for this generation "
                        "also expired)",
                        hints=(
                            *_GENERATION_HINTS,
                            "cam_list_operations reports whether the toolpath "
                            "finished in the background.",
                        ),
                    )
                raise _hints.Refusal(
                    "TIMEOUT",
                    f"Toolpath generation did not finish within {timeout:g}s. "
                    "The operation may still complete in the background — "
                    "check with cam_list_operations before regenerating.",
                    hints=(
                        _generation_bound_hint(timeout),
                        "cam_list_operations reports whether the toolpath "
                        "finished in the background.",
                    ),
                )
            time.sleep(0.1)

        # A future can complete *with* an error. The measured case never completes,
        # but nothing says that is the only one - and `is_done()` is evaluated before
        # the error, so without this a generation that failed *and* completed would
        # leave the loop and every call site would answer `generated: true`. Only a
        # *new* error is caught here (`new_error`): one that predates the call is the
        # previous attempt's verdict, and completion is this attempt's answer.
        if error := new_error():
            raise operation_failure(error)

    @staticmethod
    def _bbox_dict(bbox):
        return {
            "min": [bbox.minPoint.x, bbox.minPoint.y, bbox.minPoint.z],
            "max": [bbox.maxPoint.x, bbox.maxPoint.y, bbox.maxPoint.z],
        }

    def _checkpoint(self, label: str) -> dict:
        """Save before a risky call when asked to, and say what happened when not.

        Opt-in per call: writing a file the caller did not ask for is worse than losing
        work, so the default touches nothing.  A checkpoint on an untitled document does
        not refuse - that would be a new way to fail - it reports why it could not save.
        """
        doc = self.app.activeDocument
        if doc is None:
            return {
                "saved_before": False,
                "checkpoint_skipped": "there is no active document to save",
            }
        if not doc.isSaved:
            return {
                "saved_before": False,
                "checkpoint_skipped": (
                    "the document has never been saved; call save_document(name=...) "
                    "first"
                ),
            }
        try:
            saved = doc.save(f"checkpoint before {label}")
        except Exception as exc:
            return {
                "saved_before": False,
                "checkpoint_skipped": f"the save failed: {exc}",
            }
        if not saved:
            return {
                "saved_before": False,
                "checkpoint_skipped": "Fusion refused to save the document",
            }
        return {"saved_before": True}

    def _body_count(self) -> int:
        """Every body the design holds: the root's own plus one per occurrence.

        ``root.bRepBodies`` counts none of the bodies that live inside components —
        measured on 2706.1.17 on a design whose five bodies all sat in occurrences,
        where the root read 0.  Anything reporting "how many bodies are there" wants
        this number.  ``allOccurrences`` is walked unguarded, as ``get_scene_info`` and
        ``_body_by_name`` walk it: measured on a brand-new empty document it answers.
        """
        root = self._root()
        total = root.bRepBodies.count
        for occ in root.allOccurrences:
            total += occ.bRepBodies.count
        return total

    def _snapshot(self) -> dict | None:
        """Capture body_count, overall bbox, and total mass of the design.

        Best-effort — returns None if the design isn't readable yet.  Mass
        is reported in grams; bbox in cm (Fusion's internal unit).  ``mass_g`` is the
        **whole** design: a body held by a component is in it, counted once, because
        ``root.physicalProperties.mass`` answers for occurrences too (#222).
        """
        try:
            # The Design product, through _design()'s own preference: activeProduct
            # is the CAM product while the Manufacture workspace is active, and it
            # has no rootComponent - which silently cost every mutation its deltas.
            design = self._design()
            root = design.rootComponent

            # A component's bodies are not in ``root.bRepBodies``; _body_count walks
            # the occurrences for them, and says what it measured.
            body_count = self._body_count()

            bbox_dict = None
            if body_count > 0:
                try:
                    bbox = root.boundingBox
                    if bbox is not None:
                        bbox_dict = self._bbox_dict(bbox)
                except Exception:
                    bbox_dict = None

            mass_g: float | None = 0.0
            if body_count > 0:
                try:
                    # physicalProperties.mass is in kg, and it is the whole design:
                    # measured on 2707.1.23 (#222), a root holding a 47.100 g body and
                    # a component holding a 188.400 g one read 0.2355 kg, with
                    # ``bRepBodies`` holding only the root's own.  So no occurrence
                    # walk goes on top - one did, and it reported 0.4239 kg.
                    # ``_body_count`` needs that walk because a collection of bodies
                    # excludes the bodies of components; a mass does not.
                    mass_g = float(root.physicalProperties.mass) * 1000.0
                except Exception:
                    # None, not 0.0: a design with bodies whose mass could not be read
                    # is unknown, and a zero would let ``no_op_warning`` claim the mass
                    # did not move on the strength of a number nothing measured.
                    mass_g = None

            return {
                "body_count": body_count,
                "bbox": bbox_dict,
                "mass_g": mass_g,
            }
        except Exception as exc:
            log.debug("snapshot failed: %s", exc)
            return None

    @staticmethod
    def _compute_deltas(before: dict, after: dict) -> dict:
        """Return a diff suitable for an agent: counts + masses + bboxes.

        A mass that either snapshot could not read answers ``None`` for the *delta*,
        and the side that could not be read reports ``None`` too: the difference of an
        unknown is unknown, and a caller that read ``mass_g_delta: 0.0`` would be told
        that nothing moved.  The other side keeps its own number - it was measured.
        """
        mass_before = before.get("mass_g")
        mass_after = after.get("mass_g")
        mass_delta = (
            None
            if mass_before is None or mass_after is None
            else mass_after - mass_before
        )
        return {
            "body_count_before": before.get("body_count", 0),
            "body_count_after": after.get("body_count", 0),
            "body_count_delta": after.get("body_count", 0)
            - before.get("body_count", 0),
            "mass_g_before": mass_before,
            "mass_g_after": mass_after,
            "mass_g_delta": mass_delta,
            "bbox_before": before.get("bbox"),
            "bbox_after": after.get("bbox"),
        }
