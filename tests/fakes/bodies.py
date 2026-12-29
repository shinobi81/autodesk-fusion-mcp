"""Fake bodies, faces and bounding boxes.

``draft_faces`` selects faces by normal and ``delete_all`` deletes bodies, so a
body has to be more than a name: it carries faces with evaluators and boxes,
and its ``deleteMe()`` really removes it from the root's collection.
"""

from __future__ import annotations

import itertools
import math

from .collection import FakeCollection, FakeDeletable
from .runtime import (
    FakeCylinderGeometry,
    FakeJointGeometry,
    FakePlane,
    FakePoint3D,
    FakeVector3D,
)


class FakeBoundingBox:
    def __init__(
        self,
        min_point: tuple[float, float, float] = (0.0, 0.0, 0.0),
        max_point: tuple[float, float, float] = (1.0, 1.0, 1.0),
    ):
        self.minPoint = FakePoint3D(*min_point)
        self.maxPoint = FakePoint3D(*max_point)


class FakeOrientedBoundingBox3D:
    """``adsk.core.OrientedBoundingBox3D``: a centre, two directions, three sizes.

    Read from the shipped stub (``adsk/core.py``, ``OrientedBoundingBox3D.create``):
    ``centerPoint`` is the box's **centre**, the length and width directions carry
    only a direction ("the magnitude of the vector is ignored"), the width
    direction "must be perpendicular to the length direction", and the height runs
    along length x width by the right-hand rule.

    The perpendicularity and the size checks are the fake's **own** stricter
    rules, not quoted refusals: the stub says the width direction "must be
    perpendicular to the length direction" and gives no error, and says nothing at
    all about a zero or negative size.  Being stricter than Fusion is safe here -
    it can only fail a call Fusion would reject or mishandle - but neither is
    evidence of what Fusion does.
    """

    def __init__(
        self,
        center_point: FakePoint3D,
        length_direction: FakePoint3D,
        width_direction: FakePoint3D,
        length: float,
        width: float,
        height: float,
    ):
        self.centerPoint = center_point
        self.lengthDirection = FakeVector3D(*_as_unit(length_direction, "length"))
        self.widthDirection = FakeVector3D(*_as_unit(width_direction, "width"))
        if abs(_dot(self.lengthDirection, self.widthDirection)) > 1e-9:
            raise ValueError("widthDirection must be perpendicular to lengthDirection")
        self.heightDirection = FakeVector3D(
            *_cross(self.lengthDirection, self.widthDirection)
        )
        for name, value in (
            ("length", length),
            ("width", width),
            ("height", height),
        ):
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be a positive finite size: {value!r}")
        self.length = float(length)
        self.width = float(width)
        self.height = float(height)

    @staticmethod
    def create(
        centerPoint: FakePoint3D,
        lengthDirection: FakePoint3D,
        widthDirection: FakePoint3D,
        length: float,
        width: float,
        height: float,
    ) -> "FakeOrientedBoundingBox3D":
        return FakeOrientedBoundingBox3D(
            centerPoint, lengthDirection, widthDirection, length, width, height
        )

    def world_half_extents(self) -> tuple[float, float, float]:
        """Half the box's size along each **world** axis, after orientation.

        An oriented box's axis-aligned box is the projection of its three edge
        vectors, which for a box built on the world axes is simply half its size
        on that axis.
        """
        directions = (
            self.lengthDirection,
            self.widthDirection,
            self.heightDirection,
        )
        halves = (self.length / 2, self.width / 2, self.height / 2)
        # Materialised so ``strict`` is checked once, and so each sum below reads
        # the same three (direction, half-extent) pairs.
        edges = tuple(zip(directions, halves, strict=True))
        return (
            sum(abs(d.coords()[0]) * h for d, h in edges),
            sum(abs(d.coords()[1]) * h for d, h in edges),
            sum(abs(d.coords()[2]) * h for d, h in edges),
        )


class FakeTemporaryBRepManager:
    """``adsk.fusion.TemporaryBRepManager``: ``get()`` and the four primitives.

    Each returns a transient, face-less body whose *box* is right, so a test reads
    where the solid actually landed rather than trusting the arguments it was
    asked for.  ``createBox`` computes real volume and area as well; the other
    three leave ``FakeBody``'s placeholders (volume 1.0, area 6.0), which are *not*
    the solid's values - nothing reads them, and inventing real ones would be a
    measurement nobody took.  Face counts are not modelled for any of them.
    """

    @staticmethod
    def get() -> "FakeTemporaryBRepManager":
        return FakeTemporaryBRepManager()

    def createBox(self, box: object) -> "FakeBody":
        if not isinstance(box, FakeOrientedBoundingBox3D):
            raise TypeError(
                f"createBox takes an OrientedBoundingBox3D, not {type(box).__name__}"
            )
        centre = box.centerPoint.coords()
        half = box.world_half_extents()
        body = FakeBody(
            "Box",
            faces=FakeCollection(),
            bounding_box=FakeBoundingBox(
                (centre[0] - half[0], centre[1] - half[1], centre[2] - half[2]),
                (centre[0] + half[0], centre[1] + half[1], centre[2] + half[2]),
            ),
        )
        length, width, height = box.length, box.width, box.height
        body.volume = length * width * height
        body.area = 2 * (length * width + length * height + width * height)
        return body

    def createCylinderOrCone(self, point_one, radius_one, point_two, radius_two):
        """A cone frustum between two points: box = the span, grown by the radius.

        Fusion's own signature and argument order.  The orientation is not
        modelled - only the extent - because the handler passes the body straight
        to ``BRepBodies.add`` and nothing reads its geometry.
        """
        (x1, y1, z1) = point_one.coords()
        (x2, y2, z2) = point_two.coords()
        radius = max(radius_one, radius_two)
        return FakeBody(
            "Cylinder",
            faces=FakeCollection(),
            bounding_box=FakeBoundingBox(
                (min(x1, x2) - radius, min(y1, y2) - radius, min(z1, z2)),
                (max(x1, x2) + radius, max(y1, y2) + radius, max(z1, z2)),
            ),
        )

    def createSphere(self, center, radius: float):
        (x, y, z) = center.coords()
        return FakeBody(
            "Sphere",
            faces=FakeCollection(),
            bounding_box=FakeBoundingBox(
                (x - radius, y - radius, z - radius),
                (x + radius, y + radius, z + radius),
            ),
        )

    def createTorus(self, center, axis, major_radius: float, minor_radius: float):
        (x, y, z) = center.coords()
        outer = major_radius + minor_radius
        return FakeBody(
            "Torus",
            faces=FakeCollection(),
            bounding_box=FakeBoundingBox(
                (x - outer, y - outer, z - minor_radius),
                (x + outer, y + outer, z + minor_radius),
            ),
        )


def _as_unit(vector: FakePoint3D, name: str) -> tuple[float, float, float]:
    """A direction vector, normalised - Fusion ignores the magnitude."""
    x, y, z = vector.coords()
    length = math.sqrt(x * x + y * y + z * z)
    if length == 0:
        raise ValueError(f"{name}Direction has no direction: {vector!r}")
    return (x / length, y / length, z / length)


def _dot(a: FakePoint3D, b: FakePoint3D) -> float:
    ax, ay, az = a.coords()
    bx, by, bz = b.coords()
    return ax * bx + ay * by + az * bz


def _cross(a: FakePoint3D, b: FakePoint3D) -> tuple[float, float, float]:
    ax, ay, az = a.coords()
    bx, by, bz = b.coords()
    return (ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx)


class FakeEvaluator:
    def __init__(self, normal: tuple[float, float, float]):
        self._normal = normal

    def getNormalAtPoint(self, point):
        """Fusion returns ``(result_flag, normal)``, not the point."""
        return True, FakeVector3D(*self._normal)


class FakeVertex:
    """A vertex: the handler reads ``.geometry`` off it."""

    def __init__(self, point: tuple[float, float, float]):
        self.geometry = FakePoint3D(*point)


class FakeEdgeEvaluator:
    """Enough of Fusion's evaluator to place a point anywhere along the edge."""

    def __init__(self, edge: FakeEdge):
        self._edge = edge

    #: Fusion's edge parameters are the edge's own, not 0..1 — measured on a
    #: straight edge in Fusion 2706, which reported exactly this range.
    ranges = (-1.0, 0.0)

    #: Fusion's first answer is a flag: False means "could not measure".
    found = True

    def getParameterExtents(self):
        """``(found, low, high)`` — Fusion's three-part answer."""
        return self.found, self.ranges[0], self.ranges[1]

    def getPointAtParameter(self, parameter):
        """``(found, point)`` for a parameter inside the edge's own range.

        Fusion refuses a parameter outside that range with ``3 : invalid
        argument parameter``, and returns a two-part answer rather than a point;
        the fake does both, so a handler that samples 0..1 or unpacks wrongly
        fails here.  It did not, once: a live run found this, not the suite.
        """
        low, high = self.ranges
        if not low - 1e-9 <= parameter <= high + 1e-9:
            raise RuntimeError("3 : invalid argument parameter")
        t = 0.0 if high == low else (parameter - low) / (high - low)
        start = self._edge.startVertex.geometry
        end = self._edge.endVertex.geometry
        return True, FakePoint3D(
            start.x + (end.x - start.x) * t,
            start.y + (end.y - start.y) * t,
            start.z + (end.z - start.z) * t,
        )


class FakeEdge:
    """A straight edge with the attributes ``_select_edges`` reads.

    ``pointOnEdge`` is Fusion's point at the *parameter* midpoint, so it differs
    from the average of the vertices on a curved edge, and a closed edge's two
    vertices coincide so its midpoint *is* its seam point (measured in Fusion
    2706). ``boundingBox`` is Fusion's box for the edge itself, which is how the
    planes the top/bottom selectors use are measured; on a straight edge it is
    just the two endpoint extremes.
    """

    def __init__(
        self,
        start: tuple[float, float, float],
        end: tuple[float, float, float],
        curve_type: str = "Line3D",
        index: int = 0,
        bounding_box: FakeBoundingBox | None = None,
    ):
        self.startVertex = FakeVertex(start)
        self.endVertex = FakeVertex(end)
        self.index = index
        self.evaluator = FakeEdgeEvaluator(self)
        self.geometry = type(curve_type, (), {"__module__": "adsk.core"})()
        self._bounding_box = bounding_box
        #: Fusion's own flag. A degenerate edge has no geometry at all — a cone's
        #: apex produces them (measured on 2706) — and no fillet can round one.
        self.isDegenerate = False
        middle = sum(self.evaluator.ranges) / 2
        self.pointOnEdge = self.evaluator.getPointAtParameter(middle)[1]

    @property
    def boundingBox(self) -> FakeBoundingBox:
        """The edge's own box — not the body's, which is what went wrong.

        A closed or curved edge must be given a box of its own. Measured live on
        Fusion 2706, a ``Circle3D``'s two vertices are the *same point* and its
        box spans the whole circle, so deriving a box from the vertices would
        hide exactly the case that made the old end-to-end ``vertical`` test call
        every circle vertical. Deriving one silently for a curve would let a test
        pass on a lie, so it raises instead.
        """
        if self._bounding_box is not None:
            return self._bounding_box
        if type(self.geometry).__name__ != "Line3D":
            raise RuntimeError(
                f"FakeEdge of type {type(self.geometry).__name__} needs an explicit "
                "bounding_box: an endpoint box is only true for a straight edge."
            )
        start = self.startVertex.geometry
        end = self.endVertex.geometry
        return FakeBoundingBox(
            (min(start.x, end.x), min(start.y, end.y), min(start.z, end.z)),
            (max(start.x, end.x), max(start.y, end.y), max(start.z, end.z)),
        )

    @property
    def length(self) -> float:
        start = self.startVertex.geometry
        end = self.endVertex.geometry
        return (
            (end.x - start.x) ** 2 + (end.y - start.y) ** 2 + (end.z - start.z) ** 2
        ) ** 0.5

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"FakeEdge({self.startVertex.geometry} -> {self.endVertex.geometry})"


class FakeEdges(FakeCollection):
    """``body.edges``: indexed, iterable, and countable like Fusion's."""


class FakeFace:
    """A face: a normal, a surface, a bounding box, a point on it, joint geometry.

    ``geometry`` is the face's underlying *surface* as Fusion reports it, so
    ``adsk.core.Plane.cast(face.geometry)`` is the same test the handler makes:
    a Plate's top face is a plane, a bore wall is not.  ``pointOnFace`` is *some*
    point on the face - Fusion does not promise the centroid - and the fake uses
    the box centre, which is on the face.  It has to be: it also fixes the face's
    own plane, and a point off the face would put that plane where it never is.

    ``joint_geometry_for`` is what ``JointGeometry.createByCylinderOrConeFace``
    asks the face for.  The defaults are the live measurement for a cylinder
    whose bore is world Z with ``quadrant="middle"``: origin on the SURFACE at
    radius 2, frame primary=-X, secondary=-Y, third=+Z.  That frame matters —
    under the measured mapping (joint X = secondary, Y = third, Z = primary) it
    makes joint X world -Y, so a handler that passed the caller's axis straight
    through is caught.  An identity frame would not: it would make the mapping
    and the old passthrough indistinguishable.
    """

    def __init__(
        self,
        normal: tuple[float, float, float] = (0.0, 0.0, 1.0),
        bounding_box: FakeBoundingBox | None = None,
        joint_frame: dict | None = None,
        area: float = 1.0,
        point_on_face: tuple[float, float, float] | None = None,
        planar: bool = True,
        radius: float | None = None,
        centroid: tuple[float, float, float] | None = None,
        is_param_reversed: bool = False,
    ):
        # ``radius`` makes a non-planar face a *measured* cylinder rather than a
        # shape-less one: ``create_thread`` reads its diameter to decide whether the
        # requested designation matches the body.
        self.boundingBox = bounding_box or FakeBoundingBox()
        box = self.boundingBox
        centre = (
            (box.minPoint.x + box.maxPoint.x) / 2,
            (box.minPoint.y + box.maxPoint.y) / 2,
            (box.minPoint.z + box.maxPoint.z) / 2,
        )
        self.pointOnFace = FakePoint3D(
            *(point_on_face if point_on_face is not None else centre)
        )
        self.evaluator = FakeEvaluator(normal)
        self.area = area
        #: ``BRepFace.isParamReversed``: measured on 2706, a box reports True for its
        #: bottom and all four sides, so ``geometry.normal`` is the *surface* normal and
        #: the face's outward one is its negation. ``list_faces`` applies that.
        self.isParamReversed = is_param_reversed
        #: ``BRepFace.centroid`` - the *area* centroid the stub lists, which is what
        #: ``list_faces`` reports.  Defaults to the bounding-box centre, which is the
        #: same point for the box-shaped fixtures here; a test that needs them apart
        #: passes its own.
        self.centroid = FakePoint3D(*(centroid if centroid is not None else centre))
        #: Fusion lets an appearance be assigned to one face; ``None`` is "none
        #: assigned", and nothing here inherits the body's.
        self.appearance = None
        self.geometry = (
            FakePlane(self.pointOnFace.coords(), normal)
            if planar
            else FakeCylinderGeometry(1.0 if radius is None else radius)
        )
        self.joint_frame = joint_frame or {
            "origin": (-2.0, 0.0, 5.0),
            "primary": (-1.0, 0.0, 0.0),
            "secondary": (0.0, -1.0, 0.0),
            "third": (0.0, 0.0, 1.0),
        }

    def joint_geometry_for(self, quadrant, key_point):
        """The ``JointGeometry`` Fusion builds for this face and these enums.

        Live, the quadrant picks the angle around the bore and the key point picks
        the height along it; every combination lands on the surface.  The mapping
        is not modelled here because the handler never reads it — it reads the
        frame — so this returns the frame the test asked for.
        """
        return FakeJointGeometry(**self.joint_frame)


class FakePhysicalProperties:
    """``Body.getPhysicalProperties(accuracy)``: Fusion's five answers.

    Fusion reports its **internal** units here - mass in kilograms, volume in cm^3,
    area in cm^2, density in kg/cm^3 (steel reads ``0.00785``), and ``centerOfMass``
    a point in centimetres - so the fake does too, and a handler that converted any
    of them to SI would be caught by the reply.  Measured on 2707.1.23: a 24 cm^3
    steel body answered ``0.1884`` here while ``get_physical_properties`` reported
    ``188.400`` g for the same body (#222).  This class said grams until then, and
    the fakes disagreed with the handler about the unit it multiplies by 1000.

    The numbers are the **fixture's**: Fusion derives them from the solid and its
    material, and nothing here models a solid's density.  The defaults are
    placeholders - 1.0 in whatever each field is measured in, 6.0 for the area of a
    unit cube, not a material - and they cannot tell mass from volume because both
    are 1, so a test that reads them
    passes its own.  The ``accuracy`` argument does not change them either: Fusion
    re-meshes per accuracy, while this fake records which one was asked for and
    answers the same object.
    """

    def __init__(
        self,
        mass: float = 1.0,
        volume: float = 1.0,
        area: float = 6.0,
        density: float = 1.0,
        center_of_mass: tuple[float, float, float] = (0.0, 0.0, 0.0),
    ):
        self.mass = mass
        self.volume = volume
        self.area = area
        self.density = density
        self.centerOfMass = FakePoint3D(*center_of_mass)


_BODY_TOKENS = itertools.count(1)
"""One identity per fake body, so two bodies never share an ``entityToken``."""


class FakeBody(FakeDeletable):
    """A body with the attributes the handlers read, and real deletion."""

    def __init__(
        self,
        name: str = "Body1",
        faces: FakeCollection | None = None,
        bounding_box: FakeBoundingBox | None = None,
        edges: FakeCollection | None = None,
        physical_properties: FakePhysicalProperties | None = None,
        is_sheet_metal: bool = False,
    ):
        super().__init__(name)
        self.volume = 1.0
        self.area = 6.0
        self.material = None
        self.isVisible = True
        #: ``None`` until something assigns one. Fusion gives a new body the
        #: design's default appearance, whose name no test reads.
        self.appearance = None
        #: ``getPhysicalProperties``' answer, spelled as Fusion's method reads it.
        #: The constructor argument is snake_case, like ``bounding_box``.
        self.physicalProperties = physical_properties or FakePhysicalProperties()
        #: Every accuracy ``getPhysicalProperties`` was asked for, in order - the
        #: one thing this fake models about that argument.
        self.accuracy_requests: list = []
        self.boundingBox = bounding_box or FakeBoundingBox()
        self.faces = faces if faces is not None else FakeCollection([FakeFace()])
        self.edges = edges if edges is not None else FakeEdges([])
        #: ``get_object_info`` reports a vertex count and nothing here builds a
        #: vertex, so the collection is empty rather than absent: a count of 0 is a
        #: real answer, an AttributeError is not.
        self.vertices = FakeCollection()
        #: Fusion's stable per-body id, distinct per body - a shared ``None`` would
        #: make every sibling look like the export target, and the sweep would hide
        #: nothing while the test read as green.
        self.entityToken = f"token-{next(_BODY_TOKENS)}"
        #: ``None`` when the body sits directly in the root component.
        self.assemblyContext: object | None = None
        #: ``BRepBody.parentComponent``: the component that owns the body.  A fixture
        #: body belongs to the root, which ``FakeRoot`` wires up; STEP is exported per
        #: component, so a ``None`` here would be an ``AttributeError`` at the call.
        self.parentComponent: object | None = None
        #: Fusion's own type string, which a trim cell's ``sourceTools`` is filtered
        #: by: the owning body among a cell's sources is the one this names.
        self.objectType = "adsk::fusion::BRepBody"
        #: ``BRepBody.isSolid``: both halves of a trim have to be surfaces.  Fusion
        #: answers a solid tool with ``!body->isSolid_raw()`` and fails a solid
        #: target's cell compute with ``InternalValidationError``; the handler refuses
        #: either before Fusion is asked.
        self.isSolid = False
        #: ``BRepBody.isSheetMetal``: a converted or base-flange body is sheet metal;
        #: a plain primitive is not until a sheet-metal feature makes it one.
        self.isSheetMetal = is_sheet_metal

    def getPhysicalProperties(self, accuracy) -> FakePhysicalProperties:
        """Fusion's one-argument call: the properties, and the accuracy asked for."""
        self.accuracy_requests.append(accuracy)
        return self.physicalProperties


def body_with_faces(name: str, normals: list[tuple[float, float, float]]) -> FakeBody:
    """A body whose faces have the given normals, for ``_select_faces``."""
    faces = FakeCollection([FakeFace(normal) for normal in normals])
    return FakeBody(name, faces=faces)


def body_with_edges(
    name: str,
    pairs: list[tuple[tuple[float, float, float], tuple[float, float, float]]],
    curve_type: str = "Line3D",
    bounding_box: FakeBoundingBox | None = None,
) -> FakeBody:
    """A body whose edges run between the given start/end pairs, in order.

    The body's box is derived from the edges unless one is passed: a body whose
    top is a curved surface spans past every one of its edges, and the top/bottom
    selectors must not read that span as "where the edges are".
    """
    edges = FakeEdges(
        [
            FakeEdge(start, end, curve_type=curve_type, index=index)
            for index, (start, end) in enumerate(pairs)
        ]
    )
    box = FakeBoundingBox()
    if pairs:
        xs = [c for pair in pairs for c in (pair[0][0], pair[1][0])]
        ys = [c for pair in pairs for c in (pair[0][1], pair[1][1])]
        zs = [c for pair in pairs for c in (pair[0][2], pair[1][2])]
        box = FakeBoundingBox((min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs)))
    return FakeBody(
        name,
        faces=FakeCollection([FakeFace()]),
        bounding_box=bounding_box or box,
        edges=edges,
    )
