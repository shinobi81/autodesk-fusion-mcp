"""The document, the design type, and the two meshes ``compare_meshes`` compares.

``new_document``, ``set_design_type`` and ``compare_meshes`` were executed by no test
in this suite: ``FakeApplication`` models no document, no fixture had
``rootComponent.meshBodies``, and the design type was only ever *read* (by
``get_design_type``, pinned in ``test_addon_scene_reads.py``).  The Fusion reads these
tests are built on are named where each is asserted:

* ``app.documents.add(DocumentTypes.FusionDesignDocumentType)`` -> the new document's
  ``name``, and ``products.itemByProductType("DesignProductType")`` ->
  ``designType`` / ``rootComponent.name``: the whole of ``new_document``'s reply;
* ``design.designType = ...`` and ``adsk.doEvents()``: what ``set_design_type`` writes
  and nudges;
* ``rootComponent.meshBodies.count`` / ``.item(i)`` / ``.name`` -> ``body.mesh`` ->
  ``PolygonMesh.compareWith(other)``: the deviations ``compare_meshes`` summarises.

Every collection a command walks holds a **decoy first**: an already-open document
ahead of the one ``add`` mints, a CAM product ahead of the design in the new
document's products, and a mesh body ahead of the one compared.  A reply or a
statistic built from the first thing found is therefore wrong, not merely untested.

What is the **fake's**, not Fusion's: the name a document ``add`` mints
(``"Untitled"``), and the per-node deviations ``compareWith`` answers.  Fusion
computes those from two tessellations; nothing here models a surface, so the numbers
are handed to the fake by the test and are marked where they are asserted.
"""

from __future__ import annotations

from typing import cast

import pytest

from addon.server import fusion_api
from addon.server import hints as addon_hints
from autodesk_fusion_mcp import mock
from tests.fakes.app import FakeApplication
from tests.fakes.design import FakeDesign
from tests.fakes.document import (
    FakeDataFile,
    FakeDocument,
    FakeDocuments,
    FakeProduct,
)
from tests.fakes.mesh import FakeMeshBody, FakePolygonMesh
from tests.fakes.runtime import DIRECT, PARAMETRIC


def _app_with_documents(design: FakeDesign, **kwargs) -> FakeApplication:
    """An application whose ``documents`` collection is this test's, not invented."""
    app = FakeApplication()
    app.documents = FakeDocuments(design, **kwargs)
    return app


def _no_nudge(monkeypatch) -> list:
    """Record ``adsk.doEvents()`` instead of calling it: a switch must nudge Fusion."""
    nudges: list = []
    monkeypatch.setattr(fusion_api, "doEvents", lambda: nudges.append(True))
    return nudges


# ── new_document ─────────────────────────────────────────────────────


def test_new_document_creates_a_design_document_and_reports_its_name(bound_handler):
    design = FakeDesign(features=0)
    # A document that was already open, ahead of the one ``add`` mints: a reply built
    # from ``documents.item(0).name`` names this one instead.
    app = _app_with_documents(design, existing_documents=[FakeDocument("Earlier")])
    handler = bound_handler(design, app=app)

    reply = handler.new_document("Bracket")

    created = app.documents.added[0]
    assert app.documents.requested_types == ["FusionDesignDocumentType"], (
        "a document made through the API, not through the UI"
    )
    assert created.name == "Bracket"
    assert reply == {
        "created": True,
        "document": "Bracket",
        "design_type": "parametric",
        "component": design.rootComponent.name,
    }
    assert app.documents.count == 2, "the decoy plus the new document"


def test_new_document_without_a_name_reports_the_name_fusion_gave_it(bound_handler):
    """``"Untitled"`` is the fake's default name, not a measured Fusion one.

    The assertion is that the reply carries the *new* document's name and that the
    handler renames nothing when it was not asked to: the decoy document ahead of it
    is called something else, so a reply built from it fails.
    """
    design = FakeDesign(features=0)
    app = _app_with_documents(design, existing_documents=[FakeDocument("Earlier")])
    handler = bound_handler(design, app=app)

    reply = handler.new_document()

    assert app.documents.added[0].name == "Untitled"
    assert reply["document"] == "Untitled"


@pytest.mark.parametrize(
    "design_type, expected",
    [(PARAMETRIC, "parametric"), (DIRECT, "direct")],
)
def test_new_document_reports_the_design_product_it_found_by_type(
    bound_handler, design_type, expected
):
    """The design comes out of ``products`` by product type, not by position.

    The CAM product the test puts first is the test's arrangement: what a new Fusion
    design document's ``products`` holds was not measured here.  What it pins is that
    the handler searches - ``item(0)`` is a product with no ``designType``, so a
    reply built from it raises instead of answering.
    """
    design = FakeDesign(features=0, design_type=design_type)
    app = _app_with_documents(
        design, preceding_products=[FakeProduct("CAMProductType")]
    )
    handler = bound_handler(design, app=app)

    reply = handler.new_document()

    assert reply["design_type"] == expected
    assert reply["component"] == design.rootComponent.name


def test_new_document_without_a_design_product_is_a_design_type_mismatch(
    bound_handler, monkeypatch
):
    """The document came back holding no Design product, so there is nothing to use.

    ``FakeDocuments.add`` always puts a design in the document it mints, so the
    document is replaced here with one holding a CAM product only.  What Fusion
    hands back outside a design-capable workspace was not measured; the assertion
    is the reply, and ``DESIGN_TYPE_MISMATCH`` is the kind that says "wrong product
    type" rather than "wrong argument".
    """
    design = FakeDesign(features=0)
    app = _app_with_documents(design)
    monkeypatch.setattr(
        app.documents,
        "add",
        lambda _document_type: FakeDocument(
            "Untitled", [FakeProduct("CAMProductType")]
        ),
    )

    with pytest.raises(RuntimeError, match="no design product") as raised:
        bound_handler(design, app=app).new_document()

    assert addon_hints.classify(raised.value) == (
        "DESIGN_TYPE_MISMATCH",
        ["new_document creates a design; check get_design_type."],
    )


# ── set_design_type ──────────────────────────────────────────────────


def test_an_unsupported_design_type_is_refused_with_a_kind(bound_handler):
    """The guard behind the gate: only an MCP caller is refused before this point.

    Spec D12 keeps the add-in's own checks behind the schema gate, because a client
    can talk to ``:9876`` directly.  Without a test here the guard could be deleted
    again and no suite would notice — the direct-wire caller would be told
    ``{"value": null, "ok": true}`` for a switch that never happened.
    """
    handler = bound_handler(FakeDesign(features=0))

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.set_design_type("hybrid")

    assert raised.value.error_kind == "INVALID_INPUT"
    assert str(raised.value) == (
        "Invalid design_type 'hybrid'. Use 'parametric' or 'direct'."
    )
    assert raised.value.hints


def test_set_design_type_to_parametric_switches_a_direct_design_with_features(
    bound_handler, monkeypatch
):
    nudges = _no_nudge(monkeypatch)
    design = FakeDesign(features=3, design_type=DIRECT)
    handler = bound_handler(design)

    reply = handler.set_design_type("parametric")

    assert design.designType == PARAMETRIC
    assert reply == {"changed": True, "design_type": "parametric"}
    assert nudges == [True], "Fusion is nudged to take the switch"
    assert design.timeline_count == 3, "the switch is a property write, not a rebuild"


def test_set_design_type_to_direct_on_a_parametric_design_with_features(
    bound_handler, monkeypatch
):
    """Nothing substantiates the refusal the task brief guessed at.

    ``set_design_type`` writes ``design.designType`` and verifies it for the
    parametric direction only; neither it nor the SDK's documented setter says a
    design with features may not be switched.  So this pins the behaviour that
    exists — the property is written and the features survive — instead of inventing
    a refusal Fusion was never measured making.
    """
    nudges = _no_nudge(monkeypatch)
    design = FakeDesign(features=2)
    handler = bound_handler(design)

    reply = handler.set_design_type("direct")

    assert design.designType == DIRECT
    assert reply == {"changed": True, "design_type": "direct"}
    assert nudges == [True]
    assert design.timeline_count == 2


def test_set_design_type_already_in_that_mode_changes_nothing(
    bound_handler, monkeypatch
):
    nudges = _no_nudge(monkeypatch)
    design = FakeDesign(features=1)
    handler = bound_handler(design)

    reply = handler.set_design_type("parametric")

    assert design.designType == PARAMETRIC
    assert reply["changed"] is False
    assert nudges == [], "there is nothing to switch, so Fusion is not nudged"


# An unknown design_type no longer reaches the add-in: it is the one value the tool's
# schema enum declares a set of, and the gate refuses a value outside it before either
# mode sees the command.  ``test_schema_gate.py`` owns that assertion now.


# ── compare_meshes ───────────────────────────────────────────────────


def _decoy_mesh_body() -> FakeMeshBody:
    """A mesh body placed *before* the named ones in every fixture.

    Its one deviation is absurd on purpose, so a search that stopped comparing names
    reports ``node_count`` 1 and a 99 cm deviation instead of the fixture's.
    """
    return FakeMeshBody("Spacer", FakePolygonMesh(node_count=1, deviations=[99.0]))


def test_compare_meshes_of_one_mesh_and_itself_reports_no_deviation(bound_handler):
    panel = FakeMeshBody("Panel", FakePolygonMesh(node_count=5))
    design = FakeDesign(features=0, mesh_bodies=[_decoy_mesh_body(), panel])
    handler = bound_handler(design)

    reply = handler.compare_meshes("Panel", "Panel")

    assert reply["mesh_a"] == "Panel"
    assert reply["mesh_b"] == "Panel"
    assert reply["node_count"] == 5
    # A node lies on its own surface, so this is the one deviation list the geometry
    # supplies rather than the test: zero, five times.
    assert reply["min_deviation"] == 0.0
    assert reply["max_deviation"] == 0.0
    assert reply["mean_abs_deviation"] == 0.0
    assert reply["rms_deviation"] == 0.0
    assert reply["max_abs_deviation"] == 0.0
    assert reply["units"] == "cm"


def test_compare_meshes_reports_the_signed_deviations_it_was_given(bound_handler):
    """The four deviations are the *fake's*; the statistics are the handler's.

    Fusion computes one signed distance per node of mesh A against mesh B's surface.
    That needs two surfaces, so the list is handed to the fake by this test.  What the
    numbers pin is the summary: ``min``/``max`` keep the sign, ``mean_abs`` /
    ``max_abs`` / ``rms`` are over the absolute values, and RMS is not the mean.
    """
    deviations = [0.0, 0.1, -0.2, 0.3]
    panel = FakeMeshBody("Panel", FakePolygonMesh(node_count=4, deviations=deviations))
    # The mirror of A's list: a handler that compared B with A reports flipped signs,
    # so min/max swap and this fails.
    offset = FakeMeshBody(
        "PanelOffset",
        FakePolygonMesh(node_count=4, deviations=[-d for d in deviations]),
    )
    design = FakeDesign(features=0, mesh_bodies=[_decoy_mesh_body(), panel, offset])
    handler = bound_handler(design)

    reply = handler.compare_meshes("Panel", "PanelOffset")

    assert reply["mesh_a"] == "Panel"
    assert reply["mesh_b"] == "PanelOffset"
    assert reply["node_count"] == 4
    assert reply["min_deviation"] == pytest.approx(-0.2)
    assert reply["max_deviation"] == pytest.approx(0.3)
    assert reply["max_abs_deviation"] == pytest.approx(0.3)
    assert reply["mean_abs_deviation"] == pytest.approx(0.15)
    # sqrt((0 + 0.01 + 0.04 + 0.09) / 4), not the mean of 0.15.
    assert reply["rms_deviation"] == pytest.approx(0.18708286933869708)
    assert reply["units"] == "cm"


def test_compare_meshes_of_a_name_no_mesh_body_has_is_refused(bound_handler):
    """Two mesh bodies exist and neither is the one asked for.

    A search that stopped comparing names would answer for the decoy and return
    statistics instead, so the refusal is what pins the comparison.
    """
    panel = FakeMeshBody("Panel", FakePolygonMesh(node_count=5))
    design = FakeDesign(features=0, mesh_bodies=[_decoy_mesh_body(), panel])
    handler = bound_handler(design)

    with pytest.raises(RuntimeError):
        handler.compare_meshes("Panel", "PanelCopy")


def test_compare_meshes_of_a_body_with_no_mesh_is_fusion_refused(bound_handler):
    """``body.mesh or body.displayMesh`` answered None for the named body.

    ``FakeMeshBody`` carries no display mesh at all, so a body handed ``mesh=None``
    is the state where both reads are empty.  ``FUSION_REFUSED`` says Fusion has
    nothing to compare rather than that the argument was wrong; the hint names the
    export that works without a polygon mesh.
    """
    design = FakeDesign(features=0, mesh_bodies=[FakeMeshBody("Panel", None)])

    with pytest.raises(RuntimeError, match="Could not obtain polygon mesh") as raised:
        bound_handler(design).compare_meshes("Panel", "Panel")

    assert addon_hints.classify(raised.value) == (
        "FUSION_REFUSED",
        ["The body has no mesh to compare; export it as STL instead."],
    )


def test_compare_meshes_that_yields_no_deviation_is_fusion_refused(bound_handler):
    """``compareWith`` answered an empty list: two meshes, no measurement.

    The deviation lists are the fake's, and these two are empty, so the handler has
    no statistics to summarise.  The kind is ``FUSION_REFUSED``, not
    ``INVALID_INPUT``: the names were right and Fusion's comparison came back empty.
    """
    panel = FakeMeshBody("Panel", FakePolygonMesh(node_count=0, deviations=[]))
    offset = FakeMeshBody("PanelOffset", FakePolygonMesh(node_count=0, deviations=[]))
    design = FakeDesign(features=0, mesh_bodies=[panel, offset])

    with pytest.raises(RuntimeError, match="no deviation data") as raised:
        bound_handler(design).compare_meshes("Panel", "PanelOffset")

    assert addon_hints.classify(raised.value) == (
        "FUSION_REFUSED",
        ["compareWith found no deviation; check both bodies are meshes."],
    )


# ── save_document, and the checkpoint the risky tools take ────────────


def _saving_handler(bound_handler, document, folder="MockFolder"):
    """A handler whose app has *document* open and a data folder to save into.

    Two folders exist, so an assertion on the reply can tell ``activeFolder`` from any
    other folder the fake holds.
    """
    other = type("Folder", (), {"name": "SomeOtherFolder"})()
    active = type("Folder", (), {"name": folder})()
    app = type(
        "App",
        (),
        {
            "activeDocument": document,
            "data": type("Data", (), {"activeFolder": active, "otherFolder": other})(),
        },
    )()
    return bound_handler(FakeDesign(bodies=[]), app=app)


def test_a_saved_document_is_saved_in_place_with_an_empty_description(bound_handler):
    """`save` requires a description; "" is the value Fusion accepted in the probe."""
    document = FakeDocument("Plate", is_saved=True)
    handler = _saving_handler(bound_handler, document)

    reply = handler.save_document()

    assert document.saved == [("save", "")]
    assert reply["saved"] is True
    assert reply["saved_as"] is False
    assert reply["is_modified"] is False


def test_the_reply_reports_the_documents_own_is_modified(bound_handler):
    """A save that leaves the document modified must say so, not report a constant."""

    class _StillModified(FakeDocument):
        def save(self, description: str) -> bool:
            self.saved.append(("save", description))
            self.isModified = True  # what a partial save would look like
            return True

    handler = _saving_handler(bound_handler, _StillModified("Plate", is_saved=True))

    assert handler.save_document()["is_modified"] is True


@pytest.mark.parametrize("name", [None, "", "   "])
def test_an_untitled_document_with_no_usable_name_is_refused(bound_handler, name):
    """The brief's trap: the tool will not choose a name or a folder for the caller.

    A whitespace-only name is the untitled case by any reading, and it must not reach
    ``saveAs``.
    """
    document = FakeDocument("Untitled")
    handler = _saving_handler(bound_handler, document)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.save_document(name=name)

    assert raised.value.error_kind == "INVALID_INPUT"
    assert "never been saved" in str(raised.value)
    assert document.saved == [], "a refusal must write nothing"


def test_a_checkpoint_with_no_active_document_says_so(bound_handler):
    handler = _saving_handler(bound_handler, None)

    assert handler._checkpoint("execute_code") == {
        "saved_before": False,
        "checkpoint_skipped": "there is no active document to save",
    }


def test_a_checkpoint_whose_save_raises_does_not_abort_the_call(bound_handler):
    """A save Fusion errors on must not turn the risky call into an untyped failure."""

    class _Raising(FakeDocument):
        def save(self, description: str) -> bool:
            raise RuntimeError("3 : the data folder is read-only")

    handler = _saving_handler(bound_handler, _Raising("Plate", is_saved=True))

    report = handler._checkpoint("execute_code")

    assert report["saved_before"] is False
    assert report["checkpoint_skipped"].startswith("the save failed:")


def test_an_untitled_document_is_saved_by_name_into_the_active_folder(bound_handler):
    document = FakeDocument("Untitled")
    handler = _saving_handler(bound_handler, document)

    reply = handler.save_document(name="Plate")

    (kind, name, folder, description, tag) = document.saved[0]
    assert (kind, name, description, tag) == ("saveAs", "Plate", "", "")
    assert folder.name == "MockFolder"
    assert reply["saved_as"] is True
    assert reply["name"] == "Plate"
    assert reply["folder"] == "MockFolder"


def test_a_checkpoint_saves_a_saved_document_and_says_so(bound_handler):
    document = FakeDocument("Plate", is_saved=True)
    handler = _saving_handler(bound_handler, document)

    assert handler._checkpoint("execute_code") == {"saved_before": True}
    assert document.saved == [("save", "checkpoint before execute_code")]


def test_a_checkpoint_on_an_untitled_document_reports_why_not_refuses(bound_handler):
    """A checkpoint that refused would be a new way for the risky call to fail."""
    document = FakeDocument("Untitled")
    handler = _saving_handler(bound_handler, document)

    report = handler._checkpoint("execute_code")

    assert report["saved_before"] is False
    assert "save_document" in report["checkpoint_skipped"]
    assert document.saved == []


def test_execute_code_reports_the_checkpoint_only_when_asked(bound_handler):
    document = FakeDocument("Plate", is_saved=True)
    handler = _saving_handler(bound_handler, document)

    without = handler.execute_code("1 + 1")
    with_checkpoint = handler.execute_code("1 + 1", checkpoint=True)

    assert "saved_before" not in without, "the default writes nothing"
    assert with_checkpoint["saved_before"] is True
    assert document.saved == [("save", "checkpoint before execute_code")]


def test_a_save_fusion_refuses_is_a_typed_refusal_not_a_success(bound_handler):
    """`save` and `saveAs` return a bool; reporting True regardless would tell a caller
    a save happened that Fusion refused."""
    document = FakeDocument("Plate", is_saved=True, save_returns=False)
    handler = _saving_handler(bound_handler, document)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.save_document()

    assert raised.value.error_kind == "FUSION_REFUSED"
    assert "did not save" in str(raised.value)


def test_a_checkpoint_fusion_refuses_reports_why_instead_of_aborting(bound_handler):
    document = FakeDocument("Plate", is_saved=True, save_returns=False)
    handler = _saving_handler(bound_handler, document)

    assert handler._checkpoint("execute_code") == {
        "saved_before": False,
        "checkpoint_skipped": "Fusion refused to save the document",
    }


def test_the_by_name_save_uses_the_active_folder_not_another(bound_handler):
    document = FakeDocument("Untitled")
    handler = _saving_handler(bound_handler, document)

    handler.save_document(name="Plate")

    (_kind, _name, folder, _description, _tag) = document.saved[0]
    assert folder is handler.app.data.activeFolder
    assert folder.name != handler.app.data.otherFolder.name


def test_an_untitled_document_with_no_data_folder_is_a_typed_refusal(bound_handler):
    document = FakeDocument("Untitled")
    handler = _saving_handler(bound_handler, document)
    handler.app.data.activeFolder = None

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.save_document(name="Plate")

    assert raised.value.error_kind == "WORKSPACE_UNAVAILABLE"
    assert document.saved == []


def test_no_active_document_is_a_typed_refusal(bound_handler):
    handler = _saving_handler(bound_handler, None)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.save_document()

    assert raised.value.error_kind == "NO_ACTIVE_DESIGN"


def test_a_name_on_an_already_saved_document_is_reported_as_ignored(bound_handler):
    document = FakeDocument("Plate", is_saved=True)
    handler = _saving_handler(bound_handler, document)

    reply = handler.save_document(name="Other")

    assert reply["saved_as"] is False
    assert reply["name_ignored"] == "Other"
    assert document.name == "Plate"


def test_an_untitled_save_fusion_refuses_is_a_typed_refusal(bound_handler):
    """The path every document this server creates takes: `saveAs` can refuse too."""
    document = FakeDocument("Untitled", save_returns=False)
    handler = _saving_handler(bound_handler, document)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.save_document(name="Plate")

    assert raised.value.error_kind == "FUSION_REFUSED"
    assert document.isSaved is False


def test_mock_and_the_handler_refuse_an_untitled_save_with_one_sentence(bound_handler):
    """Mock has no document to save; it must answer this refusal, not rehearse one."""
    handler = _saving_handler(bound_handler, FakeDocument("Untitled"))

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.save_document()

    refused = mock.mock_command("save_document", {})

    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)
    assert mock.mock_command("save_document", {"name": "Plate"})["saved_as"] is True


def test_as_name_branches_a_saved_document_into_its_own_folder(bound_handler):
    """The copy goes where the document already lives, not Fusion's active folder."""
    home = type("Folder", (), {"name": "HomeFolder"})()
    document = FakeDocument("Plate", is_saved=True)
    document.dataFile = FakeDataFile(home)
    handler = _saving_handler(bound_handler, document, folder="SomeOtherFolder")

    reply = handler.save_document(as_name="  Copy  ")

    assert document.saved == [("saveAs", "Copy", home, "", "")]
    assert document.name == "Copy"
    assert reply == {
        "saved": True,
        "name": "Copy",
        "folder": "HomeFolder",
        "saved_as": True,
        "is_modified": False,
    }


def test_as_name_saves_an_untitled_document_into_the_active_folder(bound_handler):
    """No dataFile yet, so the one folder the tool may use is activeFolder."""
    document = FakeDocument("Untitled")
    handler = _saving_handler(bound_handler, document)

    reply = handler.save_document(as_name="Copy")

    (kind, name, folder, description, tag) = document.saved[0]
    assert (kind, name, description, tag) == ("saveAs", "Copy", "", "")
    assert folder is handler.app.data.activeFolder
    assert reply == {
        "saved": True,
        "name": "Copy",
        "folder": "MockFolder",
        "saved_as": True,
        "is_modified": False,
    }


def test_a_blank_name_does_not_conflict_with_as_name(bound_handler):
    """Only a non-blank name is a second intent; whitespace is not a name."""
    home = type("Folder", (), {"name": "HomeFolder"})()
    document = FakeDocument("Plate", is_saved=True)
    document.dataFile = FakeDataFile(home)
    handler = _saving_handler(bound_handler, document)

    reply = handler.save_document(name="   ", as_name="Copy")

    assert reply["name"] == "Copy"
    assert "name_ignored" not in reply


def test_a_whitespace_name_on_a_saved_document_is_not_echoed_as_ignored(
    bound_handler,
):
    """The rule treats whitespace as no name; the reply must agree."""
    document = FakeDocument("Plate", is_saved=True)
    handler = _saving_handler(bound_handler, document)

    reply = handler.save_document(name="   ")

    assert reply["saved_as"] is False
    assert "name_ignored" not in reply


@pytest.mark.parametrize("as_name", ["", "   ", 5])
def test_a_blank_or_non_string_as_name_is_refused_and_writes_nothing(
    bound_handler, as_name
):
    home = type("Folder", (), {"name": "HomeFolder"})()
    document = FakeDocument("Plate", is_saved=True)
    document.dataFile = FakeDataFile(home)
    handler = _saving_handler(bound_handler, document)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.save_document(as_name=as_name)

    assert raised.value.error_kind == "INVALID_INPUT"
    assert document.saved == []
    refused = mock.mock_command("save_document", {"as_name": as_name})
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


@pytest.mark.parametrize("name", [5, ["Plate"]])
def test_a_non_string_name_is_refused_in_both_modes(bound_handler, name):
    """A non-string name used to reach ``.strip()`` and answer UNKNOWN, or be
    echoed as an ignored name; mock already answered a typed refusal."""
    home = type("Folder", (), {"name": "HomeFolder"})()
    document = FakeDocument("Plate", is_saved=True)
    document.dataFile = FakeDataFile(home)
    handler = _saving_handler(bound_handler, document)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.save_document(name=name)

    assert raised.value.error_kind == "INVALID_INPUT"
    assert document.saved == []
    refused = mock.mock_command("save_document", {"name": name})
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


def test_name_and_as_name_together_are_refused_and_write_nothing(bound_handler):
    document = FakeDocument("Plate", is_saved=True)
    handler = _saving_handler(bound_handler, document)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.save_document(name="One", as_name="Two")

    assert raised.value.error_kind == "INVALID_INPUT"
    assert "drop as_name" in raised.value.hints[0]
    assert document.saved == []
    refused = mock.mock_command("save_document", {"name": "One", "as_name": "Two"})
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


def test_as_name_is_refused_before_the_active_document_is_read(bound_handler):
    """A malformed argument outranks NO_ACTIVE_DESIGN, in both modes."""
    handler = _saving_handler(bound_handler, None)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.save_document(as_name="   ")

    assert raised.value.error_kind == "INVALID_INPUT"
    refused = mock.mock_command("save_document", {"as_name": "   "})
    assert refused["error_kind"] == raised.value.error_kind
    assert refused["error_message"] == str(raised.value)


def test_as_name_on_an_untitled_document_needs_an_active_folder(bound_handler):
    document = FakeDocument("Untitled")
    handler = _saving_handler(bound_handler, document)
    handler.app.data.activeFolder = None

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.save_document(as_name="Copy")

    assert raised.value.error_kind == "WORKSPACE_UNAVAILABLE"
    assert document.saved == []


def test_as_name_on_a_saved_document_with_no_parent_folder_is_refused(bound_handler):
    """The copy must not go somewhere the caller did not ask for."""
    document = FakeDocument("Plate", is_saved=True)
    document.dataFile = FakeDataFile(None)
    handler = _saving_handler(bound_handler, document)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.save_document(as_name="Copy")

    assert raised.value.error_kind == "WORKSPACE_UNAVAILABLE"
    assert document.saved == []


def test_as_name_on_a_saved_document_with_no_data_file_is_refused(bound_handler):
    """A saved document with no dataFile does not fall back to activeFolder."""
    document = FakeDocument("Plate", is_saved=True)
    handler = _saving_handler(bound_handler, document)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.save_document(as_name="Copy")

    assert raised.value.error_kind == "WORKSPACE_UNAVAILABLE"
    assert document.saved == []


def test_as_name_refuses_when_the_saved_documents_parent_folder_raises(bound_handler):
    """Reading parentFolder is guarded: a Fusion error is a typed refusal."""

    class _RaisingDataFile:
        """Duck-typed DataFile stub: only parentFolder is read, and it raises."""

        @property
        def parentFolder(self):
            raise RuntimeError("3 : the data folder is not available")

    document = FakeDocument("Plate", is_saved=True)
    document.dataFile = cast(FakeDataFile, _RaisingDataFile())
    handler = _saving_handler(bound_handler, document)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.save_document(as_name="Copy")

    assert raised.value.error_kind == "WORKSPACE_UNAVAILABLE"
    assert document.saved == []


class _UnreadableDataFileDocument(FakeDocument):
    """A document whose ``dataFile`` getter raises as Fusion's did after a save.

    Measured on 2707.1.38: after ``Document.saveAs`` returned true, reading
    ``doc.dataFile`` raised ``3 : Failed to get temporary file``.
    """

    @property
    def dataFile(self):
        raise RuntimeError("3 : Failed to get temporary file")

    @dataFile.setter
    def dataFile(self, _value):
        pass


def test_as_name_on_a_document_with_an_unreadable_data_file_is_refused(bound_handler):
    """A raising dataFile getter is the same answer as no folder, not UNKNOWN."""
    document = _UnreadableDataFileDocument("Plate", is_saved=True)
    handler = _saving_handler(bound_handler, document)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.save_document(as_name="Copy")

    assert raised.value.error_kind == "WORKSPACE_UNAVAILABLE"
    assert document.saved == []


def test_in_place_save_survives_an_unreadable_data_file_in_the_reply(bound_handler):
    """A successful save must not answer an error because the reply read failed."""
    document = _UnreadableDataFileDocument("Plate", is_saved=True)
    handler = _saving_handler(bound_handler, document)

    reply = handler.save_document()

    assert document.saved == [("save", "")]
    assert reply == {
        "saved": True,
        "name": "Plate",
        "folder": None,
        "saved_as": False,
        "is_modified": False,
    }


def test_as_name_save_survives_an_unreadable_data_file_in_the_reply(bound_handler):
    """The saveAs path hit live: saveAs returned true, then dataFile raised."""
    document = _UnreadableDataFileDocument("Untitled")
    handler = _saving_handler(bound_handler, document)

    reply = handler.save_document(as_name="Copy")

    assert document.saved == [("saveAs", "Copy", handler.app.data.activeFolder, "", "")]
    assert reply == {
        "saved": True,
        "name": "Copy",
        "folder": None,
        "saved_as": True,
        "is_modified": False,
    }


def test_an_as_name_save_fusion_refuses_is_a_typed_refusal(bound_handler):
    home = type("Folder", (), {"name": "HomeFolder"})()
    document = FakeDocument("Plate", is_saved=True, save_returns=False)
    document.dataFile = FakeDataFile(home)
    handler = _saving_handler(bound_handler, document)

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.save_document(as_name="Copy")

    assert raised.value.error_kind == "FUSION_REFUSED"
    assert document.saved == [("saveAs", "Copy", home, "", "")]
    assert document.name == "Plate", "a refused saveAs must not rename the document"


def test_mock_as_name_answers_the_handlers_reply(bound_handler):
    home = type("Folder", (), {"name": "HomeFolder"})()
    document = FakeDocument("Plate", is_saved=True)
    document.dataFile = FakeDataFile(home)
    handler = _saving_handler(bound_handler, document)

    add_in_reply = handler.save_document(as_name="  Copy  ")
    mock_reply = mock.mock_command("save_document", {"as_name": "  Copy  "})

    assert set(mock_reply) - {"ok", "mode"} == set(add_in_reply)
    for key in ("saved", "name", "saved_as", "is_modified"):
        assert mock_reply[key] == add_in_reply[key]
