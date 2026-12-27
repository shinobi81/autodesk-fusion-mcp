"""``Application.importManager``: the STEP import path measured on 2707.1.23.

The add-in calls ``createSTEPImportOptions(filename)`` and then
``importToTarget2(options, target)``.  Measured through ``execute_code`` on Fusion
2707.1.23: the second call returns an ``ObjectCollection`` holding one ``Occurrence``
(the imported component, holding the file's bodies), placed inside the target
component's own occurrences - a root import adds a root occurrence, a named component
adds a nested one.  Both calls take what Fusion's binding takes:

    createSTEPImportOptions(filename: str) -> STEPImportOptions
    importToTarget2(importOptions, target: Component) -> ObjectCollection

``importToTarget`` (the bool-returning sibling) is deliberately absent: the handler
uses ``importToTarget2`` because the created occurrence is what its reply names, and a
handler that reached for the bool version must fail here as it would have nothing to
report.
"""

from __future__ import annotations

from tests.fakes.bodies import FakeBody, FakeBoundingBox
from tests.fakes.collection import FakeItemCollection
from tests.fakes.design import FakeComponent, FakeOccurrence


class FakeSTEPImportOptions:
    """``adsk.core.STEPImportOptions``: only the two members Fusion's stub gives it."""

    def __init__(self, filename: str):
        self.filename = filename
        self.isViewFit = True


class FakeImportManager:
    """What ``app.importManager`` answers for a STEP import in this suite."""

    def __init__(
        self,
        bodies: list[FakeBody] | None = None,
        component_name: str = "Imported1",
        occurrence_name: str = "Imported1:1",
        fail: Exception | None = None,
        empty: bool = False,
    ):
        self.bodies = (
            list(bodies)
            if bodies is not None
            else [
                FakeBody(
                    "Body1",
                    bounding_box=FakeBoundingBox((0.0, 0.0, 0.0), (2.0, 1.0, 0.5)),
                )
            ]
        )
        self.component_name = component_name
        self.occurrence_name = occurrence_name
        #: A RuntimeError the fake raises from ``importToTarget2`` - what Fusion raises
        #: for a missing or corrupt STEP (measured: "2 : InternalValidationError :
        #: pResult").
        self.fail = fail
        #: ``importToTarget2`` returning an empty collection, the shape a file Fusion
        #: imports nothing from would have.
        self.empty = empty
        self.options_seen: list[FakeSTEPImportOptions] = []
        self.imports: list[tuple[str, str]] = []

    def createSTEPImportOptions(self, filename) -> FakeSTEPImportOptions:
        if not isinstance(filename, str):
            raise TypeError(
                "Wrong number or type of arguments for overloaded function "
                "'ImportManager_createSTEPImportOptions'"
            )
        options = FakeSTEPImportOptions(filename)
        self.options_seen.append(options)
        return options

    def importToTarget2(self, importOptions, target):
        if not isinstance(importOptions, FakeSTEPImportOptions):
            raise TypeError(
                f"importToTarget2 takes STEPImportOptions, not "
                f"{type(importOptions).__name__}"
            )
        if not hasattr(target, "occurrences"):
            raise TypeError(
                f"importToTarget2 takes a Component, not {type(target).__name__}"
            )
        self.imports.append((importOptions.filename, target.name))
        if self.fail is not None:
            raise self.fail
        if self.empty:
            return FakeItemCollection([])
        component = FakeComponent(self.component_name, bodies=self.bodies)
        occurrence = FakeOccurrence(component)
        occurrence.fullPathName = self.occurrence_name
        target.occurrences.add(occurrence)
        return FakeItemCollection([occurrence])
