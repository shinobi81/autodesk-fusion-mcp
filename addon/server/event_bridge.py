"""
EventBridge — dispatches work from request threads to Fusion's main thread.

Uses adsk.core.CustomEvent + a thread-safe queue so all Fusion API calls
happen on the main thread.  A 200 ms backup timer fires the custom event
periodically in case fireCustomEvent from a daemon thread is unreliable.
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
    """One unit of work submitted from a request thread."""

    __slots__ = ("cancelled", "command", "done", "error", "error_kind", "result")

    def __init__(self, command: dict):
        self.command = command
        self.result: dict | None = None
        #: A string when execution raised, None when it did not. Annotated because
        #: ``drain_queue`` assigns a formatted traceback to it, and an untyped
        #: body let mypy infer ``None`` and skip the check entirely.
        self.error: str | None = None
        #: Set by ``drain_queue`` when a ``BaseException`` bypassed the handler's
        #: own classification; ``submit`` uses it instead of re-classifying text.
        self.error_kind: str | None = None
        self.done = threading.Event()
        # Set when the waiting request thread gave up (timeout).  A
        # cancelled item is skipped by drain_queue so a timed-out command
        # never executes late — the client has already reported failure.
        self.cancelled = False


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

    Request thread calls ``submit(command)`` which blocks (up to *timeout*
    seconds) until the main thread has executed the command and stored the
    result.
    """

    def __init__(self, app: _EventSource, command_handler):
        self._app = app
        self._handler = command_handler
        self._queue: queue.Queue = queue.Queue()
        #: The `health` command reports how many commands are waiting; the queue lives
        #: here, so the handler is handed the bridge - after the queue it will read.  A
        #: handler built without one (a unit test) answers `queue_depth: None`.
        self._handler.bridge = self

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

    def submit(self, command: dict, timeout: float = 30.0) -> dict:
        """Queue *command* for main-thread execution; block until done."""
        cmd_type = command.get("type", "?")

        # Fast-path: ping never touches Fusion API — answer immediately
        if cmd_type == "ping":
            log.debug("ping (fast path)")
            return {"status": "success", "result": {"ok": True, "status": "pong"}}

        log.debug("submit cmd=%s", cmd_type)
        item = WorkItem(command)
        self._queue.put(item)

        # Poke the main thread
        with suppress(Exception):
            self._app.fireCustomEvent(CUSTOM_EVENT_ID)  # the timer will pick it up

        if not item.done.wait(timeout=timeout):
            # The client has given up.  Cancel the item so drain_queue
            # skips it instead of executing it late — a late execution
            # plus a client retry would apply mutations twice.
            item.cancelled = True
            log.warning("Command %s timed out after %ss (cancelled)", cmd_type, timeout)
            return {
                "status": "error",
                "error_kind": "TIMEOUT",
                "message": f"Command timed out after {timeout}s",
            }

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

    # ------------------------------------------------------------------
    # Called on Fusion's main thread (from CustomEventHandler.notify)
    # ------------------------------------------------------------------

    def drain_queue(self) -> None:
        """Execute every queued work item (main thread only)."""
        while True:
            try:
                item: WorkItem = self._queue.get_nowait()
            except queue.Empty:
                break

            cmd_type = item.command.get("type", "?")
            if item.cancelled:
                log.info("Skipping cancelled command %s", cmd_type)
                continue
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
                    item.result = self._handler.execute_command(item.command)
            except BaseException as exc:
                # Last resort: a BaseException that escapes every handler layer must
                # not unwind Fusion's main-thread custom-event callback.  Mark the
                # item as an add-in defect so submit does not classify the traceback
                # text as UNKNOWN.
                item.error_kind = "INTERNAL_ERROR"
                item.error = f"{exc}\n{traceback.format_exc()}"
                log.error("Main-thread exec of %s raised: %s", cmd_type, exc)
            finally:
                item.done.set()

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
        # a dead bridge.
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            item.cancelled = True
            item.error = "Add-in stopped before the command executed"
            item.done.set()
        with suppress(Exception):
            self._event.remove(self._event_handler)
        with suppress(Exception):
            self._app.unregisterCustomEvent(CUSTOM_EVENT_ID)
        log.info("EventBridge stopped")
