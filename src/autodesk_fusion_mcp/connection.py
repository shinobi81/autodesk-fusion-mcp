"""
TCP connection to the AutodeskFusionMCP add-in running inside Fusion.

The add-in listens on 127.0.0.1:9876 by default and speaks
newline-delimited JSON. Override via env vars FUSION_MCP_HOST /
FUSION_MCP_PORT for cross-machine setups (e.g. MCP server on a
Mac Mini connecting to Fusion running on a Windows PC).

A cross-machine add-in requires the socket token (issue #253): when one is
configured, ``connect`` presents it once per connection before any command.
The token, its file and the comparison are the add-in's ``token.py``, adopted
through ``_canonical`` - one copy, so the two ends cannot disagree.
"""

import json
import logging
import os
import socket
import time
from contextlib import suppress
from typing import Any

from . import token as _token
from .hints import classify as _classify
from .mock import _MUTATION_MOCKS as _MUTATION_COMMANDS

log = logging.getLogger("autodesk_fusion_mcp.connection")


def default_host() -> str:
    """The add-in's host: ``FUSION_MCP_HOST``, else the loopback literal.

    The literal, not "localhost": on Windows "localhost" resolves to ::1 first,
    and every connect attempt then spends ~2s failing over to IPv4 before it
    reaches the add-in. That is paid on each reconnect.

    A function because the CLI reads it per invocation, while the connection
    object's default is fixed at import; both read through here so there is one
    answer to "what is the default host".
    """
    return os.environ.get("FUSION_MCP_HOST", "127.0.0.1")


def default_port() -> int:
    """``FUSION_MCP_PORT`` as an int, or 9876 with a warning if it is not one.

    Tolerating a bad value is the contract: a typo in an environment variable
    should not stop the server from starting when the default is perfectly
    usable.  This is the only parser in *this package*: a second one that raised
    instead would let the same typo kill one entry point and not the other.  The
    add-in parses it too, cannot import this, and carries the same tolerance by hand.
    """
    raw = os.environ.get("FUSION_MCP_PORT", "9876")
    try:
        return int(raw)
    except ValueError:
        log.warning("Invalid FUSION_MCP_PORT %r — falling back to 9876", raw)
        return 9876


_DEFAULT_HOST = default_host()
_DEFAULT_PORT = default_port()
_RECV_BUF = 65536
# Must exceed the add-in's 30s bridge timeout so a structured TIMEOUT
# response arrives before the client gives up.
_TIMEOUT = 45.0
_PING_TIMEOUT = 5.0
#: `health` waits on the main thread, so its own bound is what a supervisor can afford.
_HEALTH_TIMEOUT = 5.0
_MAX_RETRIES = 2
_RETRY_DELAY = 1.0  # seconds between reconnect attempts


class FusionError(RuntimeError):
    """Structured error reported by the add-in (or a timed-out command).

    ``traceback`` is the add-in's own, when the envelope carried one: it names the
    add-in line that failed, which no client-side traceback can.  A socket timeout has
    no envelope to take one from, so it keeps the empty default.
    """

    def __init__(
        self,
        message: str,
        error_kind: str = "UNKNOWN",
        hints: list[str] | None = None,
        traceback: str = "",
    ):
        super().__init__(message)
        self.error_kind = error_kind
        self.hints = hints or []
        self.traceback = traceback


class FusionConnection:
    """Persistent TCP connection to the Fusion add-in socket server."""

    def __init__(
        self,
        host: str = _DEFAULT_HOST,
        port: int = _DEFAULT_PORT,
        token: str | None = None,
    ):
        self.host = host
        self.port = port
        #: The secret to present, or None to resolve it at connect time from
        #: ``FUSION_MCP_TOKEN`` and the token file.  Resolved per connection, not at
        #: import: an ``--init-token`` run must be picked up by the next connect.
        self.token = token
        self._sock: socket.socket | None = None

    # ------------------------------------------------------------------
    # Connect / disconnect
    # ------------------------------------------------------------------

    def connect(self) -> bool:
        """Open the socket and present the token, if one is configured.

        A token refusal is *raised*, not turned into ``False``: the add-in answered with
        a typed ``UNAUTHORIZED`` envelope and the caller's next move is different from
        "Fusion is not running", so it must keep the kind.  Every other failure stays a
        ``False`` with the reason in the log, as before.
        """
        if self._sock is not None:
            return True
        s: socket.socket | None = None
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(_PING_TIMEOUT)
            s.connect((self.host, self.port))
            self._sock = s
            self._handshake()
        except Exception as exc:
            if s is not None:
                with suppress(Exception):
                    s.close()
            self._sock = None
            if isinstance(exc, FusionError):
                raise
            log.error("Failed to connect: %s", exc)
            return False
        log.info("Connected to Fusion at %s:%s", self.host, self.port)
        return True

    def _handshake(self) -> None:
        """Present the token once, on this connection, before any command.

        Nothing configured is the loopback path and sends nothing: a server that
        requires no token dispatches the first frame as the command it is.  The reply is
        read here rather than on the first command because the add-in answers the
        handshake itself - the command behind it never reaches the bridge.
        """
        presented = self.token if self.token is not None else _token.read_token()
        if presented is None:
            return
        self._send_frame({"type": "auth", "token": presented})
        reply = self._recv_json()
        if reply.get("status") != "error":
            return
        refusal = _token.token_refusal()
        raise FusionError(
            reply.get("message") or str(refusal),
            error_kind=reply.get("error_kind") or refusal.error_kind,
            hints=reply.get("hints") or list(refusal.hints),
            traceback=reply.get("traceback") or "",
        )

    def _send_frame(self, frame: dict) -> None:
        """Write one newline-delimited JSON frame."""
        sock = self._sock
        if sock is None:
            raise ConnectionError("Connection closed by Fusion")
        sock.sendall((json.dumps(frame) + "\n").encode("utf-8"))

    def disconnect(self):
        if self._sock:
            with suppress(Exception):
                self._sock.close()
            self._sock = None

    def health(self, timeout: float = _HEALTH_TIMEOUT) -> dict:
        """Ask Fusion's *main thread* whether it is alive - fast, or not at all.

        ``ping`` is answered by the socket thread before the command is queued, so it
        says nothing about the thread that runs work.  ``health`` is queued like every
        other command, so its reply proves the main thread executed something; its bound
        is deliberately short, because a wedged main thread is the case it exists for.
        """
        return self.send_command("health", {}, retries=0, timeout=timeout)

    def reconnect(self) -> bool:
        """Drop the existing socket and open a fresh one."""
        self.disconnect()
        return self.connect()

    @property
    def connected(self) -> bool:
        return self._sock is not None

    # ------------------------------------------------------------------
    # Health check
    # ------------------------------------------------------------------

    def ping(self) -> bool:
        """Send a ping and return True if the add-in responds.

        Uses a short timeout and no retries so it stays a cheap health
        check even when the Fusion main thread is wedged.
        """
        try:
            self.send_command("ping", retries=0, timeout=_PING_TIMEOUT)
            return True
        except Exception:
            return False

    def ensure_connected(self) -> bool:
        """Verify the connection is alive (via ping), reconnect if not."""
        if self._sock is not None and self.ping():
            return True
        # Connection is dead — try to reconnect
        log.warning("Connection lost, attempting reconnect...")
        return self.reconnect()

    # ------------------------------------------------------------------
    # Send / receive
    # ------------------------------------------------------------------

    def send_command(
        self,
        command_type: str,
        params: dict[str, Any] | None = None,
        retries: int = _MAX_RETRIES,
        timeout: float = _TIMEOUT,
    ) -> dict:
        """Send a JSON command and block until a JSON response arrives.

        On connection failure, read-only commands are retried up to
        ``retries`` times with a fresh socket.  Mutation commands are
        **never** retried after a send was attempted: the add-in may have
        queued or executed the command already, and re-sending could apply
        the change twice.
        """
        if not self._sock and not self.connect():
            raise ConnectionError(
                "Not connected to Fusion.  Make sure the add-in is running."
            )

        is_mutation = command_type in _MUTATION_COMMANDS
        sock = self._sock
        # connect() above either set a socket or raised, so this is a narrowing
        # for the type checker, not a second branch a caller can reach.
        assert sock is not None
        try:
            self._send_frame({"type": command_type, "params": params or {}})
            sock.settimeout(timeout)
            response = self._recv_json()
        except (socket.timeout, OSError, ConnectionError) as exc:
            log.error("Socket error: %s", exc)
            self.disconnect()
            if is_mutation:
                raise FusionError(
                    f"{command_type}: no response from Fusion "
                    f"({exc}). The command was NOT retried, but it may "
                    "still have executed — call get_scene_info to check "
                    "the design state before trying again.",
                    error_kind="TIMEOUT",
                    hints=[
                        "Call get_scene_info to see whether the "
                        "operation partially applied.",
                        "Long operations (CAM toolpaths, complex fillets) "
                        "exceed the add-in's 30s bridge timeout — split "
                        "them into smaller steps.",
                    ],
                ) from exc
            if retries > 0:
                log.info("Retrying (%d left)...", retries)
                time.sleep(_RETRY_DELAY)
                if self.connect():
                    return self.send_command(
                        command_type, params, retries=retries - 1, timeout=timeout
                    )
            raise ConnectionError(f"Lost connection to Fusion: {exc}") from exc

        if response.get("status") == "error":
            message = response.get("message", "Unknown error")
            kind = response.get("error_kind")
            hints = response.get("hints")
            if kind is None:
                kind, classified_hints = _classify(message)
                if hints is None:
                    hints = classified_hints
            if kind == "UNAUTHORIZED":
                # The add-in closed this connection after refusing it, so keeping the
                # socket would make the *next* call look like a network fault.  Every
                # other error leaves the connection usable, which is why this is here
                # and not in the shared error path.
                self.disconnect()
            raise FusionError(
                message,
                error_kind=kind,
                hints=hints,
                traceback=response.get("traceback") or "",
            )

        return response.get("result", {})

    def _recv_json(self) -> dict:
        """Read newline-delimited JSON from the socket."""
        sock = self._sock
        if sock is None:
            raise ConnectionError("Connection closed by Fusion")
        buf = b""
        while True:
            chunk = sock.recv(_RECV_BUF)
            if not chunk:
                raise ConnectionError("Connection closed by Fusion")
            buf += chunk

            # Look for a complete newline-terminated message
            if b"\n" in buf:
                line, _rest = buf.split(b"\n", 1)
                try:
                    return json.loads(line)
                except json.JSONDecodeError as exc:
                    # A complete line that will not parse is the add-in's protocol
                    # failing, not the caller's input: typed, so it reaches the wire as
                    # a kind with hints instead of a bare decode error.
                    raise FusionError(
                        f"Fusion sent a complete line that is not JSON: {exc}"
                    ) from exc

            # Fallback: try to parse the whole buffer as JSON
            try:
                return json.loads(buf)
            except json.JSONDecodeError:
                continue


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

_connection: FusionConnection | None = None


def get_connection(
    *, host: str = _DEFAULT_HOST, port: int = _DEFAULT_PORT
) -> FusionConnection:
    """Return (and lazily create) a shared connection.

    If the cached connection targets a different host/port than
    requested, it is dropped and recreated — silently reusing the wrong
    endpoint is worse than reconnecting.
    """
    global _connection
    if _connection is not None and (
        _connection.host != host or _connection.port != port
    ):
        log.info(
            "Endpoint changed (%s:%s -> %s:%s), reconnecting",
            _connection.host,
            _connection.port,
            host,
            port,
        )
        reset_connection()
    if _connection is None:
        _connection = FusionConnection(host, port)
        _connection.connect()
    return _connection


def reset_connection():
    """Drop the cached connection (e.g. after an error)."""
    global _connection
    if _connection:
        _connection.disconnect()
    _connection = None
