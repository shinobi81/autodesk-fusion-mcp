"""
EventBridge — dispatches work from request threads to Fusion's main thread.

Uses adsk.core.CustomEvent + a thread-safe queue so all Fusion API calls
happen on the main thread.  A 200 ms backup timer fires the custom event
periodically in case fireCustomEvent from a daemon thread is unreliable.
A drain pass is guarded against re-entry (a handler pumping adsk.doEvents()
re-enters notify) and bounded by DRAIN_BUDGET_S / DRAIN_MAX_ITEMS so Fusion's
message pump is not starved.

A submit waits in two separate budgets: QUEUE_WAIT_TIMEOUT_S (default, capped
by the call's timeout) for the item to start, then the call's own execution
``timeout`` measured from that start.  Timeout envelopes report ``queued_s``
and ``elapsed_s``.  While a command owns the main thread, ``health`` is
answered by a bridge watchdog without queueing.
"""

from __future__ import annotations

import queue
import threading
import time
import traceback
from contextlib import suppress
from typing import Protocol

from . import fusion_api as adsk
from . import get_logger
from . import hints as _hints

log = get_logger("bridge")

CUSTOM_EVENT_ID = "AutodeskFusionMCP_BridgeEvent"
TIMER_INTERVAL_MS = 200  # backup polling interval

#: One ``drain_queue`` pass stops once this much wall time has been spent (checked
#: between items, so a single longer command always finishes) or ``DRAIN_MAX_ITEMS``
#: items have been handled.  Leftover items stay queued for the 200 ms backup timer or
#: the next ``notify``, so a flood of commands cannot starve Fusion's message pump.
DRAIN_BUDGET_S = 1.0
DRAIN_MAX_ITEMS = 64

#: How long ``submit`` waits for an item to leave the queue before giving up and
#: cancelling it (or, if it has already started, switching to the execution budget).
#: The default is ``min(timeout, QUEUE_WAIT_TIMEOUT_S)`` so a short-bound call like
#: ``health`` does not wait 10 s behind other commands.  Worst case for an ordinary
#: call is 10 + 30 = 40 s, inside the Python client's 45 s timeout.
QUEUE_WAIT_TIMEOUT_S = 10.0

#: The modules under ``server/`` that declare command methods, in reload order:
#: anything the next module inherits from first, ``command_handler`` last, because a
#: module re-executed after its importer leaves the importer holding the old class.
#: The add-in cannot import ``scripts/reload_addin.py``, so this is its own copy of
#: that list; ``tests/test_reload_addin.py`` fails when the two disagree.
COMMAND_MODULES = (
    "handler_base",
    "handler_assembly",
    "handler_sketch",
    "handler_features",
    "handler_surface",
    "handler_primitives",
    "handler_scene",
    "handler_export",
    "handler_cam",
    "command_handler",
)

#: Everything ``reload_handler`` re-executes, in dependency order: the sibling modules
#: a command module imports at module scope, then ``COMMAND_MODULES``.  A new domain
#: module is one entry here.
RELOAD_ORDER = (
    "hints",
    "rules",
    "hole_geometry",
    "parameter_units",
    "mutation_commands",
    # ``handler_cam`` imports this at module scope, so a reload has to re-execute it
    # too - otherwise an edit to the tool JSON keeps serving the loaded copy.
    "cam_tool",
    # The canonical MCP surface and dispatch: tools/schema_gate/mcp_surface and the
    # reporting* modules are read by the embedded HTTP endpoint; the package's mock
    # mode also reads tools/schema_gate, dispatch and the mcp_surface/reporting* shims.
    # ``reporting`` is a facade over focused modules, reloaded in dependency order so
    # the facade re-binds the fresh pieces. The embedded HTTP server module itself is
    # not reloaded - it needs an add-in restart.
    "tools",
    "schema_gate",
    "mcp_surface",
    "reporting_journal",
    "reporting_scrub",
    "reporting_draft",
    "reporting_filing",
    "reporting_surface",
    "reporting",
    "dispatch",
    *COMMAND_MODULES,
)


class WorkItem:
    """One unit of work submitted from a request thread.

    States are guarded by ``_lock``: ``PENDING -> CLAIMED -> RUNNING -> DONE``.
    ``drain_queue`` claims an item (``PENDING -> CLAIMED``) before running it and
    skips it when it was cancelled first; cancellation moves a ``PENDING`` item to
    ``CANCELLED`` and is refused for any other state.

    So the guarantee is narrower than "a cancelled item never executes late": a
    ``PENDING`` item cancelled on timeout is skipped and never runs, but an item
    already ``CLAIMED`` or ``RUNNING`` cannot be stopped.  It still executes and
    its result is discarded; ``submit`` reports ``may_have_applied: true`` for
    that case instead of pretending the mutation did not happen.
    """

    __slots__ = (
        "_lock",
        "claimed_at",
        "command",
        "done",
        "error",
        "error_kind",
        "execution_timeout",
        "queued_at",
        "result",
        "started_at",
        "state",
    )

    #: An item starts PENDING, drain_queue moves it CLAIMED -> RUNNING -> DONE,
    #: and only a PENDING item may be moved to CANCELLED.
    PENDING = "pending"
    CLAIMED = "claimed"
    RUNNING = "running"
    DONE = "done"
    CANCELLED = "cancelled"

    def __init__(self, command: dict, execution_timeout: float = 30.0):
        self.command = command
        self.execution_timeout = float(execution_timeout)
        #: Monotonic timestamps: when the item was submitted, claimed, and started.
        #: ``started_at`` is set under the item lock in ``start()``; ``claimed_at``
        #: is the deterministic execution-clock origin when a CLAIMED item is
        #: observed before ``start()`` has run.
        self.queued_at = time.monotonic()
        self.claimed_at: float | None = None
        self.started_at: float | None = None
        self.result: dict | None = None
        #: A string when execution raised, None when it did not. Annotated because
        #: ``drain_queue`` assigns a formatted traceback to it, and an untyped
        #: body let mypy infer ``None`` and skip the check entirely.
        self.error: str | None = None
        #: Set by ``drain_queue`` when a ``BaseException`` bypassed the handler's
        #: own classification; ``submit`` uses it instead of re-classifying text.
        self.error_kind: str | None = None
        self.done = threading.Event()
        self.state = self.PENDING
        self._lock = threading.Lock()

    def claim(self) -> bool:
        """PENDING -> CLAIMED; False if the item was cancelled or already left it."""
        with self._lock:
            if self.state != self.PENDING:
                return False
            self.state = self.CLAIMED
            self.claimed_at = time.monotonic()
            return True

    def start(self) -> None:
        """CLAIMED -> RUNNING, just before the handler is invoked.

        Raises ``INTERNAL_ERROR`` on a non-CLAIMED predecessor: a bad start is a
        state-machine defect, not an input error.
        """
        with self._lock:
            if self.state != self.CLAIMED:
                # Typed as a Refusal so the repo's raise-site kind guard sees the
                # internal-defect kind; INTERNAL_ERROR here is not an input error.
                raise _hints.Refusal(
                    "INTERNAL_ERROR",
                    f"cannot start a work item in state {self.state!r}; "
                    "expected claimed",
                )
            self.state = self.RUNNING
            self.started_at = time.monotonic()

    def execution_origin(self) -> float | None:
        """When this item's execution budget started (``started_at`` or ``claimed_at``).

        A CLAIMED item observed before ``start()`` has no ``started_at`` yet, so the
        claim timestamp is the deterministic origin for the remaining-budget wait.
        """
        with self._lock:
            if self.started_at is not None:
                return self.started_at
            return self.claimed_at

    def timing(self) -> tuple[str, float, float | None]:
        """Snapshot (state, queued_at, execution_origin) under the item lock."""
        with self._lock:
            origin = (
                self.started_at if self.started_at is not None else self.claimed_at
            )
            return self.state, self.queued_at, origin

    def finish(self) -> None:
        """Mark the item DONE and wake any waiting request thread."""
        # Unconditional: finish is the terminal finally path, so it must mark DONE
        # even if start() refused a bad predecessor and the handler never ran.
        with self._lock:
            self.state = self.DONE
            self.done.set()

    def cancel(self, message: str | None = None) -> bool:
        """Cancel a PENDING item; refuse any item that already left PENDING."""
        with self._lock:
            if self.state != self.PENDING:
                return False
            self.state = self.CANCELLED
            if message is not None:
                self.error = message
            self.done.set()
            return True

    def observe_timeout(self) -> str:
        """Return the state observed at timeout, cancelling it if still PENDING.

        Runs under the item lock so it orders against ``claim`` and ``finish``: a
        PENDING item becomes CANCELLED and will be skipped; a CLAIMED or RUNNING
        item is left alone because its handler is already on the main thread.
        """
        with self._lock:
            observed = self.state
            if observed == self.PENDING:
                self.state = self.CANCELLED
                self.done.set()
            return observed


class _CustomEvent(Protocol):
    """``adsk.core.CustomEvent``: the handler list the bridge adds to and drops from."""

    def add(self, handler) -> None:
        pass

    def remove(self, handler) -> None:
        pass


class _EventSource(Protocol):
    """What the bridge needs from ``adsk.core.Application``: its custom-event API.

    Stated structurally because Fusion's own class cannot be resolved outside Fusion,
    and because it is the whole dependency - the bridge never touches a document.
    """

    def registerCustomEvent(self, event_id: str) -> _CustomEvent:
        # An abstract member: raising is what a Protocol body does, and unlike
        # `pass` it satisfies the declared return type.  `...` said the same thing
        # but CodeQL reads it as a statement with no effect.
        raise NotImplementedError

    def fireCustomEvent(self, event_id: str) -> None:
        pass

    def unregisterCustomEvent(self, event_id: str) -> None:
        pass


class _DrainsQueue(Protocol):
    """Everything the CustomEvent handler needs from the bridge: one method.

    Stated as a protocol rather than as ``EventBridge`` so the handler's dependency is
    visible, and so a test can stand in for the bridge without constructing one.
    """

    def drain_queue(self) -> None:
        pass


def _handler_class(base):
    """The CustomEvent handler, built with the base class Fusion provides.

    Not a module-level subclass: that resolved ``adsk.core.CustomEventHandler`` at
    import time, which is what kept this module unimportable outside Fusion.
    """

    class MainThreadHandler(base):
        """Attached to the CustomEvent; runs on Fusion's main thread."""

        def __init__(self, bridge: _DrainsQueue):
            super().__init__()
            self._bridge = bridge

        def notify(self, args):  # called on main thread
            self._bridge.drain_queue()

    return MainThreadHandler


class EventBridge:
    """
    Bridge between daemon request threads and Fusion's main thread.

    Request thread calls ``submit(command)`` which blocks for up to
    ``queue_timeout`` seconds waiting for the item to start, then up to
    *timeout* seconds of execution measured from that start, until the main
    thread has executed the command and stored the result.
    """

    def __init__(self, app: _EventSource, command_handler):
        self._app = app
        self._handler = command_handler
        self._queue: queue.Queue = queue.Queue()
        # Non-reentrant on purpose: a handler calling ``adsk.doEvents()`` on the main
        # thread pumps the bridge's custom event back into ``drain_queue``, and the
        # non-blocking acquire must see the lock already held by the outer pass.
        self._drain_lock = threading.Lock()
        #: The `health` command reports how many commands are waiting; the queue lives
        #: here, so the handler is handed the bridge - after the queue it will read.  A
        #: handler built without one (a unit test) answers `queue_depth: None`.
        self._handler.bridge = self

        #: Guarded state read by other request threads: the currently executing
        #: command and its budget, plus the last main-thread ``health`` answer.
        #: ``_current_command`` is set around execute_command and cleared in
        #: ``finally``; health's busy watchdog answers from it without queueing.
        self._state_lock = threading.Lock()
        self._current_command: str | None = None
        self._current_started_at: float | None = None
        self._current_execution_timeout: float | None = None
        self._last_health: dict | None = None

        # Register a custom event on the main thread.  The base class is resolved first:
        # a failure here would otherwise leave an event registered with no handler, and
        # ``stop()`` would never run to unregister it.
        handler_class = _handler_class(adsk.core.CustomEventHandler)
        self._event = app.registerCustomEvent(CUSTOM_EVENT_ID)
        self._event_handler = handler_class(self)
        self._event.add(self._event_handler)

        # Backup timer thread — fires the custom event every 200 ms
        self._timer_running = True
        self._timer_thread = threading.Thread(target=self._timer_loop, daemon=True)
        self._timer_thread.start()

        log.info("EventBridge initialised (custom event: %s)", CUSTOM_EVENT_ID)

    # ------------------------------------------------------------------
    # Called from request (daemon) threads
    # ------------------------------------------------------------------

    def submit(
        self,
        command: dict,
        timeout: float = 30.0,
        queue_timeout: float | None = None,
    ) -> dict:
        """Queue *command* for main-thread execution; block until done.

        ``timeout`` is the execution budget measured from when the main thread starts
        the item, not from enqueue.  ``queue_timeout`` (default
        ``min(timeout, QUEUE_WAIT_TIMEOUT_S)``) bounds the wait for it to start, so an
        ordinary call waits at most 10 s behind earlier work and then has its own 30 s
        to run (40 s worst case, inside the client's 45 s timeout).
        """
        cmd_type = command.get("type", "?")

        # Fast-path: ping never touches Fusion API — answer immediately
        if cmd_type == "ping":
            log.debug("ping (fast path)")
            return {"status": "success", "result": {"ok": True, "status": "pong"}}

        # Fast-path: while a command owns the main thread, health is answered from
        # the bridge watchdog instead of queueing behind it (where its short bound
        # could only time out although Fusion is alive).
        if cmd_type == "health":
            busy = self._busy_health_result()
            if busy is not None:
                log.debug("health answered by busy watchdog")
                return {"status": "success", "result": busy}

        log.debug("submit cmd=%s", cmd_type)
        item = WorkItem(command, execution_timeout=timeout)
        if queue_timeout is None:
            queue_timeout = min(timeout, QUEUE_WAIT_TIMEOUT_S)
        queue_timeout = max(0.0, queue_timeout)
        self._queue.put(item)

        # Poke the main thread
        with suppress(Exception):
            self._app.fireCustomEvent(CUSTOM_EVENT_ID)  # the timer will pick it up

        if item.done.wait(timeout=queue_timeout):
            return self._completed_reply(item, cmd_type)

        state = item.observe_timeout()
        if state in (WorkItem.PENDING, WorkItem.CANCELLED):
            return self._pending_timeout_reply(
                item, cmd_type, state, queue_timeout, timeout
            )
        if state == WorkItem.DONE:
            return self._completed_reply(item, cmd_type)

        # CLAIMED or RUNNING: it started during the queue wait, so wait out the
        # remaining execution budget measured from its start (or claim, if CLAIMED).
        # Snapshot the origin and queued_at here, once, so the reply's timings cannot
        # shift if start() runs while the second wait is under way.
        _observed, queued_at, origin = item.timing()
        if origin is None:
            origin = time.monotonic()
        remaining = (origin + timeout) - time.monotonic()
        if remaining > 0 and item.done.wait(timeout=remaining):
            return self._completed_reply(item, cmd_type)
        if item.done.is_set():
            return self._completed_reply(item, cmd_type)
        state = item.observe_timeout()
        if state == WorkItem.DONE:
            return self._completed_reply(item, cmd_type)
        return self._running_timeout_reply(
            cmd_type, state, timeout, queued_at, origin
        )

    def _completed_reply(self, item: WorkItem, cmd_type: str) -> dict:
        """The item's own result or error once it is DONE."""
        if item.error is not None:
            log.error("Command %s failed: %s", cmd_type, item.error)
            if item.error_kind is not None:
                kind = item.error_kind
                hints = list(_hints._KIND_HINTS[kind])
            else:
                kind, hints = _hints.classify(item.error)
            return {
                "status": "error",
                "error_kind": kind,
                "hints": hints,
                "message": item.error,
            }

        if item.result is None:
            # No result and no error is a handler defect.  The old ``assert`` raised
            # here and vanished under ``-O``, where ``submit`` handed ``None`` back to
            # the HTTP thread; answer the envelope the bridge promises instead.
            message = f"Command {cmd_type} completed with no result"
            log.error(message)
            # The canonical INTERNAL_ERROR advice names a traceback; this branch has
            # none to report, so keep the defect framing and name the command instead.
            hints = [
                _hints._KIND_HINTS["INTERNAL_ERROR"][0],
                f"Command {cmd_type} returned no result; report the command and "
                "check the add-in log.",
            ]
            return {
                "status": "error",
                "error_kind": "INTERNAL_ERROR",
                "hints": hints,
                "message": message,
            }

        log.debug("Command %s completed", cmd_type)
        return item.result

    def _pending_timeout_reply(
        self,
        item: WorkItem,
        cmd_type: str,
        state: str,
        queue_timeout: float,
        timeout: float,
    ) -> dict:
        """TIMEOUT envelope for an item that never started (cancelled if PENDING)."""
        queued_s = round(max(0.0, time.monotonic() - item.queued_at), 3)
        log.warning(
            "Command %s timed out after %.3fs queued (queue budget %ss, "
            "execution budget %ss; state=%s)",
            cmd_type,
            queued_s,
            queue_timeout,
            timeout,
            state,
        )
        if state == WorkItem.CANCELLED:
            message = (
                f"Command timed out while pending: queued {queued_s:.3f}s, "
                f"elapsed 0.000s (queue budget {queue_timeout}s, execution budget "
                f"{timeout}s); it was cancelled while pending (e.g. by add-in stop) "
                "and never ran"
            )
        else:
            message = (
                f"Command timed out while pending: queued {queued_s:.3f}s, "
                f"elapsed 0.000s (queue budget {queue_timeout}s, execution budget "
                f"{timeout}s); it was cancelled and never ran"
            )
        return {
            "status": "error",
            "error_kind": "TIMEOUT",
            "may_have_applied": False,
            "state": state,
            "queued_s": queued_s,
            "elapsed_s": 0.0,
            "hints": [
                "The command was cancelled while pending and never ran.",
                "Nothing was written by this call.",
                "Retry once the main thread responds.",
            ],
            "message": message,
        }

    def _running_timeout_reply(
        self,
        cmd_type: str,
        state: str,
        timeout: float,
        queued_at: float,
        origin: float,
    ) -> dict:
        """TIMEOUT_RUNNING envelope for an item that started but exceeded its budget."""
        now = time.monotonic()
        queued_s = round(max(0.0, origin - queued_at), 3)
        elapsed_s = round(max(0.0, now - origin), 3)
        log.warning(
            "Command %s timed out after %.3fs running (queued %.3fs, elapsed "
            "%.3fs, execution budget %ss; state=%s)",
            cmd_type,
            elapsed_s,
            queued_s,
            elapsed_s,
            timeout,
            state,
        )
        return {
            "status": "error",
            "error_kind": "TIMEOUT_RUNNING",
            "may_have_applied": True,
            "state": state,
            "queued_s": queued_s,
            "elapsed_s": elapsed_s,
            "hints": [
                "The command had already started.",
                "It was not cancelled and its result was discarded.",
                "If this was a mutation, it may still be running.",
                "It may already have changed the design.",
                "Call get_scene_info before retrying.",
                "Also run the family's verify check.",
            ],
            "message": (
                f"Command timed out after {elapsed_s:.3f}s running (queued "
                f"{queued_s:.3f}s, elapsed {elapsed_s:.3f}s, execution budget "
                f"{timeout}s) while {state}; if this was a mutation, it may still "
                "complete and may have applied"
            ),
        }

    def _busy_health_result(self) -> dict | None:
        """Busy watchdog answer for ``health`` while a command owns the main thread."""
        with self._state_lock:
            current = self._current_command
            started_at = self._current_started_at
            cached = dict(self._last_health) if self._last_health is not None else {}
        if current is None:
            return None
        elapsed = (
            max(0.0, time.monotonic() - started_at)
            if started_at is not None
            else 0.0
        )
        return {
            "ok": True,
            "busy": True,
            "current_command": current,
            "elapsed_s": round(elapsed, 3),
            "queue_depth": self.queue_depth(),
            "main_thread_answered": False,
            "app_version": cached.get("app_version"),
            "active_document": cached.get("active_document"),
        }

    def remember_health(self, result: dict) -> None:
        """Cache the build/document from a main-thread health answer.

        A later busy watchdog reply carries them; before the first main-thread
        health they are ``None`` rather than invented values.
        """
        with self._state_lock:
            self._last_health = {
                "app_version": result.get("app_version"),
                "active_document": result.get("active_document"),
            }

    def remaining_execution_s(self) -> float | None:
        """Seconds left in the current command's execution budget, or None when idle.

        Used by the handler to scale a CAM generation wait so the before/after
        snapshots still fit inside the budget.
        """
        with self._state_lock:
            started_at = self._current_started_at
            timeout = self._current_execution_timeout
        if started_at is None or timeout is None:
            return None
        return max(0.0, (started_at + timeout) - time.monotonic())

    def _mark_current(self, cmd_type: str, item: WorkItem) -> None:
        origin = item.execution_origin()
        with self._state_lock:
            self._current_command = cmd_type
            self._current_started_at = (
                origin if origin is not None else time.monotonic()
            )
            self._current_execution_timeout = item.execution_timeout

    def _clear_current(self) -> None:
        with self._state_lock:
            self._current_command = None
            self._current_started_at = None
            self._current_execution_timeout = None

    # ------------------------------------------------------------------
    # Called on Fusion's main thread (from CustomEventHandler.notify)
    # ------------------------------------------------------------------

    def drain_queue(self) -> None:
        """Execute queued work items on the main thread in one bounded pass.

        Re-entrant calls return immediately: a handler pumping ``adsk.doEvents()`` (or
        the backup timer firing ``notify``) while a pass is already running must not
        run the next command nested inside the current one.  The outer pass keeps
        draining FIFO until the queue is empty, ``DRAIN_BUDGET_S`` has elapsed since
        the pass started (checked between items, so one long command still finishes),
        or ``DRAIN_MAX_ITEMS`` items have been handled; anything left stays queued for
        the next ``notify`` or the 200 ms timer.
        """
        if not self._drain_lock.acquire(blocking=False):
            log.debug(
                "drain_queue already in progress; leaving work for the active pass"
            )
            return
        try:
            deadline = time.monotonic() + DRAIN_BUDGET_S
            drained = 0
            while True:
                if drained >= DRAIN_MAX_ITEMS:
                    if self._queue.qsize():
                        log.debug(
                            "Drain item cap (%d) reached; %d left queued",
                            DRAIN_MAX_ITEMS,
                            self._queue.qsize(),
                        )
                    break
                if drained > 0 and time.monotonic() >= deadline:
                    if self._queue.qsize():
                        log.debug(
                            "Drain budget reached after %d item(s); %d left queued",
                            drained,
                            self._queue.qsize(),
                        )
                    break
                try:
                    item: WorkItem = self._queue.get_nowait()
                except queue.Empty:
                    break
                drained += 1

                cmd_type = item.command.get("type", "?")
                if not item.claim():
                    log.info("Skipping cancelled command %s", cmd_type)
                    continue
                try:
                    item.start()
                    self._mark_current(cmd_type, item)
                    try:
                        if cmd_type == "reload_handler":
                            # Must run on the main thread — CommandHandler's
                            # constructor touches the Fusion API.
                            self.reload_handler()
                            item.result = {
                                "status": "success",
                                "result": {"ok": True, "reloaded": True},
                            }
                        else:
                            item.result = self._handler.execute_command(
                                item.command
                            )
                    finally:
                        self._clear_current()
                except BaseException as exc:
                    # Last resort: a BaseException that escapes every handler layer must
                    # not unwind Fusion's main-thread custom-event callback.  Mark the
                    # item as an add-in defect so submit does not classify the traceback
                    # text as UNKNOWN.
                    item.error_kind = "INTERNAL_ERROR"
                    item.error = f"{exc}\n{traceback.format_exc()}"
                    log.error("Main-thread exec of %s raised: %s", cmd_type, exc)
                finally:
                    item.finish()
        finally:
            self._drain_lock.release()

    # ------------------------------------------------------------------
    # Backup timer
    # ------------------------------------------------------------------

    def _timer_loop(self):
        interval = TIMER_INTERVAL_MS / 1000.0
        while self._timer_running:
            time.sleep(interval)
            if not self._queue.empty():
                with suppress(Exception):
                    self._app.fireCustomEvent(CUSTOM_EVENT_ID)

    # ------------------------------------------------------------------
    # Hot reload
    # ------------------------------------------------------------------

    def reload_handler(self):
        """Reimport the handler modules and replace the active handler instance.

        Called on the main thread (from drain_queue).  ``RELOAD_ORDER`` is the
        dependency order: a module is re-read from sys.modules unless it is listed,
        and a module the next one imports at module scope is re-executed before its
        importer re-binds it - ``command_handler`` is last so ``CommandHandler`` is
        composed from the freshly loaded base and mixins.
        """
        import importlib

        for stem in RELOAD_ORDER:
            importlib.reload(importlib.import_module(f".{stem}", __package__))
        # A fresh instance builds its own dispatch table, so a reloaded handler
        # cannot answer from the previous one's bound methods.
        self._handler = importlib.import_module(
            ".command_handler", __package__
        ).CommandHandler()
        self._handler.bridge = self
        log.info("CommandHandler reloaded")

    def queue_depth(self) -> int:
        """How many commands are waiting *behind* this one for the main thread.

        ``drain_queue`` pops an item before executing it, so a ``health`` call reporting
        its own depth is never counting itself - which is the number a supervisor wants.
        """
        return self._queue.qsize()

    # ------------------------------------------------------------------
    # Teardown
    # ------------------------------------------------------------------

    def stop(self):
        self._timer_running = False
        # Release any queued items so blocked request threads wake up
        # immediately instead of waiting out their full timeout against
        # a dead bridge.  Only PENDING items are cancellable; a claimed item
        # is already off the queue and finishes on its own.
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            item.cancel("Add-in stopped before the command executed")
        with suppress(Exception):
            self._event.remove(self._event_handler)
        with suppress(Exception):
            self._app.unregisterCustomEvent(CUSTOM_EVENT_ID)
        log.info("EventBridge stopped")
