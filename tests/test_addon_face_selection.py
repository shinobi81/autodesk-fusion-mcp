"""Which faces `shell` / `draft_faces` / `offset_faces` are told to open.

`_select_faces` and `shell` both took their threshold from the body's bounding
box, so a face matched whenever it *reached* the top - and on a plain box every
side wall reaches it. Measured live on Fusion 2706: `shell(face_selection="top")`
on a 10 x 10 x 2 box removed **five** faces, the top and all four walls.

"Top" now means the faces lying in the top plane, the rule the edge selectors got
in #46, and `shell` shares it instead of duplicating the threshold.

The fake carries a `shellFeatures` collection for this; `shell` had no test at all
before (no fake could build one).
"""

from __future__ import annotations

import pytest

from addon.server import hints as addon_hints
from addon.server import rules
from autodesk_fusion_mcp.hints import classify
from autodesk_fusion_mcp.mock import mock_command
from tests.fakes.bodies import FakeBody, FakeBoundingBox, FakeFace
from tests.fakes.collection import FakeCollection
from tests.fakes.design import FakeDesign


def face(z0: float, z1: float, normal=(0.0, 0.0, 1.0)) -> FakeFace:
    """A face spanning *z0*..*z1* — a box face, or a curved one if the span is wide."""
    return FakeFace(
        normal=normal,
        bounding_box=FakeBoundingBox((-1.0, -1.0, z0), (1.0, 1.0, z1)),
    )


def box_faces() -> list[FakeFace]:
    """A 2 cm plate: one top face, one bottom, four walls that reach both."""
    wall_normal = (1.0, 0.0, 0.0)
    return [
        face(2.0, 2.0),  # 0 top
        face(0.0, 0.0),  # 1 bottom
        face(0.0, 2.0, wall_normal),  # 2 wall
        face(0.0, 2.0, wall_normal),  # 3 wall
        face(0.0, 2.0, wall_normal),  # 4 wall
        face(0.0, 2.0, wall_normal),  # 5 wall
    ]


def _removed_faces(design: FakeDesign) -> list:
    """The faces the last shell was told to open, narrowed for the type checker.

    Fusion carries them in the ``inputEntities`` collection handed to
    ``createInput``; there is no ``facesToRemove`` property to read.
    """
    inp = design.rootComponent.features.shellFeatures.last_input
    assert inp is not None, "no shell input was created"
    return [item for item in inp.inputEntities if isinstance(item, FakeFace)]


def _design(faces: list[FakeFace]) -> FakeDesign:
    body = FakeBody("Plate", faces=FakeCollection(faces))
    return FakeDesign(bodies=[body])


def test_the_fake_refuses_a_face_and_the_body_that_owns_it(bound_handler):
    """Pins the fake, not the handler: Fusion's ownership rule, modelled here.

    Fusion fails "if any faces are input, and the owning bodies of the faces are
    also input".  Without this the fake would accept the old shape's collection
    and a reader could believe both were honoured.  The regression itself is
    caught by `test_shell_hands_fusion_the_faces_and_never_the_body` below, which
    reads `inputEntities`; this test only keeps the fake honest.
    """
    design = _design(box_faces())
    body = design.rootComponent.bRepBodies.item(0)

    with pytest.raises(TypeError) as raised:
        design.rootComponent.features.shellFeatures.createInput(
            [body, body.faces.item(0)]
        )

    assert "face(s)" in str(raised.value)


def test_the_fake_allows_a_body_with_another_bodys_face(bound_handler):
    """Ownership, not mere presence: Fusion accepts this call, so the fake must."""
    design = _design(box_faces())
    other = FakeBody("Other", faces=FakeCollection(box_faces()))
    design.rootComponent.bRepBodies.add_existing(other)
    body = design.rootComponent.bRepBodies.item(0)

    inp = design.rootComponent.features.shellFeatures.createInput(
        [body, other.faces.item(0)]
    )

    assert list(inp.inputEntities) == [body, other.faces.item(0)]


def test_shell_hands_fusion_the_faces_and_never_the_body(bound_handler):
    """The measured defect: Fusion was given a body and no faces at all.

    `ShellFeatureInput` has no `facesToRemove` property.  Assigning one attaches
    an attribute to the SWIG wrapper, which reads back as if it were stored and
    is invisible to Fusion - so the shell closed the cavity and reported
    `faces_removed: 1`.  Live reading of the same input: `inputEntities` is the
    only place the faces can travel, and Fusion refuses a face in the same call
    as the body that owns it.  Asking for a body now fails here.
    """
    design = _design(box_faces())
    handler = bound_handler(design)

    handler.shell(thickness=0.2, body_name="Plate", face_selection="top")

    inp = design.rootComponent.features.shellFeatures.last_input
    assert inp is not None
    body = design.rootComponent.bRepBodies.item(0)
    assert list(inp.inputEntities) == [body.faces.item(0)], (
        "the faces to remove travel in inputEntities, and only the chosen one"
    )
    assert not any(isinstance(item, FakeBody) for item in inp.inputEntities), (
        "Fusion refuses a face whose own body is in the same collection"
    )
    assert inp.isTangentChain is False, (
        "the selector already chose the faces; tangent propagation would open more"
    )


def test_shell_top_opens_one_face_on_a_box(bound_handler):
    """The measured defect: five faces removed where one is meant."""
    design = _design(box_faces())
    handler = bound_handler(design)

    result = handler.shell(thickness=0.2, body_name="Plate", face_selection="top")

    assert result["faces_removed"] == 1
    removed = _removed_faces(design)
    assert removed == [design.rootComponent.bRepBodies.item(0).faces.item(0)], (
        "the top face is the only one in the top plane"
    )


def test_shell_bottom_opens_the_bottom_face_only(bound_handler):
    design = _design(box_faces())
    handler = bound_handler(design)

    result = handler.shell(thickness=0.2, body_name="Plate", face_selection="bottom")

    assert result["faces_removed"] == 1
    assert _removed_faces(design) == [
        design.rootComponent.bRepBodies.item(0).faces.item(1)
    ]


def test_select_faces_top_returns_only_the_flat_top(bound_handler):
    """Identity, not index: the fake's faces carry no index of their own."""
    faces = box_faces()
    handler = bound_handler(_design(faces))
    body = handler._root().bRepBodies.item(0)

    assert list(handler._select_faces(body, "top")) == [faces[0]]


def test_a_face_that_only_reaches_the_top_is_not_in_it(bound_handler):
    """A wall spans 0..2; the top plane is z=2. Reaching is not lying in."""
    handler = bound_handler(_design(box_faces()))
    body = handler._root().bRepBodies.item(0)

    chosen = list(handler._select_faces(body, "top"))

    assert all(f.boundingBox.minPoint.z == pytest.approx(2.0) for f in chosen)


def test_a_domed_body_resolves_to_its_flat_top_ring(bound_handler):
    """A curved face's box peaks at the dome apex; a plane needs a face in it."""
    faces = [face(1.0, 1.0), face(-2.0, 4.0)]  # flat ring at z=1, dome bulging
    handler = bound_handler(_design(faces))
    body = handler._root().bRepBodies.item(0)

    coll = handler._select_faces(body, "top")

    assert list(coll) == [faces[0]], "the flat ring at z=1, not the dome"


def test_a_body_with_no_flat_top_refuses_and_says_where_it_lost(bound_handler):
    handler = bound_handler(_design([face(-2.0, 4.0)]))
    body = handler._root().bRepBodies.item(0)

    with pytest.raises(RuntimeError) as raised:
        handler._select_faces(body, "top")

    kind, hints = classify(raised.value)
    assert kind == "GEOMETRY_UNSUPPORTED"
    assert any("flat plane" in hint for hint in hints), hints


def test_shell_without_a_selection_opens_the_top_face(bound_handler):
    """The None default resolves to the documented top face, not to no selection."""
    design = _design(box_faces())
    handler = bound_handler(design)

    result = handler.shell(thickness=0.2, body_name="Plate")

    assert result["faces_removed"] == 1
    assert _removed_faces(design) == [
        design.rootComponent.bRepBodies.item(0).faces.item(0)
    ]


def test_shell_refuses_an_unknown_selection_without_building_a_feature(
    bound_handler,
):
    design = _design(box_faces())
    handler = bound_handler(design)

    with pytest.raises(RuntimeError) as raised:
        handler.shell(thickness=0.2, body_name="Plate", face_selection="sideways")

    assert "top/bottom" in str(raised.value)
    assert design.rootComponent.features.shellFeatures.inputs == [], (
        "no shell input may exist after a refusal"
    )


def test_shell_with_face_indices_opens_exactly_the_named_faces(bound_handler):
    """list_faces indices reach shell: index 2 is a wall, not the top plane."""
    design = _design(box_faces())
    handler = bound_handler(design)

    result = handler.shell(thickness=0.2, body_name="Plate", face_indices=[2, 0])

    body = design.rootComponent.bRepBodies.item(0)
    assert result["faces_removed"] == 2
    assert _removed_faces(design) == [body.faces.item(2), body.faces.item(0)]


def test_shell_with_face_indices_deduplicates_them(bound_handler):
    design = _design(box_faces())
    handler = bound_handler(design)

    result = handler.shell(thickness=0.2, body_name="Plate", face_indices=[0, 0])

    assert result["faces_removed"] == 1
    assert _removed_faces(design) == [
        design.rootComponent.bRepBodies.item(0).faces.item(0)
    ]


def test_draft_faces_with_face_indices_selects_exactly_them(bound_handler):
    design = _design(box_faces())
    handler = bound_handler(design)

    result = handler.draft_faces("Plate", 3, face_indices=[1, 3])

    body = design.rootComponent.bRepBodies.item(0)
    inp = design.rootComponent.features.draftFeatures.added[0]
    assert list(inp.faces) == [body.faces.item(1), body.faces.item(3)]
    assert result["face_count"] == 2


def test_a_face_index_on_a_body_with_no_faces_says_so(bound_handler):
    body = FakeBody("Empty", faces=FakeCollection([]))
    design = FakeDesign(bodies=[body])
    handler = bound_handler(design)

    with pytest.raises(RuntimeError) as raised:
        handler.shell(thickness=0.2, body_name="Empty", face_indices=[0])

    message = str(raised.value)
    assert "it has no faces to index" in message
    assert "list_faces" in message
    assert classify(raised.value)[0] == "INVALID_INPUT"
    assert design.rootComponent.features.shellFeatures.inputs == []


@pytest.mark.parametrize(
    ("method", "kwargs"),
    [
        ("shell", {"thickness": 0.2, "body_name": "Plate", "face_indices": [3]}),
        (
            "draft_faces",
            {"body_name": "Plate", "angle": 2, "face_indices": [3]},
        ),
        (
            "offset_faces",
            {"body_name": "Plate", "distance": 0.2, "face_indices": [3]},
        ),
        ("split_face", {"body_name": "Plate", "face_indices": [3]}),
    ],
)
def test_an_out_of_range_face_index_names_the_range_and_list_faces(
    bound_handler, method, kwargs
):
    """The caller reads the body's range, not Fusion's raw item(idx) sentence."""
    body = FakeBody("Plate", faces=FakeCollection(box_faces()[:3]))
    design = FakeDesign(bodies=[body])
    handler = bound_handler(design)

    with pytest.raises(RuntimeError) as raised:
        getattr(handler, method)(**kwargs)

    message = str(raised.value)
    assert "Face index 3 is out of range" in message
    assert "body 'Plate' has 3 face(s)" in message
    assert "0..2" in message
    assert "list_faces" in message
    kind, hints = classify(raised.value)
    assert kind == "INVALID_INPUT"
    assert any("list_faces" in hint for hint in hints)
    features = design.rootComponent.features
    assert features.shellFeatures.inputs == []
    assert features.draftFeatures.added == []
    assert features.offsetFacesFeatures.added == []
    assert features.splitFaceFeatures.added == []


def test_vertical_still_selects_by_normal(bound_handler):
    """Unchanged behaviour: walls have a horizontal normal, the flat faces do not."""
    faces = box_faces()
    handler = bound_handler(_design(faces))
    body = handler._root().bRepBodies.item(0)

    coll = handler._select_faces(body, "vertical")

    assert list(coll) == faces[2:]


# ── mock parity ───────────────────────────────────────────────────────


def test_mock_refuses_an_unknown_face_selection():
    result = mock_command("shell", {"thickness": 0.2, "face_selection": "sideways"})

    assert result["ok"] is False
    assert result["error_kind"] == "INVALID_INPUT"
    assert result["hints"]


def test_mock_accepts_the_two_it_documents():
    for selection in ("top", "bottom"):
        assert mock_command("shell", {"thickness": 0.2, "face_selection": selection})[
            "ok"
        ]


@pytest.mark.parametrize(
    "thickness", [0.0, -1.0, float("nan"), float("inf"), "0.2", True]
)
def test_shell_refuses_a_thickness_fusion_cannot_honour(bound_handler, thickness):
    """A wall thickness of zero, negative, NaN or infinity never reaches Fusion.

    The schema says ``minimum: 0.001``, but the socket takes anything a client
    sends - ``json.loads`` accepts ``NaN`` and ``Infinity`` - and Fusion answers a
    wall it cannot honour with ``3 : Some input argument is invalid.``, which used to
    arrive as UNKNOWN with no hints.  Refusing here names the field,
    and the hints give the unit.
    """
    design = _design(box_faces())
    handler = bound_handler(design)

    with pytest.raises((RuntimeError, ValueError)) as raised:
        handler.shell(thickness=thickness)

    message = str(raised.value)
    assert "thickness" in message
    assert addon_hints.classify(raised.value)[0] == "INVALID_INPUT"
    assert design.rootComponent.features.shellFeatures.inputs == [], (
        "no shell input was built for a value Fusion would refuse"
    )


def test_the_wall_is_judged_before_the_body_is_looked_up(bound_handler):
    """A bad wall and a missing body must report the wall, not the lookup.

    Both are wrong; the caller's value is judged first because it is the value they
    passed, and the message names the field.
    """
    design = _design(box_faces())
    handler = bound_handler(design)

    with pytest.raises(RuntimeError) as raised:
        handler.shell(thickness=0.0, body_name="Missing")

    assert "thickness" in str(raised.value)
    assert "Missing" not in str(raised.value)


@pytest.mark.parametrize("thickness", [0.0, -1.0, float("nan"), float("inf"), "0.2"])
def test_mock_refuses_a_wall_the_handler_refuses(thickness):
    """Mock mode is where an agent develops the sequence; it must not teach this."""
    result = mock_command("shell", {"thickness": thickness})

    assert result["ok"] is False
    assert result["error_kind"] == "INVALID_INPUT"
    assert result["hints"]
    assert "thickness" in result["error_message"]


@pytest.mark.parametrize(
    ("command", "params"),
    [
        (
            "shell",
            {"thickness": 0.2, "face_selection": "top", "face_indices": [0]},
        ),
        (
            "draft_faces",
            {
                "body_name": "Body1",
                "angle": 2,
                "face_selection": "vertical",
                "face_indices": [0],
            },
        ),
        (
            "offset_faces",
            {
                "body_name": "Body1",
                "distance": 0.2,
                "face_selection": "top",
                "face_indices": [0],
            },
        ),
        ("split_face", {"body_name": "Body1", "face_indices": []}),
        ("shell", {"thickness": 0.2, "face_indices": ["0"]}),
    ],
)
def test_mock_refuses_a_bad_face_selector(command, params):
    result = mock_command(command, params)

    assert result["ok"] is False
    assert result["error_kind"] == "INVALID_INPUT"
    if "face_selection" in params:
        assert any("not both" in hint for hint in result["hints"]), result["hints"]
    elif params.get("face_indices") == []:
        assert any("list_faces" in hint for hint in result["hints"]), result["hints"]
    else:
        assert any(
            "whole numbers from list_faces" in hint for hint in result["hints"]
        ), result["hints"]


def test_mock_accepts_face_indices_on_each_tool():
    for command, params in (
        ("shell", {"thickness": 0.2, "face_indices": [0]}),
        ("draft_faces", {"body_name": "Body1", "angle": 3, "face_indices": [0]}),
        (
            "offset_faces",
            {"body_name": "Body1", "distance": 0.2, "face_indices": [0]},
        ),
        ("split_face", {"body_name": "Body1", "face_indices": [0]}),
    ):
        assert mock_command(command, params)["ok"], command


def test_mock_refuses_unknown_face_selection_with_four_value_hints():
    for command, params in (
        ("draft_faces", {"body_name": "Body1", "angle": 2}),
        ("offset_faces", {"body_name": "Body1", "distance": 0.2}),
    ):
        refused = mock_command(command, {**params, "face_selection": "sideways"})
        assert refused["ok"] is False
        assert refused["error_kind"] == "INVALID_INPUT"
        assert "use all/top/bottom/vertical" in refused["error_message"]
        assert any("all / top / bottom / vertical" in h for h in refused["hints"])


def test_every_face_selection_value_is_accepted_and_one_outside_is_refused(
    bound_handler,
):
    handler = bound_handler(_design(box_faces()))
    body = handler._root().bRepBodies.item(0)

    for selection in rules.FACE_SELECTIONS:
        assert handler._select_faces(body, selection).count > 0, selection
        for command, params in (
            ("draft_faces", {"body_name": "Body1", "angle": 2}),
            ("offset_faces", {"body_name": "Body1", "distance": 0.2}),
        ):
            assert mock_command(command, {**params, "face_selection": selection})[
                "ok"
            ], selection

    with pytest.raises(RuntimeError) as raised:
        handler._select_faces(body, "diagonal")
    assert "Unknown face_selection 'diagonal'" in str(raised.value)
    refused = mock_command(
        "draft_faces",
        {"body_name": "Body1", "angle": 2, "face_selection": "diagonal"},
    )
    assert refused["ok"] is False
    assert refused["error_message"] == str(raised.value)


def test_mock_shell_counts_the_faces_the_selection_named():
    default = mock_command("shell", {"thickness": 0.2, "body_name": "Box"})
    by_index = mock_command(
        "shell", {"thickness": 0.2, "body_name": "Box", "face_indices": [0, 0]}
    )

    assert default["faces_removed"] == 1
    assert by_index["faces_removed"] == 1
    # The add-in answers feature_name, thickness and faces_removed only.
    assert "face_selection" not in default
    assert "face_selection" not in by_index


def test_mock_shell_judges_the_wall_before_the_selection():
    """Same order as the handler, so the first error matches."""
    result = mock_command("shell", {"thickness": 0.0, "face_selection": "sideways"})

    assert result["ok"] is False
    assert "thickness" in result["error_message"]
    assert "sideways" not in result["error_message"]
