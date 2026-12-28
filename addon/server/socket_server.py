"""
Autodesk Fusion MCP Socket Server

TCP socket on 127.0.0.1:9876.  Each client gets its own daemon thread.
All Fusion API work is dispatched through the EventBridge so it runs on
the main thread.

The accept loop auto-restarts on transient socket errors so the bridge
stays alive even if the listening socket dies.

A server given a token requires the first frame of every connection to
present it (``{"type": "auth", "token": ...}``) and refuses anything else with one
``UNAUTHORIZED`` envelope before closing.  A server given none - the loopback
default - dispatches the first frame as the command it is, exactly as before.
``start()`` refuses a non-loopback bind with no token as well, so a caller that
builds the server directly cannot listen unprotected either.
"""

import json
import socket
import threading
import time
import traceback
from contextlib import suppress

# ``_token``, not ``token``: the server's own argument is named for the secret, and a
# module shadowed by a parameter is a bug waiting for the first caller that reads it in
# the wrong method.
from . import get_logger
from . import token as _token

log = get_logger("socket")

_RESTART_DELAY = 2.0  # seconds before rebinding after socket error
_MAX_RESTARTS = 10  # consecutive restart cap before giving up
_MAX_BUFFER_BYTES = 16 * 1024 * 1024  # close clients that never frame a message


class AutodeskFusionMCPServer:
    """TCP server that receives JSON commands and dispatches via EventBridge."""

    def __init__(self, event_bridge, host="127.0.0.1", port=9876, token=None):
        self.host = host
        self.port = port
        #: The secret this socket requires, or None for the loopback, unchanged path.
        #: Captured at construction: the add-in reads the file once at start-up, so a
        #: rotated token needs the add-in **restarted**.  ``scripts/reload_addin.py``
        #: cannot do it - it does not reload this module, and even a reload would leave
        #: this string as it was.  A blank string is no token, matching ``bind_policy``.
        self.token = token.strip() if isinstance(token, str) and token.strip() else None
        self._bridge = event_bridge
        self._running = False
        self._socket = None
        self._accept_thread = None
        self._clients: set[socket.socket] = set()
        self._clients_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self):
        if self._running:
            return False
        # The add-in refuses this before it builds the server, with a message box; this
        # is the same rule for a caller that builds one directly.  ``self.token`` is
        # authoritative and ``bind_token`` is not consulted: ``run()`` resolves the
        # environment and the file once, at start-up, and a server armed from a second
        # read here could require a value the caller never decided on.  So a caller
        # that exported ``FUSION_MCP_TOKEN`` and built the server without ``token=``
        # gets this refusal, not a listener the environment quietly protects.
        if self.token is None and not _token.is_loopback(self.host):
            refusal = _token.bind_refusal(self.host)
            log.error("%s", refusal)
            for hint in refusal.hints:
                log.error("  %s", hint)
            return False

        self._running = True
        self._accept_thread = threading.Thread(
            target=self._accept_loop_with_restart, daemon=True
        )
        self._accept_thread.start()
        return True

    def stop(self):
        self._running = False
        self._close_socket()
        # Close accepted client sockets so per-client threads exit
        # instead of blocking on recv() against a stopped server.
        with self._clients_lock:
            clients = list(self._clients)
        for c in clients:
            with suppress(Exception):
                c.shutdown(socket.SHUT_RDWR)
            with suppress(Exception):
                c.close()
        if self._accept_thread and self._accept_thread.is_alive():
            self._accept_thread.join(timeout=2.0)
        self._accept_thread = None
        log.info("Server stopped")

    def is_running(self):
        return self._running

    # ------------------------------------------------------------------
    # Socket helpers
    # ------------------------------------------------------------------

    def _bind_socket(self):
        """Create, bind, and listen.  Returns True on success."""
        self._close_socket()
        try:
            # The family the host names, so ``FUSION_MCP_HOST=::1`` binds instead of
            # failing ten restarts deep: an IPv6 literal cannot be bound by AF_INET.
            family = socket.AF_INET6 if ":" in self.host else socket.AF_INET
            s = socket.socket(family, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.settimeout(1.0)
            s.bind((self.host, self.port))
            s.listen(5)
            self._socket = s
            log.info("Server listening on %s:%s", self.host, self.port)
            return True
        except Exception as exc:
            log.error("Bind failed: %s", exc)
            self._close_socket()
            return False

    def _close_socket(self):
        if self._socket:
            with suppress(Exception):
                self._socket.close()
            self._socket = None

    # ------------------------------------------------------------------
    # Accept loop with automatic restart
    # ------------------------------------------------------------------

    def _accept_loop_with_restart(self):
        """Outer loop: rebinds the socket up to _MAX_RESTARTS times."""
        restarts = 0

        while self._running:
            if not self._bind_socket():
                restarts += 1
                if restarts > _MAX_RESTARTS:
                    log.error("Exceeded %d restart attempts — giving up", _MAX_RESTARTS)
                    break
                log.warning(
                    "Retrying bind in %.1fs (attempt %d/%d)",
                    _RESTART_DELAY,
                    restarts,
                    _MAX_RESTARTS,
                )
                time.sleep(_RESTART_DELAY)
                continue

            # Reset counter on a successful bind
            restarts = 0

            try:
                self._accept_loop()
            except Exception:
                if self._running:
                    log.error("Accept loop crashed:\n%s", traceback.format_exc())

            # If we get here and still running, the socket died — restart
            if self._running:
                log.warning("Socket lost — restarting in %.1fs", _RESTART_DELAY)
                self._close_socket()
                time.sleep(_RESTART_DELAY)

    def _accept_loop(self):
        """Inner loop: accepts clients until the socket errors out."""
        # Narrowed once, up front: ``_socket`` is None until ``_bind_socket`` runs and
        # again after ``_close_socket``, and the reader below must not index an Optional
        # (pyright's reportOptionalMemberAccess - invisible in CI because `addon/` is
        # excluded there).  A None here means nothing was bound, so the outer loop
        # restarts rather than this one spinning.
        sock = self._socket
        if sock is None:
            return

        while self._running:
            try:
                client, addr = sock.accept()
                log.info("Client connected: %s", addr)
                with self._clients_lock:
                    self._clients.add(client)
                t = threading.Thread(
                    target=self._handle_client, args=(client,), daemon=True
                )
                t.start()
            except socket.timeout:
                continue
            except OSError:
                if self._running:
                    raise  # bubble up so outer loop can restart
                break

    # ------------------------------------------------------------------
    # Per-client handler (daemon thread)
    # ------------------------------------------------------------------

    def _handle_client(self, client: socket.socket):
        client.settimeout(None)
        buf = b""
        # Per connection, and true only while the gate is off.  A token configured at
        # start-up means the *first* complete frame must be the handshake; every frame
        # after it is dispatched as the command it is.
        authenticated = self.token is None

        try:
            while self._running:
                chunk = client.recv(65536)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > _MAX_BUFFER_BYTES:
                    log.warning(
                        "Client buffer over %d bytes — closing", _MAX_BUFFER_BYTES
                    )
                    break

                # Newline-delimited JSON messages
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        command = json.loads(line)
                    except json.JSONDecodeError:
                        # A malformed *complete* line is not tolerated. Browsers
                        # can reach this loopback port, and an HTTP request line
                        # is never valid JSON, so skipping bad lines let the body
                        # of a cross-protocol POST be dispatched as a command.
                        # Closing here kills that path; an *unterminated* buffer
                        # is still treated as incomplete below, not as an error.
                        self._send(
                            client, {"status": "error", "message": "Invalid JSON"}
                        )
                        return
                    if not authenticated:
                        if not self._authenticate(client, command):
                            return
                        authenticated = True
                        continue
                    self._dispatch(client, command)

                # Fallback: try raw JSON blob (no newline framing)
                if buf:
                    stripped = buf.strip()
                    if stripped:
                        try:
                            command = json.loads(stripped)
                            buf = b""
                            # The same gate as the framed path: an unterminated
                            # handshake is still a handshake, and the fallback is not a
                            # way around the token.
                            if not authenticated:
                                if not self._authenticate(client, command):
                                    return
                                authenticated = True
                                continue
                            self._dispatch(client, command)
                        except json.JSONDecodeError:
                            pass  # incomplete — wait for more data
        except Exception:
            if self._running:
                log.debug("Client handler error:\n%s", traceback.format_exc())
        finally:
            with self._clients_lock:
                self._clients.discard(client)
            with suppress(Exception):
                client.close()
            log.info("Client disconnected")

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _authenticate(self, client, command) -> bool:
        """Answer the handshake frame: True accepted, False refused and closed.

        A frame is the handshake when it is an object whose ``type`` is ``auth`` and
        whose ``token`` matches.  Anything else on an unauthenticated connection is
        refused *once* - the caller returns, which closes the socket - so a client that
        presented nothing learns one sentence rather than a stream of them.

        ``_token.presented_ok`` does the comparison, so a frame carrying a list, a
        number or a non-ASCII string is a refusal rather than a ``TypeError`` escaping
        into an ``UNKNOWN`` envelope.
        """
        expected = self.token
        if expected is None:  # the gate is off; start() refused the unprotected binds
            return True
        presented = command.get("token") if isinstance(command, dict) else None
        if (
            isinstance(command, dict)
            and command.get("type") == "auth"
            and _token.presented_ok(presented, expected)
        ):
            log.info("Client authenticated")
            self._send(client, {"status": "success", "result": {"authenticated": True}})
            return True
        log.warning("Refused a connection that did not present the socket token")
        self._send(client, self._refusal_envelope())
        return False

    @staticmethod
    def _refusal_envelope() -> dict:
        """The refusal, built from the one sentence in ``token.py``.

        The factory is shared with the add-in's start-up refusal and with any future
        caller, so the wire answer and the sentence a test reads are the same object's
        text - which is what ``tests/test_rules.py`` compares.
        """
        refusal = _token.token_refusal()
        return {
            "status": "error",
            "error_kind": refusal.error_kind,
            "message": str(refusal),
            "hints": list(refusal.hints),
        }

    def _dispatch(self, client, command):
        """Submit command to bridge and send response back to client."""
        try:
            response = self._bridge.submit(command)
        except Exception as exc:
            response = {"status": "error", "message": str(exc)}
        self._send(client, response)

    @staticmethod
    def _send(client, data: dict):
        try:
            payload = json.dumps(data) + "\n"
            client.sendall(payload.encode("utf-8"))
        except Exception as exc:
            log.warning("Failed to send response to client: %s", exc)
