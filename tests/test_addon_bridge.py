"""The bridge, constructed outside Fusion: the factory is the part that moved.

``_MainThreadHandler`` used to take ``adsk.core.CustomEventHandler`` as a base class at
import time, and annotate with ``adsk.core.Application`` in a module without
``from __future__ import annotations``.  Both now happen at construction, so this test
exists to prove the class is still wired to the bridge and still drains the queue.
"""

from __future__ import annotations

import threading
import time
import types

import pytest

from addon.server import event_bridge, fusion_api
from addon.server import hints as addon_hints
from tests.fakes.app import FakeApplication, FakeCustomEventHandler


@pytest.fixture(autouse=True)
def _bridge_base():
    """Give the adapter a ``core`` carrying the base class the bridge subclasses.

    ``EventBridge.__init__`` resolves ``adsk.core.CustomEventHandler`` at
    construction, so a test that builds a bridge outside Fusion supplies exactly that.
    If a core is already installed (a module-scoped ``handler_module``), the base class
    is added to it rather than replacing it: replacing would strip the rest of the
    fake API mid-module.
    """
    installed = fusion_api.__dict__.get("core")
    added = installed is None or not hasattr(installed, "CustomEventHandler")

    if installed is None:
        fusion_api.core = types.SimpleNamespace(
            CustomEventHandler=FakeCustomEventHandler
        )
    elif added:
        installed.CustomEventHandler = FakeCustomEventHandler

    yield

    if installed is None:
        fusion_api.__dict__.pop("core", None)
    elif added:
        delattr(installed, "CustomEventHandler")


class Handler:
    """A command handler with no Fusion behind it, standing in for the real one."""

    def __init__(self):
        self.commands: list = []

    def execute_command(self, command):
        self.commands.append(command)
        return {"ok": True, "ran": command["type"]}


class StubBridge:
    """Only what ``notify`` needs from the bridge: a queue to drain."""

    def __init__(self):
        self.drained = 0

    def drain_queue(self) -> None:
        self.drained += 1


def test_health_is_queued_where_ping_is_answered_on_the_spot():
    """The whole point of ``health``: it reaches the main thread, or it does not answer.

    ``ping`` returns from the HTTP handler thread before the queue is touched, which is
    why a wedged Fusion still says pong.  A queued ``health`` that nothing drains must
    *time out* - and the item must still be in the queue afterwards, which is what
    proves the command was not given the same fast path.
    """
    app = FakeApplication()
    handler = Handler()
    bridge = event_bridge.EventBridge(app, handler)
    try:
        assert bridge.submit({"type": "ping"})["result"] == {
            "ok": True,
            "status": "pong",
        }
        assert bridge.queue_depth() == 0

        reply = bridge.submit({"type": "health"}, timeout=0.05)

        assert reply["status"] == "error", reply
        assert reply["error_kind"] == "TIMEOUT", reply
        assert bridge.queue_depth() == 1, "health must be queued, not answered inline"
        assert handler.commands == [], "nothing drained the queue"
    finally:
        bridge.stop()


def test_the_event_handler_is_built_for_the_bridge_and_drains_its_queue():
    app = FakeApplication()
    handler = Handler()
    bridge = event_bridge.EventBridge(app, handler)
    try:
        (event_handler,) = app.events[0].handlers
        assert bridge._handler.bridge is bridge, (
            "the health command reads the queue through the handler's bridge"
        )
        bridge._queue.put(event_bridge.WorkItem({"type": "queued"}))

        event_handler.notify(None)

        assert handler.commands == [{"type": "queued"}]
    finally:
        bridge.stop()

    assert app.unregistered == [event_bridge.CUSTOM_EVENT_ID]


def test_the_factory_builds_a_subclass_of_the_base_it_is_given():
    class Base:
        def __init__(self):
            self.base_ran = True

    bridge = StubBridge()
    cls = event_bridge._handler_class(Base)
    instance = cls(bridge)

    assert issubclass(cls, Base)
    assert instance.base_ran is True

    instance.notify(None)
    assert bridge.drained == 1, "the handler reached the bridge it was given"


def test_submit_survives_a_failing_fire_because_the_timer_retries():
    """A dead ``fireCustomEvent`` must not fail the call: the timer picks it up.

    ``submit``'s own fire raises; the 200 ms timer fires again, and this time the
    faked application drains the queue the way Fusion's handler does on notify.  So
    the command still runs - a nudge that fails is not a lost command, which is the
    claim the ``suppress`` in ``submit`` exists to make.

    Which fire raises is decided by the calling thread, not by arrival order: a fire
    that happened to come from the timer first would put the raise inside
    ``_timer_loop``'s own ``suppress`` and leave ``submit``'s swallowed one untested.
    """
    app = FakeApplication()
    fires = []

    def flaky(event_id):
        fires.append(event_id)
        if threading.current_thread() is threading.main_thread():
            raise RuntimeError("no event")  # submit's own fire, always
        bridge.drain_queue()  # the timer's retry, standing in for Fusion's notify

    app.fireCustomEvent = flaky
    bridge = event_bridge.EventBridge(app, Handler())

    try:
        result = bridge.submit({"type": "noop"}, timeout=5.0)
    finally:
        bridge.stop()

    assert fires[0] == event_bridge.CUSTOM_EVENT_ID
    assert len(fires) >= 2, "the timer never retried the fire"
    assert result == {"ok": True, "ran": "noop"}


def test_drain_queue_records_a_base_exception_as_the_item_error():
    """A ``BaseException`` must not escape the main-thread drain.

    ``drain_queue`` caught only ``Exception``, so a ``SystemExit`` from a command
    unwound Fusion's custom-event callback and left the item with neither a result nor
    an error.  The last-resort ``BaseException`` catch records it as an add-in defect
    on the item instead.
    """

    class RaisingHandler(Handler):
        def execute_command(self, command):
            raise SystemExit(7)

    app = FakeApplication()
    bridge = event_bridge.EventBridge(app, RaisingHandler())
    try:
        item = event_bridge.WorkItem({"type": "execute_code"})
        bridge._queue.put(item)
        bridge.drain_queue()
    finally:
        bridge.stop()

    assert item.result is None
    assert item.error is not None
    assert item.error_kind == "INTERNAL_ERROR"
    assert "SystemExit" in item.error
    assert "Traceback" in item.error


def test_submit_answers_internal_error_when_a_base_exception_escapes():
    """The drain catch reaches ``submit`` as a typed envelope, not UNKNOWN."""

    class RaisingHandler(Handler):
        def execute_command(self, command):
            raise SystemExit(7)

    app = FakeApplication()
    bridge = event_bridge.EventBridge(app, RaisingHandler())

    def drain(event_id):
        bridge.drain_queue()

    app.fireCustomEvent = drain
    try:
        reply = bridge.submit({"type": "execute_code"}, timeout=5.0)
    finally:
        bridge.stop()

    assert reply["status"] == "error"
    assert reply["error_kind"] == "INTERNAL_ERROR"
    assert reply["hints"] == list(addon_hints._KIND_HINTS["INTERNAL_ERROR"])
    assert "SystemExit" in reply["message"]


def test_submit_answers_the_stop_message_when_the_bridge_stops():
    """A submit waiting when ``stop()`` cancels its item still gets an envelope.

    ``stop`` sets ``item.error`` without an ``error_kind``, which is the fallback
    classification branch beside the typed ``drain_queue`` one.
    """
    app = FakeApplication()
    bridge = event_bridge.EventBridge(app, Handler())
    result: dict = {}

    def wait():
        result.update(bridge.submit({"type": "noop"}, timeout=5.0))

    thread = threading.Thread(target=wait)
    thread.start()
    try:
        deadline = time.monotonic() + 2.0
        while bridge.queue_depth() == 0 and time.monotonic() < deadline:
            time.sleep(0.001)
        assert bridge.queue_depth() == 1, "submit never queued the command"
        bridge.stop()
        thread.join(timeout=5.0)
    finally:
        bridge.stop()

    assert not thread.is_alive()
    assert result["status"] == "error"
    assert result["error_kind"] == "UNKNOWN"
    assert result["message"] == "Add-in stopped before the command executed"
    assert result["hints"] == []


def test_a_result_less_command_answers_an_internal_error_envelope():
    """No result and no error is an add-in defect, not ``None`` on the wire.

    The old ``assert item.result is not None`` raised ``AssertionError`` here and
    vanished under ``python -O``, where ``submit`` handed ``None`` back to the HTTP
    thread.  The bridge owns an envelope either way.
    """

    class NoneHandler(Handler):
        def execute_command(self, command):
            return None

    app = FakeApplication()
    bridge = event_bridge.EventBridge(app, NoneHandler())

    def drain(event_id):
        bridge.drain_queue()

    app.fireCustomEvent = drain
    try:
        reply = bridge.submit({"type": "nothing"}, timeout=5.0)
    finally:
        bridge.stop()

    assert reply["status"] == "error"
    assert reply["error_kind"] == "INTERNAL_ERROR"
    assert reply["hints"] == [
        addon_hints._KIND_HINTS["INTERNAL_ERROR"][0],
        "Command nothing returned no result; report the command and check the "
        "add-in log.",
    ]
    assert "nothing" in reply["message"]


def test_a_permanently_dead_fire_times_out_instead_of_raising():
    """A nudge that never works is a timeout, not an exception at the caller.

    The item can never be drained here - the only thing that would drain it is the
    same ``fireCustomEvent``, and that raises every time - so ``timeout=0`` decides
    the result deterministically.  This is the caller-facing half of the ``suppress``:
    a dead nudge delays nothing, and what comes back is the envelope any unpicked-up
    command gets.
    """
    app = FakeApplication()

    def dead(event_id):  # named as ``FakeApplication.fireCustomEvent`` declares it
        raise RuntimeError("no event")

    app.fireCustomEvent = dead
    bridge = event_bridge.EventBridge(app, Handler())

    try:
        result = bridge.submit({"type": "noop"}, timeout=0)
    finally:
        bridge.stop()

    assert result["status"] == "error"
    assert result["error_kind"] == "TIMEOUT"
