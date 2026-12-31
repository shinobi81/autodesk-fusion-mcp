"""Scene, query and inspection commands: the document, the model tree, execution.

The commands and the helpers only they call.  A helper a second domain needs lives
in ``handler_base``; this module imports nothing from another domain and nothing
from ``command_handler``.  Mixed into ``command_handler.CommandHandler``.
"""

import ast
import io
import math
from contextlib import redirect_stdout, suppress
from typing import TYPE_CHECKING

from . import fusion_api as adsk
from . import get_logger
from . import hints as _hints
from . import parameter_units as _param_units
from . import rules as _rules

log = get_logger("handler")


if TYPE_CHECKING:  # pragma: no cover - the mixin's contract, for type checkers only
    # Not inherited at runtime: ``CommandHandler`` supplies the base.  The reason this
    # exists at all is stated once, above ``class HandlerBase``.
    from .handler_base import HandlerBase as _Contract
else:  # pragma: no cover - unchanged runtime hierarchy: ``object``
    _Contract = object


class SceneCommands(_Contract):
    def new_document(self, name: str | None = None):
        """Create a design document and make it active.

        Fusion starts at the data tab with no active product, and every command
        needs a design, so this is the way in from a cold start. Created through
        the API on purpose: a document created in the Fusion UI is a Part Design
        document, which rejects ``addNewComponent``, so components and joints are
        impossible in it.
        """
        doc = self.app.documents.add(adsk.core.DocumentTypes.FusionDesignDocumentType)
        if name:
            doc.name = name

        design = doc.products.itemByProductType("DesignProductType")
        if design is None:
            raise _hints.Refusal(
                "DESIGN_TYPE_MISMATCH",
                "New document has no design product",
                hints=("new_document creates a design; check get_design_type.",),
            )

        design_types = adsk.fusion.DesignTypes
        if design.designType == design_types.ParametricDesignType:
            kind = "parametric"
        elif design.designType == design_types.DirectDesignType:
            kind = "direct"
        else:
            kind = str(design.designType)

        return {
            "created": True,
            "document": doc.name,
            "design_type": kind,
            "component": design.rootComponent.name,
        }

    def get_scene_info(self):
        design = self._design()
        root = self._root()

        bodies = []

        def _row(b, component=None, occurrence=None):
            return {
                "name": b.name,
                "volume": b.volume,
                "area": b.area,
                "material": b.material.name if b.material else None,
                "is_visible": b.isVisible,
                # Which component holds it, and the occurrence: the refusal that sends
                # a caller here asks for a label it can pass back in, and a component
                # placed twice answers to its component name twice.
                "component": component,
                "occurrence": occurrence,
            }

        for i in range(root.bRepBodies.count):
            bodies.append(_row(root.bRepBodies.item(i)))
        # Measured on 2706.1.17: a design whose five bodies all sat in occurrences
        # answered bodies_count: 0 with an empty list, and a caller read that as an
        # empty design.  The count below is derived from this list, not counted again:
        # two walks can disagree, and a list that is shorter than its own count is the
        # bug this replies to.
        for occ in root.allOccurrences:
            for i in range(occ.bRepBodies.count):
                bodies.append(
                    _row(
                        occ.bRepBodies.item(i),
                        occ.component.name,
                        self._occurrence_label(occ),
                    )
                )

        sketches = []
        for i in range(root.sketches.count):
            s = root.sketches.item(i)
            sketches.append(
                {
                    "name": s.name,
                    "profile_count": s.profiles.count,
                    "is_visible": s.isVisible,
                }
            )

        return {
            "design_name": design.parentDocument.name,
            "design_type": design.productType,
            "bodies": bodies,
            "sketches": sketches,
            "bodies_count": len(bodies),
            "sketches_count": root.sketches.count,
            "features_count": root.features.count,
            "timeline_count": self._timeline_count(design),
            "camera": self._camera_info(),
        }

    def get_object_info(self, name: str):
        """A body's or a sketch's detail, or ``found: false`` when it is neither.

        A browse command does not raise for a name nothing has, so ``BODY_NOT_FOUND``
        falls through to the sketch lookup.  That includes the resolver's "a component
        holding several bodies" answer, which a caller then reads as ``found: false``;
        ``get_bounding_box`` is the call that names the component in that case.
        """
        root = self._root()

        def _body_row(b, component=None, occurrence=None):
            return {
                "found": True,
                "type": "body",
                "name": b.name,
                "volume": b.volume,
                "area": b.area,
                "material": b.material.name if b.material else None,
                "is_visible": b.isVisible,
                "faces_count": b.faces.count,
                "edges_count": b.edges.count,
                "vertices_count": b.vertices.count,
                "bounding_box": self._bbox_dict(b.boundingBox),
                # Which component holds it — the same key get_scene_info reports, so a
                # name copied from that list resolves to the body that carries it.
                "component": component,
                "occurrence": occurrence,
            }

        # Bodies go through the one resolver every body command uses, so a qualified
        # name works here too and a bare name two components share is refused instead of
        # answered for whichever came first.  Measured on 2706.1.17, a design whose
        # components each held a ``Body1`` answered this call for the first of them and
        # said nothing about the others.  A browse command does not raise for a name
        # that is not a body - it may be a sketch - so BODY_NOT_FOUND falls through and
        # every other refusal is the caller's to see.
        try:
            body, component, occurrence = self._resolve_body(name)
        except _hints.Refusal as refused:
            if refused.error_kind != "BODY_NOT_FOUND":
                raise
        else:
            return _body_row(body, component, occurrence)

        # sketches
        for i in range(root.sketches.count):
            s = root.sketches.item(i)
            if s.name == name:
                return {
                    "found": True,
                    "type": "sketch",
                    "name": name,
                    "is_visible": s.isVisible,
                    "profile_count": s.profiles.count,
                    "curve_count": s.sketchCurves.count,
                }

        return {"found": False, "name": name}

    def list_edges(
        self,
        body_name: str | None = None,
        body_index: int = 0,
        limit: int = 200,
    ):
        """Every edge of a body, with the geometry needed to choose one.

        ``count`` is the body's real edge count and ``truncated`` says whether
        ``limit`` clipped the list — a body with thousands of edges must not
        flood a caller's context, but a caller that reads ``count`` as "how many
        I got back" would plan against a shorter list than the body has.
        """
        body, component, occurrence = self._body_and_component(body_name, body_index)
        count = body.edges.count
        # None is the caller saying nothing (a direct caller can send it), 0 is a
        # floor violation: both mean "at least one", never a different default.
        limit = 200 if limit is None else max(1, int(limit))

        def coords(point):
            return [point.x, point.y, point.z]

        edges = []
        for index in range(min(count, limit)):
            edge = body.edges.item(index)
            edges.append(
                {
                    "index": index,
                    "start": coords(edge.startVertex.geometry),
                    "end": coords(edge.endVertex.geometry),
                    "midpoint": coords(edge.pointOnEdge),
                    "length": edge.length,
                    # The class name (``Line3D``, ``Circle3D``) rather than an
                    # enum number: an agent reads it without a lookup table.
                    "curve_type": type(edge.geometry).__name__,
                    # Fusion's own flag: a degenerate edge has no geometry, no
                    # fillet can round it, and every selector skips it. Reported
                    # so a caller comparing count against a selection can see why
                    # they differ - and so naming one by index is diagnosable.
                    "is_degenerate": bool(edge.isDegenerate),
                }
            )
        return {
            "body_name": body.name,
            # Which component answered, and the occurrence it sits in: a component
            # placed twice answers to its component name twice, so the occurrence is
            # the only label that always addresses the body that was resolved.
            "component": component,
            "occurrence": occurrence,
            "count": count,
            "truncated": len(edges) < count,
            "edges": edges,
        }

    def list_faces(
        self,
        body_name: str | None = None,
        body_index: int = 0,
        limit: int = 200,
    ):
        """Every face of a body, with the geometry needed to choose one.

        ``face_indices`` arguments take these indices in the body's own order, and until
        now the only way to learn them was ``execute_code`` - a wrong-but-in-range index
        was accepted silently. ``count`` is the body's real face count and ``truncated``
        says whether ``limit`` clipped the list, the same contract ``list_edges`` keeps.

        A face is reported with its index, whether it is planar, its area and its
        centroid; a planar face also carries its **outward** normal, which is what tells
        a caller which way it faces without a second call. The planar test is Fusion's
        own enum member, not a constant copied from it.

        The outward normal is not ``geometry.normal``. Measured on 2706.1.17 with a
        centred box: the bottom face and all four side faces report the *surface*
        normal with ``isParamReversed`` true, so the raw property says +Z for a face
        that points down - and two faces of one box then claim the same direction.
        Negating the surface normal where the flag is set is what makes it outward.
        """
        body, component, occurrence = self._body_and_component(body_name, body_index)
        count = body.faces.count
        # None is the caller saying nothing (a direct caller can send it), 0 is a
        # floor violation: both mean "at least one", never a different default.
        limit = 200 if limit is None else max(1, int(limit))
        plane_type = adsk.core.SurfaceTypes.PlaneSurfaceType

        def coords(point):
            return [point.x, point.y, point.z]

        faces = []
        for index in range(min(count, limit)):
            face = body.faces.item(index)
            geometry = face.geometry
            is_planar = geometry.surfaceType == plane_type
            entry = {
                "index": index,
                "surface_type": self._surface_type_name(geometry.surfaceType),
                "is_planar": is_planar,
                "area": face.area,
                "centroid": coords(face.centroid),
            }
            if is_planar:
                normal = geometry.normal
                sign = -1.0 if face.isParamReversed else 1.0
                entry["normal"] = [sign * normal.x, sign * normal.y, sign * normal.z]
            faces.append(entry)
        return {
            "body_name": body.name,
            "component": component,
            "occurrence": occurrence,
            "count": count,
            "truncated": len(faces) < count,
            "faces": faces,
        }

    def list_components(self):
        root = self._root()
        components = [
            {
                "name": root.name,
                "occurrence": None,
                "is_root": True,
                "is_visible": True,
            }
        ]
        for occ in root.allOccurrences:
            components.append(
                {
                    "name": occ.component.name,
                    # The occurrence is what a qualifier takes when one component is
                    # placed twice, and nothing else in the reply names it.  It is
                    # Fusion's fullPathName, because ``name`` is only the leaf.
                    "occurrence": self._occurrence_label(occ),
                    "is_root": False,
                    "is_visible": occ.isVisible,
                }
            )
        return {"components": components, "count": len(components)}

    def get_bounding_box(self, name: str):
        """Axis-aligned bounding box for a body or component. Values in cm."""

        def _payload(obj_type, mn, mx, component=None, occurrence=None):
            return {
                "found": True,
                "type": obj_type,
                "name": name,
                # The keys every other resolving read carries.  Both are None when the
                # answer is the component itself, which is what ``type`` already says.
                "component": component,
                "occurrence": occurrence,
                "min": mn,
                "max": mx,
                "size": [mx[i] - mn[i] for i in range(3)],
                "center": [(mn[i] + mx[i]) / 2 for i in range(3)],
            }

        # The body first: that covers the root's own and every occurrence's, and a
        # component name too when it holds exactly one body.
        try:
            body, _component, _occurrence = self._resolve_body(
                name, shorthand=False
            )
        except _hints.Refusal as refused:
            # Only "no body of that name" falls through to the component path below -
            # a component may hold the name.  An ambiguity, a malformed qualifier or an
            # unknown component is the caller's to settle, and swallowing one would
            # answer ``found: false`` for a body the design holds.
            if refused.error_kind != "BODY_NOT_FOUND":
                raise
        else:
            bb = body.boundingBox
            return _payload(
                "body",
                [bb.minPoint.x, bb.minPoint.y, bb.minPoint.z],
                [bb.maxPoint.x, bb.maxPoint.y, bb.maxPoint.z],
                _component,
                _occurrence,
            )

        # Fall back to component: union bbox of all contained bodies
        try:
            comp = self._component_by_name(name)
        except RuntimeError:
            return {"found": False, "name": name}

        mn = [float("inf")] * 3
        mx = [float("-inf")] * 3

        def _extend(bodies):
            for i in range(bodies.count):
                bb = bodies.item(i).boundingBox
                lo = [bb.minPoint.x, bb.minPoint.y, bb.minPoint.z]
                hi = [bb.maxPoint.x, bb.maxPoint.y, bb.maxPoint.z]
                for axis in range(3):
                    if lo[axis] < mn[axis]:
                        mn[axis] = lo[axis]
                    if hi[axis] > mx[axis]:
                        mx[axis] = hi[axis]

        _extend(comp.bRepBodies)
        for occ in comp.allOccurrences:
            _extend(occ.bRepBodies)

        if mn[0] == float("inf"):
            # The same keys as every other payload: a caller that reads ``component``
            # off this reply must not be the one that gets a KeyError.
            return {
                "found": True,
                "type": "component",
                "name": name,
                "component": None,
                "occurrence": None,
                "empty": True,
            }

        return _payload("component", mn, mx)

    def measure_distance(self, entity_one: str, entity_two: str):
        def get_entity(name):
            # The resolver first: it reaches the root's bodies *and* every occurrence's
            # - this walk read only the root's, so in an assembly design every body
            # name was NAME_NOT_FOUND - and it refuses a name two components share
            # rather than answering for one of them.
            try:
                return self._resolve_body(name)[0]
            except _hints.Refusal as refused:
                if refused.error_kind not in ("BODY_NOT_FOUND", "NAME_NOT_FOUND"):
                    raise
                if self._component_entries(name) is not None:
                    # A component is not a measurable entity, and its own sentence
                    # names the bodies it holds; restyling it as "not found" would deny
                    # one that is right there.
                    raise
            # Then a point (x,y,z): the other thing this command measures.
            if "," in name:
                coords = [float(x.strip()) for x in name.split(",")]
                return adsk.core.Point3D.create(*coords)
            raise _hints.Refusal(
                "NAME_NOT_FOUND",
                f"Entity '{name}' not found",
                hints=("Call get_scene_info for the entity names in this design.",),
            )

        e1 = get_entity(entity_one)
        e2 = get_entity(entity_two)

        measure = self.app.measureManager
        result = measure.measureMinimumDistance(e1, e2)
        return {
            "distance": result.value,
            "point_one": [
                result.positionOne.x,
                result.positionOne.y,
                result.positionOne.z,
            ],
            "point_two": [
                result.positionTwo.x,
                result.positionTwo.y,
                result.positionTwo.z,
            ],
        }

    def measure_angle(self, entity_one: str, entity_two: str):
        def get_entity(name):
            # The first face of the body the resolver reaches: the root's own or one
            # inside an occurrence, which this walk used to miss entirely.  An
            # ambiguous name is refused rather than measured against a guess.
            try:
                return self._resolve_body(name)[0].faces.item(0)
            except _hints.Refusal as refused:
                if refused.error_kind != "BODY_NOT_FOUND":
                    raise
                if self._component_entries(name) is not None:
                    raise
                raise _hints.Refusal(
                    "NAME_NOT_FOUND",
                    f"Entity '{name}' not found",
                    hints=("Call get_scene_info for the entity names in this design.",),
                ) from None

        e1 = get_entity(entity_one)
        e2 = get_entity(entity_two)

        measure = self.app.measureManager
        result = measure.measureAngle(e1, e2)
        return {"angle_degrees": math.degrees(result.value)}

    def get_physical_properties(self, body_name: str, accuracy: str = "medium"):
        body, component, occurrence = self._resolve_body(body_name)

        accuracy_map = {
            "low": adsk.fusion.CalculationAccuracy.LowCalculationAccuracy,
            "medium": adsk.fusion.CalculationAccuracy.MediumCalculationAccuracy,
            "high": adsk.fusion.CalculationAccuracy.HighCalculationAccuracy,
            "very_high": adsk.fusion.CalculationAccuracy.VeryHighCalculationAccuracy,
        }
        acc = accuracy_map.get(accuracy, accuracy_map["medium"])

        props = body.getPhysicalProperties(acc)
        return {
            # Which body: a component name resolves to its single body, so the caller
            # would otherwise not learn which body the numbers are about.
            "body_name": body.name,
            "component": component,
            "occurrence": occurrence,
            "mass": props.mass,
            "volume": props.volume,
            "area": props.area,
            "density": props.density,
            "center_of_mass": [
                props.centerOfMass.x,
                props.centerOfMass.y,
                props.centerOfMass.z,
            ],
        }

    def create_section_analysis(self, plane: str = "yz", offset: float = 0):
        # ``design.analyses``, never ``rootComponent.analyses``: measured on
        # 2706.1.17, a Component has no ``analyses`` at all - the old call raised
        # ``'Component' object has no attribute 'analyses'`` - and the section
        # collection hangs off the design.  Its builder takes the plane and the
        # distance together, ``createInput(cutPlaneEntity, distance)``, so neither
        # is assigned to the input afterwards.
        design = self._design()
        sections = design.analyses.sectionAnalyses

        analysis = sections.add(
            sections.createInput(self._construction_plane(plane), offset)
        )
        return {
            "created": True,
            # Named so the agent can reference it: every other builder reports a
            # name, and add() returns the SectionAnalysis the name lives on.
            "analysis_name": analysis.name,
            "plane": plane,
            "offset": offset,
        }

    def check_interference(
        self, component_names: list, include_coincident_faces: bool = False
    ):
        root = self._root()
        bodies = adsk.core.ObjectCollection.create()

        for name in component_names:
            for occ in root.allOccurrences:
                if occ.component.name == name:
                    for b in occ.bRepBodies:
                        bodies.add(b)

        if bodies.count < 2:
            raise _hints.Refusal(
                "GEOMETRY_UNSUPPORTED",
                "Need at least 2 components with bodies",
                hints=("Create the components with create_component first.",),
            )

        # Interference analysis is a Design-level API.  Component has no
        # interfere() method at all, so the previous call raised
        # AttributeError for every caller.
        design = self._design()
        inp = design.createInterferenceInput(bodies)
        inp.areCoincidentFacesIncluded = bool(include_coincident_faces)
        interference = design.analyzeInterference(inp)

        results = []
        if interference is not None:
            for i in range(interference.count):
                result = interference.item(i)
                results.append(
                    {
                        "body_one": result.entityOne.name,
                        "body_two": result.entityTwo.name,
                        "volume": result.interferenceBody.volume,
                    }
                )

        return {"interferences": results, "count": len(results)}

    def compare_meshes(self, mesh_name_a: str, mesh_name_b: str):
        """Compare two mesh bodies; report per-node deviation statistics.

        Uses PolygonMesh.compareWith (Fusion 2026): for every node in mesh A,
        the signed distance to the closest point on mesh B (cm).  Positive
        means the node lies on the surface-normal side of B.
        """
        design = self._design()
        root = design.rootComponent

        def _mesh_body_by_name(name):
            for i in range(root.meshBodies.count):
                mb = root.meshBodies.item(i)
                if mb.name == name:
                    return mb
            raise RuntimeError(
                f"Mesh body '{name}' not found in root component. "
                "Use get_scene_info to list mesh bodies."
            )

        body_a = _mesh_body_by_name(mesh_name_a)
        body_b = _mesh_body_by_name(mesh_name_b)

        mesh_a = body_a.mesh or body_a.displayMesh
        mesh_b = body_b.mesh or body_b.displayMesh
        if mesh_a is None or mesh_b is None:
            raise _hints.Refusal(
                "FUSION_REFUSED",
                "Could not obtain polygon mesh data",
                hints=("The body has no mesh to compare; export it as STL instead.",),
            )

        deviations = list(mesh_a.compareWith(mesh_b))
        if not deviations:
            raise _hints.Refusal(
                "FUSION_REFUSED",
                "compareWith returned no deviation data",
                hints=(
                    "compareWith found no deviation; check both bodies are meshes.",
                ),
            )

        abs_dev = [abs(d) for d in deviations]
        n = len(deviations)
        mean_abs = sum(abs_dev) / n
        rms = math.sqrt(sum(d * d for d in deviations) / n)
        return {
            "mesh_a": mesh_name_a,
            "mesh_b": mesh_name_b,
            "node_count": n,
            "min_deviation": min(deviations),
            "max_deviation": max(deviations),
            "mean_abs_deviation": mean_abs,
            "rms_deviation": rms,
            "max_abs_deviation": max(abs_dev),
            "units": "cm",
        }

    def set_appearance(
        self,
        target_name: str,
        appearance_name: str,
        target_type: str = "body",
        face_index: int | None = None,
    ):
        # Find appearance in library — try both known library names
        app_lib = self.app.materialLibraries.itemByName("Fusion Appearance Library")
        if app_lib is None:
            app_lib = self.app.materialLibraries.itemByName(
                "Fusion Appearance Library"
            )
        if app_lib is None:
            # Fall back to searching all libraries
            for i in range(self.app.materialLibraries.count):
                lib = self.app.materialLibraries.item(i)
                if lib.appearances.count > 0:
                    app_lib = lib
                    break
        if app_lib is None:
            raise _hints.Refusal(
                "WORKSPACE_UNAVAILABLE",
                "No appearance library found",
                hints=("Open the Appearance panel once in Fusion, then retry.",),
            )

        appearance = None
        for i in range(app_lib.appearances.count):
            app = app_lib.appearances.item(i)
            if app.name == appearance_name:
                appearance = app
                break

        if not appearance:
            raise _hints.Refusal(
                "NAME_NOT_FOUND",
                f"Appearance '{appearance_name}' not found",
                hints=(
                    "Use an appearance name from the library, e.g. 'Steel - Satin'.",
                ),
            )

        # The target is resolved before anything is copied: a refusal here must not
        # leave an appearance in the design's own collection for a call that failed.
        if target_type == "body":
            target = self._body_by_name(target_name)
        elif target_type == "component":
            target = self._component_by_name(target_name)
        elif target_type == "face":
            target = self._body_by_name(target_name).faces.item(face_index)
        else:
            target = None

        # Library appearances must be copied into the design before
        # assignment — assigning a library appearance directly is
        # version-dependent and known to fail on recent Fusion builds.
        design = self._design()
        local = design.appearances.itemByName(appearance.name)
        if local is None:
            local = design.appearances.addByCopy(appearance, appearance.name)
        if local is None:
            raise _hints.Refusal(
                "FUSION_REFUSED",
                f"Could not copy appearance '{appearance_name}' into the design",
                hints=("Copy the appearance into the document first, then set it.",),
            )

        if target is not None:
            target.appearance = local

        return {"applied": True, "target": target_name, "appearance": appearance_name}

    def set_color(
        self,
        body_name: str,
        red: int,
        green: int,
        blue: int,
        opacity: float = 1.0,
    ):
        """Assign a flat RGB color to a body via a design-local appearance.

        Uses the Appearances.add + Appearance.color API (July 2026), so no
        library copy is needed.  Appearances are reused when the same color
        is requested again.  opacity 1.0 = fully opaque, 0.0 = invisible.
        """
        body = self._body_by_name(body_name)
        design = self._design()

        red = max(0, min(255, int(red)))
        green = max(0, min(255, int(green)))
        blue = max(0, min(255, int(blue)))
        alpha = max(0, min(255, round(opacity * 255)))

        color_name = f"MCP_{red}_{green}_{blue}_{alpha}"
        appearance = design.appearances.itemByName(color_name)
        if appearance is None:
            appearance = design.appearances.add(color_name)
            appearance.color = adsk.core.Color.create(red, green, blue, alpha)

        body.appearance = appearance
        return {
            # Which body: a component name resolves to its single body, so echoing the
            # argument would not say which body was painted.
            "body": body.name,
            "color": [red, green, blue],
            "opacity": alpha / 255.0,
            "appearance": color_name,
        }

    def get_parameters(self):
        design = self._design()
        params = []
        for param in design.userParameters:
            params.append(
                {
                    "name": param.name,
                    "value": param.value,
                    "expression": param.expression,
                    "unit": param.unit,
                    "comment": param.comment,
                }
            )
        return {"parameters": params, "count": len(params)}

    def create_parameter(
        self, name: str, value: float, unit: str, comment: str | None = None
    ):
        # Validated before the design is looked up, deliberately: a bad argument
        # is wrong whichever document is open, so INVALID_INPUT outranks
        # NO_ACTIVE_DESIGN. Before either factory too -- "inf mm" is an
        # expression Fusion would reject with no clue why, and json.loads
        # accepts Infinity/NaN, so a direct handler caller can deliver one.
        value = _param_units.require_finite(value)
        design = self._design()
        params = design.userParameters
        unit = _param_units.normalise_unit(unit)
        # createByReal() is read in internal units (cm, radians), so a caller
        # asking for 1000 mm would get 1000 cm labelled "mm".
        value_input = _param_units.build_value_input(
            value,
            unit,
            adsk.core.ValueInput.createByString,
            adsk.core.ValueInput.createByReal,
        )
        param = params.add(name, value_input, unit, comment or "")
        return {
            "created": True,
            "name": name,
            "value": value,
            "unit": unit,
            "expression": param.expression,
        }

    def set_parameter(self, name: str, value: float):
        # Same order as create_parameter: the argument is judged before the
        # design and the name are looked up, so a bad value outranks
        # NO_ACTIVE_DESIGN and a misspelt name instead of hiding behind them.
        value = _param_units.require_finite(value)
        design = self._design()
        param = design.userParameters.itemByName(name)
        if not param:
            raise _hints.Refusal(
                "NAME_NOT_FOUND",
                f"Parameter '{name}' not found",
                hints=("Call get_parameters for the names this design has.",),
            )
        # Assigning .value would be read in internal units, silently rescaling
        # any parameter whose unit is not the internal one. Write the
        # expression, in the unit the parameter already declares.
        unit = _param_units.normalise_unit(param.unit)
        param.expression = _param_units.expression_for(value, unit)
        return {
            "updated": True,
            "name": name,
            "value": value,
            "unit": unit,
            "expression": param.expression,
        }

    def delete_parameter(self, name: str):
        design = self._design()
        param = design.userParameters.itemByName(name)
        if not param:
            raise _hints.Refusal(
                "NAME_NOT_FOUND",
                f"Parameter '{name}' not found",
                hints=("Call get_parameters for the names this design has.",),
            )
        param.deleteMe()
        return {"deleted": True, "name": name}

    def ping(self):
        return {"pong": True}

    def health(self):
        """Answer from the main thread: the app's version, the open document, the queue.

        Idle ``health`` runs through the work queue, so ``main_thread_answered: true``
        proves the main thread executed something - unlike ``ping``, which the HTTP
        handler answers without touching Fusion.  While a command is executing on the
        main thread the bridge's busy watchdog answers instead, with ``busy: true`` and
        ``main_thread_answered: false`` (it says a command is running, not that it
        progresses).  No document is not a failure: "answering, and nothing is open"
        is a different fact from "wedged".
        """
        doc = self.app.activeDocument
        result = {
            "app_version": self.app.version,
            "active_document": doc.name if doc is not None else None,
            "queue_depth": (
                self.bridge.queue_depth() if self.bridge is not None else None
            ),
            "busy": False,
            "main_thread_answered": True,
        }
        # Stash the build/document so a later busy watchdog answer can carry them;
        # a stub bridge in a unit test may not implement it.
        remember = getattr(self.bridge, "remember_health", None)
        if callable(remember):
            remember(result)
        return result

    def save_document(self, name: str | None = None, as_name: str | None = None):
        """Save the active document, in place, by naming an untitled one, or as a copy.

        Measured on 2706.1.17 against the shipped binding: ``Document.save`` takes a
        version *description*, and ``Document.saveAs`` takes a name and a ``DataFolder``
        - there is no local-file overload, and this build exposes no ``activeFile`` or
        ``pathName``.  So the unit of saving is a document in a data folder, and the
        one folder that needs no resolution is ``app.data.activeFolder``.

        ``as_name`` branches (measured on 2707.1.38): ``Document.saveAs`` saves the
        currently open document to the named copy and that document becomes the saved
        copy, leaving the original saved document untouched.  A saved document's copy
        goes into its own ``dataFile.parentFolder``; an untitled one has no folder yet,
        so it uses ``app.data.activeFolder`` as ``name`` already does.  An ``as_name``
        equal to the current name is passed to Fusion as-is.

        An untitled document with no name is refused rather than saved somewhere the
        caller did not choose: that is the one write this tool will not make on its own.
        """
        if refusal := _rules.save_document_argument_refusal(name, as_name):
            raise refusal
        doc = self.app.activeDocument
        if doc is None:
            raise _hints.Refusal(
                "NO_ACTIVE_DESIGN",
                "No document to save — open or create one first",
                hints=("new_document creates one.",),
            )
        saved_as = False
        save_name: str | None = None
        if as_name is not None:
            save_name = as_name.strip()
        elif not doc.isSaved:
            # The shipped docstring: "Property that indicates if this document has been
            # saved or not. The initial save of a document requires that the name and
            # location be specified and requires the saveAs method to be used."
            # The stripped value is what is saved: the padding is not part of the name
            # a caller meant, and the reply echoes what Fusion was given.
            stripped = (name or "").strip()
            if not stripped:
                raise _rules.document_untitled_refusal()
            name = stripped
            save_name = stripped
        if save_name is not None:
            folder = None
            if doc.isSaved:
                # The copy goes where the document already lives, never into a
                # folder the caller did not choose.  Reading `dataFile` can itself
                # raise (`3 : Failed to get temporary file`, measured on 2707.1.38
                # after a saveAs), so that read is guarded too.
                with suppress(Exception):
                    data_file = doc.dataFile
                    if data_file is not None:
                        folder = data_file.parentFolder
                if folder is None:
                    raise _hints.Refusal(
                        "WORKSPACE_UNAVAILABLE",
                        "Fusion did not report the folder this document lives in",
                        hints=("Open the Data Panel once, then retry.",),
                    )
            else:
                folder = self.app.data.activeFolder
                if folder is None:
                    raise _hints.Refusal(
                        "WORKSPACE_UNAVAILABLE",
                        "Fusion has no active data folder to save into",
                        hints=("Open the Data Panel once, then retry.",),
                    )
            saved = doc.saveAs(save_name, folder, "", "")
            saved_as = True
        else:
            # The description is required; "" is the value Fusion accepted in the probe.
            saved = doc.save("")
        if not saved:
            raise _hints.Refusal(
                "FUSION_REFUSED",
                "Fusion did not save the document",
                hints=(
                    "Check the Data Panel for a read-only folder or a lost "
                    "connection.",
                    "is_modified says whether the document still has unsaved changes.",
                ),
            )
        folder_name = None
        # `dataFile` is None until the document is saved; a saved one carries the
        # folder it lives in, which is the closest thing to a location the API has.
        # Guarded: measured on 2707.1.38, a degraded Fusion returned true from
        # saveAs and then raised here on dataFile - the reply became an error even
        # though saveAs had reported success (that degraded state did not persist
        # the copy).
        with suppress(Exception):
            data_file = doc.dataFile
            if data_file is not None:
                folder_name = data_file.parentFolder.name
        reply = {
            "saved": True,
            "name": doc.name,
            "folder": folder_name,
            "saved_as": saved_as,
            "is_modified": doc.isModified,
        }
        if isinstance(name, str) and name.strip() and not saved_as:
            # The argument did nothing; saying so beats a reply that reports the old
            # name as though the caller's were applied.  Whitespace is not a name.
            reply["name_ignored"] = name
        return reply

    def get_design_type(self):
        """Return current design type: 'parametric' or 'direct'."""
        design = self._design()
        dt = design.designType
        is_parametric = dt == adsk.fusion.DesignTypes.ParametricDesignType
        return {
            "design_type": "parametric" if is_parametric else "direct",
            "design_type_id": dt,
        }

    def set_design_type(self, design_type: str):
        """Switch design type. Use 'parametric' to recover from accidental
        direct-mode switches (equivalent to UI 'Capture Design History')."""
        if refusal := _rules.design_type_refusal(design_type):
            raise refusal
        design = self._design()
        current = design.designType

        if design_type == "parametric":
            target = adsk.fusion.DesignTypes.ParametricDesignType
            if current == target:
                return {
                    "changed": False,
                    "design_type": "parametric",
                    "message": "Already in parametric mode",
                }
            design.designType = target
            adsk.doEvents()
            # Verify it actually changed
            if design.designType != target:
                raise RuntimeError(
                    "Failed to switch to parametric mode. "
                    "Try 'Capture Design History' in the Fusion UI."
                )
            return {"changed": True, "design_type": "parametric"}

        elif design_type == "direct":
            target = adsk.fusion.DesignTypes.DirectDesignType
            if current == target:
                return {
                    "changed": False,
                    "design_type": "direct",
                    "message": "Already in direct mode",
                }
            design.designType = target
            adsk.doEvents()
            return {"changed": True, "design_type": "direct"}

    def execute_code(self, code: str, checkpoint: bool = False):
        # Before the design is read: a checkpoint that failed after the script ran would
        # be a save of the damage.
        checkpoint_report = self._checkpoint("execute_code") if checkpoint else {}
        design = None
        component = None
        design_missing: BaseException | None = None
        try:
            design = self._design()
            component = self._root()
        except RuntimeError as exc:
            if "No active design" not in str(exc):
                raise
            design_missing = exc
        type_before = design.designType if design is not None else None

        ns = {
            "adsk": adsk,
            "app": self.app,
            "ui": self.ui,
            "design": design,
            "component": component,
            "math": math,
        }
        # The names the script starts with, for advice a failure can quote: the live
        # namespace gains the script's own locals and ``__builtins__`` as it runs, and
        # listing those would read as "these survive the retry".
        seed_names = tuple(sorted(ns))

        buf = io.StringIO()

        # One refusal, both modes: ``rules`` builds the sentence, this raises it and
        # mock returns it.  The caret-annotated source line only exists in the parser's
        # rendering, which is why the rule builds the message from
        # ``format_exception_only``.
        if syntax_refusal := _rules.script_syntax_refusal(code):
            raise syntax_refusal
        tree = ast.parse(code, _rules.SCRIPT_FILENAME)
        if design_missing is not None and any(
            isinstance(node, ast.Name) and node.id in ("design", "component")
            for node in ast.walk(tree)
        ):
            raise design_missing

        last_expr_value = None
        last_expr = (
            tree.body[-1] if tree.body and isinstance(tree.body[-1], ast.Expr) else None
        )
        # The failure is caught, judged outside the handler, and only then raised: a
        # ``raise`` from inside ``except`` would chain the original error into the
        # envelope, and the message is already the diagnostic.  Which failures are the
        # script's own is ``rules.script_runtime_refusal``'s call - it reads the
        # innermost frame, so a refusal raised outside the script's own source keeps
        # its own kind.  Re-raising the caught object puts this function's frame at the
        # top of the traceback the envelope prints: one added frame, and no chained
        # second failure.  The fence must run *before* that re-raise: afterwards the
        # innermost frame is this function's, so a second judgement would decline.
        # ``BaseException`` too: a script's ``sys.exit()`` is not an ``Exception``,
        # and catching only ``Exception`` let it escape the handler and unwind
        # Fusion's main-thread custom-event callback.
        failure: BaseException | None = None
        try:
            if last_expr is not None:
                tree.body.pop()
                if tree.body:
                    with redirect_stdout(buf):
                        exec(
                            compile(
                                ast.Module(body=tree.body, type_ignores=[]),
                                _rules.SCRIPT_FILENAME,
                                "exec",
                            ),
                            ns,
                        )
                expr_code = compile(
                    ast.Expression(body=last_expr.value),
                    _rules.SCRIPT_FILENAME,
                    "eval",
                )
                with redirect_stdout(buf):
                    last_expr_value = eval(expr_code, ns)
            else:
                with redirect_stdout(buf):
                    exec(compile(tree, _rules.SCRIPT_FILENAME, "exec"), ns)
        except BaseException as exc:
            failure = exc
        if failure is not None:
            if runtime_refusal := _rules.script_runtime_refusal(
                failure, seed_names, code
            ):
                raise runtime_refusal
            if termination_refusal := _rules.script_termination_refusal(
                failure, seed_names, code
            ):
                raise termination_refusal
            raise failure

        output = buf.getvalue()
        result = last_expr_value if last_expr_value is not None else output

        # Warn if design type changed during execution. The script may have closed
        # the document this design belongs to - a legitimate thing to do from a
        # REPL - and reading a closed design raises "4 : An API Object refers to a
        # deleted Object" AFTER the script has already run.  The caller was told
        # the call failed when it had succeeded.
        document_closed = False
        design_type_warning = None
        if design is not None:
            document_closed = not design.isValid
            type_after = type_before if document_closed else design.designType
            if type_before != type_after:
                parametric = adsk.fusion.DesignTypes.ParametricDesignType
                design_type_warning = (
                    f"WARNING: Design type changed from "
                    f"{'parametric' if type_before == parametric else 'direct'} to "
                    f"{'parametric' if type_after == parametric else 'direct'} "
                    f"during code execution. Use set_design_type to recover."
                )
                log.warning(design_type_warning)
        if result is not None:
            try:
                import json as _json

                _json.dumps(result)
            except (TypeError, ValueError):
                result = str(result)

        response = {"executed": True, "result": result, "output": output}
        if not _rules.script_may_write(code):
            # Present only when the gate proves it: the key means "this script cannot
            # write", and ``execute_command`` skips the snapshot and the no-op warning
            # for it.  Measured on 2707.1.23, a read carried the warning a real no-op
            # carried, so the one call that mattered could not be told from the noise.
            response["read_only"] = True
        # Only when the caller asked: the keys are absent otherwise, so nothing claims a
        # save that was never attempted.
        response.update(checkpoint_report)
        if design_type_warning:
            response["design_type_warning"] = design_type_warning
        if document_closed:
            # Say it rather than failing: the design-type question does not apply
            # to a document that no longer exists.
            response["document_closed"] = True
        return response

    def _camera_info(self):
        try:
            cam = self.app.activeViewport.camera
            return {
                "eye": [cam.eye.x, cam.eye.y, cam.eye.z],
                "target": [cam.target.x, cam.target.y, cam.target.z],
                "up_vector": [cam.upVector.x, cam.upVector.y, cam.upVector.z],
            }
        except Exception:
            return None
