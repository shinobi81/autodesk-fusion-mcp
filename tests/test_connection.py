"""Tests for the TCP connection module (no Fusion required)."""

import json
import os
import socket
import sys
import threading
import time
from contextlib import suppress

import pytest

from autodesk_fusion_mcp.connection import (
    FusionConnection,
    FusionError,
    get_connection,
    reset_connection,
)


def test_default_host_is_the_loopback_literal():
    """The default must be "127.0.0.1", never "localhost".

    On Windows "localhost" resolves to ::1 first, and each connect attempt then
    spends about two seconds failing over to IPv4 before it reaches the add-in.
    A persistent socket hides most of it, but every reconnect pays it.
    """
    if os.environ.get("FUSION_MCP_HOST"):
        pytest.skip("FUSION_MCP_HOST overrides the default host")

    assert FusionConnection().host == "127.0.0.1"


def _start_echo_server(host="127.0.0.1", port=0):
    """Start a minimal TCP server that echoes back JSON commands as responses."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((host, port))
    srv.listen(1)
    actual_port = srv.getsockname()[1]

    def handler():
        conn, _ = srv.accept()
        buf = b""
        with suppress(Exception):
            while True:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    cmd = json.loads(line)
                    resp = {
                        "status": "success",
                        "result": {
                            "echoed_type": cmd["type"],
                            "echoed_params": cmd.get("params", {}),
                        },
                    }
                    conn.sendall((json.dumps(resp) + "\n").encode())
        conn.close()
        srv.close()

    t = threading.Thread(target=handler, daemon=True)
    t.start()
    return actual_port, srv, t


def _start_multi_accept_server(host="127.0.0.1", port=0, max_accepts=3):
    """Server that accepts multiple sequential connections (for reconnect tests)."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((host, port))
    srv.listen(5)
    actual_port = srv.getsockname()[1]

    def handler():
        for _ in range(max_accepts):
            try:
                conn, _ = srv.accept()
            except OSError:
                break
            buf = b""
            with suppress(Exception):
                while True:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        cmd = json.loads(line)
                        resp = {
                            "status": "success",
                            "result": {
                                "echoed_type": cmd["type"],
                                "echoed_params": cmd.get("params", {}),
                            },
                        }
                        conn.sendall((json.dumps(resp) + "\n").encode())
            conn.close()
        srv.close()

    t = threading.Thread(target=handler, daemon=True)
    t.start()
    return actual_port, srv, t


class TestFusionConnection:
    def test_connect_to_echo_server(self):
        port, _srv, _ = _start_echo_server()
        conn = FusionConnection(host="127.0.0.1", port=port)
        assert conn.connect() is True
        assert conn.connected is True
        conn.disconnect()
        assert conn.connected is False

    def test_send_command_round_trip(self):
        port, _srv, _ = _start_echo_server()
        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()

        result = conn.send_command("ping", {"foo": "bar"})
        assert result["echoed_type"] == "ping"
        assert result["echoed_params"] == {"foo": "bar"}
        conn.disconnect()

    def test_connect_failure(self):
        conn = FusionConnection(host="127.0.0.1", port=1)  # nothing listens
        assert conn.connect() is False
        assert conn.connected is False

    def test_health_forwards_its_bound_and_no_retries(self, monkeypatch):
        """`health` exists for a wedged main thread, so it must not inherit the generic
        45 s bound or its two retries - both are longer than the answer is worth."""
        conn = FusionConnection(host="127.0.0.1", port=9876)
        seen: dict = {}

        def spy(command_type, params=None, retries=2, timeout=45.0):
            seen.update(command=command_type, retries=retries, timeout=timeout)
            return {"ok": True}

        monkeypatch.setattr(conn, "send_command", spy)

        assert conn.health(timeout=2.5) == {"ok": True}
        assert seen == {"command": "health", "retries": 0, "timeout": 2.5}

    def test_send_without_connection_raises(self):
        conn = FusionConnection(host="127.0.0.1", port=1)
        with pytest.raises(ConnectionError):
            conn.send_command("ping", retries=0)

    def test_error_response_raises_runtime_error(self):
        """If the server returns status=error, send_command raises RuntimeError."""
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        def handler():
            c, _ = srv.accept()
            c.recv(4096)
            resp = {"status": "error", "message": "boom"}
            c.sendall((json.dumps(resp) + "\n").encode())
            c.close()
            srv.close()

        t = threading.Thread(target=handler, daemon=True)
        t.start()

        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()
        with pytest.raises(RuntimeError, match="boom"):
            conn.send_command("explode")


class TestPing:
    def test_ping_returns_true_when_connected(self):
        port, _srv, _ = _start_echo_server()
        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()
        assert conn.ping() is True
        conn.disconnect()

    def test_ping_returns_false_when_disconnected(self):
        conn = FusionConnection(host="127.0.0.1", port=1)
        assert conn.ping() is False


class TestReconnect:
    def test_reconnect_after_disconnect(self):
        port, _srv, _ = _start_multi_accept_server()
        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()
        assert conn.connected is True

        conn.disconnect()
        assert conn.connected is False

        assert conn.reconnect() is True
        assert conn.connected is True
        conn.disconnect()

    def test_ensure_connected_recovers(self):
        port, _srv, _ = _start_multi_accept_server()
        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()

        # Simulate a dropped connection by closing the socket directly
        assert conn._sock is not None  # connect() above
        conn._sock.close()
        conn._sock = None

        assert conn.ensure_connected() is True
        conn.disconnect()

    def test_ensure_connected_on_healthy_connection(self):
        port, _srv, _ = _start_echo_server()
        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()

        # Should succeed without reconnecting
        assert conn.ensure_connected() is True
        conn.disconnect()


class TestRetry:
    def test_send_command_retries_on_broken_connection(self, monkeypatch):
        """When the socket dies mid-command, send_command reconnects and retries."""
        port, _srv, _ = _start_multi_accept_server()
        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()

        # Reduce retry delay so the test runs fast
        monkeypatch.setattr("autodesk_fusion_mcp.connection._RETRY_DELAY", 0.05)

        # Kill the underlying socket to simulate a dropped connection
        assert conn._sock is not None  # connect() above
        conn._sock.close()

        # send_command should reconnect and succeed
        result = conn.send_command("ping", retries=1)
        assert result["echoed_type"] == "ping"
        conn.disconnect()

    def test_send_command_exhausts_retries(self, monkeypatch):
        """After all retries fail, ConnectionError is raised."""
        monkeypatch.setattr("autodesk_fusion_mcp.connection._RETRY_DELAY", 0.01)

        conn = FusionConnection(host="127.0.0.1", port=1)
        # Force a socket so the first send attempt actually tries the wire
        conn._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        with pytest.raises(ConnectionError):
            conn.send_command("ping", retries=1)


class TestRecvJson:
    """Edge cases in _recv_json parsing."""

    def _make_server_sending(self, data: bytes):
        """Create a server that sends raw bytes then closes."""
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        def handler():
            c, _ = srv.accept()
            c.recv(4096)  # consume the command
            c.sendall(data)
            c.close()
            srv.close()

        t = threading.Thread(target=handler, daemon=True)
        t.start()
        return port

    def test_json_without_trailing_newline(self):
        """Server sends valid JSON but no newline — fallback parse."""
        resp = {"status": "success", "result": {"ok": True}}
        port = self._make_server_sending(json.dumps(resp).encode())

        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()
        result = conn.send_command("ping", retries=0)
        assert result == {"ok": True}

    def test_a_line_that_is_not_json_is_a_typed_error(self):
        """The add-in's own output is the one thing the client cannot re-ask for.

        A complete line that will not parse used to escape as a bare
        ``JSONDecodeError``, which reached the caller as ``UNKNOWN`` with no hints -
        the shape ``#138`` removed for the add-in's side and left on this one.
        """
        port = self._make_server_sending(b"not json at all\n")

        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()

        with pytest.raises(FusionError) as raised:
            conn.send_command("ping", retries=0)

        assert "not JSON" in str(raised.value)

    def test_json_with_trailing_newline(self):
        """Standard newline-delimited JSON."""
        resp = {"status": "success", "result": {"ok": True}}
        data = (json.dumps(resp) + "\n").encode()
        port = self._make_server_sending(data)

        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()
        result = conn.send_command("ping", retries=0)
        assert result == {"ok": True}

    def test_connection_closed_raises(self):
        """Server closes immediately after accepting."""
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        def handler():
            c, _ = srv.accept()
            c.recv(4096)
            c.close()  # close without sending
            srv.close()

        t = threading.Thread(target=handler, daemon=True)
        t.start()

        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()
        with pytest.raises(ConnectionError):
            conn.send_command("ping", retries=0)


class TestGetConnectionSingleton:
    """Verify the module-level singleton behavior."""

    def test_reset_clears_singleton(self, monkeypatch):
        """reset_connection drops the cache, so the next call rebuilds it."""
        port, _srv, _ = _start_echo_server()
        monkeypatch.setattr("autodesk_fusion_mcp.connection._connection", None)

        first = get_connection(port=port)
        assert get_connection(port=port) is first  # cached

        reset_connection()

        second = get_connection(port=port)
        assert second is not first
        second.disconnect()

    def test_reset_when_no_connection(self, monkeypatch):
        """reset_connection should not error when nothing is cached."""
        monkeypatch.setattr("autodesk_fusion_mcp.connection._connection", None)
        reset_connection()  # must not raise
        assert sys.modules["autodesk_fusion_mcp.connection"]._connection is None

    def test_get_connection_returns_same_instance(self, monkeypatch):
        """Repeated calls return the same connection object."""
        port, _srv, _ = _start_echo_server()
        monkeypatch.setattr("autodesk_fusion_mcp.connection._connection", None)

        c1 = get_connection(port=port)
        c2 = get_connection(port=port)
        assert c1 is c2
        c1.disconnect()


class TestMultipleCommands:
    """Verify sending multiple commands on one connection."""

    def test_sequential_commands(self):
        port, _srv, _ = _start_echo_server()
        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()

        for cmd in ["ping", "get_scene_info", "extrude"]:
            result = conn.send_command(cmd, {"test": cmd})
            assert result["echoed_type"] == cmd
            assert result["echoed_params"]["test"] == cmd

        conn.disconnect()

    def test_command_with_empty_params(self):
        port, _srv, _ = _start_echo_server()
        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()
        result = conn.send_command("ping")
        assert result["echoed_type"] == "ping"
        assert result["echoed_params"] == {}
        conn.disconnect()

    def test_command_with_nested_params(self):
        port, _srv, _ = _start_echo_server()
        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()
        params = {
            "points": [[0, 0], [1, 2], [3, 1]],
            "nested": {"a": 1, "b": [True, False]},
        }
        result = conn.send_command("draw_spline", params)
        assert result["echoed_params"] == params
        conn.disconnect()


class TestStructuredErrors:
    """status:error envelopes must surface as structured FusionError."""

    def _make_error_server(self, response: dict):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        def handler():
            c, _ = srv.accept()
            c.recv(4096)
            c.sendall((json.dumps(response) + "\n").encode())
            c.close()
            srv.close()

        threading.Thread(target=handler, daemon=True).start()
        return port

    def test_error_message_is_classified(self):
        """A bare message envelope gets error_kind from the hints table."""
        port = self._make_error_server(
            {"status": "error", "message": "Unknown command: frobnicate"}
        )
        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()
        with pytest.raises(FusionError) as exc_info:
            conn.send_command("frobnicate")
        assert exc_info.value.error_kind == "UNKNOWN_COMMAND"
        assert exc_info.value.hints  # classified hints, not empty

    def test_explicit_error_kind_and_hints_preserved(self):
        """An envelope carrying error_kind/hints passes them through."""
        port = self._make_error_server(
            {
                "status": "error",
                "error_kind": "TIMEOUT",
                "message": "Command timed out after 30s",
                "hints": ["split it up"],
            }
        )
        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()
        with pytest.raises(FusionError) as exc_info:
            conn.send_command("extrude")
        assert exc_info.value.error_kind == "TIMEOUT"
        assert exc_info.value.hints == ["split it up"]

    def test_a_failure_carries_the_add_in_traceback(self):
        """Pins the client's handling of a `traceback` key in an error envelope.

        The add-in emits no such key today: a handler failure's traceback reaches the
        client inside `result`, not here.
        """
        envelope = {
            "status": "error",
            "message": "regen failed",
            "error_kind": "REGEN_FAILED",
            "hints": ["check the profile"],
            "traceback": (
                'Traceback (most recent call last):\n  File "x.py", line 1\nValueError'
            ),
        }
        port = self._make_error_server(envelope)
        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()
        with pytest.raises(FusionError) as excinfo:
            conn.send_command("extrude")

        assert excinfo.value.error_kind == "REGEN_FAILED"
        assert excinfo.value.traceback.startswith("Traceback (most recent call last):")

    def test_a_failure_without_a_traceback_answers_an_empty_string(self):
        """No key in the envelope is an empty string, never ``None``."""
        envelope = {
            "status": "error",
            "message": "regen failed",
            "error_kind": "REGEN_FAILED",
        }
        port = self._make_error_server(envelope)
        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()
        with pytest.raises(FusionError) as excinfo:
            conn.send_command("extrude")

        assert excinfo.value.traceback == ""


class TestMutationTimeoutSafety:
    """A timed-out mutation must NOT be retried — the add-in may have
    queued or executed it already, and re-sending applies it twice."""

    def _start_silent_server(self, received: list, max_accepts: int = 4):
        """Accept connections, record each command, never respond."""
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(5)
        port = srv.getsockname()[1]

        def handler():
            try:
                with suppress(OSError):
                    for _ in range(max_accepts):
                        c, _ = srv.accept()
                        c.settimeout(5)
                        try:
                            data = c.recv(4096)
                            if data:
                                received.append(json.loads(data.split(b"\n")[0]))
                        finally:
                            c.close()
            finally:
                srv.close()

        threading.Thread(target=handler, daemon=True).start()
        return port

    def test_mutation_not_retried_on_timeout(self, monkeypatch):
        monkeypatch.setattr("autodesk_fusion_mcp.connection._RETRY_DELAY", 0.01)
        received = []
        port = self._start_silent_server(received)

        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()
        with pytest.raises(FusionError) as exc_info:
            conn.send_command("extrude", {"distance": 5}, timeout=0.3)

        assert exc_info.value.error_kind == "TIMEOUT"
        assert "get_scene_info" in str(exc_info.value)
        assert exc_info.value.hints
        # The critical invariant: exactly ONE command reached the server.
        assert len(received) == 1
        assert received[0]["type"] == "extrude"

    def test_read_only_command_retried_on_timeout(self, monkeypatch):
        monkeypatch.setattr("autodesk_fusion_mcp.connection._RETRY_DELAY", 0.01)
        received = []
        port = self._start_silent_server(received)

        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()
        with pytest.raises(ConnectionError):
            conn.send_command("get_scene_info", timeout=0.3, retries=1)

        # Read-only commands are safe to retry: 2 attempts total.
        assert len(received) == 2

    def test_ping_uses_short_timeout(self, monkeypatch):
        """ping() must not block for the full command timeout."""
        monkeypatch.setattr("autodesk_fusion_mcp.connection._PING_TIMEOUT", 0.2)
        received = []
        port = self._start_silent_server(received)

        conn = FusionConnection(host="127.0.0.1", port=port)
        conn.connect()
        import time

        t0 = time.monotonic()
        assert conn.ping() is False
        assert time.monotonic() - t0 < 2.0


class TestEndpointChange:
    """get_connection must not silently reuse a connection aimed at a
    different host/port."""

    def test_different_port_recreates_connection(self, monkeypatch):
        port, _srv, _ = _start_echo_server()
        monkeypatch.setattr("autodesk_fusion_mcp.connection._connection", None)

        c1 = get_connection(port=port)
        c2 = get_connection(port=port + 1)  # nothing listens there
        assert c2 is not c1
        assert c2.port == port + 1
        assert c2.connected is False  # connect() failed, object replaced
        c1.disconnect()

    def test_same_endpoint_reuses_connection(self, monkeypatch):
        port, _srv, _ = _start_echo_server()
        monkeypatch.setattr("autodesk_fusion_mcp.connection._connection", None)

        c1 = get_connection(port=port)
        c2 = get_connection(port=port)
        assert c1 is c2
        c1.disconnect()


def test_the_cli_port_default_is_the_one_parser_connection_owns():
    """``FUSION_MCP_PORT`` must be parsed in one place, with one failure mode.

    ``connection.default_port`` falls back to 9876 and warns; ``server`` used to
    do its own ``int(os.environ[...])`` in a click default, which raises at
    start-up instead, so the same typo killed one entry point and not the other.
    Sharing the parser is the fix, and the identity check is what keeps a second
    one from reappearing quietly.
    """
    from autodesk_fusion_mcp import server
    from autodesk_fusion_mcp.connection import default_host, default_port

    defaults = {param.name: param.default for param in server.main.params}
    assert defaults["port"] is default_port
    assert defaults["host"] is default_host


def test_a_bad_port_falls_back_instead_of_refusing(monkeypatch):
    """A typo must warn and use 9876 - the CLI and the socket agree on that now."""
    from autodesk_fusion_mcp import connection

    monkeypatch.setenv("FUSION_MCP_PORT", "not-a-port")
    assert connection.default_port() == 9876


def test_the_port_parser_reads_the_environment(monkeypatch):
    from autodesk_fusion_mcp import connection

    monkeypatch.setenv("FUSION_MCP_PORT", "9999")
    monkeypatch.setenv("FUSION_MCP_HOST", "10.0.0.9")
    assert connection.default_port() == 9999
    assert connection.default_host() == "10.0.0.9"


# ---------------------------------------------------------------------------
# The socket token (#253)
# ---------------------------------------------------------------------------

#: A token of the documented shape: 32 bytes, as hex.
_HEX = "a" * 64


class _AddInBridge:
    """The add-in's bridge seam: records the commands, answers a success envelope."""

    def __init__(self):
        self.commands: list[dict] = []

    def submit(self, command):
        self.commands.append(command)
        return {"status": "success", "result": {"ok": True}}


def _start_addin(token_value=None):
    """A real add-in socket on an ephemeral port, and the bridge behind it.

    The add-in's own server rather than a stub: the handshake is the property under
    test, and a stub that answers it would pin the stub.  Nothing here needs Fusion -
    ``socket_server`` imports no ``adsk``.
    """
    from addon.server.socket_server import AutodeskFusionMCPServer

    bridge = _AddInBridge()
    server = AutodeskFusionMCPServer(
        bridge, host="127.0.0.1", port=0, token=token_value
    )
    assert server.start() is True
    deadline = time.monotonic() + 5.0
    while server._socket is None:
        assert time.monotonic() < deadline, "the listener never bound its port"
        time.sleep(0.005)
    return server, bridge, server._socket.getsockname()[1]


@pytest.fixture
def no_token(tmp_path, monkeypatch):
    """Neither token source configured, whatever this machine holds."""
    from autodesk_fusion_mcp import _token as token

    monkeypatch.delenv(token.TOKEN_ENV, raising=False)
    monkeypatch.setenv(token.TOKEN_FILE_ENV, str(tmp_path / "absent"))
    return tmp_path


def _spy_on_the_handshake(server):
    """Record every frame that reaches the gate, and still run the real one.

    The auth frame is answered by the socket thread and never dispatched, so the bridge
    cannot see it: the gate itself is what has to be counted, and an instance attribute
    is enough because the handler reaches it through ``self``.
    """
    frames: list[dict] = []
    authenticate = server._authenticate

    def counting(client, command):
        frames.append(command)
        return authenticate(client, command)

    server._authenticate = counting
    return frames


def test_no_token_configured_presents_nothing(no_token):
    """The loopback path is unchanged: no handshake is attempted, the command runs."""
    server, bridge, port = _start_addin()
    frames = _spy_on_the_handshake(server)
    conn = FusionConnection(port=port)
    try:
        assert conn.connect() is True
        conn.send_command("ping")
    finally:
        conn.disconnect()
        server.stop()

    assert frames == []
    assert [entry["type"] for entry in bridge.commands] == ["ping"]


def test_the_token_is_presented_once_per_connection(no_token, monkeypatch):
    """On ``connect``, not on each command: the cost is once per connection."""
    from autodesk_fusion_mcp import _token as token

    server, bridge, port = _start_addin(_HEX)
    frames = _spy_on_the_handshake(server)
    monkeypatch.setenv(token.TOKEN_ENV, _HEX)
    conn = FusionConnection(port=port)
    try:
        assert conn.connect() is True
        conn.send_command("ping")
        conn.send_command("ping")
        assert [entry["type"] for entry in bridge.commands] == ["ping", "ping"]

        assert conn.reconnect() is True
        conn.send_command("ping")
    finally:
        conn.disconnect()
        server.stop()

    assert [entry["type"] for entry in frames] == ["auth", "auth"], (
        "one handshake per connection, not one per command"
    )
    assert [entry["token"] for entry in frames] == [_HEX, _HEX]


def test_the_token_file_is_read_when_the_connection_opens(no_token, monkeypatch):
    """Resolved at connect, not at import: an ``--init-token`` run is picked up."""
    from autodesk_fusion_mcp import _token as token

    path = no_token / "token"
    path.write_text(_HEX + "\n", encoding="utf-8")
    monkeypatch.setenv(token.TOKEN_FILE_ENV, str(path))
    server, bridge, port = _start_addin(_HEX)
    frames = _spy_on_the_handshake(server)
    conn = FusionConnection(port=port)
    try:
        assert conn.connect() is True
        conn.send_command("ping")
    finally:
        conn.disconnect()
        server.stop()

    assert [entry["token"] for entry in frames] == [_HEX]
    assert [entry["type"] for entry in bridge.commands] == ["ping"]


def test_a_wrong_token_is_a_typed_refusal(no_token, monkeypatch):
    """The kind survives: ``UNAUTHORIZED`` is what the caller branches on."""
    from autodesk_fusion_mcp import _token as token

    server, bridge, port = _start_addin(_HEX)
    monkeypatch.setenv(token.TOKEN_ENV, "b" * 64)
    conn = FusionConnection(port=port)
    try:
        with pytest.raises(FusionError) as raised:
            conn.connect()
    finally:
        server.stop()

    assert raised.value.error_kind == "UNAUTHORIZED"
    assert raised.value.hints, "the refusal carries the advice that fixes it"
    assert conn.connected is False, "a refused socket is not kept"
    assert bridge.commands == [], "nothing was dispatched to the add-in"


def test_a_client_with_no_token_is_refused_on_its_first_command(no_token):
    """A client with nothing to present sends nothing, so it learns on the first call.

    The socket answers the handshake itself, which is why ``connect`` has no reply to
    read when it presented no token: the add-in cannot refuse what has not been said.
    The refusal is typed and dispatched nothing, so the design is unchanged.
    """
    server, bridge, port = _start_addin(_HEX)
    conn = FusionConnection(port=port)
    try:
        assert conn.connect() is True
        with pytest.raises(FusionError) as raised:
            conn.send_command("ping", retries=0)
    finally:
        conn.disconnect()
        server.stop()

    assert raised.value.error_kind == "UNAUTHORIZED"
    assert raised.value.hints
    assert conn.connected is False, "a socket the add-in closed is not kept"
    assert bridge.commands == [], "the refused command was never dispatched"


def test_the_refusal_is_the_add_ins_own_sentence(no_token):
    """One copy of the text: the client reports what the socket answered."""
    from addon.server import token as addon_token

    server, _bridge, port = _start_addin(_HEX)
    conn = FusionConnection(port=port, token="c" * 64)
    try:
        with pytest.raises(FusionError) as raised:
            conn.connect()
    finally:
        server.stop()

    assert str(raised.value) == str(addon_token.token_refusal())
    assert raised.value.hints == list(addon_token.token_refusal().hints)
