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


def _pump_registered_events(app):
    """Deliver ``notify(None)`` the way Fusion's main-thread event pump does."""
    for event in list(app.events):
        for event_handler in list(event.handlers):
            event_handler.notify(None)


def _count_bridge_notifies(monkeypatch, app):
    """Record ``notify`` calls reaching the bridge handler registered on *app*."""
    (event_handler,) = app.events[0].handlers
    deliveries = []
    original_notify = event_handler.notify

    def notify(args):
        deliveries.append(args)
        original_notify(args)

    monkeypatch.setattr(event_handler, "notify", notify)
    return deliveries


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


def test_work_item_state_machine_only_cancels_pending_items():
    """A claimed item cannot be cancelled; a pending one can.

    The state machine is what makes the timeout decision race-free: timeout handling
    and ``drain_queue`` both decide under the item's lock, so a timeout either
    cancels a PENDING item (it never runs) or observes CLAIMED/RUNNING (it may run).
    """
    pending = event_bridge.WorkItem({"type": "extrude"})
    assert pending.state == event_bridge.WorkItem.PENDING
    assert pending.cancel("never ran") is True
    assert pending.state == event_bridge.WorkItem.CANCELLED
    assert pending.error == "never ran"
    assert pending.done.is_set()
    assert pending.claim() is False
    assert pending.state == event_bridge.WorkItem.CANCELLED

    timed_out = event_bridge.WorkItem({"type": "extrude"})
    assert timed_out.observe_timeout() == event_bridge.WorkItem.PENDING
    assert timed_out.state == event_bridge.WorkItem.CANCELLED

    unclaimed = event_bridge.WorkItem({"type": "extrude"})
    with pytest.raises(RuntimeError, match="pending"):
        unclaimed.start()
    assert unclaimed.state == event_bridge.WorkItem.PENDING

    claimed = event_bridge.WorkItem({"type": "extrude"})
    assert claimed.claim() is True
    assert claimed.state == event_bridge.WorkItem.CLAIMED
    assert claimed.observe_timeout() == event_bridge.WorkItem.CLAIMED
    assert claimed.state == event_bridge.WorkItem.CLAIMED
    assert claimed.cancel("too late") is False
    assert claimed.state == event_bridge.WorkItem.CLAIMED
    assert claimed.error is None
    claimed.start()
    assert claimed.state == event_bridge.WorkItem.RUNNING
    assert claimed.observe_timeout() == event_bridge.WorkItem.RUNNING
    assert claimed.state == event_bridge.WorkItem.RUNNING
    with pytest.raises(RuntimeError, match="running"):
        claimed.start()
    assert claimed.cancel("too late") is False
    claimed.finish()
    assert claimed.state == event_bridge.WorkItem.DONE
    assert claimed.done.is_set()
    assert claimed.observe_timeout() == event_bridge.WorkItem.DONE
    assert claimed.state == event_bridge.WorkItem.DONE

    abandoned = event_bridge.WorkItem({"type": "extrude"})
    abandoned.finish()
    assert abandoned.state == event_bridge.WorkItem.DONE
    assert abandoned.done.is_set()


def test_timeout_on_a_pending_item_cancels_it_before_it_ever_runs():
    """A still-PENDING item is cancelled, skipped, and reported as not applied.

    ``drain_queue`` has not claimed the item, so cancelling it under its lock makes
    the later drain skip it.  The client envelope says the mutation cannot have
    applied and names the state observed at timeout.
    """
    app = FakeApplication()
    handler = Handler()
    bridge = event_bridge.EventBridge(app, handler)
    try:
        reply = bridge.submit({"type": "extrude"}, timeout=0.05)

        assert reply["status"] == "error", reply
        assert reply["error_kind"] == "TIMEOUT", reply
        assert reply["may_have_applied"] is False, reply
        assert reply["state"] == "pending", reply
        hints = " ".join(reply["hints"]).lower()
        assert "cancel" in hints and "never ran" in hints, reply
        assert bridge.queue_depth() == 1
        assert handler.commands == []

        bridge.drain_queue()
        assert handler.commands == [], "a cancelled pending item must be skipped"
        assert bridge.queue_depth() == 0
    finally:
        bridge.stop()


def test_timeout_on_a_claimed_item_does_not_cancel_it(monkeypatch):
    """Barrier between the claim and the handler start: CLAIMED is not cancellable.

    The drain thread blocks in ``WorkItem.start`` after ``claim`` has moved the item
    out of PENDING.  The timeout must see CLAIMED, leave the item alone, and report
    that the mutation may still apply.
    """
    claimed = threading.Event()
    release = threading.Event()
    original_start = event_bridge.WorkItem.start

    def blocking_start(self):
        claimed.set()
        assert release.wait(timeout=5.0), "test never released the claimed barrier"
        original_start(self)

    monkeypatch.setattr(event_bridge.WorkItem, "start", blocking_start)

    app = FakeApplication()
    handler = Handler()
    bridge = event_bridge.EventBridge(app, handler)
    drainers: list[threading.Thread] = []
    drain_lock = threading.Lock()
    wait_results: list[bool] = []

    def fire(event_id):
        # Start the drain for the queued item and wait until it has claimed it, so
        # submit's timeout starts only once the item is CLAIMED and parked at the
        # barrier.  No timing dependence between the queue put and the drain.
        with drain_lock:
            if not drainers:
                thread = threading.Thread(target=bridge.drain_queue, daemon=True)
                drainers.append(thread)
                thread.start()
            wait_results.append(claimed.wait(timeout=5.0))

    app.fireCustomEvent = fire
    try:
        reply = bridge.submit({"type": "extrude"}, timeout=0.05)

        assert claimed.is_set(), "drain never claimed the item"
        assert reply["status"] == "error", reply
        assert reply["error_kind"] == "TIMEOUT_RUNNING", reply
        assert reply["may_have_applied"] is True, reply
        assert reply["state"] == "claimed", reply
        hints = " ".join(reply["hints"])
        assert "get_scene_info" in hints, reply
        assert handler.commands == [], "handler must not have started past the barrier"

        release.set()
        with drain_lock:
            threads = list(drainers)
            waits = list(wait_results)
        assert len(threads) == 1
        for thread in threads:
            thread.join(timeout=5.0)
            assert not thread.is_alive()
        assert waits and all(waits), "barrier wait timed out"
        assert handler.commands == [{"type": "extrude"}], (
            "a claimed item must still run after its timeout"
        )
    finally:
        release.set()
        bridge.stop()


def test_timeout_on_a_running_item_reports_that_it_may_have_applied():
    """A RUNNING handler is not stopped; the reply names its state and verify step.

    ``execute_command`` blocks after setting RUNNING, so the timeout can only observe
    RUNNING: the item is left alone, the handler runs to completion, and its result is
    discarded because the client already received TIMEOUT with ``may_have_applied``.
    """
    started = threading.Event()
    release = threading.Event()

    class BlockingHandler(Handler):
        def execute_command(self, command):
            self.commands.append(command)
            started.set()
            assert release.wait(timeout=5.0), "test never released the running handler"
            return {"status": "success", "result": {"ok": True}}

    app = FakeApplication()
    handler = BlockingHandler()
    bridge = event_bridge.EventBridge(app, handler)
    drainers: list[threading.Thread] = []
    drain_lock = threading.Lock()
    wait_results: list[bool] = []

    def fire(event_id):
        with drain_lock:
            if not drainers:
                thread = threading.Thread(target=bridge.drain_queue, daemon=True)
                drainers.append(thread)
                thread.start()
            wait_results.append(started.wait(timeout=5.0))

    app.fireCustomEvent = fire
    try:
        reply = bridge.submit({"type": "extrude"}, timeout=0.05)

        assert started.is_set(), "handler never started"
        assert reply["status"] == "error", reply
        assert reply["error_kind"] == "TIMEOUT_RUNNING", reply
        assert reply["may_have_applied"] is True, reply
        assert reply["state"] == "running", reply
        hints = " ".join(reply["hints"])
        assert "get_scene_info" in hints, reply
        assert "if this was a mutation" in reply["message"], reply
        assert "result" not in reply, "the timed-out result must be discarded"

        release.set()
        with drain_lock:
            threads = list(drainers)
            waits = list(wait_results)
        assert len(threads) == 1
        for thread in threads:
            thread.join(timeout=5.0)
            assert not thread.is_alive()
        assert waits and all(waits), "handler start wait timed out"
        assert handler.commands == [{"type": "extrude"}]
    finally:
        release.set()
        bridge.stop()


@pytest.mark.parametrize("error", [None, "late failure"])
def test_timeout_race_that_already_finished_returns_the_real_outcome(
    monkeypatch, error
):
    """A DONE race between the wait timeout and observe_timeout is not a TIMEOUT.

    If the main thread finishes the item just after ``done.wait`` gives up, the
    observed state is DONE and submit returns the item's real result or error.
    """
    app = FakeApplication()
    bridge = event_bridge.EventBridge(app, Handler())

    def finish_before_observe(self):
        if error is None:
            self.result = {
                "status": "success",
                "result": {"ok": True, "late": True},
            }
        else:
            self.error = error
            self.error_kind = "INTERNAL_ERROR"
        self.finish()
        return event_bridge.WorkItem.DONE

    monkeypatch.setattr(event_bridge.WorkItem, "observe_timeout", finish_before_observe)
    try:
        reply = bridge.submit({"type": "extrude"}, timeout=0)
    finally:
        bridge.stop()

    if error is None:
        assert reply == {
            "status": "success",
            "result": {"ok": True, "late": True},
        }
    else:
        assert reply["status"] == "error"
        assert reply["error_kind"] == "INTERNAL_ERROR"
        assert reply["message"] == error


def test_timeout_observing_a_cancelled_item_reports_that_it_never_ran(monkeypatch):
    """A pending item already cancelled (e.g. by stop) answers may_have_applied false.

    ``observe_timeout`` returns the state as observed before mutating; a CANCELLED
    reading means the item was cancelled while pending and never ran, so the timeout
    reply must say that rather than the generic "before it started" wording.
    """
    app = FakeApplication()
    bridge = event_bridge.EventBridge(app, Handler())

    def cancelled_before_observe(self):
        self.cancel("Add-in stopped before the command executed")
        return event_bridge.WorkItem.CANCELLED

    monkeypatch.setattr(
        event_bridge.WorkItem, "observe_timeout", cancelled_before_observe
    )
    try:
        reply = bridge.submit({"type": "extrude"}, timeout=0)
    finally:
        bridge.stop()

    assert reply["status"] == "error"
    assert reply["error_kind"] == "TIMEOUT"
    assert reply["may_have_applied"] is False
    assert reply["state"] == "cancelled"
    assert "cancelled while pending" in reply["message"]
    assert "never ran" in reply["message"]
    assert "before it started" not in reply["message"]


def test_stopping_with_an_already_cancelled_item_is_a_no_op():
    """``stop()`` cancels queued PENDING items; an already-cancelled one is left."""
    app = FakeApplication()
    bridge = event_bridge.EventBridge(app, Handler())
    item = event_bridge.WorkItem({"type": "extrude"})
    try:
        assert item.cancel("first cancellation") is True
        bridge._queue.put(item)
        bridge.stop()
        assert item.state == event_bridge.WorkItem.CANCELLED
        assert item.error == "first cancellation"
        assert item.done.is_set()
    finally:
        bridge.stop()


def test_do_events_during_a_command_does_not_run_a_queued_command_nested(monkeypatch):
    """A handler pumping events must not nest the next queued command inside it.

    ``adsk.doEvents()`` on the main thread pumps Fusion's event queue, which runs the
    bridge's own CustomEvent handler -> ``notify`` -> ``drain_queue``.  Without a
    re-entrancy guard the outer pass pops the next queued item and runs it mid-command,
    breaking FIFO order and leaving the outer command's state polluted.
    """
    app = FakeApplication()
    order = []

    class ReentrantHandler(Handler):
        def execute_command(self, command):
            self.commands.append(command)
            if command["type"] == "first":
                order.append("first-start")
                fusion_api.doEvents()
                order.append("first-end")
            else:
                order.append("second-start")
                order.append("second-end")
            return {"ok": True, "ran": command["type"]}

    monkeypatch.setattr(
        fusion_api, "doEvents", lambda: _pump_registered_events(app), raising=False
    )
    handler = ReentrantHandler()
    bridge = event_bridge.EventBridge(app, handler)
    deliveries = _count_bridge_notifies(monkeypatch, app)
    try:
        first = event_bridge.WorkItem({"type": "first"})
        second = event_bridge.WorkItem({"type": "second"})
        bridge._queue.put(first)
        bridge._queue.put(second)

        bridge.drain_queue()
    finally:
        bridge.stop()

    assert len(deliveries) >= 1, "doEvents never re-entered the bridge handler"
    assert order == ["first-start", "first-end", "second-start", "second-end"]
    assert handler.commands == [{"type": "first"}, {"type": "second"}]
    assert first.state == event_bridge.WorkItem.DONE
    assert second.state == event_bridge.WorkItem.DONE


def test_a_nested_command_cannot_land_inside_another_commands_delta_window(monkeypatch):
    """A nested B would change the design between A's before/after readings.

    Command A reads the state, calls ``doEvents``, then reads it again to compute its
    delta.  If B can run inside that window the delta reports B's change as A's.
    """
    app = FakeApplication()
    counts = {"bodies": 1}
    observed = {}

    class SnapshotHandler(Handler):
        def execute_command(self, command):
            self.commands.append(command)
            if command["type"] == "mutate":
                before = counts["bodies"]
                fusion_api.doEvents()
                after = counts["bodies"]
                observed["delta"] = after - before
                return {
                    "ok": True,
                    "deltas": {"body_count_delta": after - before},
                }
            counts["bodies"] += 1
            return {"ok": True, "body_count": counts["bodies"]}

    monkeypatch.setattr(
        fusion_api, "doEvents", lambda: _pump_registered_events(app), raising=False
    )
    handler = SnapshotHandler()
    bridge = event_bridge.EventBridge(app, handler)
    deliveries = _count_bridge_notifies(monkeypatch, app)
    try:
        bridge._queue.put(event_bridge.WorkItem({"type": "mutate"}))
        bridge._queue.put(event_bridge.WorkItem({"type": "other"}))

        bridge.drain_queue()
    finally:
        bridge.stop()

    assert len(deliveries) >= 1, "doEvents never re-entered the bridge handler"
    assert observed["delta"] == 0, "the second command ran inside the first's window"
    assert counts["bodies"] == 2
    assert handler.commands == [{"type": "mutate"}, {"type": "other"}]


def test_a_second_drain_while_a_pass_is_running_returns_without_running_work(
    monkeypatch,
):
    """A drain call made while another pass holds the bridge must not block or run.

    The first pass is parked inside its handler; a second ``drain_queue()`` runs in a
    worker thread so a blocking acquire fails the test instead of hanging the suite.
    It must return without touching the queued item, which stays PENDING until a later
    pass.  The budget is set to zero so the outer pass stops before the remainder.
    """
    monkeypatch.setattr(event_bridge, "DRAIN_BUDGET_S", 0.0, raising=False)
    app = FakeApplication()
    started = threading.Event()
    release = threading.Event()
    probe_errors: list = []
    probe_done = threading.Event()

    class BlockingHandler(Handler):
        def execute_command(self, command):
            self.commands.append(command)
            if command["type"] == "first":
                started.set()
                assert release.wait(timeout=5.0), "test never released the first item"
            return {"ok": True, "ran": command["type"]}

    handler = BlockingHandler()
    bridge = event_bridge.EventBridge(app, handler)
    first = event_bridge.WorkItem({"type": "first"})
    second = event_bridge.WorkItem({"type": "second"})
    bridge._queue.put(first)
    drainer = threading.Thread(target=bridge.drain_queue, daemon=True)
    drainer.start()

    def probe_drain():
        try:
            bridge.drain_queue()
        except BaseException as exc:
            probe_errors.append(exc)
        finally:
            probe_done.set()

    probe = threading.Thread(target=probe_drain, daemon=True)
    try:
        assert started.wait(timeout=5.0), "first pass never started the first item"
        bridge._queue.put(second)

        probe.start()
        probe.join(timeout=2.0)

        assert not probe.is_alive(), (
            "a second drain blocked while another pass held the bridge"
        )
        assert probe_done.is_set()
        assert probe_errors == []
        assert handler.commands == [{"type": "first"}]
        assert second.state == event_bridge.WorkItem.PENDING
        assert bridge.queue_depth() == 1
    finally:
        release.set()
        drainer.join(timeout=5.0)
        probe.join(timeout=2.0)
    try:
        assert not drainer.is_alive()
        assert handler.commands == [{"type": "first"}]
        assert second.state == event_bridge.WorkItem.PENDING

        bridge.drain_queue()

        assert handler.commands == [{"type": "first"}, {"type": "second"}]
        assert second.state == event_bridge.WorkItem.DONE
    finally:
        bridge.stop()


def test_a_drain_pass_stops_at_the_budget_and_leaves_the_remainder_queued(monkeypatch):
    """One pass handles a bounded number of items; later passes pick up the rest."""
    monkeypatch.setattr(event_bridge, "DRAIN_BUDGET_S", 0.0, raising=False)
    app = FakeApplication()
    handler = Handler()
    bridge = event_bridge.EventBridge(app, handler)
    items = [event_bridge.WorkItem({"type": f"cmd{i}"}) for i in range(3)]
    try:
        for item in items:
            bridge._queue.put(item)

        bridge.drain_queue()

        assert [c["type"] for c in handler.commands] == ["cmd0"]
        assert bridge.queue_depth() == 2
        assert [item.state for item in items] == [
            event_bridge.WorkItem.DONE,
            event_bridge.WorkItem.PENDING,
            event_bridge.WorkItem.PENDING,
        ]

        bridge.drain_queue()
        bridge.drain_queue()

        assert [c["type"] for c in handler.commands] == ["cmd0", "cmd1", "cmd2"]
        assert bridge.queue_depth() == 0
        assert all(item.state == event_bridge.WorkItem.DONE for item in items)
    finally:
        bridge.stop()


def test_a_drain_pass_stops_at_the_item_cap_and_leaves_the_remainder_queued(
    monkeypatch,
):
    """The item cap bounds a pass even when the wall-time budget is generous."""
    monkeypatch.setattr(event_bridge, "DRAIN_BUDGET_S", 60.0, raising=False)
    monkeypatch.setattr(event_bridge, "DRAIN_MAX_ITEMS", 2, raising=False)
    app = FakeApplication()
    handler = Handler()
    bridge = event_bridge.EventBridge(app, handler)
    items = [event_bridge.WorkItem({"type": f"cmd{i}"}) for i in range(3)]
    try:
        for item in items:
            bridge._queue.put(item)

        bridge.drain_queue()

        assert [c["type"] for c in handler.commands] == ["cmd0", "cmd1"]
        assert bridge.queue_depth() == 1
        assert [item.state for item in items] == [
            event_bridge.WorkItem.DONE,
            event_bridge.WorkItem.DONE,
            event_bridge.WorkItem.PENDING,
        ]

        bridge.drain_queue()

        assert [c["type"] for c in handler.commands] == ["cmd0", "cmd1", "cmd2"]
        assert bridge.queue_depth() == 0
        assert all(item.state == event_bridge.WorkItem.DONE for item in items)
    finally:
        bridge.stop()


def test_a_single_command_longer_than_the_budget_still_finishes_in_one_pass(
    monkeypatch,
):
    """The budget is checked between items, so one long command runs to DONE."""
    monkeypatch.setattr(event_bridge, "DRAIN_BUDGET_S", 0.0, raising=False)
    app = FakeApplication()
    handler = Handler()
    bridge = event_bridge.EventBridge(app, handler)
    item = event_bridge.WorkItem({"type": "slow"})
    try:
        bridge._queue.put(item)

        bridge.drain_queue()

        assert item.state == event_bridge.WorkItem.DONE
        assert item.result == {"ok": True, "ran": "slow"}
        assert handler.commands == [{"type": "slow"}]
        assert bridge.queue_depth() == 0
    finally:
        bridge.stop()


def test_fake_runtime_do_events_pumps_registered_custom_event_handlers():
    """The fake ``adsk.doEvents`` runs the bridge handler registered on the fake app."""
    from tests.fakes.runtime import fake_runtime

    with fake_runtime():
        app = FakeApplication.get()
        handler = Handler()
        bridge = event_bridge.EventBridge(app, handler)
        try:
            bridge._queue.put(event_bridge.WorkItem({"type": "via-do-events"}))

            fusion_api.doEvents()

            assert handler.commands == [{"type": "via-do-events"}]
            assert bridge.queue_depth() == 0
        finally:
            bridge.stop()


def test_fake_runtime_do_events_is_a_no_op_with_no_registered_handler():
    """Most handler tests never register an event, so doEvents must stay harmless."""
    from tests.fakes.runtime import fake_runtime

    with fake_runtime():
        app = FakeApplication.get()
        assert app.events == []

        fusion_api.doEvents()

        assert app.events == []


def test_the_default_queue_wait_is_ten_seconds_and_a_short_timeout_caps_it(monkeypatch):
    """The queue budget defaults to min(timeout, 10 s), so a short-bound call is not
    stretched to a 10 s wait behind other commands."""
    assert event_bridge.QUEUE_WAIT_TIMEOUT_S == 10.0
    app = FakeApplication()
    bridge = event_bridge.EventBridge(app, Handler())
    try:
        monkeypatch.setattr(event_bridge, "QUEUE_WAIT_TIMEOUT_S", 0.05)
        started = time.monotonic()
        reply = bridge.submit({"type": "noop"}, timeout=5.0)
        elapsed = time.monotonic() - started
        assert reply["status"] == "error"
        assert reply["error_kind"] == "TIMEOUT"
        assert elapsed < 1.0, "queue wait was not capped by QUEUE_WAIT_TIMEOUT_S"
        assert reply["queued_s"] >= 0.04
        assert reply["elapsed_s"] == 0.0
    finally:
        bridge.stop()

    app = FakeApplication()
    bridge = event_bridge.EventBridge(app, Handler())
    try:
        monkeypatch.setattr(event_bridge, "QUEUE_WAIT_TIMEOUT_S", 5.0)
        started = time.monotonic()
        reply = bridge.submit({"type": "noop"}, timeout=0.05)
        elapsed = time.monotonic() - started
        assert reply["status"] == "error"
        assert reply["error_kind"] == "TIMEOUT"
        assert elapsed < 1.0, "a short timeout must cap the queue wait below 5 s"
    finally:
        bridge.stop()


def test_pending_timeout_reports_queue_wait_and_zero_execution_in_fields_and_message():
    app = FakeApplication()
    handler = Handler()
    bridge = event_bridge.EventBridge(app, handler)
    try:
        reply = bridge.submit({"type": "extrude"}, timeout=5.0, queue_timeout=0.05)
        assert reply["error_kind"] == "TIMEOUT"
        assert reply["may_have_applied"] is False
        assert reply["queued_s"] >= 0.04
        assert reply["elapsed_s"] == 0.0
        assert f"queued {reply['queued_s']:.3f}s" in reply["message"]
        assert "elapsed 0.000s" in reply["message"]
    finally:
        bridge.stop()


class _FakeClock:
    def __init__(self, start: float = 100.0):
        self.now = start

    def __call__(self) -> float:
        return self.now


class _ScriptedDone(threading.Event):
    """A ``done`` event driven by the test instead of the wall clock."""

    def __init__(self, item, clock, steps):
        super().__init__()
        self.item = item
        self.clock = clock
        self.steps = list(steps)
        self.waits: list[float | None] = []

    def wait(self, timeout=None):
        self.waits.append(timeout)
        step = self.steps.pop(0) if self.steps else None
        if step is not None:
            step(self, timeout)
        return super().wait(0)


def _scripted_work_items(monkeypatch, clock, steps):
    """Make ``submit`` use scripted done events and a controlled monotonic clock."""
    monkeypatch.setattr(
        event_bridge,
        "time",
        types.SimpleNamespace(monotonic=clock, sleep=time.sleep),
    )

    class ScriptedWorkItem(event_bridge.WorkItem):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.done = _ScriptedDone(self, clock, steps)

    monkeypatch.setattr(event_bridge, "WorkItem", ScriptedWorkItem)


def test_execution_budget_starts_at_start_not_at_enqueue(monkeypatch):
    """The execution clock runs from start(), so queue wait does not consume it."""
    clock = _FakeClock()
    seen_waits: list[float] = []

    def during_queue_wait(done, timeout):
        seen_waits.append(timeout)
        clock.now += 0.2
        assert done.item.claim() is True
        done.item.start()
        clock.now += 0.3

    def during_execution_wait(done, timeout):
        seen_waits.append(timeout)
        clock.now += timeout

    _scripted_work_items(monkeypatch, clock, [during_queue_wait, during_execution_wait])
    app = FakeApplication()
    bridge = event_bridge.EventBridge(app, Handler())
    app.fireCustomEvent = lambda event_id: None
    try:
        reply = bridge.submit({"type": "extrude"}, timeout=1.0, queue_timeout=0.5)
    finally:
        bridge.stop()

    assert seen_waits == [pytest.approx(0.5), pytest.approx(0.7)]
    assert reply["status"] == "error", reply
    assert reply["error_kind"] == "TIMEOUT_RUNNING", reply
    assert reply["state"] == "running", reply
    assert reply["queued_s"] == 0.2, reply
    assert reply["elapsed_s"] == 1.0, reply
    assert "queued 0.200s" in reply["message"], reply
    assert "elapsed 1.000s" in reply["message"], reply


def test_claimed_before_start_uses_claimed_at_as_execution_origin(monkeypatch):
    """A CLAIMED item observed before start() still gets a deterministic budget."""
    clock = _FakeClock()
    seen_waits: list[float] = []

    def during_queue_wait(done, timeout):
        seen_waits.append(timeout)
        clock.now += 0.1
        assert done.item.claim() is True
        clock.now += 0.3

    def during_execution_wait(done, timeout):
        seen_waits.append(timeout)
        clock.now += timeout

    _scripted_work_items(monkeypatch, clock, [during_queue_wait, during_execution_wait])
    app = FakeApplication()
    bridge = event_bridge.EventBridge(app, Handler())
    app.fireCustomEvent = lambda event_id: None
    try:
        reply = bridge.submit({"type": "extrude"}, timeout=0.6, queue_timeout=0.4)
    finally:
        bridge.stop()

    assert seen_waits == [pytest.approx(0.4), pytest.approx(0.3)]
    assert reply["error_kind"] == "TIMEOUT_RUNNING", reply
    assert reply["state"] == "claimed", reply
    assert reply["queued_s"] == 0.1, reply
    assert reply["elapsed_s"] == 0.6, reply
    assert "queued 0.100s" in reply["message"], reply
    assert "elapsed 0.600s" in reply["message"], reply


def test_remaining_execution_s_tracks_the_current_command_and_clears_after():
    app = FakeApplication()
    started = threading.Event()
    release = threading.Event()

    class BlockingHandler(Handler):
        def execute_command(self, command):
            self.commands.append(command)
            started.set()
            assert release.wait(timeout=5.0)
            return {"ok": True}

    bridge = event_bridge.EventBridge(app, BlockingHandler())
    app.fireCustomEvent = lambda event_id: None
    assert bridge.remaining_execution_s() is None
    drainer = threading.Thread(target=bridge.drain_queue, daemon=True)
    bridge._queue.put(event_bridge.WorkItem({"type": "extrude"}, execution_timeout=0.5))
    drainer.start()
    try:
        assert started.wait(timeout=2.0)
        first = bridge.remaining_execution_s()
        assert first is not None and 0.0 < first <= 0.5, first
        time.sleep(0.05)
        second = bridge.remaining_execution_s()
        assert second is not None and second < first, (first, second)
    finally:
        release.set()
        drainer.join(timeout=5.0)
        bridge.stop()
    assert bridge.remaining_execution_s() is None


def test_health_during_a_running_command_answers_from_the_watchdog_without_queueing():
    app = FakeApplication()
    started = threading.Event()
    release = threading.Event()

    class BlockingHandler(Handler):
        def execute_command(self, command):
            self.commands.append(command)
            started.set()
            assert release.wait(timeout=5.0)
            return {"ok": True}

    handler = BlockingHandler()
    bridge = event_bridge.EventBridge(app, handler)
    app.fireCustomEvent = lambda event_id: None
    drainer = threading.Thread(target=bridge.drain_queue, daemon=True)
    bridge._queue.put(event_bridge.WorkItem({"type": "extrude"}))
    drainer.start()
    try:
        assert started.wait(timeout=2.0)
        reply = bridge.submit({"type": "health"}, timeout=0.05)
        deadline = time.monotonic() + 2.0
        while True:
            later = bridge.submit({"type": "health"}, timeout=0.05)
            if later["result"]["elapsed_s"] > reply["result"]["elapsed_s"]:
                break
            assert time.monotonic() < deadline, "elapsed_s never grew while running"
            time.sleep(0.002)
    finally:
        release.set()
        drainer.join(timeout=5.0)
        bridge.stop()

    assert reply["status"] == "success", reply
    result = reply["result"]
    assert result["ok"] is True
    assert result["busy"] is True
    assert result["current_command"] == "extrude"
    assert result["main_thread_answered"] is False
    assert result["elapsed_s"] >= 0.0
    assert result["queue_depth"] == 0
    assert result["app_version"] is None
    assert result["active_document"] is None
    assert handler.commands == [{"type": "extrude"}]


def test_current_command_clears_after_a_handler_exception():
    """A raising handler must not leave health reporting busy forever."""

    class RaisingHandler(Handler):
        def execute_command(self, command):
            raise RuntimeError("boom")

    app = FakeApplication()
    bridge = event_bridge.EventBridge(app, RaisingHandler())
    app.fireCustomEvent = lambda event_id: bridge.drain_queue()
    try:
        failed = bridge.submit({"type": "extrude"}, timeout=1.0)
        assert failed["status"] == "error", failed
        assert bridge.remaining_execution_s() is None
        assert bridge._current_command is None

        app.fireCustomEvent = lambda event_id: None
        health = bridge.submit({"type": "health"}, timeout=0.05)
        queued_depth = bridge.queue_depth()
    finally:
        bridge.stop()

    assert health["status"] == "error", health
    assert health["error_kind"] == "TIMEOUT", health
    assert queued_depth == 1


def test_busy_health_reports_the_last_main_thread_health_values():
    app = FakeApplication()
    started = threading.Event()
    release = threading.Event()

    class BlockingHandler(Handler):
        def execute_command(self, command):
            self.commands.append(command)
            started.set()
            assert release.wait(timeout=5.0)
            return {"ok": True}

    handler = BlockingHandler()
    bridge = event_bridge.EventBridge(app, handler)
    app.fireCustomEvent = lambda event_id: None
    bridge.remember_health(
        {
            "app_version": "2706.1.17",
            "active_document": "Plate",
            "queue_depth": 0,
        }
    )
    drainer = threading.Thread(target=bridge.drain_queue, daemon=True)
    bridge._queue.put(event_bridge.WorkItem({"type": "extrude"}))
    drainer.start()
    try:
        assert started.wait(timeout=2.0)
        reply = bridge.submit({"type": "health"}, timeout=0.05)
    finally:
        release.set()
        drainer.join(timeout=5.0)
        bridge.stop()

    result = reply["result"]
    assert result["busy"] is True
    assert result["app_version"] == "2706.1.17"
    assert result["active_document"] == "Plate"
