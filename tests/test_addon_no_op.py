"""A mutation that changed nothing measurable says so.

``execute_command`` computed ``body_count_delta`` and ``mass_g_delta`` (through
``_compute_deltas``, from what ``_snapshot`` measured) for every mutation and nothing
read them back as a judgement, so ``execute_code`` running a script that touched
no geometry answered ``ok: true`` with both deltas zero - which reads as success to an
agent that stops at ``ok``.

Measured live on Fusion 2706.1.17: the case the brief for this feature named,
``extrude(operation="cut")`` with a profile outside every body, is **refused** by Fusion
(``3 : No target body found to cut or intersect!``), so it can never be the proof.
``execute_code`` with a script that changes nothing is the call that really is silent,
and it is what these tests pin.
"""

from __future__ import annotations

import pathlib

import pytest

# Imported from the add-in's own module rather than the package's name for it: this is
# the file the add-in executes.  The package's ``_mutation_commands`` adopts the objects
# of the copy it loads under ``autodesk_fusion_mcp._addon_server``, so this import is a
# second
# module object from the same file - not a second copy of the source.
from addon.server.mutation_commands import (
    MUTATION_COMMANDS,
    NO_OP_EXEMPT,
    no_op_warning,
)
from tests.fakes.bodies import FakeBody, FakeBoundingBox, FakePhysicalProperties
from tests.fakes.design import FakeDesign, FakeRoot

UNCHANGED = {
    "body_count_before": 3,
    "body_count_after": 3,
    "body_count_delta": 0,
    "mass_g_before": 7850.0,
    "mass_g_after": 7850.0,
    "mass_g_delta": 0.0,
    "bbox_before": {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]},
    "bbox_after": {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]},
}


def _deltas(**overrides):
    return {**UNCHANGED, **overrides}


# ── the judgement ─────────────────────────────────────────────────────


def test_an_unchanged_snapshot_warns_and_names_all_three_measures():
    warning = no_op_warning("execute_code", _deltas())

    assert warning is not None
    assert warning.startswith("nothing changed in the snapshot: ")
    assert "body_count 3 -> 3" in warning
    assert "mass_g 7850.000 -> 7850.000" in warning
    assert "bounding box is identical" in warning


def test_a_body_appearing_does_not_warn():
    """A consistent snapshot: one more body, its 10 g, and a box grown to hold it."""
    deltas = _deltas(
        body_count_after=4,
        body_count_delta=1,
        mass_g_after=7860.0,
        mass_g_delta=10.0,
        bbox_after={"min": [0.0, 0.0, 0.0], "max": [2.0, 1.0, 1.0]},
    )

    assert no_op_warning("extrude", deltas) is None


def test_a_mass_change_does_not_warn():
    """A cut that removes a gram: neither count nor bbox need move for it to be real."""
    deltas = _deltas(mass_g_after=7849.0, mass_g_delta=-1.0)

    assert no_op_warning("extrude", deltas) is None


def test_a_bounding_box_change_alone_does_not_warn():
    """The box is judged because a real change can leave count and mass at zero -
    measured on a 2 cm ``move_body``.  The command name here is any non-exempt
    mutation; what the test pins is the box comparison."""
    deltas = _deltas(
        bbox_after={"min": [5.0, 0.0, 0.0], "max": [6.0, 1.0, 1.0]},
    )

    assert no_op_warning("unfold", deltas) is None


def test_a_mass_delta_below_the_tolerance_still_warns():
    """The tolerance absorbs Fusion's own re-evaluation, not ours: the kg -> g
    conversion is identical on both sides of a no-op, so a last-bit difference is Fusion
    computing the mass twice."""
    deltas = _deltas(mass_g_after=7850.0000001, mass_g_delta=1e-7)

    assert no_op_warning("execute_code", deltas) is not None


def test_a_nan_mass_delta_is_not_a_zero_mass():
    """NaN compares False against every threshold, so an unguarded rule would report
    "nothing changed" and print ``mass_g nan -> nan`` for a mass nothing computed."""
    deltas = _deltas(mass_g_after=float("nan"), mass_g_delta=float("nan"))

    assert no_op_warning("execute_code", deltas) is None


def test_an_unknown_mass_is_not_a_zero_mass():
    """``_snapshot`` is best-effort: a deltas dict without the key must not be read as
    "the mass did not move"."""
    deltas = _deltas()
    del deltas["mass_g_delta"]

    assert no_op_warning("execute_code", deltas) is None


def test_an_unknown_body_count_is_not_a_zero_delta():
    deltas = _deltas()
    del deltas["body_count_delta"]

    assert no_op_warning("execute_code", deltas) is None


def test_an_empty_design_has_two_absent_bounding_boxes_that_are_not_a_change():
    """No bodies on either side: there is no box to read, so ``None`` really is
    unchanged rather than unread."""
    deltas = _deltas(
        body_count_before=0,
        body_count_after=0,
        mass_g_before=0.0,
        mass_g_after=0.0,
        bbox_before=None,
        bbox_after=None,
    )

    assert no_op_warning("execute_code", deltas) is not None


def test_bodies_with_no_bounding_box_are_unknown_not_unchanged():
    """Bodies exist, so a box exists: ``None`` on both sides means the read failed,
    and "identical" would be a claim about a measurement nobody took."""
    deltas = _deltas(bbox_before=None, bbox_after=None)

    assert no_op_warning("execute_code", deltas) is None


# ── the exemption table ───────────────────────────────────────────────

#: Pinned by name on purpose: a name reaches this table only by being listed here, so an
#: exemption cannot be added - or quietly inherited by a rename - without a test that
#: says so and a reason beside it.
#:
#: ``move_body`` is here because a 1 cm move of a body *inside* a larger body's extents
#: left the root box identical, measured on 2706.1.17: the union cannot prove a move
#: did nothing, and Fusion refuses a zero translation anyway.  ``delete_all`` is here
#: because it sweeps sketches and timeline entries, which the snapshot does not count.
_EXEMPT = {
    "auto_constrain",
    "create_thread",
    "create_ucs",
    "delete_all",
    "delete_feature",
    "move_body",
    "move_component",
    "set_color",
    "set_parameter",
    "split_face",
    "suppress_feature",
    "undo",
    "unsuppress_feature",
}


def test_the_exempt_set_is_exactly_this():
    assert set(NO_OP_EXEMPT) == _EXEMPT


def test_every_exempt_command_is_a_mutation():
    """An exemption for a command that is not a mutation is dead code that reads as
    protection - and a rename in one table would otherwise go unnoticed."""
    assert set(NO_OP_EXEMPT) <= MUTATION_COMMANDS


def test_every_exemption_carries_a_reason():
    for command, reason in NO_OP_EXEMPT.items():
        assert reason.strip(), f"{command} is exempt with no reason recorded"


@pytest.mark.parametrize("command", sorted(_EXEMPT))
def test_an_exempt_command_never_warns(command):
    assert no_op_warning(command, _deltas()) is None


#: Each prose list of exemptions, between the words that open its sentence and the words
#: that close it.  Both bounds matter: every exempt command is also a tool name in the
#: catalogue further down, so a whole-file search passes however the list is edited, and
#: a one-sided slice would accept a name moved anywhere else in the paragraph.
_DOC_LISTS = {
    "docs/TOOLS.md": ("A mutation whose snapshot did not move", "never carry it"),
}

#: The count ``AGENTS.md`` spells out.  It is prose, so it is checked as prose: the word
#: has to be the size of the table.
_WORDS = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
]


def _doc_between(doc: str, start: str, end: str) -> str:
    """The slice of *doc* from *start* to the next *end* after it."""
    text = (pathlib.Path(__file__).resolve().parents[1] / doc).read_text(
        encoding="utf-8"
    )
    return text[text.index(start) : text.index(end, text.index(start))]


@pytest.mark.parametrize("doc", sorted(_DOC_LISTS))
def test_every_exemption_is_named_in_the_doc_paragraph(doc):
    """An exemption added in code alone leaves the caller-facing docs claiming every
    mutation is judged, so the list itself is checked for every name.  Rewording the
    list is free; dropping a name from it is not - and neither is rewording a marker
    sentence, which ``text.index`` would turn into an error, not a clean failure."""
    listed = _doc_between(doc, *_DOC_LISTS[doc])

    missing = [name for name in NO_OP_EXEMPT if f"`{name}`" not in listed]
    assert not missing, (doc, missing)


#: The docs that state the exempt count as a word, and the sentence each states it in.
_COUNT_DOCS = {
    "AGENTS.md": ("command exempt from", "never carries the key"),
    "docs/ARCHITECTURE.md": ("the warning is the verdict", "reason:"),
    "docs/VERIFYING.md": ("names the", "cannot answer"),
}


@pytest.mark.parametrize("doc", sorted(_COUNT_DOCS))
def test_the_count_each_doc_spells_out_matches_the_table(doc):
    """The number is prose, so it is checked as prose: the word has to be the size of
    the table, in every file that states it."""
    count = len(NO_OP_EXEMPT)
    spelled = _WORDS[count] if count < len(_WORDS) else repr(count)

    # A word rather than a substring, and case-insensitive: ``docs/ARCHITECTURE.md``
    # opens a sentence with it and wraps the line after it, so ``split()`` compares.
    words = _doc_between(doc, *_COUNT_DOCS[doc]).lower().split()
    # Strip the punctuation the prose wraps the word in: "judgement (eleven today" and
    # "verdict. Eleven" are both the count.
    assert spelled in [word.strip("(),.;:-") for word in words], (doc, spelled)


# ── through the envelope ──────────────────────────────────────────────

#: A script that may write and changes nothing measurable: what the warning is for.
#: ``count = 1`` is not one - a local assignment writes nothing, and the gate issue #209
#: adds reads the script and says so.
NO_OP_WRITE = "design.rootComponent.bRepBodies.item(0).name = 'Body1'"


def test_a_read_only_script_carries_no_deltas_and_no_warning(bound_handler):
    """The issue's reproduction: ``design.rootComponent.bRepBodies.count``.

    Measured on 2707.1.23 it answered ``ok: true`` with the warning and a full
    ``deltas`` block, identical to the warning on a cut that quietly removed the wrong
    material.
    """
    handler = bound_handler(_measured_design())

    read_count = "design.rootComponent.bRepBodies.count"
    result = _result(handler, "execute_code", code=read_count)

    assert result["result"] == 1
    assert result["read_only"] is True
    assert "deltas" not in result
    assert "warning" not in result


def test_a_read_only_script_is_never_snapshotted(bound_handler):
    """The branch exists because the snapshot totals every body's mass.

    Without this, suppressing the keys after the fact would pass every other test here
    and the expensive half would still run on every read.
    """
    handler = bound_handler(_measured_design())
    calls = []
    real = handler._snapshot
    handler._snapshot = lambda: (calls.append(1), real())[1]

    read_count = "design.rootComponent.bRepBodies.count"
    handler.execute_command({"type": "execute_code", "params": {"code": read_count}})

    assert calls == []
    handler.execute_command({"type": "execute_code", "params": {"code": NO_OP_WRITE}})
    assert len(calls) == 2, "a script that may write still snapshots before and after"


def test_a_script_that_may_write_keeps_the_warning(bound_handler):
    """A no-op rename is a write the snapshot cannot see: the warning must stay."""
    handler = bound_handler(_measured_design())

    result = _result(handler, "execute_code", code=NO_OP_WRITE)

    assert "read_only" not in result
    assert result["deltas"]["body_count_delta"] == 0
    assert result["warning"].startswith("nothing changed in the snapshot: ")


@pytest.mark.parametrize(
    "code",
    [
        # A callback through a keyword: the callee would invoke what it is handed.
        "sorted([2, 1], key=abs)",
        # An alias of a collection accessor called through its new name.
        "get = design.rootComponent.bRepBodies.item\nget(0).name",
    ],
    ids=["callback", "alias"],
)
def test_a_script_the_gate_cannot_prove_read_only_is_snapshotted(bound_handler, code):
    """The issue's false assurance: a bypassed script must keep its snapshot/deltas."""
    handler = bound_handler(_measured_design())

    result = _result(handler, "execute_code", code=code)

    assert result["ok"] is True
    assert "read_only" not in result
    assert result["deltas"]["body_count_delta"] == 0
    assert result["deltas"]["mass_g_delta"] == 0.0


def test_a_script_that_does_not_parse_is_still_refused_as_a_script_error(
    bound_handler,
):
    """The dispatcher's read-only probe must not pre-empt the handler's refusal."""
    handler = bound_handler(_measured_design())

    result = _result(handler, "execute_code", code="def broken(:")

    assert result["ok"] is False
    assert result["error_kind"] == "SCRIPT_ERROR"


def _result(handler, command: str, **params):
    """Run *command* through the dispatch envelope, as the HTTP bridge does."""
    return handler.execute_command({"type": command, "params": params})["result"]


class _UnreadableMassRoot(FakeRoot):
    """A design whose mass cannot be read, as one with a closed document cannot."""

    @property
    def physicalProperties(self):
        raise RuntimeError("4 : An API Object refers to a deleted Object")


class _MassLostAfterTheCallRoot(FakeRoot):
    """Readable before the call, unreadable after it - a document invalidated mid-call.

    The reply must keep the number it did measure and blank only the delta.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.reads = 0

    @property
    def physicalProperties(self):
        self.reads += 1
        if self.reads > 1:
            raise RuntimeError("4 : An API Object refers to a deleted Object")
        return super().physicalProperties


class _AbsentBoxRoot(FakeRoot):
    """A design whose box is absent, as one with no reachable body would be."""

    @property
    def boundingBox(self):
        return None


class _UnreadableBoxRoot(FakeRoot):
    """A design whose box cannot be read, as one with a closed document cannot."""

    @property
    def boundingBox(self):
        raise RuntimeError("4 : An API Object refers to a deleted Object")


_BOX = FakeBoundingBox()


def _measured_design(root_class=FakeRoot):
    """A one-body design whose snapshot is measured through ``FakeRoot`` itself."""
    design = FakeDesign(
        bodies=[
            FakeBody(
                "Body1",
                bounding_box=_BOX,
                physical_properties=FakePhysicalProperties(7.85),
            )
        ]
    )
    if root_class is not FakeRoot:
        design.rootComponent = root_class(
            design, bodies=list(design.rootComponent.bRepBodies)
        )
    return design


def test_a_script_that_changes_nothing_carries_the_warning(bound_handler):
    """The live call, rehearsed: Fusion accepts it and the design does not move."""
    handler = bound_handler(_measured_design())

    result = _result(handler, "execute_code", code=NO_OP_WRITE)

    assert result["ok"] is True
    assert result["deltas"]["body_count_delta"] == 0
    assert result["deltas"]["mass_g_delta"] == 0.0
    assert result["warning"].startswith("nothing changed in the snapshot: ")


def test_a_mutation_that_adds_a_body_carries_no_warning(bound_handler):
    handler = bound_handler(_measured_design())

    result = _result(handler, "create_box", length=2.0, width=2.0, height=2.0)

    assert result["deltas"]["body_count_delta"] == 1
    assert "warning" not in result


def test_an_exempt_command_carries_no_warning_through_the_envelope(bound_handler):
    """Measured-instance parity: these deltas are identical on every measure, so only
    the exemption keeps the key off."""
    handler = bound_handler(_measured_design())

    result = _result(handler, "set_color", body_name="Body1", red=1, green=0, blue=0)

    assert result["deltas"]["body_count_delta"] == 0
    assert result["deltas"]["mass_g_delta"] == 0.0
    assert "warning" not in result


def test_an_unreadable_snapshot_carries_neither_deltas_nor_a_warning(bound_handler):
    """Unknown is not zero: with no snapshot there is nothing to judge."""
    handler = bound_handler(_measured_design())
    handler._snapshot = lambda: None

    result = _result(handler, "execute_code", code=NO_OP_WRITE)

    assert result["ok"] is True
    assert "deltas" not in result
    assert "warning" not in result


def test_an_unreadable_mass_is_reported_as_unknown_not_as_zero(bound_handler):
    """A design whose mass cannot be read answers ``None``, and nothing is judged: the
    old fallback answered 0.0, which reads as "the mass did not move"."""
    handler = bound_handler(_measured_design(root_class=_UnreadableMassRoot))

    result = _result(handler, "execute_code", code=NO_OP_WRITE)

    assert result["deltas"]["mass_g_delta"] is None
    assert "warning" not in result


@pytest.mark.parametrize(
    "root_class",
    [_AbsentBoxRoot, _UnreadableBoxRoot],
    ids=["absent", "raises"],
)
def test_a_design_with_bodies_and_an_unreadable_bounding_box_is_not_judged(
    bound_handler, root_class
):
    """Both unreadable-box paths - None and a raising read - are unknown."""
    handler = bound_handler(_measured_design(root_class=root_class))

    result = _result(handler, "execute_code", code=NO_OP_WRITE)

    assert result["deltas"]["bbox_before"] is None
    assert result["deltas"]["bbox_after"] is None
    assert "warning" not in result


def test_a_mass_lost_between_the_snapshots_keeps_the_side_that_was_measured(
    bound_handler,
):
    """Only the delta is unknown: ``mass_g_before`` is a number Fusion did answer, and
    blanking it would throw away the one measurement there is."""
    handler = bound_handler(_measured_design(root_class=_MassLostAfterTheCallRoot))

    result = _result(handler, "execute_code", code=NO_OP_WRITE)

    # 7.85 kg in the fake's own unit, reported as grams by the snapshot.
    assert result["deltas"]["mass_g_before"] == 7850.0
    assert result["deltas"]["mass_g_after"] is None
    assert result["deltas"]["mass_g_delta"] is None
    assert "warning" not in result


def test_delete_all_does_not_claim_nothing_changed_on_a_body_less_design(bound_handler):
    """Measured on 2706.1.17: a sketch-only design answers ``ok: true`` with all three
    measures identical and the sketch gone - so the judgement has nothing to stand on,
    and the command is exempt."""
    handler = bound_handler(_measured_design())
    handler._root().bRepBodies._items.clear()

    result = _result(handler, "delete_all")

    assert result["ok"] is True
    assert result["deltas"]["body_count_delta"] == 0
    assert "warning" not in result


def test_a_handlers_own_warning_is_not_replaced_by_the_no_op_one(bound_handler):
    """No shipped mutation sets its own ``warning`` today, so ``setdefault`` is
    indistinguishable from assignment in production - which is why it is pinned here,
    with a stub that answers one."""
    handler = bound_handler(_measured_design())
    handler._commands["execute_code"] = lambda **_: {
        "executed": True,
        "warning": "the operation half-finished",
    }

    result = _result(handler, "execute_code", code=NO_OP_WRITE)

    assert result["deltas"]["body_count_delta"] == 0
    # The two warnings really do collide here: without the handler's own, this call
    # would be told nothing changed.
    assert no_op_warning("execute_code", result["deltas"]) is not None
    assert result["warning"] == "the operation half-finished"


def test_a_read_only_command_gets_no_deltas_and_no_warning(bound_handler):
    """The judgement lives inside the mutation branch, not beside it."""
    handler = bound_handler(_measured_design())

    result = _result(handler, "get_scene_info")

    assert result["ok"] is True
    assert "deltas" not in result
    assert "warning" not in result
