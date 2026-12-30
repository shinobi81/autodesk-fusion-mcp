"""``adsk.core.Application``, as far as the bridge and ``CommandHandler`` reach it.

The bridge registers a custom event, fires it, and unregisters it;
``CommandHandler.__init__`` reads ``Application.get()`` and ``app.userInterface``.
Nothing here models a document: a handler under test gets its design from a fixture, and
an invented ``activeProduct`` would change what ``_snapshot`` reports.
"""

from __future__ import annotations

import types
from typing import Any, ClassVar
from weakref import WeakSet

from .appearance import FakeMaterialLibraries


class FakeCustomEvent:
    """``adsk.core.CustomEvent``: the handler list the bridge adds to and drops from."""

    def __init__(self):
        self.handlers: list = []

    def add(self, handler) -> None:
        self.handlers.append(handler)

    def remove(self, handler) -> None:
        self.handlers.remove(handler)


class FakeCustomEventHandler:
    """``adsk.core.CustomEventHandler``: the base the bridge subclasses at construction.

    It lives on ``adsk.core``, not on the application, which is why a test that builds
    an ``EventBridge`` outside Fusion has to put it there - the adapter resolves it
    lazily.
    """


class FakeApplication:
    """``adsk.core.Application``: an event registry and a UI, no document.

    ``get()`` is memoised because Fusion's is: ``CommandHandler.__init__`` and the
    bridge share one session object, so a fake that minted a new one per call would
    let a reloaded handler be wired to an application the bridge knows nothing about.
    """

    # Installed by a test that needs a document (``tests/fakes/document.py``); a
    # missing one is the absence this fake is built around, so there is no default.
    # ``Any`` because a test assigns it, and importing the fake document here would
    # put this module in the import cycle it deliberately avoids.
    documents: Any

    _instance: "FakeApplication | None" = None
    #: Live applications constructed since the last reset, weakly held so old test
    #: apps are not retained and cannot be pumped later by a stale reference.
    _instances: ClassVar[WeakSet["FakeApplication"]] = WeakSet()

    def __init__(self):
        self.userInterface = types.SimpleNamespace()
        #: `health` reads both: the version Fusion is running, and whether a document is
        #: open.  ``None`` is the state a bare session is in, not a guess.
        self.version = "2706.1.17"
        self.activeDocument = None
        #: ``None`` on purpose — ``_snapshot`` then reports no deltas, which is what
        #: every existing handler test already sees.
        self.activeProduct = None
        self.events: list[FakeCustomEvent] = []
        #: Registered (event id, event) pairs; unregister drops them, so ``doEvents``
        #: pumps only events Fusion still has registered.
        self._registered_events: list[tuple[str, FakeCustomEvent]] = []
        self.unregistered: list[str] = []
        #: Fusion's appearance/material libraries. Empty, not invented: which
        #: libraries an install ships is not measured here, so a test that reaches
        #: ``set_appearance`` supplies its own.
        self.materialLibraries = FakeMaterialLibraries()
        FakeApplication._instances.add(self)

    @staticmethod
    def get() -> "FakeApplication":
        if FakeApplication._instance is None:
            FakeApplication._instance = FakeApplication()
        return FakeApplication._instance

    @classmethod
    def reset(cls) -> None:
        """Forget the session instance - ``install()`` calls this per fixture."""
        cls._instance = None
        cls._instances.clear()

    def registerCustomEvent(self, event_id: str) -> FakeCustomEvent:
        event = FakeCustomEvent()
        self.events.append(event)
        self._registered_events.append((event_id, event))
        return event

    def fireCustomEvent(self, event_id: str) -> None:
        """Nothing to record: firing the event is a nudge, not the dispatch itself."""

    def unregisterCustomEvent(self, event_id: str) -> None:
        """Remove every registration for *event_id*.

        One unregister drops all handlers registered under that id, so two
        simultaneous bridges on one app would unregister each other; the fake keeps
        a list of id/event pairs instead of refusing a duplicate id.
        """
        self.unregistered.append(event_id)
        self._registered_events = [
            (registered_id, event)
            for registered_id, event in self._registered_events
            if registered_id != event_id
        ]

    def pump_custom_events(self) -> None:
        """Run every registered handler the way Fusion's main-thread pump does.

        A snapshot of the handler list is taken because a handler may remove itself
        (``EventBridge.stop``).  With no event registered this is a no-op.
        """
        for _, event in list(self._registered_events):
            for handler in list(event.handlers):
                handler.notify(None)

    @classmethod
    def pump_all_custom_events(cls) -> None:
        """``adsk.doEvents()`` for the fake runtime: pump every live fake app."""
        for app in list(cls._instances):
            app.pump_custom_events()
