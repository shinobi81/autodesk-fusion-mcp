"""Fake feature builders and the measurement API.

These are the calls the ``ast`` guards in ``test_addon_api_usage.py`` used to
police by reading the source.  Modelling them lets the same claims be checked by
running the handler instead: an API that does not exist raises ``AttributeError``,
and a wrongly-shaped argument raises ``TypeError``, the way Fusion does.
"""

from __future__ import annotations

from typing import ClassVar

from .bodies import FakeBody
from .collection import FakeCollection, FakeItemCollection
from .runtime import FakeMatrix3D, FakePoint3D, FakeValueInput
from .sketch import FakeProfile as _SketchProfile


class FakeFeature:
    def __init__(self, name: str, bodies=()):
        self.name = name
        #: Fusion's ``Feature.bodies`` - the bodies the feature created or
        #: modified.  Empty unless a fake models a body, and only
        #: ``FakeExtrudeFeatures`` does: ``create_box_parametric`` renames the body
        #: it built and has nothing else to read it from.  A ``FakeItemCollection``
        #: because Fusion's is a derived view over bodies that live in the
        #: component - it owns none of them and must not reparent one.
        self.bodies = FakeItemCollection(bodies)


class FakeDraftInput:
    def __init__(self, faces, plane, is_tangent_chain):
        self.faces = faces
        self.plane = plane
        self.isTangentChain = is_tangent_chain
        self.angle: FakeValueInput | None = None
        self.symmetric: bool | None = None

    def setSingleAngle(self, is_symmetric, angle) -> None:
        self.symmetric = is_symmetric
        self.angle = angle


class FakeDraftFeatures:
    """``root.features.draftFeatures``.

    ``createInput`` demands a *sequence* of faces.  Fusion rejects an
    ObjectCollection with "Wrong number or type of arguments for overloaded
    function", which is exactly the bug the old source guard covered, so the
    fake rejects it too rather than accepting anything iterable.
    """

    def __init__(self):
        self.added: list[FakeDraftInput] = []

    def createInput(self, input_faces, plane, is_tangent_chain) -> FakeDraftInput:
        if not isinstance(input_faces, (list, tuple)):
            raise TypeError(
                "Wrong number or type of arguments for overloaded function "
                "'DraftFeatures_createInput'"
            )
        return FakeDraftInput(input_faces, plane, is_tangent_chain)

    def add(self, inp: FakeDraftInput) -> FakeFeature:
        self.added.append(inp)
        return FakeFeature("Draft1")


class FakeInterferenceInput:
    def __init__(self, entities):
        self.entities = entities
        self.areCoincidentFacesIncluded = False


class FakeInterferenceBody:
    def __init__(self, volume: float):
        self.volume = volume


class FakeInterferenceResult:
    def __init__(self, entity_one, entity_two, volume: float = 0.5):
        self.entityOne = entity_one
        self.entityTwo = entity_two
        self.interferenceBody = FakeInterferenceBody(volume)


class FakeMeasureResult:
    """``MeasureResults``: ``positionOne`` / ``positionTwo`` and nothing else.

    ``pointOnEntityOne`` does not exist in the Fusion API; the bug was reading
    it, and a fake that quietly provided it would hide that.
    """

    def __init__(
        self,
        value: float,
        point_one: tuple[float, float, float],
        point_two: tuple[float, float, float],
    ):
        self.value = value
        self.positionOne = FakePoint3D(*point_one)
        self.positionTwo = FakePoint3D(*point_two)


class FakeMeasureManager:
    """``app.measureManager``: the two queries the measure commands use.

    ``measureAngle`` answers in **radians**, as Fusion does, so a reply that
    skipped ``math.degrees`` reads 1.5708 where the caller asked for 90.  Both
    queries record into ``measured``, because the command's job is to resolve the
    names to the entities it measures - a face pair, for the angle.
    """

    def __init__(
        self,
        value: float = 5.0,
        point_one: tuple[float, float, float] = (0.0, 0.0, 0.0),
        point_two: tuple[float, float, float] = (5.0, 0.0, 0.0),
        angle: float = 0.0,
    ):
        self._result = FakeMeasureResult(value, point_one, point_two)
        self._angle = angle
        self.measured: list[tuple] = []

    def measureMinimumDistance(self, entity_one, entity_two) -> FakeMeasureResult:
        self.measured.append((entity_one, entity_two))
        return self._result

    def measureAngle(self, entity_one, entity_two) -> FakeMeasureResult:
        self.measured.append((entity_one, entity_two))
        return FakeMeasureResult(self._angle, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))


class FakeInterference:
    """The design-level interference API: ``createInterferenceInput`` + analyse."""

    def __init__(self, results: list[FakeInterferenceResult] | None = None):
        self.results = FakeCollection(results or [])
        self.inputs: list[FakeInterferenceInput] = []

    def createInterferenceInput(self, entities) -> FakeInterferenceInput:
        created = FakeInterferenceInput(entities)
        self.inputs.append(created)
        return created

    def analyzeInterference(self, inp: FakeInterferenceInput) -> FakeCollection:
        return self.results


#: ``(designation, is_internal) -> (major, minor)``, measured on Fusion 2706.
#:
#: Measured, not derived: an ISO formula gives the nominal profile, while Fusion
#: reports the tolerance-band extremes, and they differ by *class* - 6g external and 6H
#: internal are different numbers for the same designation (``M3x0.5`` is 2.927 mm
#: major externally and 3.086 mm internally).  A single value per designation is wrong
#: for half the calls, which is how the first version of this table shipped a 2.459 mm
#: minor for M3x0.5 when Fusion says 2.529 mm.
_THREAD_SIZES: dict[tuple[str, bool], tuple[float, float]] = {
    ("M3x0.5", False): (0.2927, 0.2356),
    ("M3x0.5", True): (0.3086, 0.2529),
    ("M6x1", False): (0.5884, 0.4744),
    ("M6x1", True): (0.6147, 0.5035),
    ("M10x1.5", False): (0.985, 0.8141),
    ("M10x1.5", True): (1.0198, 0.8526),
    ("M20x2.5", False): (1.9791, 1.6938),
    ("M20x2.5", True): (2.0293, 1.7519),
}


class FakeThreadInfo:
    """``adsk.fusion.ThreadInfo``: what a thread feature is actually built from.

    The class is the reason ``create_thread`` was rebuilt: Fusion's
    ``ThreadFeatures.createInput`` takes a **ThreadInfo**, not the
    ``ThreadDataQuery`` the handler used to pass, and it raises
    ``TypeError: argument 3 of type ThreadInfo`` when handed the query.  Measured
    on Fusion 2706 through ``execute_code``.  So the fake takes ThreadInfo and
    refuses anything else, and the query object below is deliberately not one.
    """

    def __init__(
        self,
        is_tapered,
        is_internal,
        thread_type,
        designation,
        thread_class,
        is_right_handed,
    ):
        if (designation, bool(is_internal)) not in _THREAD_SIZES:
            # Fusion builds a ThreadInfo from its thread XML, so an unknown
            # designation fails there; a fake that invented a diameter would let the
            # size check pass for a thread that does not exist.
            raise RuntimeError(f"{designation!r} is not a thread this fake models")
        if thread_class is None:
            # The real call refuses a null class ("invalid null reference in method
            # ThreadInfo_create, argument 5"), so the fake does too rather than
            # flattering a caller Fusion would reject.
            raise RuntimeError("ThreadInfo.create needs a thread class, not None")
        self.isTapered = is_tapered
        self.isInternal = is_internal
        self.threadType = thread_type
        self.threadDesignation = designation
        self.threadClass = thread_class
        self.isRightHanded = is_right_handed
        self.majorDiameter, self.minorDiameter = _THREAD_SIZES[
            (designation, bool(is_internal))
        ]

    @staticmethod
    def create(
        is_tapered,
        is_internal,
        thread_type,
        thread_designation,
        thread_class,
        is_right_handed,
    ) -> "FakeThreadInfo":
        """Six arguments, in Fusion's order - ``ThreadInfo.create`` from the SDK."""
        return FakeThreadInfo(
            is_tapered,
            is_internal,
            thread_type,
            thread_designation,
            thread_class,
            is_right_handed,
        )


class FakeThreadDataQuery:
    """``threadFeatures.threadDataQuery``: a query, and *not* a ThreadInfo.

    Fusion's query has no ``threadDesignation``/``threadClass`` properties; a
    handler that assigned them would be writing plain Python attributes that
    Fusion never reads.  Keeping the class free of them makes that mistake fail
    here instead of shipping.
    """

    allThreadTypes: ClassVar[list[str]] = [
        "ISO Metric profile",
        "ANSI Unified Screw Threads",
    ]
    defaultMetricThreadType = "ISO Metric profile"
    defaultInchThreadType = "ANSI Unified Screw Threads"

    @staticmethod
    def create(is_tapered: bool = False) -> "FakeThreadDataQuery":
        """``ThreadDataQuery.create(isTapered)`` - the current accessor.

        ``threadFeatures.threadDataQuery`` is the retired one; Fusion's own docstring
        says so, and the handler uses this.
        """
        return FakeThreadDataQuery()

    def recommendThreadData(self, model_diameter, is_internal, thread_type):
        """``(ok, designation, class)`` for the nearest standard thread.

        Fusion returns the three through out-parameters, which SWIG folds into a
        tuple - measured on 2706: ``(True, 'M20x2.5', '6g')`` for a 2 cm shaft.
        """
        candidates = {
            name: size
            for (name, internal), size in _THREAD_SIZES.items()
            if internal == bool(is_internal)
        }
        # The diameter a thread must match is the major one externally and the minor
        # one in a tapped hole, the same rule the handler applies.
        index = 1 if is_internal else 0
        nearest = min(
            candidates, key=lambda name: abs(candidates[name][index] - model_diameter)
        )
        return True, nearest, "6H" if is_internal else "6g"


class FakeThreadFeatureInput:
    def __init__(self, faces, thread_info: FakeThreadInfo):
        self.inputCylindricalFace = faces
        self.threadInfo = thread_info
        self.isModeled: bool | None = None
        self.isFullLength: bool | None = None
        self.isRightHanded: bool | None = None
        self.threadLength: FakeValueInput | None = None


class FakeThreadFeatures:
    """``root.features.threadFeatures``: strict where Fusion is strict."""

    def __init__(self):
        self.threadDataQuery = FakeThreadDataQuery()
        self.inputs: list[FakeThreadFeatureInput] = []

    def createInput(self, faces, thread_info) -> FakeThreadFeatureInput:
        if not isinstance(thread_info, FakeThreadInfo):
            raise TypeError(
                "in method 'ThreadFeatures_createInput', argument 3 of type "
                "'adsk::core::Ptr< adsk::fusion::ThreadInfo > const &'"
            )
        created = FakeThreadFeatureInput(faces, thread_info)
        self.inputs.append(created)
        return created

    def add(self, inp: FakeThreadFeatureInput) -> FakeFeature:
        return FakeFeature(f"Thread{len(self.inputs)}")


class FakeRuledSurfaceInput:
    def __init__(self, profile, distance, angle, ruled_type):
        self.profile = profile
        self.distance = distance
        self.angle = angle
        self.ruleType = ruled_type


class FakeProfile:
    """What ``Component.createBRepEdgeProfile`` returns, and the only legal first
    argument to ``RuledSurfaceFeatures.createInput``.

    Fusion's signature is ``createInput(profile, distance, angle, type)``; the
    handler used to pass a raw edge and two arguments, which is the bug these
    fakes exist to keep buried.  Arity alone would not have caught a two-argument
    call that passed an edge - the type check does.
    """

    def __init__(self, edges, chain_edges: bool):
        self.edges = edges
        self.chainEdges = chain_edges


class FakeRuledSurfaceFeatures:
    """``root.features.ruledSurfaceFeatures``: four positional arguments, as in the SDK.

    ``createInput(profile, distance, angle, ruledSurfaceType)`` is the shipped
    signature - the handler used to call it with two arguments and a raw edge,
    which raised ``TypeError: Wrong number or type of arguments`` every time the
    tool was invoked.  The arity is declared so that regression cannot come back.
    """

    def __init__(self):
        self.inputs: list[FakeRuledSurfaceInput] = []

    def createInput(
        self, profile, distance, angle, ruled_type
    ) -> FakeRuledSurfaceInput:
        if not isinstance(profile, FakeProfile):
            raise TypeError(
                "Wrong number or type of arguments for overloaded function "
                "'RuledSurfaceFeatures_createInput'"
            )
        created = FakeRuledSurfaceInput(profile, distance, angle, ruled_type)
        self.inputs.append(created)
        return created

    def add(self, inp: FakeRuledSurfaceInput) -> FakeFeature:
        return FakeFeature(f"Ruled Surface{len(self.inputs)}")


class FakePatchInput:
    """``PatchFeatureInput``: the two ``createInput`` arguments, under Fusion's names.

    The shipped signature is ``createInput(boundaryCurve, operation)`` - the
    boundary may be a sketch profile, an edge, an ObjectCollection or a Path, and
    only ``NewBodyFeatureOperation``/``NewComponentFeatureOperation`` are accepted
    for the operation (``adsk.fusion.PatchFeatures.createInput``'s own docstring).

    ``continuity`` and ``groupContinuity`` are the names the stub lists.  The
    retired ``continuity`` stays ``None``; ``groupContinuity`` is the one
    ``patch_surface`` writes, and Fusion's own instances also accept arbitrary
    attribute names, so a call site that writes a name the SDK does not ship
    (``boundaryContinuity``) leaves it ``None`` - a silent no-op, which is what
    makes the real name worth declaring.
    """

    def __init__(self, boundary_curve, operation):
        self.boundaryCurve = boundary_curve
        self.operation = operation
        self.continuity = None
        self.groupContinuity = None


class FakePatchFeatures:
    """``root.features.patchFeatures``: two positional arguments, as in the SDK.

    A one- or three-argument call is a ``TypeError`` here as it is in the binding.
    The patched surface itself is not modelled - that needs the boundary's
    geometry - so the reply can only be built from what the call passed.
    """

    def __init__(self):
        self.inputs: list[FakePatchInput] = []
        self.added: list[FakePatchInput] = []
        self.created: list[FakeFeature] = []

    @property
    def last_input(self) -> FakePatchInput | None:
        return self.inputs[-1] if self.inputs else None

    def createInput(self, boundary_curve, operation) -> FakePatchInput:
        created = FakePatchInput(boundary_curve, operation)
        self.inputs.append(created)
        return created

    def add(self, inp: FakePatchInput) -> FakeFeature:
        if not isinstance(inp, FakePatchInput):
            raise TypeError("patchFeatures.add takes the input createInput made")
        self.added.append(inp)
        feature = FakeFeature(f"Patch{len(self.added)}")
        self.created.append(feature)
        return feature


class FakeStitchInput:
    """``stitchFeatures.createInput(stitchSurfaces, tolerance, operation)``.

    ``stitchSurfaces`` is the ``ObjectCollection`` of open bodies the handler
    assembled by name; ``tolerance`` is the ``ValueInput``.  Nothing is set on the
    input afterwards, so the three attributes are the ``createInput`` arguments.
    """

    def __init__(self, stitch_surfaces, tolerance, operation):
        self.stitchSurfaces = stitch_surfaces
        self.tolerance = tolerance
        self.operation = operation


class FakeStitchFeatures:
    """``root.features.stitchFeatures``: three arguments, the last optional.

    The shipped signature is ``createInput(stitchSurfaces, tolerance,
    operation=NewBodyFeatureOperation)``, so the operation may be left out; the
    fake then records the fake runtime's spelling of that default (``new_body``).
    Whether the surfaces actually touch - and therefore whether they stitch at
    all - is Fusion's judgement about geometry this fake does not carry, so it
    records the request and refuses nothing beyond a wrong arity or a wrong
    ``add`` argument.
    """

    def __init__(self):
        self.inputs: list[FakeStitchInput] = []
        self.added: list[FakeStitchInput] = []
        self.created: list[FakeFeature] = []

    @property
    def last_input(self) -> FakeStitchInput | None:
        return self.inputs[-1] if self.inputs else None

    def createInput(
        self, stitch_surfaces, tolerance, operation="new_body"
    ) -> FakeStitchInput:
        created = FakeStitchInput(stitch_surfaces, tolerance, operation)
        self.inputs.append(created)
        return created

    def add(self, inp: FakeStitchInput) -> FakeFeature:
        if not isinstance(inp, FakeStitchInput):
            raise TypeError("stitchFeatures.add takes the input createInput made")
        self.added.append(inp)
        feature = FakeFeature(f"Stitch{len(self.added)}")
        self.created.append(feature)
        return feature


class FakeThickenInput:
    """``ThickenFeatureInput``: the four required ``createInput`` arguments.

    ``thickness`` stays the ``ValueInput`` Fusion was handed, so a test reads
    whether the call site passed a real; ``operation`` is the enum member.
    ``isChainSelection`` carries Fusion's shipped default of ``True`` when the
    call site omits the fifth argument.

    There is no direction or flip member: the shipped properties are
    ``inputFaces``, ``thickness``, ``isSymmetric``, ``operation``,
    ``isChainSelection``, ``targetBaseFeature``, ``creationOccurrence`` and
    ``thickenType``.  So ``positive`` and ``negative`` cannot be modelled as
    different calls, which is the API's limit rather than the fake's.
    """

    def __init__(
        self,
        input_faces,
        thickness,
        is_symmetric,
        operation,
        is_chain_selection,
    ):
        self.inputFaces = input_faces
        self.thickness = thickness
        self.isSymmetric = is_symmetric
        self.operation = operation
        self.isChainSelection = is_chain_selection


class FakeThickenFeatures:
    """``root.features.thickenFeatures``: Fusion's five-argument ``createInput``.

    ``createInput(inputFaces, thickness, isSymmetric, operation,
    isChainSelection=True)`` is the shipped signature, so a missing required
    argument or a sixth one is a ``TypeError``.  The thickened solid is not
    modelled: where it lands depends on the faces' normals and the thickness,
    which this fake does not carry.
    """

    def __init__(self):
        self.inputs: list[FakeThickenInput] = []
        self.added: list[FakeThickenInput] = []
        self.created: list[FakeFeature] = []

    @property
    def last_input(self) -> FakeThickenInput | None:
        return self.inputs[-1] if self.inputs else None

    def createInput(
        self,
        input_faces,
        thickness,
        is_symmetric,
        operation,
        is_chain_selection=True,
    ) -> FakeThickenInput:
        created = FakeThickenInput(
            input_faces, thickness, is_symmetric, operation, is_chain_selection
        )
        self.inputs.append(created)
        return created

    def add(self, inp: FakeThickenInput) -> FakeFeature:
        if not isinstance(inp, FakeThickenInput):
            raise TypeError("thickenFeatures.add takes the input createInput made")
        self.added.append(inp)
        feature = FakeFeature(f"Thicken{len(self.added)}")
        self.created.append(feature)
        return feature


class FakeMirrorInput:
    """``mirrorFeatures.createInput(objects, mirrorPlane)``: two arguments, no setters.

    ``mirror`` sets no property on this input - it hands over one body and one
    construction plane and calls ``add`` - so nothing here has to match a call
    site's attribute name.  The two attributes are named after Fusion's own
    arguments; that ``createInput`` keeps them is the fake's arrangement, kept so
    a test can read back what the call site passed.  Fusion's ``MirrorFeatureInput``
    also has ``isCombine``, which the handler never touches and the fake does not
    model.
    """

    def __init__(self, objects, mirror_plane):
        self.objects = objects
        self.mirrorPlane = mirror_plane


class FakeMirrorFeatures:
    """``root.features.mirrorFeatures``: the input, and the copy a mirror makes.

    Two things are modelled and one refused:

    * ``createInput`` takes exactly two arguments, Fusion's arity, so a one- or
      three-argument call is a ``TypeError`` rather than a recorded call.
    * ``add`` appends one **new** body per input body to the root component.
      That count is the **fake's model**, not a measurement: it is what a mirror
      produces while ``isCombine`` sits at Fusion's default of false, and the
      handler never sets that property.  The copy's geometry and *name* are the
      fake's too - no test reads either, and none may.
    """

    def __init__(self, design=None):
        self._design = design
        self.inputs: list[FakeMirrorInput] = []
        self.added: list[FakeMirrorInput] = []
        self.created: list[FakeFeature] = []

    @property
    def last_input(self) -> FakeMirrorInput | None:
        return self.inputs[-1] if self.inputs else None

    def createInput(self, objects, mirror_plane) -> FakeMirrorInput:
        created = FakeMirrorInput(objects, mirror_plane)
        self.inputs.append(created)
        return created

    def add(self, inp: FakeMirrorInput) -> FakeFeature:
        if not isinstance(inp, FakeMirrorInput):
            raise TypeError("mirrorFeatures.add takes the input createInput returned")
        self.added.append(inp)
        self._copy_each(list(inp.objects))
        feature = FakeFeature(f"Mirror{len(self.added)}")
        self.created.append(feature)
        return feature

    def _copy_each(self, bodies: list) -> None:
        """One copy per body, appended to the root - the fake's only geometry.

        ``add_existing``, not ``add``: a parametric design's ``BRepBodies.add``
        demands a base feature in edit, while a mirror is a timeline feature and
        opens none.  Wrapping the copy in a base feature would invent history.
        """
        root = None if self._design is None else self._design.rootComponent
        if root is None:
            return
        for body in bodies:
            root.bRepBodies.add_existing(FakeBody(f"{body.name} (mirrored)"))


class FakeRectangularPatternInput:
    """``rectangularPatternFeatures``: the first direction up front, the second later.

    Fusion splits the two: ``createInput(inputEntities, directionOne, quantityOne,
    distanceOne, patternDistanceType)`` and then ``setDirectionTwo(direction,
    quantity, distance)``.  The fake declares both halves at that arity, so a
    handler that passes all five to ``createInput`` - or never sets the second
    direction - fails here instead of building a single-direction pattern.

    The attributes are named after Fusion's arguments; that ``createInput`` keeps
    them, and that ``setDirectionTwo`` fills the second triple, is the fake's
    arrangement.  No handler reads any of them back from Fusion.
    """

    def __init__(
        self,
        input_entities,
        direction_one,
        quantity_one,
        distance_one,
        pattern_distance_type,
    ):
        self.inputEntities = input_entities
        self.directionOne = direction_one
        self.quantityOne: FakeValueInput = quantity_one
        self.distanceOne: FakeValueInput = distance_one
        self.patternDistanceType = pattern_distance_type
        # ``None`` until ``setDirectionTwo`` runs, so a call site that skips it is
        # visible rather than defaulted to a second direction nobody asked for.
        self.directionTwo = None
        self.quantityTwo: FakeValueInput | None = None
        self.distanceTwo: FakeValueInput | None = None

    def setDirectionTwo(self, direction, quantity, distance) -> None:
        self.directionTwo = direction
        self.quantityTwo = quantity
        self.distanceTwo = distance


class FakeRectangularPatternFeatures:
    """``root.features.rectangularPatternFeatures``: five arguments, then a setter.

    ``add`` refuses nothing beyond a wrong type: Fusion's second direction is
    optional, and no measurement says what it does with an input that never got
    one, so the fake records the absence (``quantityTwo`` stays ``None``) and
    lets a test assert on it rather than inventing a refusal.
    """

    def __init__(self):
        self.inputs: list[FakeRectangularPatternInput] = []
        self.added: list[FakeRectangularPatternInput] = []
        self.created: list[FakeFeature] = []

    @property
    def last_input(self) -> FakeRectangularPatternInput | None:
        return self.inputs[-1] if self.inputs else None

    def createInput(
        self,
        input_entities,
        direction_one,
        quantity_one,
        distance_one,
        pattern_distance_type,
    ) -> FakeRectangularPatternInput:
        created = FakeRectangularPatternInput(
            input_entities,
            direction_one,
            quantity_one,
            distance_one,
            pattern_distance_type,
        )
        self.inputs.append(created)
        return created

    def add(self, inp: FakeRectangularPatternInput) -> FakeFeature:
        if not isinstance(inp, FakeRectangularPatternInput):
            raise TypeError(
                "rectangularPatternFeatures.add takes the input createInput returned"
            )
        self.added.append(inp)
        feature = FakeFeature(f"Rectangular Pattern{len(self.added)}")
        self.created.append(feature)
        return feature


class FakeCircularPatternInput:
    """``circularPatternFeatures.createInput(inputEntities, axis)``.

    Two properties follow it, both ``ValueInput``s: ``quantity`` and
    ``totalAngle``.  Both start ``None`` so a call site that sets neither is
    visible.  Fusion's input also has ``isSymmetric``, which the handler never
    touches and the fake therefore does not model.
    """

    def __init__(self, input_entities, axis):
        self.inputEntities = input_entities
        self.axis = axis
        self.quantity: FakeValueInput | None = None
        self.totalAngle: FakeValueInput | None = None


class FakeCircularPatternFeatures:
    """``root.features.circularPatternFeatures``: an entity set and an axis.

    The axis is positional and the fake does not check its type: no measurement
    says what Fusion does with something that is not a construction axis, so the
    fake records what it was handed and leaves the judgement to the test.
    """

    def __init__(self):
        self.inputs: list[FakeCircularPatternInput] = []
        self.added: list[FakeCircularPatternInput] = []
        self.created: list[FakeFeature] = []

    @property
    def last_input(self) -> FakeCircularPatternInput | None:
        return self.inputs[-1] if self.inputs else None

    def createInput(self, input_entities, axis) -> FakeCircularPatternInput:
        created = FakeCircularPatternInput(input_entities, axis)
        self.inputs.append(created)
        return created

    def add(self, inp: FakeCircularPatternInput) -> FakeFeature:
        if not isinstance(inp, FakeCircularPatternInput):
            raise TypeError(
                "circularPatternFeatures.add takes the input createInput returned"
            )
        self.added.append(inp)
        feature = FakeFeature(f"Circular Pattern{len(self.added)}")
        self.created.append(feature)
        return feature


class FakeSplitBodyInput:
    """``splitBodyFeatures.createInput(body, splitTool, isSplittingToolExtended)``.

    One call, two shapes: the split tool is a construction plane or another
    BRepBody, and the handler chooses between them on whether a body was named.
    The fake keeps the tool exactly as it was handed over rather than demanding
    one type - which of the two Fusion accepts depends on the same branch, so a
    fake that took only a plane would refuse the body form.  The attribute names
    are Fusion's ``createInput`` arguments; the handler sets no property here.
    """

    def __init__(self, body, split_tool, is_extended):
        self.body = body
        self.splitTool = split_tool
        self.isSplittingToolExtended = is_extended


class FakeSplitBodyFeatures:
    """``root.features.splitBodyFeatures``: what a split was told to cut.

    Three arguments, Fusion's arity, so a two- or four-argument call is a
    ``TypeError``.  What is **not** modelled is the split itself: where a plane
    cuts a solid - and therefore how many bodies come out - needs the geometry,
    so a count here would be the fake's invention, and no handler reports one.
    """

    def __init__(self):
        self.inputs: list[FakeSplitBodyInput] = []
        self.added: list[FakeSplitBodyInput] = []
        self.created: list[FakeFeature] = []

    def createInput(self, body, split_tool, is_extended) -> FakeSplitBodyInput:
        created = FakeSplitBodyInput(body, split_tool, is_extended)
        self.inputs.append(created)
        return created

    def add(self, inp: FakeSplitBodyInput) -> FakeFeature:
        if not isinstance(inp, FakeSplitBodyInput):
            raise TypeError("splitBodyFeatures.add takes the input createInput made")
        self.added.append(inp)
        feature = FakeFeature(f"Split Body{len(self.added)}")
        self.created.append(feature)
        return feature


class FakeSplitFaceInput:
    """``splitFaceFeatures.createInput(faces, splittingPlane, isExtended)``.

    ``faces`` is the ``ObjectCollection`` of the faces to split, not a body: the
    handler assembles it from indices or from every face the body has.  Nothing
    is set on the input afterwards, so the three attributes are named after
    Fusion's arguments.
    """

    def __init__(self, faces, splitting_plane, is_extended):
        self.faces = faces
        self.splittingPlane = splitting_plane
        self.isSplittingToolExtended = is_extended


class FakeSplitFaceFeatures:
    """``root.features.splitFaceFeatures``: which faces, on which plane.

    Three arguments, Fusion's arity.  The split - a face becoming two - is not
    modelled for the same reason as ``FakeSplitBodyFeatures``: it needs the
    geometry, and no reply field is built on it.
    """

    def __init__(self):
        self.inputs: list[FakeSplitFaceInput] = []
        self.added: list[FakeSplitFaceInput] = []
        self.created: list[FakeFeature] = []

    def createInput(self, faces, splitting_plane, is_extended) -> FakeSplitFaceInput:
        created = FakeSplitFaceInput(faces, splitting_plane, is_extended)
        self.inputs.append(created)
        return created

    def add(self, inp: FakeSplitFaceInput) -> FakeFeature:
        if not isinstance(inp, FakeSplitFaceInput):
            raise TypeError("splitFaceFeatures.add takes the input createInput made")
        self.added.append(inp)
        feature = FakeFeature(f"Split Face{len(self.added)}")
        self.created.append(feature)
        return feature


class FakeOffsetFacesInput:
    """``offsetFacesFeatures.createInput(faces, distance)``: which faces, how far.

    Two arguments, Fusion's arity: ``Offset Faces`` always edits the body it was given,
    so there is no operation to record.  ``distance`` stays the ``ValueInput`` Fusion
    was handed, so a test reads whether the call site passed a real or an expression;
    ``faces`` is a **list** because Fusion's ``createInput`` rejects the
    ``ObjectCollection`` the handler's face selectors build (measured: ``argument 2 of
    type std::vector<Ptr<BRepFace>> const &``).
    """

    def __init__(self, faces, distance):
        self.faces = faces
        self.distance = distance


class FakeOffsetFacesFeatures:
    """``root.features.offsetFacesFeatures``: which faces, by how much.

    How far a face moves is not modelled - it depends on the face's geometry, which this
    fake does not carry - so only the request is recorded, and a test asserts on that.
    ``root.features.offsetFeatures`` is a different feature (it builds a new surface
    body); the add-in does not call it.
    """

    def __init__(self):
        self.inputs: list[FakeOffsetFacesInput] = []
        self.added: list[FakeOffsetFacesInput] = []
        self.created: list[FakeFeature] = []

    def createInput(self, faces, distance) -> FakeOffsetFacesInput:
        # As FakeDraftFeatures: Fusion wants a BRepFace array, so a collection passed by
        # mistake fails here rather than passing a signature Fusion rejects.
        if not isinstance(faces, (list, tuple)):
            raise TypeError(
                "in method 'OffsetFacesFeatures_createInput', argument 2 of "
                "type 'std::vector<Ptr<BRepFace>> const &'"
            )
        created = FakeOffsetFacesInput(faces, distance)
        self.inputs.append(created)
        return created

    def add(self, inp: FakeOffsetFacesInput) -> FakeFeature:
        if not isinstance(inp, FakeOffsetFacesInput):
            raise TypeError("offsetFacesFeatures.add takes the input createInput made")
        self.added.append(inp)
        feature = FakeFeature(f"Offset{len(self.added)}")
        self.created.append(feature)
        return feature


class FakeScaleInput:
    """``ScaleFeatureInput``: one uniform factor, or three after ``setToNonUniform``.

    Fusion's ``createInput`` takes the bodies, the point and one uniform factor;
    a per-axis scale is that same input with ``setToNonUniform(x, y, z)`` called
    on it, which fills ``xScale``/``yScale``/``zScale`` and flips ``isUniform``
    to ``False``.  ``point`` is the *reference* the handler built from
    ``anchor_x``/``anchor_y``/``anchor_z`` - a sketch point, because a Point3D is
    refused (measured on 2706.1.17).
    """

    def __init__(self, input_entities, point, scale_factor):
        self.inputEntities = input_entities
        self.point = point
        self.scaleFactor = scale_factor
        self.isUniform = True
        self.xScale = None
        self.yScale = None
        self.zScale = None

    def setToNonUniform(self, x_scale, y_scale, z_scale) -> bool:
        self.xScale = x_scale
        self.yScale = y_scale
        self.zScale = z_scale
        self.isUniform = False
        return True


class FakeScaleFeatures:
    """``root.features.scaleFeatures``: three arguments, as the binding declares.

    ``ScaleFeatures.createInput(inputEntities, point, scaleFactor)`` is not
    overloaded - a four- or five-argument call is a ``TypeError`` here as it is
    in Fusion - and the three factors go on the returned input through
    ``setToNonUniform``.  The scaled geometry is not modelled: a body's points
    move by an amount that depends on the anchor and every vertex, and no reply
    field is built on it.
    """

    def __init__(self):
        self.inputs: list[FakeScaleInput] = []
        self.added: list[FakeScaleInput] = []
        self.created: list[FakeFeature] = []

    def createInput(self, input_entities, point, scale_factor) -> FakeScaleInput:
        # The binding's own docstring: "This can be a BRepVertex, a SketchPoint or a
        # ConstructionPoint."  Measured on 2706.1.17, a raw Point3D is refused with
        # "3 : invalid ref point", so the fake refuses one too rather than recording
        # a call Fusion never accepts.
        if isinstance(point, FakePoint3D):
            raise RuntimeError("3 : invalid ref point")
        created = FakeScaleInput(input_entities, point, scale_factor)
        self.inputs.append(created)
        return created

    def add(self, inp: FakeScaleInput) -> FakeFeature:
        if not isinstance(inp, FakeScaleInput):
            raise TypeError("scaleFeatures.add takes the input createInput made")
        self.added.append(inp)
        feature = FakeFeature(f"Scale{len(self.added)}")
        self.created.append(feature)
        return feature


class FakeMoveInput:
    """``moveFeatures.createInput(inputEntities, transform)``.

    The transform is the ``Matrix3D`` the handler built, so a test can read the
    ``translation`` it set on it.  Nothing is set on the input afterwards.
    """

    def __init__(self, input_entities, transform):
        self.inputEntities = input_entities
        self.transform = transform


class FakeMoveFeatures:
    """``root.features.moveFeatures``: two arguments, as the binding declares.

    The type check is not decoration: the handler's mistake would be to hand
    over a ``Vector3D`` - the translation it just built - where the placement
    belongs, and Fusion answers that with "Wrong number or type of arguments".
    The move itself is not modelled; nothing reads where the body went.
    """

    def __init__(self):
        self.inputs: list[FakeMoveInput] = []
        self.added: list[FakeMoveInput] = []
        self.created: list[FakeFeature] = []
        #: A direct design has no timeline, so Fusion's ``add`` returns nothing there;
        #: set this in a test to model that answer.
        self.return_none = False

    def createInput(self, input_entities, transform) -> FakeMoveInput:
        if not isinstance(transform, FakeMatrix3D):
            raise TypeError(
                "Wrong number or type of arguments for overloaded function "
                "'MoveFeatures_createInput': expected a Matrix3D, got "
                f"{type(transform).__name__}"
            )
        created = FakeMoveInput(input_entities, transform)
        self.inputs.append(created)
        return created

    def add(self, inp: FakeMoveInput) -> FakeFeature | None:
        if not isinstance(inp, FakeMoveInput):
            raise TypeError("moveFeatures.add takes the input createInput made")
        self.added.append(inp)
        if self.return_none:
            return None
        feature = FakeFeature(f"Move{len(self.added)}")
        self.created.append(feature)
        return feature


class FakeUnfoldFeatureInput:
    """``UnfoldFeatureInput``: the stationary face up front, the bends afterwards.

    Read from ``Fusion/SheetMetal/UnfoldFeatureInput.h``: ``stationaryFace``
    (``:46-47``, "The stationary face is set when createInput is called but can be
    changed before calling add"), ``bendFaces`` (``:54-55``, a
    ``std::vector<core::Ptr<BRepFace>>`` - the inner or outer cylindrical face of
    each bend), and ``isUnfoldAllBends`` (``:61-62``), which ``:58-59`` says unfolds
    every bend and **ignores** ``bendFaces`` when true, defaulting to false.

    The two later properties start at Fusion's defaults - no bend faces and the flag
    off - so a call site that sets neither is visible rather than defaulted, and a
    call site that sets both is visible too, since Fusion would read only the flag.
    """

    def __init__(self, stationary_face):
        self.stationaryFace = stationary_face
        self.bendFaces: list = []
        self.isUnfoldAllBends: bool = False


class FakeUnfoldFeatures:
    """``root.features.unfoldFeatures``: ``createInput`` takes the stationary face
    alone.

    ``UnfoldFeatures.h:63`` ships ``createInput(const core::Ptr<BRepFace>&
    stationaryFace)`` - **one** argument, the face that stays fixed.  The handler
    used to pass ``(bends, stationary)``, a collection first, which Fusion answers
    with ``TypeError: Wrong number or type of arguments`` on every call; declaring
    the arity here is what keeps that call from coming back, so a two- or
    three-argument call is a ``TypeError`` in the fake too.

    The face is not type-checked and the unfold itself is not modelled: whether a
    face is a bend's wall, and what the flattened body looks like, is Fusion's
    judgement about geometry this fake does not carry.
    """

    def __init__(self):
        self.inputs: list[FakeUnfoldFeatureInput] = []
        self.added: list[FakeUnfoldFeatureInput] = []
        self.created: list[FakeFeature] = []

    @property
    def last_input(self) -> FakeUnfoldFeatureInput | None:
        return self.inputs[-1] if self.inputs else None

    def createInput(self, stationary_face) -> FakeUnfoldFeatureInput:
        created = FakeUnfoldFeatureInput(stationary_face)
        self.inputs.append(created)
        return created

    def add(self, inp: FakeUnfoldFeatureInput) -> FakeFeature:
        if not isinstance(inp, FakeUnfoldFeatureInput):
            raise TypeError("unfoldFeatures.add takes the input createInput made")
        self.added.append(inp)
        feature = FakeFeature(f"Unfold{len(self.added)}")
        self.created.append(feature)
        return feature


class FakeSectionAnalysisInput:
    """``SectionAnalyses.createInput(cutPlaneEntity, distance)``.

    Both values go in at creation - ``Fusion/SectionAnalysis/SectionAnalyses.h``
    ships ``createInput(cutPlaneEntity, distance)``, and the input has no ``plane``
    or ``distance`` property to assign afterwards.  A handler written against
    ``createInput()`` therefore raises ``TypeError`` here, as it does live.
    """

    def __init__(self, cut_plane_entity, distance):
        self.cutPlaneEntity = cut_plane_entity
        self.distance = distance


class FakeSectionAnalysis:
    """A created analysis: Fusion's ``Analysis`` carries the name the UI shows."""

    def __init__(self, name: str):
        self.name = name
        self.isLightBulbOn = True
        #: The input it was built from, so a test can read the plane handed over.
        self.input: FakeSectionAnalysisInput | None = None


class FakeSectionAnalyses(FakeCollection):
    """``analyse.sectionAnalyses``: the collection that builds analyses."""

    def __init__(self):
        super().__init__()
        self.inputs: list[FakeSectionAnalysisInput] = []
        self.added: list[FakeSectionAnalysis] = []

    def createInput(self, cut_plane_entity, distance) -> FakeSectionAnalysisInput:
        created = FakeSectionAnalysisInput(cut_plane_entity, distance)
        self.inputs.append(created)
        return created

    def add(self, inp: FakeSectionAnalysisInput) -> FakeSectionAnalysis:
        if not isinstance(inp, FakeSectionAnalysisInput):
            raise TypeError("sectionAnalyses.add takes the input createInput made")
        analysis = FakeSectionAnalysis(f"Section Analysis{len(self.added) + 1}")
        analysis.input = inp
        self.added.append(analysis)
        super().add(analysis)
        return analysis


class FakeAnalyses:
    """``design.analyses``: the typed sub-collections, not a builder itself.

    Measured on 2706.1.17, a **Component** has no ``analyses`` at all; the
    collection lives on the design and each analysis kind hangs off it, so a
    handler that reached ``root.analyses`` raised ``AttributeError`` live.
    """

    def __init__(self):
        self.sectionAnalyses = FakeSectionAnalyses()


class FakeExportOptions:
    """One export's options: the entity, the path, and the flags set on it.

    ``meshRefinement`` exists on STL options only - Fusion's STEP options have no
    such property and SWIG raises ``AttributeError`` when one is assigned.  The
    write is refused here for the same reason, so "set the refinement for both
    kinds" fails with the error Fusion gives rather than a value mismatch.
    """

    # Declared for the type checker: the ``__setattr__`` below writes through
    # ``object.__setattr__``, which pyright cannot see as initialisation.
    kind: str
    entity: object
    path: str
    meshRefinement: object | None

    def __init__(self, kind: str, entity, path: str):
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "entity", entity)
        object.__setattr__(self, "path", path)
        object.__setattr__(self, "meshRefinement", None)

    def __setattr__(self, name, value):
        if name == "meshRefinement" and self.kind != "stl":
            raise AttributeError(f"'{self.kind}' export options have no meshRefinement")
        object.__setattr__(self, name, value)


class FakeExportManager:
    """``design.exportManager``.

    The two creation methods keep Fusion's own argument order, which is the whole
    reason the STL and STEP call sites could not simply be merged by name:
    ``createSTLExportOptions(entity, path)`` against
    ``createSTEPExportOptions(path, entity)``.  A fake that took them in one order
    would let a wrong call pass.
    """

    def __init__(self, fail: bool = False):
        self.executed: list[FakeExportOptions] = []
        #: ``isVisible`` of every body in the exported occurrence, sampled inside
        #: ``execute``.  Asserting after the handler returns can only see the state
        #: after the ``finally`` restored it, which is how a sibling sweep that
        #: never ran would still pass.
        self.visible_at_execute: list[bool] | None = None
        self.fail = fail

    # The ``isinstance(path, str)`` guards below exist for one mistake: calling a
    # factory with the arguments swapped.  The tests also assert on ``entity`` and
    # ``path`` directly, so the guard is belt-and-braces - and it is the only way
    # the fake fails with Fusion's own TypeError rather than a shape mismatch.
    def createSTLExportOptions(self, entity, path: str) -> FakeExportOptions:
        if not isinstance(path, str):
            raise TypeError(
                "Wrong number or type of arguments for overloaded function "
                "'ExportManager_createSTLExportOptions'"
            )
        return FakeExportOptions("stl", entity, path)

    def createSTEPExportOptions(self, path: str, entity) -> FakeExportOptions:
        if not isinstance(path, str):
            raise TypeError(
                "Wrong number or type of arguments for overloaded function "
                "'ExportManager_createSTEPExportOptions'"
            )
        # The binding: "Valid geometry for this is currently a Component object."
        # Measured on 2706.1.17, a BRepBody answers this - Fusion's own spelling.
        if isinstance(entity, FakeBody):
            raise RuntimeError("3 : invlid argument geometry")
        return FakeExportOptions("step", entity, path)

    def createFusionArchiveExportOptions(self, path: str) -> FakeExportOptions:
        return FakeExportOptions("f3d", None, path)

    def execute(self, options: FakeExportOptions) -> None:
        self.executed.append(options)
        # Cleared first: a second export must not read the previous sample.
        self.visible_at_execute = None
        bodies = getattr(options.entity, "bRepBodies", None)
        if bodies is not None:
            self.visible_at_execute = [
                bodies.item(i).isVisible for i in range(bodies.count)
            ]
        if self.fail:
            raise RuntimeError("3 : Some input argument is invalid.")


class FakeBendRadiusOverride:
    """``BendRadiusOverride``: an override object, not a settable property.

    ``SheetMetal/BendRadiusOverride.h`` ships ``setOverride(bendRadius)`` and
    returns whether it activated; the feature inputs expose it as a *getter*
    only, so ``inp.bendRadiusOverride = ValueInput`` raises in Fusion (measured on
    2706: ``property '_get_bendRadiusOverride' ... has no setter``).  Assigning to
    :attr:`value` here would silently succeed, so the class carries no setter -
    the only way in is :meth:`setOverride`, as in the binding.
    """

    def __init__(self):
        #: The ``ValueInput`` handed to ``setOverride``, or ``None``.
        self.value = None
        self.overrides: list = []

    def setOverride(self, bend_radius) -> bool:
        if bend_radius is None:
            return False
        self.value = bend_radius
        self.overrides.append(bend_radius)
        return True


class FakeEdgeFlangeInput:
    """``EdgeFlangeInput``: the members ``create_flange`` writes.

    ``SheetMetal/EdgeFlangeInput.h`` ships ``distance`` (via
    ``setDistanceExtent``), ``angle``, ``bendRadiusOverride``,
    ``bendReliefOverride``, ``extentType``, ``isFlipped`` and the corner-relief
    overrides.  There is **no** ``height`` and no settable ``bendRadius``, which
    is what the old handler wrote.
    """

    def __init__(self, edges, distance):
        self.edges = list(edges)
        self.distance = distance
        self.angle = None
        self.bendRadiusOverride = FakeBendRadiusOverride()
        self.isFlipped = False


class FakeSheetMetalRule:
    """``SheetMetalRule``: the name the handlers report, and nothing more.

    ``Component.activeSheetMetalRule`` returns one of these;
    ``create_base_flange`` reads its ``name``.  ``FakeFlangeFeatures.add`` assigns
    one of these when a base flange creates the design's first rule, as Fusion
    does; a test may preset ``root.activeSheetMetalRule`` to model a rule that
    already exists.
    """

    def __init__(self, name: str = "Steel"):
        self.name = name


class FakeBaseFlangeInput:
    """``BaseFlangeInput``: the closed profiles a base flange is built from.

    ``SheetMetal/FlangeFeatures.h`` ships ``createBaseFlangeInput(profiles)``,
    whose profiles are a ``std::vector<Ptr<Profile>>``.  The fake keeps the list
    the handler passed and the two settable members the SDK declares, so a test
    reads exactly which profile the feature was handed.
    """

    def __init__(self, profiles: list["_SketchProfile"]):
        self.profiles = list(profiles)
        self.orientation = None
        self.operation = None


class FakeFlangeFeatures:
    """``root.features.flangeFeatures``: the three flange builders, no ``createInput``.

    ``SheetMetal/FlangeFeatures.h`` ships ``createBaseFlangeInput(profiles)``,
    ``createContourFlangeInput(profiles, distance)`` and
    ``createEdgeFlangeInput(edges, distance)``.  A ``createInput`` method here
    would let the handler's old call pass, so it is deliberately absent: the
    handler that used it raised ``AttributeError`` on 2706.1.17 and any
    regression fails the same way.
    """

    def __init__(self, design=None):
        self._design = design
        self.edge_inputs: list[FakeEdgeFlangeInput] = []
        self.base_inputs: list[FakeBaseFlangeInput] = []
        self.created: list[FakeFeature] = []

    def createBaseFlangeInput(
        self, profiles: "list[_SketchProfile]"
    ) -> FakeBaseFlangeInput:
        """``createBaseFlangeInput(profiles: list[Profile])``: a *list* of profiles.

        A single profile where the vector belongs is a ``TypeError``, as the
        binding's ``std::vector<Ptr<Profile>> const &`` is.
        """
        if not isinstance(profiles, list):
            raise TypeError(
                "in method 'FlangeFeatures_createBaseFlangeInput', argument 2 of "
                "type 'std::vector<Ptr<Profile>> const &'"
            )
        if not all(isinstance(profile, _SketchProfile) for profile in profiles):
            raise TypeError(
                "in method 'FlangeFeatures_createBaseFlangeInput', argument 2 of "
                "type 'std::vector<Ptr<Profile>> const &'"
            )
        made = FakeBaseFlangeInput(profiles)
        self.base_inputs.append(made)
        return made

    def createEdgeFlangeInput(
        self, edges: "list", distance: "FakeValueInput"
    ) -> FakeEdgeFlangeInput:
        """``createEdgeFlangeInput(edges: list[BRepEdge], distance: ValueInput)``.

        A ``BRepEdge`` or a ``Profiles`` collection where the list belongs is a
        ``TypeError``, as the binding's ``std::vector<Ptr<BRepEdge>>`` is.
        """
        if not isinstance(edges, list):
            raise TypeError(
                "in method 'FlangeFeatures_createEdgeFlangeInput', argument 2 of "
                "type 'std::vector<Ptr<BRepEdge>> const &'"
            )
        if not isinstance(distance, FakeValueInput):
            raise TypeError(
                "in method 'FlangeFeatures_createEdgeFlangeInput', argument 3 of "
                "type 'Ptr<ValueInput> const &'"
            )
        made = FakeEdgeFlangeInput(edges, distance)
        self.edge_inputs.append(made)
        return made

    def add(self, inp: FakeEdgeFlangeInput | FakeBaseFlangeInput) -> FakeFeature:
        if isinstance(inp, FakeBaseFlangeInput):
            feature = FakeFeature(
                f"BaseFlange{len(self.created) + 1}",
                bodies=[FakeBody("Body1", is_sheet_metal=True)],
            )
            self.created.append(feature)
            root = None if self._design is None else self._design.rootComponent
            if root is not None and getattr(root, "activeSheetMetalRule", None) is None:
                root.activeSheetMetalRule = FakeSheetMetalRule("Steel")
            return feature
        if not isinstance(inp, FakeEdgeFlangeInput):
            raise TypeError(
                "flangeFeatures.add takes the input createBaseFlangeInput or "
                "createEdgeFlangeInput made"
            )
        feature = FakeFeature(f"EdgeFlange{len(self.created) + 1}")
        self.created.append(feature)
        return feature


class FakeFoldBendLineDefinition:
    """One bend line on a fold: what ``FoldBendLineDefinitions.add`` returns."""

    def __init__(self, bend_line, bend_angle, line_position, allow_bend_relief):
        self.bendLine = bend_line
        self.bendAngle = bend_angle
        self.linePosition = line_position
        self.allowBendRelief = allow_bend_relief


class FakeFoldBendLineDefinitions:
    """``FoldFeatureInput.bendLines``: Fusion's four-argument ``add``.

    ``SheetMetal/FoldBendLineDefinitions.h`` ships ``add(bendLine: SketchLine,
    bendAngle: ValueInput, linePosition: FoldBendLinePositionTypes,
    allowBendRelief: bool)``.  A missing argument is a ``TypeError`` here as it
    is in the binding.
    """

    def __init__(self):
        self.added: list[FakeFoldBendLineDefinition] = []

    def add(
        self, bend_line, bend_angle, line_position, allow_bend_relief
    ) -> FakeFoldBendLineDefinition:
        definition = FakeFoldBendLineDefinition(
            bend_line, bend_angle, line_position, allow_bend_relief
        )
        self.added.append(definition)
        return definition


class FakeFoldFeatureInput:
    """``FoldFeatureInput``: the stationary face, the bend lines, the overrides."""

    def __init__(self, stationary_face):
        self.stationaryFace = stationary_face
        self.bendLines = FakeFoldBendLineDefinitions()
        self.bendRadiusOverride = FakeBendRadiusOverride()
        self.isUseCornerRelief = True


class FakeFoldFeatures:
    """``root.features.foldFeatures``: ``createInput(stationaryFace)`` - one argument.

    ``SheetMetal/FoldFeatures.h:64`` ships ``createInput(stationaryFace:
    BRepFace)``; the bend lines go on the input afterwards.  A two-argument call
    is a ``TypeError``, which is what keeps ``create_bend`` from going back to a
    ``bendFeatures`` collection that does not exist.
    """

    def __init__(self):
        self.inputs: list[FakeFoldFeatureInput] = []
        self.created: list[FakeFeature] = []

    @property
    def last_input(self) -> FakeFoldFeatureInput | None:
        return self.inputs[-1] if self.inputs else None

    def createInput(self, stationary_face) -> FakeFoldFeatureInput:
        made = FakeFoldFeatureInput(stationary_face)
        self.inputs.append(made)
        return made

    def add(self, inp: FakeFoldFeatureInput) -> FakeFeature:
        if not isinstance(inp, FakeFoldFeatureInput):
            raise TypeError("foldFeatures.add takes the input createInput made")
        feature = FakeFeature(f"Fold{len(self.created) + 1}")
        self.created.append(feature)
        return feature


class FakeBRepCell:
    """``BRepCell``: a transient body plus the selection flag a trim reads.

    ``Features/BRepCell.h``: ``isSelected`` is settable, and for a **trim** a
    selected cell is *removed* - the opposite of a boundary fill.

    ``sourceTools`` carries the tool and the body the cell belongs to, measured on
    2707.1.23: a trim's cell lists exactly ``[the trim tool, the body it came from]``.
    The owning body is what ``trim_surface`` resolves its target against - Fusion's
    ``cellBody`` is transient and its ``name`` reads ``""`` (measured), so it cannot
    name one.  The fixture body is kept here so a test can tell cells apart; one is
    never named after the target, so a handler that resolved ownership by
    ``cellBody.name`` fails these tests rather than passing them.
    """

    def __init__(self, cell_body, owner=None):
        self.cellBody = cell_body
        self.isSelected = False
        self.sourceTools = [owner] if owner is not None else []


class FakeBRepCells:
    """``BRepCells``: ``count`` and ``item(i)`` over the cells Fusion computed.

    The same ``FakeBRepCell`` objects serve every input ``createInput`` makes - the
    fixture's list is shared - so a selection a test reads is the latest call's, and the
    tool prepend is guarded against a second pass.

    ``count`` reports the **stale** 1 after ``add`` has invalidated the collection,
    which is what an input's ``bRepCells`` answered on 2707.1.23 for both a 2-cell
    and a 4-cell trim.  A reply that reads the count after the add therefore prints
    1, and ``cells`` (the pre-add list) is what a test asserts against.
    """

    def __init__(self, cells=(), tool=None):
        self.cells = [
            cell if isinstance(cell, FakeBRepCell) else FakeBRepCell(cell)
            for cell in cells
        ]
        # The tool leads every cell's ``sourceTools`` (measured on 2707.1.23), and a
        # body used as the tool is a ``BRepBody`` too - so a fixture that leaves the
        # tool out hides the one case where the tool can be mistaken for the target.
        if tool is not None and getattr(tool, "objectType", None):
            for cell in self.cells:
                if not any(source is tool for source in cell.sourceTools):
                    cell.sourceTools = [tool, *cell.sourceTools]
        self._added = False
        #: A tool that crosses no body raises here rather than answering 0: measured
        #: ``2 : InternalValidationError : this->executeStep(editingFeature_.target(),
        #: false)`` on 2707.1.23.  ``None`` until a test asks for that shape.
        self.count_error: str | None = None

    @property
    def count(self) -> int:
        if self.count_error is not None:
            raise RuntimeError(self.count_error)
        return 1 if self._added else len(self.cells)

    def mark_added(self) -> None:
        self._added = True

    def item(self, index: int) -> FakeBRepCell:
        return self.cells[index]


class FakeTrimFeatureInput:
    """``TrimFeatureInput``: the tool, the cells, and the transaction's cancel.

    ``createInput`` starts a trim transaction that ``add`` completes; the
    header says leaving it open leaves Fusion in a bad state and can crash it, so
    :meth:`cancel` is modelled and every test that expects a refusal asserts it
    was called.
    """

    def __init__(self, trim_tool, cells=()):
        self.trimTool = trim_tool
        self.bRepCells = FakeBRepCells(cells, tool=trim_tool)
        self.cancelled = False
        #: A cancel that raises, for the test that proves a failed cancel cannot
        #: replace the refusal it was tidying up after.  ``None`` by default.
        self.cancel_error: str | None = None

    def cancel(self) -> None:
        self.cancelled = True
        if self.cancel_error is not None:
            raise RuntimeError(self.cancel_error)


class FakeTrimFeatures:
    """``root.features.trimFeatures``: ``createInput(trimTool)`` - one argument.

    ``Features/TrimFeatures.h:63`` ships ``createInput(trimTool: Base)``; the
    handler passed ``(body, tool)``, which is a ``TypeError`` on every call.  The
    cells Fusion computes come from ``cell_bodies``, which a test supplies: how a
    surface splits is geometry this fake does not carry.
    """

    def __init__(self, cell_bodies=(), count_error=None, cancel_error=None):
        self._cell_bodies = list(cell_bodies)
        self.count_error = count_error
        #: Copied onto each input ``createInput`` makes; see ``FakeTrimFeatureInput``.
        self.cancel_error = cancel_error
        self.inputs: list[FakeTrimFeatureInput] = []
        self.created: list[FakeFeature] = []

    @property
    def cell_bodies(self) -> list:
        """The cells ``createInput`` computes, as ``FakeBRepCell`` objects.

        A test sets this before calling: how a surface splits is geometry the
        fake does not carry, so the cells are the fixture's claim about the
        geometry, not the fake's.
        """
        return self._cell_bodies

    @cell_bodies.setter
    def cell_bodies(self, bodies) -> None:
        self._cell_bodies = list(bodies)

    @property
    def last_input(self) -> "FakeTrimFeatureInput | None":
        return self.inputs[-1] if self.inputs else None

    def createInput(self, trim_tool) -> FakeTrimFeatureInput:
        made = FakeTrimFeatureInput(trim_tool, self._cell_bodies)
        made.bRepCells.count_error = self.count_error
        made.cancel_error = self.cancel_error
        self.inputs.append(made)
        return made

    def add(self, inp: FakeTrimFeatureInput) -> FakeFeature:
        if not isinstance(inp, FakeTrimFeatureInput):
            raise TypeError("trimFeatures.add takes the input createInput made")
        if not any(cell.isSelected for cell in inp.bRepCells.cells):
            # Fusion's own sentence, measured on 2707.1.23; the handler now refuses
            # this shape before the add, so nothing reaches this guard today.
            raise RuntimeError("3 : No cells are selected.")
        feature = FakeFeature(f"Trim{len(self.created) + 1}")
        self.created.append(feature)
        # The add invalidates the input's cell collection (measured on 2707.1.23).
        inp.bRepCells.mark_added()
        return feature
