"""What a mutation reports back: the deltas, and the name of what it created.

``_snapshot`` read ``app.activeProduct`` — the one thing ``_design()`` exists to
avoid, because in the Manufacture workspace that product is the **CAM** product
and ``hasattr(design, "rootComponent")`` is false.  The snapshot then returned
``None``, ``execute_command`` attached no deltas, and every mutation in that
workspace reported "body count and mass unchanged" to an agent that AGENTS.md
tells to read exactly those numbers.

``create_section_analysis`` had the mirror-image defect: it discarded the object
``analyses.add()`` returned and reported ``created: True`` with no name, so the
analysis it just made could not be referenced — unlike every other builder, which
reports ``feature_name``.

The three #222 tests pin the other measure: ``mass_g`` is the whole design's mass, so
a body held by a component is in it once, not once per occurrence above it - the old
snapshot added each occurrence's mass to a root total that already carried it, twice at
one level and three times nested.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.fakes.bodies import FakeBody, FakeBoundingBox, FakePhysicalProperties
from tests.fakes.design import FakeDesign
from tests.fakes.runtime import FakeMatrix3D

#: The two masses #222 measured on 2707.1.23, in Fusion's kilograms: a 6 cm^3 root
#: body and a 24 cm^3 body inside a component.  ``_snapshot`` reports grams.
ROOT_MASS_KG = 0.0471
COMPONENT_MASS_KG = 0.1884


def _component_body_design() -> FakeDesign:
    """A root body plus a heavier one held by a component placed once.

    The shape #222 measured: ``root.physicalProperties.mass`` answers both bodies
    (``0.2355`` kg) while ``root.bRepBodies`` holds only the root's own.
    """
    design = FakeDesign(
        bodies=[
            FakeBody("Root1", physical_properties=FakePhysicalProperties(ROOT_MASS_KG))
        ]
    )
    occurrence = design.rootComponent.occurrences.addNewComponent(FakeMatrix3D())
    occurrence.component.name = "Probe"
    occurrence.name = "Probe"
    occurrence.component.bRepBodies.add_existing(
        FakeBody("Block", physical_properties=FakePhysicalProperties(COMPONENT_MASS_KG))
    )
    return design


def _handler(handler_module, design, active_product=None):
    """A handler wired to the *real* ``_design``, so the lookup itself is under test."""
    handler = handler_module.CommandHandler.__new__(handler_module.CommandHandler)
    handler.app = SimpleNamespace(
        activeDocument=SimpleNamespace(
            products=SimpleNamespace(itemByProductType=lambda _type: design)
        ),
        activeProduct=active_product,
    )
    handler.ui = object()
    return handler


def test_the_snapshot_reads_the_design_product_even_in_the_manufacture_workspace(
    handler_module,
):
    design = FakeDesign(bodies=[FakeBody("Body1")])
    # The Manufacture workspace: activeProduct is the CAM product, no rootComponent.
    cam_product = SimpleNamespace(name="CAM")

    snapshot = _handler(handler_module, design, active_product=cam_product)._snapshot()

    assert snapshot is not None, "no deltas would be attached to any mutation here"
    assert snapshot["body_count"] == 1


def test_the_snapshot_still_returns_nothing_when_there_is_no_design(handler_module):
    """Best-effort stays best-effort: a missing design must not reach the mutation."""
    handler = _handler(handler_module, design=None, active_product=None)

    assert handler._snapshot() is None


def test_the_snapshot_counts_a_component_body_once(handler_module):
    """#222: the root's mass already covers its occurrences, so adding them doubles it.

    Measured on 2707.1.23 on a design whose root held ``Root1`` (47.100 g) and whose
    component held ``Block`` (188.400 g): the snapshot answered **423.900** g because
    ``root.physicalProperties.mass`` was added to each occurrence's mass, while the
    design itself weighs 235.500 g (``get_physical_properties`` on each body).
    """
    snapshot = _handler(handler_module, _component_body_design())._snapshot()

    assert snapshot["body_count"] == 2
    assert snapshot["mass_g"] == pytest.approx(235.5)


def test_the_snapshot_reads_the_box_and_mass_from_a_plain_fake_root(handler_module):
    """``FakeRoot`` itself carries both measures, so no subclass has to supply them."""
    design = FakeDesign(
        bodies=[
            FakeBody(
                "Body1",
                bounding_box=FakeBoundingBox((1.0, 2.0, 3.0), (4.0, 6.0, 8.0)),
                physical_properties=FakePhysicalProperties(0.25),
            )
        ]
    )

    snapshot = _handler(handler_module, design)._snapshot()

    assert snapshot["bbox"] == {
        "min": [1.0, 2.0, 3.0],
        "max": [4.0, 6.0, 8.0],
    }
    assert snapshot["mass_g"] == pytest.approx(250.0)


def test_the_root_box_unions_occurrence_and_nested_occurrence_bodies(handler_module):
    """A component's box reaches its own bodies and every occurrence below it."""
    design = FakeDesign(
        features=0,
        bodies=[
            FakeBody(
                "Root1",
                bounding_box=FakeBoundingBox((1.0, 2.0, 3.0), (4.0, 6.0, 8.0)),
            )
        ],
    )
    occurrence = design.rootComponent.occurrences.addNewComponent(FakeMatrix3D())
    occurrence.component.name = "Probe"
    occurrence.name = "Probe"
    occurrence.component.bRepBodies.add_existing(
        FakeBody(
            "Mid",
            bounding_box=FakeBoundingBox((10.0, -1.0, 0.0), (12.0, 1.0, 1.0)),
        )
    )
    nested = occurrence.component.occurrences.addNewComponent(FakeMatrix3D())
    nested.component.name = "Sub"
    nested.name = "Sub"
    nested.component.bRepBodies.add_existing(
        FakeBody(
            "Deep",
            bounding_box=FakeBoundingBox((-3.0, 0.0, 4.0), (0.0, 2.0, 5.0)),
        )
    )

    snapshot = _handler(handler_module, design)._snapshot()

    assert snapshot["body_count"] == 3
    assert snapshot["bbox"] == {
        "min": [-3.0, -1.0, 0.0],
        "max": [12.0, 6.0, 8.0],
    }


def test_the_snapshot_reads_an_occurrence_only_design(handler_module):
    """The root's box and mass cover an occurrence body even with no root bodies."""
    design = FakeDesign(features=0, bodies=[])
    occurrence = design.rootComponent.occurrences.addNewComponent(FakeMatrix3D())
    occurrence.component.name = "Probe"
    occurrence.name = "Probe"
    occurrence.component.bRepBodies.add_existing(
        FakeBody(
            "Block",
            bounding_box=FakeBoundingBox((2.0, 3.0, 4.0), (6.0, 8.0, 10.0)),
            physical_properties=FakePhysicalProperties(0.5),
        )
    )

    snapshot = _handler(handler_module, design)._snapshot()

    assert snapshot["body_count"] == 1
    assert snapshot["bbox"] == {
        "min": [2.0, 3.0, 4.0],
        "max": [6.0, 8.0, 10.0],
    }
    assert snapshot["mass_g"] == pytest.approx(500.0)


def test_an_empty_root_has_no_bounding_box():
    """No reachable body leaves the box absent, as ``_snapshot`` already guards."""
    assert FakeDesign(features=0).rootComponent.boundingBox is None


def test_a_body_added_inside_a_component_moves_the_mass_by_its_own_weight(
    handler_module,
):
    """The delta, not just the total: a component body adds its mass once.

    #222's probe, with a smaller body than the one that exposed it: there, creating a
    24 cm^3 body inside a component reported ``mass_g_delta: +376.800`` for a body
    weighing 188.400 g - twice its weight.  The fixture here adds 7.850 g, so the old
    walk answers +15.700 and a green test means it is gone.

    ``add`` rather than ``add_existing``: this one is the mutation.  The fake accepts it
    without a base feature because ``FakeComponent`` builds its ``bRepBodies`` with no
    design attached, which is the fake's limit, not a claim about Fusion.
    """
    design = _component_body_design()
    handler = _handler(handler_module, design)
    before = handler._snapshot()

    design.rootComponent.allOccurrences.item(0).component.bRepBodies.add(
        FakeBody("Block2", physical_properties=FakePhysicalProperties(0.00785))
    )
    deltas = handler._compute_deltas(before, handler._snapshot())

    assert deltas["body_count_delta"] == 1
    assert deltas["mass_g_delta"] == pytest.approx(7.85)


def test_a_nested_component_body_is_in_the_mass_and_the_count_once(handler_module):
    """Nested: ``allOccurrences`` is flat, so both measures reach the bottom.

    Measured on 2707.1.23 (#222): with ``Sub`` placed inside ``Probe``, a read of
    ``root.allOccurrences`` listed both occurrences, and creating a 7.850 g body in
    ``Sub`` moved the design by 7.850 (188.400 -> 196.250) with ``body_count`` 1 -> 2.
    The old walk added ``Probe:1``'s total *and* ``Sub``'s body to a root total that
    carried both - 447.450 g for this 243.350 g fixture - which is why the fakes list
    occurrences flatly too.
    """
    design = _component_body_design()
    parent = design.rootComponent.allOccurrences.item(0)
    nested = parent.component.occurrences.addNewComponent(FakeMatrix3D())
    nested.component.name = "Sub"
    nested.name = "Sub"
    nested.component.bRepBodies.add_existing(
        FakeBody("Deep", physical_properties=FakePhysicalProperties(0.00785))
    )

    occurrences = design.rootComponent.allOccurrences
    assert [occurrences.item(i).name for i in range(occurrences.count)] == [
        "Probe",
        "Sub",
    ]

    snapshot = _handler(handler_module, design)._snapshot()

    assert snapshot["body_count"] == 3
    assert snapshot["mass_g"] == pytest.approx(243.35)


def test_a_section_analysis_reports_the_name_it_created(bound_handler):
    """The analysis is built where Fusion builds it: on the **design**.

    Measured on 2706.1.17: a Component has no ``analyses`` at all - the live call
    raised ``'Component' object has no attribute 'analyses'`` - and the collection's
    builder takes the plane and the offset together, ``createInput(cutPlaneEntity,
    distance)``, with no ``plane`` property to assign afterwards.
    """
    design = FakeDesign(bodies=[FakeBody("Body1")])
    handler = bound_handler(design)

    out = handler.create_section_analysis(plane="xz", offset=2.0)

    created = design.analyses.sectionAnalyses.added[0]
    assert out["analysis_name"] == created.name
    analysis_input = created.input
    assert analysis_input is not None, "the analysis was added with no input"
    assert analysis_input.cutPlaneEntity is design.rootComponent.xZConstructionPlane
    assert analysis_input.distance == 2.0
    assert not hasattr(design.rootComponent, "analyses"), "a Component has none live"
