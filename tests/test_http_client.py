"""The package's client for the add-in's embedded Streamable HTTP endpoint.

Most cases run against the real ``StreamableHTTPServer`` on an ephemeral loopback
port with a recording bridge, so the client and the endpoint negotiate the same wire
format the scripts use.  Parser and refusal branches use small direct fixtures.
"""

from __future__ import annotations

import json
import pathlib
import sys
import threading

import pytest

from autodesk_fusion_mcp import _token, http_client
from autodesk_fusion_mcp.errors import FusionError
from autodesk_fusion_mcp.http_client import (
    HttpConnection,
    HttpProtocolError,
    _first_text,
    _parse_error,
    _parse_fields,
)

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from addon.server import http_server as addon_http  # noqa: E402
from addon.server.http_server import StreamableHTTPServer  # noqa: E402


class RecordingBridge:
    def __init__(self):
        self.commands: list[dict] = []
        self.timeouts: list[float] = []
        self.reply: dict = {
            "status": "success",
            "result": {
                "ok": True,
                "app_version": "2707.1.38",
                "active_document": "Plate",
                "queue_depth": 2,
            },
        }

    def submit(self, command: dict, timeout: float = 30.0) -> dict:
        self.commands.append(command)
        self.timeouts.append(timeout)
        if command.get("type") == "ping":
            return {
                "status": "success",
                "result": {"ok": True, "status": "pong"},
            }
        return self.reply


@pytest.fixture
def endpoint():
    bridge = RecordingBridge()
    server = StreamableHTTPServer(bridge, host="127.0.0.1", port=0)
    assert server.start() is True
    try:
        yield server, bridge
    finally:
        server.stop()


@pytest.fixture
def clean_token(tmp_path, monkeypatch):
    monkeypatch.delenv(_token.TOKEN_ENV, raising=False)
    monkeypatch.setenv(_token.TOKEN_FILE_ENV, str(tmp_path / "absent"))


def test_http_client_constants_match_the_addin_endpoint():
    assert http_client.DEFAULT_HTTP_HOST == addon_http.DEFAULT_HTTP_HOST
    assert http_client.DEFAULT_HTTP_PORT == addon_http.DEFAULT_HTTP_PORT
    assert http_client.DEFAULT_HTTP_PATH == addon_http.DEFAULT_HTTP_PATH
    assert http_client.HTTP_HOST_ENV == addon_http.HTTP_HOST_ENV
    assert http_client.HTTP_PORT_ENV == addon_http.HTTP_PORT_ENV


def test_environment_defaults_and_endpoint_format(monkeypatch, caplog):
    monkeypatch.delenv(http_client.HTTP_HOST_ENV, raising=False)
    monkeypatch.delenv(http_client.HTTP_PORT_ENV, raising=False)

    assert http_client.default_host() == "127.0.0.1"
    assert http_client.default_port() == 9877
    assert http_client.format_endpoint() == "http://127.0.0.1:9877/mcp"

    monkeypatch.setenv(http_client.HTTP_HOST_ENV, "::1")
    monkeypatch.setenv(http_client.HTTP_PORT_ENV, "9999")
    assert http_client.format_endpoint() == "http://[::1]:9999/mcp"
    assert http_client.format_endpoint("10.0.0.5", 9878, "/mcp") == (
        "http://10.0.0.5:9878/mcp"
    )
    assert HttpConnection(host="[::1]", port=1).host == "::1"


def test_an_invalid_http_port_warns_and_falls_back(monkeypatch, caplog):
    monkeypatch.setenv(http_client.HTTP_PORT_ENV, "not-a-port")

    with caplog.at_level("WARNING", logger="autodesk_fusion_mcp.http_client"):
        assert http_client.default_port() == 9877
    assert "FUSION_MCP_HTTP_PORT" in caplog.text


def test_parse_fields_handles_scalars_and_ignores_nested_sections():
    text = "\n".join(
        [
            "**execute_code** OK",
            "  executed: True",
            '  result: {"reloaded": true}',
            "  output: ",
            "  count: -2",
            "  absent: None",
            "  ready: False",
            "  hints:",
            "    - ignored",
            "  deltas:",
            "    body_count: 1 → 2 (Δ+1)",
            "  malformed",
        ]
    )

    assert _parse_fields(text) == {
        "executed": True,
        "result": '{"reloaded": true}',
        "output": "",
        "count": -2,
        "absent": None,
        "ready": False,
    }


def test_parse_fields_coerces_decimals_but_not_multi_dot_versions():
    text = "\n".join(
        [
            "**health** OK",
            "  elapsed_s: 12.345",
            "  app_version: 2707.1.38",
            "  negative: -0.5",
            "  whole: 2",
        ]
    )

    assert _parse_fields(text) == {
        "elapsed_s": 12.345,
        "app_version": "2707.1.38",
        "negative": -0.5,
        "whole": 2,
    }


def test_busy_health_round_trip_parses_elapsed_s_as_float(endpoint, clean_token):
    server, bridge = endpoint
    bridge.reply = {
        "status": "success",
        "result": {
            "ok": True,
            "busy": True,
            "current_command": "execute_code",
            "elapsed_s": 12.345,
            "queue_depth": 2,
            "main_thread_answered": False,
            "app_version": "2707.1.38",
            "active_document": "Plate",
        },
    }
    conn = HttpConnection(host="127.0.0.1", port=server.port)
    assert conn.connect() is True
    try:
        reply = conn.health(timeout=3.0)
    finally:
        conn.disconnect()

    assert reply["elapsed_s"] == pytest.approx(12.345)
    assert isinstance(reply["elapsed_s"], float)
    assert reply["app_version"] == "2707.1.38"
    assert reply["busy"] is True
    assert reply["main_thread_answered"] is False
    assert reply["current_command"] == "execute_code"
    assert reply["queue_depth"] == 2


def test_parse_error_reads_header_message_hints_and_traceback():
    text = "\n".join(
        [
            "**health** ERROR (BODY_NOT_FOUND)",
            "  Body 'Nope' not found",
            "  hints:",
            "    - call get_scene_info",
            "    - check the name",
            "",
            "traceback:",
            "Traceback (most recent call last):",
            "  boom",
        ]
    )

    exc = _parse_error("health", text)

    assert exc.error_kind == "BODY_NOT_FOUND"
    assert str(exc) == "Body 'Nope' not found"
    assert exc.hints == ["call get_scene_info", "check the name"]
    assert exc.traceback.startswith("Traceback")
    fallback = _parse_error("health", "plain failure")
    assert fallback.error_kind == "UNKNOWN"
    assert str(fallback) == "plain failure"


def test_parse_error_reads_timeout_running_kind():
    text = "\n".join(
        [
            "**extrude** ERROR (TIMEOUT_RUNNING)",
            "  Command timed out after 30.0s while running; it may have applied",
            "  hints:",
            "    - Call get_scene_info before retrying.",
        ]
    )

    exc = _parse_error("extrude", text)

    assert exc.error_kind == "TIMEOUT_RUNNING"
    assert "may have applied" in str(exc)
    assert exc.hints == ["Call get_scene_info before retrying."]


def test_first_text_requires_a_text_block():
    with pytest.raises(HttpProtocolError) as raised:
        _first_text({"content": [{"type": "image", "data": "x"}]})
    assert raised.value.error_kind == "INTERNAL_ERROR"


def test_connect_ping_and_health_round_trip(endpoint, clean_token):
    server, bridge = endpoint
    conn = HttpConnection(host="127.0.0.1", port=server.port)

    assert conn.connect() is True
    assert conn.connected is True
    assert conn.connect() is True, "a second connect reuses the logical connection"
    assert conn.ping() is True
    assert conn.endpoint == f"http://127.0.0.1:{server.port}/mcp"
    assert bridge.commands[0]["type"] == "ping"

    reply = conn.health(timeout=3.0)

    assert reply == {
        "ok": True,
        "app_version": "2707.1.38",
        "active_document": "Plate",
        "queue_depth": 2,
    }
    assert bridge.commands[-1] == {"type": "health", "params": {}}
    assert bridge.timeouts[-1] == 5.0, "health keeps the endpoint's short bound"
    conn.disconnect()
    assert conn.connected is False
    assert conn.reconnect() is True


def test_connect_returns_false_when_nothing_listens(clean_token):
    server = StreamableHTTPServer(RecordingBridge(), host="127.0.0.1", port=0)
    assert server.start() is True
    port = server.port
    server.stop()
    conn = HttpConnection(host="127.0.0.1", port=port, timeout=0.5)

    assert conn.connect() is False
    assert conn.ping() is False
    assert conn.connected is False


def test_call_tool_fields_parses_execute_code_result(endpoint, clean_token):
    server, bridge = endpoint
    bridge.reply = {
        "status": "success",
        "result": {
            "executed": True,
            "result": '{"reloaded": true}',
            "output": "",
        },
    }
    conn = HttpConnection(host="127.0.0.1", port=server.port)

    fields = conn.call_tool_fields("execute_code", {"code": "1"})

    assert fields == {
        "executed": True,
        "result": '{"reloaded": true}',
        "output": "",
    }
    assert bridge.commands[-1] == {
        "type": "execute_code",
        "params": {"code": "1"},
    }


def test_a_tool_error_becomes_a_typed_fusion_error(endpoint, clean_token):
    server, bridge = endpoint
    bridge.reply = {
        "status": "success",
        "result": {
            "ok": False,
            "error_kind": "BODY_NOT_FOUND",
            "error_message": "Body 'Nope' not found",
            "hints": ["call get_scene_info"],
            "traceback": "Traceback (most recent call last):\n  boom",
        },
    }
    conn = HttpConnection(host="127.0.0.1", port=server.port)

    with pytest.raises(FusionError) as raised:
        conn.call_tool_fields("get_object_info", {"name": "Nope"})

    assert type(raised.value) is FusionError
    assert raised.value.error_kind == "BODY_NOT_FOUND"
    assert str(raised.value) == "Body 'Nope' not found"
    assert raised.value.hints == ["call get_scene_info"]
    assert raised.value.traceback.startswith("Traceback")


def test_an_unregistered_tool_maps_to_unknown_command(endpoint, clean_token):
    """The endpoint says Unknown tool, not a typed body; map it to UNKNOWN_COMMAND."""
    server, _bridge = endpoint
    conn = HttpConnection(host="127.0.0.1", port=server.port)

    with pytest.raises(FusionError) as raised:
        conn.call_tool_fields("no_such_tool", {})

    assert type(raised.value) is FusionError
    assert raised.value.error_kind == "UNKNOWN_COMMAND"
    assert "Unknown tool: no_such_tool" in str(raised.value)


def test_bearer_token_is_sent_when_configured(endpoint, clean_token, monkeypatch):
    server, _bridge = endpoint
    token = "a" * 64
    server.token = token
    conn = HttpConnection(host="127.0.0.1", port=server.port)
    with pytest.raises(HttpProtocolError) as refused:
        conn.connect()
    assert refused.value.error_kind == "UNAUTHORIZED"
    assert refused.value.hints

    monkeypatch.setenv(_token.TOKEN_ENV, token)
    assert conn.connect() is True
    assert conn.ping() is True


def test_http_refusals_and_malformed_replies_are_errors(endpoint, clean_token):
    server, _bridge = endpoint
    conn = HttpConnection(host="127.0.0.1", port=server.port, path="/wrong")
    with pytest.raises(HttpProtocolError) as not_found:
        conn.connect()
    assert not_found.value.error_kind == "UNKNOWN"
    assert "HTTP 404" in str(not_found.value)

    good_path = HttpConnection(host="127.0.0.1", port=server.port)
    with pytest.raises(HttpProtocolError) as unknown_method:
        good_path._request("no/such/method", {}, timeout=5.0)
    assert "Method not found" in str(unknown_method.value)

    with pytest.raises(HttpProtocolError) as non_json:
        good_path._parse_response(200, b"not json")
    assert "non-JSON" in str(non_json.value)
    with pytest.raises(HttpProtocolError) as no_result:
        good_path._parse_response(200, b'{"jsonrpc":"2.0","id":1}')
    assert "without a result" in str(no_result.value)
    with pytest.raises(HttpProtocolError) as server_error:
        good_path._parse_response(500, b'{"error":{"code":-32603,"message":"boom"}}')
    assert "boom" in str(server_error.value)
    with pytest.raises(HttpProtocolError) as plain_error:
        good_path._parse_response(503, b"")
    assert "HTTP 503" in str(plain_error.value)


def test_transport_exceptions_become_connection_errors(monkeypatch):
    created: list = []

    class BrokenConnection:
        def __init__(self, *args, **kwargs):
            self.closed = False
            created.append(self)

        def request(self, *args, **kwargs):
            raise TimeoutError("timed out")

        def close(self):
            self.closed = True

    monkeypatch.setattr(http_client.http.client, "HTTPConnection", BrokenConnection)
    conn = HttpConnection(host="127.0.0.1", port=9877)

    with pytest.raises(ConnectionError, match="timed out"):
        conn._request("ping", {}, timeout=0.1)
    assert created and created[-1].closed is True


def test_unreachable_health_still_maps_through_transport(monkeypatch):
    """Health's timeout is a transport failure; the caller maps it to NO_ANSWER."""
    created: list = []

    class BrokenConnection:
        def __init__(self, *args, **kwargs):
            self.closed = False
            created.append(self)

        def request(self, *args, **kwargs):
            raise ConnectionRefusedError("refused")

        def close(self):
            self.closed = True

    monkeypatch.setattr(http_client.http.client, "HTTPConnection", BrokenConnection)
    conn = HttpConnection(host="127.0.0.1", port=9877)

    with pytest.raises(ConnectionError):
        conn.health()
    assert created and created[-1].closed is True


def test_request_returns_the_addins_raw_mcp_result_object(endpoint, clean_token):
    """The proxy's seam: one JSON-RPC method, the raw result, no parsing."""
    server, _bridge = endpoint
    conn = HttpConnection(host="127.0.0.1", port=server.port)

    result = conn.request("tools/call", {"name": "ping", "arguments": {}})
    explicit = conn.request(
        "tools/call", {"name": "ping", "arguments": {}}, timeout=5.0
    )

    assert result["isError"] is False
    assert result["content"][0]["text"] == "**ping** OK\n  status: pong"
    assert explicit == result


def test_request_forwards_the_timeout_to_the_transport(monkeypatch):
    seen: list[float | None] = []

    class Capture:
        def __init__(self, host, port, timeout=None):
            seen.append(timeout)

        def request(self, method, path, body, headers):
            raise ConnectionRefusedError("refused")

        def close(self):
            pass

    monkeypatch.setattr(http_client.http.client, "HTTPConnection", Capture)
    conn = HttpConnection(host="127.0.0.1", port=9877, timeout=12.5)

    with pytest.raises(ConnectionError):
        conn.request("ping", {})
    with pytest.raises(ConnectionError):
        conn.request("ping", {}, timeout=2.5)

    assert seen == [12.5, 2.5]


def test_concurrent_requests_get_distinct_jsonrpc_ids(monkeypatch):
    ids: list[int] = []
    lock = threading.Lock()

    class Response:
        status = 200

        def read(self):
            return b'{"jsonrpc":"2.0","id":0,"result":{"ok":true}}'

    class Capture:
        def __init__(self, host, port, timeout=None):
            pass

        def request(self, method, path, body, headers):
            payload = json.loads(body)
            with lock:
                ids.append(payload["id"])

        def getresponse(self):
            return Response()

        def close(self):
            pass

    monkeypatch.setattr(http_client.http.client, "HTTPConnection", Capture)
    conn = HttpConnection(host="127.0.0.1", port=9877)
    threads = [
        threading.Thread(target=conn.request, args=("ping", {})) for _ in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert sorted(ids) == list(range(1, 9))
