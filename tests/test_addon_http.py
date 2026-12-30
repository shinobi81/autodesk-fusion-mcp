"""Conformance tests for the add-in's stdlib Streamable HTTP MCP endpoint (#300).

The endpoint is independent of Fusion's API, so these tests drive a real
``ThreadingHTTPServer`` on an ephemeral loopback port with a recording bridge and
raw HTTP requests - one case per protocol rule - plus the real ``mcp`` SDK v2
client in both its modern (``mode="auto"``) and legacy (``mode="legacy"``) eras.
"""

from __future__ import annotations

import asyncio
import base64
import http.client
import json
import pathlib
import sys
import threading
from typing import Any

import pytest
from mcp import types as mcp_types

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from addon.server import hints as addon_hints  # noqa: E402
from addon.server import http_server as addon_http  # noqa: E402
from addon.server import reporting as addon_reporting  # noqa: E402
from addon.server import token as addon_token  # noqa: E402
from addon.server import tools as addon_tools  # noqa: E402
from addon.server.http_server import (  # noqa: E402
    DEFAULT_HTTP_HOST,
    DEFAULT_HTTP_PORT,
    LEGACY_PROTOCOL_VERSIONS,
    MODERN_PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    StreamableHTTPServer,
)

_TIMEOUT = 5.0


class _RecordingBridge:
    """The bridge seam: records commands, answers a scripted envelope."""

    def __init__(self):
        self.commands: list[dict] = []
        self.reply: dict = {"status": "success", "result": {"ok": True}}
        self.timeouts: list[float] = []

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
def http_server():
    bridge = _RecordingBridge()
    server = StreamableHTTPServer(bridge, host="127.0.0.1", port=0)
    assert server.start() is True
    try:
        yield server, bridge
    finally:
        server.stop()


def _headers(**extra: str) -> dict[str, str]:
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    headers.update(extra)
    return headers


def _raw(
    server: StreamableHTTPServer,
    body: object | bytes | None,
    *,
    method: str = "POST",
    path: str = "/mcp",
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    payload: bytes
    if isinstance(body, (dict, list)):
        payload = json.dumps(body).encode("utf-8")
    elif isinstance(body, str):
        payload = body.encode("utf-8")
    elif isinstance(body, bytes):
        payload = body
    else:
        payload = b""
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=_TIMEOUT)
    try:
        connection.request(
            method,
            path,
            body=payload,
            headers=_headers() if headers is None else headers,
        )
        response = connection.getresponse()
        data = response.read()
        reply_headers = {name.lower(): value for name, value in response.getheaders()}
        return response.status, reply_headers, data
    finally:
        connection.close()


def _json_response(
    format_response: tuple[int, dict[str, str], bytes],
) -> tuple[int, dict[str, str], Any]:
    status, headers, data = format_response
    parsed: Any = json.loads(data) if data else None
    return status, headers, parsed


def _meta(version: str = MODERN_PROTOCOL_VERSION) -> dict:
    return {
        "io.modelcontextprotocol/protocolVersion": version,
        "io.modelcontextprotocol/clientCapabilities": {},
    }


def _modern_body(
    method: str, params: dict | None = None, *, version: str = MODERN_PROTOCOL_VERSION
) -> dict:
    body_params = dict(params or {})
    body_params["_meta"] = _meta(version)
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": body_params,
    }


def _modern_post(
    server: StreamableHTTPServer,
    method: str,
    params: dict | None = None,
    *,
    name: str | None = None,
    body: dict | None = None,
    header_version: str = MODERN_PROTOCOL_VERSION,
    header_method: str | None = None,
    extra_headers: dict[str, str] | None = None,
):
    request = body if body is not None else _modern_body(method, params)
    headers = _headers(
        **{
            "MCP-Protocol-Version": header_version,
            "Mcp-Method": method if header_method is None else header_method,
        }
    )
    if name is not None:
        headers["Mcp-Name"] = name
    if extra_headers:
        headers.update(extra_headers)
    return _raw(server, request, headers=headers)


def _legacy_post(
    server: StreamableHTTPServer,
    body: dict,
    *,
    version: str | None = None,
    extra_headers: dict[str, str] | None = None,
):
    headers = _headers()
    if version is not None:
        headers["MCP-Protocol-Version"] = version
    if extra_headers:
        headers.update(extra_headers)
    return _raw(server, body, headers=headers)


# ---------------------------------------------------------------------------
# Constants and loopback guard
# ---------------------------------------------------------------------------


def test_defaults_and_supported_versions_are_the_documented_ones():
    assert DEFAULT_HTTP_HOST == "127.0.0.1"
    assert DEFAULT_HTTP_PORT == 9877
    assert MODERN_PROTOCOL_VERSION == "2026-07-28"
    assert LEGACY_PROTOCOL_VERSIONS == ("2025-11-25", "2025-06-18", "2025-03-26")
    assert SUPPORTED_PROTOCOL_VERSIONS == (
        "2026-07-28",
        "2025-11-25",
        "2025-06-18",
        "2025-03-26",
    )


def test_a_non_loopback_bind_without_a_token_is_refused_and_names_init_token(caplog):
    bridge = _RecordingBridge()
    server = StreamableHTTPServer(bridge, host="0.0.0.0", port=0)

    with caplog.at_level("ERROR", logger="autodeskfusionmcp.http"):
        assert server.start() is False

    assert server.port == 0
    assert "--init-token" in caplog.text
    assert addon_token.TOKEN_FILE_ENV in caplog.text
    assert server.is_running() is False


# ---------------------------------------------------------------------------
# Modern era: 2026-07-28
# ---------------------------------------------------------------------------


def test_modern_discover_reports_versions_capabilities_and_cache_hints(http_server):
    server, bridge = http_server
    status, headers, reply = _json_response(_modern_post(server, "server/discover"))

    assert status == 200
    assert headers["content-type"].startswith("application/json")
    result = reply["result"]
    assert result["supportedVersions"] == list(SUPPORTED_PROTOCOL_VERSIONS)
    assert set(result["capabilities"]) >= {"tools", "resources", "prompts"}
    assert result["resultType"] == "complete"
    assert result["ttlMs"] == 0
    assert result["cacheScope"] == "private"
    assert result["_meta"]["io.modelcontextprotocol/serverInfo"] == {
        "name": "autodesk-fusion-mcp",
        "version": addon_reporting.package_version(),
    }
    assert headers["server"] == (
        f"AutodeskFusionMCP/{addon_reporting.package_version()}"
    )
    assert bridge.commands == []


def test_modern_tools_list_returns_the_canonical_registry(http_server):
    server, bridge = http_server
    status, _, reply = _json_response(_modern_post(server, "tools/list"))

    assert status == 200
    result = reply["result"]
    assert len(result["tools"]) == len(addon_tools.TOOLS) == 107
    assert result["resultType"] == "complete"
    assert result["ttlMs"] == 0
    assert result["cacheScope"] == "private"
    assert result["tools"][0]["name"] == addon_tools.TOOLS[0]["name"]
    assert bridge.commands == []


def test_modern_tools_call_dispatches_through_the_bridge(http_server):
    server, bridge = http_server
    bridge.reply = {"status": "success", "result": {"ok": True, "pong": True}}

    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "ping", "arguments": {}},
            name="ping",
        )
    )

    assert status == 200
    result = reply["result"]
    assert result["resultType"] == "complete"
    assert result["isError"] is False
    assert "**ping** OK" in result["content"][0]["text"]
    assert bridge.commands == [
        {"type": "ping", "params": {}},
    ]
    assert "_meta" in result


def test_modern_tools_call_enforces_the_shared_schema_gate(http_server):
    server, bridge = http_server

    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "extrude", "arguments": {"height": 1.0, "direction": "both"}},
            name="extrude",
        )
    )

    assert status == 200
    result = reply["result"]
    assert result["isError"] is True
    assert "INVALID_INPUT" in result["content"][0]["text"]
    assert bridge.commands == []


def test_modern_tools_call_journals_and_formats_an_addin_failure(http_server):
    server, bridge = http_server
    addon_reporting.reset_session()
    bridge.reply = {
        "status": "success",
        "result": {
            "ok": False,
            "error_kind": "BODY_NOT_FOUND",
            "error_message": "Body 'Nope' not found",
            "hints": ["call get_scene_info"],
            "traceback": "Traceback (...)",
        },
    }

    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "get_object_info", "arguments": {"name": "Nope"}},
            name="get_object_info",
        )
    )

    assert status == 200
    result = reply["result"]
    assert result["isError"] is True
    assert "BODY_NOT_FOUND" in result["content"][0]["text"]
    assert addon_reporting.journal()[-1]["error_kind"] == "BODY_NOT_FOUND"


def test_modern_tools_call_maps_a_bridge_error_envelope_to_is_error(http_server):
    server, bridge = http_server
    bridge.reply = {
        "status": "error",
        "error_kind": "TIMEOUT",
        "message": "Command timed out after 30.0s",
        "hints": ["call get_scene_info"],
    }

    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "extrude", "arguments": {"height": 1.0}},
            name="extrude",
        )
    )

    assert status == 200
    result = reply["result"]
    assert result["isError"] is True
    text = result["content"][0]["text"]
    assert "TIMEOUT" in text
    assert "Command timed out" in text


def test_timeout_envelopes_keep_distinct_error_kinds_at_the_mcp_surface(
    http_server,
):
    """The bridge's two timeout outcomes render as TIMEOUT vs TIMEOUT_RUNNING.

    The bridge distinguishes a still-PENDING timeout (``may_have_applied: false``)
    from a CLAIMED/RUNNING one (``may_have_applied: true``); dispatch and the MCP
    surface must pass the kind through so a client can branch on it instead of
    parsing prose.
    """
    server, bridge = http_server
    bridge.reply = {
        "status": "error",
        "error_kind": "TIMEOUT",
        "may_have_applied": False,
        "state": "pending",
        "message": "Command timed out after 30.0s while pending; it was cancelled "
        "and never ran",
        "hints": [
            "The command was cancelled while pending and never ran.",
            "Nothing was written by this call.",
            "Retry once the main thread responds.",
        ],
    }

    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "extrude", "arguments": {"height": 1.0}},
            name="extrude",
        )
    )

    assert status == 200
    result = reply["result"]
    assert result["isError"] is True
    text = result["content"][0]["text"]
    assert text.startswith("**extrude** ERROR (TIMEOUT)")
    assert "ERROR (TIMEOUT_RUNNING)" not in text

    bridge.reply = {
        "status": "error",
        "error_kind": "TIMEOUT_RUNNING",
        "may_have_applied": True,
        "state": "running",
        "message": "Command timed out after 30.0s while running; if this was a "
        "mutation, it may still complete and may have applied",
        "hints": [
            "The command had already started.",
            "It was not cancelled and its result was discarded.",
            "If this was a mutation, it may still be running.",
            "It may already have changed the design.",
            "Call get_scene_info before retrying.",
            "Also run the family's verify check.",
        ],
    }

    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "extrude", "arguments": {"height": 1.0}},
            name="extrude",
        )
    )

    assert status == 200
    result = reply["result"]
    assert result["isError"] is True
    text = result["content"][0]["text"]
    assert text.startswith("**extrude** ERROR (TIMEOUT_RUNNING)")
    assert "get_scene_info" in text


def test_modern_resources_and_prompts_use_the_canonical_surface(http_server):
    server, bridge = http_server
    status, _, reply = _json_response(_modern_post(server, "resources/list"))
    assert status == 200
    assert len(reply["result"]["resources"]) == 3
    assert reply["result"]["ttlMs"] == 0

    status, _, reply = _json_response(_modern_post(server, "resources/templates/list"))
    assert status == 200
    assert len(reply["result"]["resourceTemplates"]) == 2

    status, _, reply = _json_response(
        _modern_post(
            server,
            "resources/read",
            {"uri": "autodesk-fusion-mcp://status"},
            name="autodesk-fusion-mcp://status",
        )
    )
    assert status == 200
    assert reply["result"]["contents"][0]["uri"] == "autodesk-fusion-mcp://status"

    status, _, reply = _json_response(_modern_post(server, "prompts/list"))
    assert status == 200
    assert len(reply["result"]["prompts"]) == 3

    status, _, reply = _json_response(
        _modern_post(
            server,
            "prompts/get",
            {"name": "create-box", "arguments": {"length": "42"}},
            name="create-box",
        )
    )
    assert status == 200
    assert "height=42" in reply["result"]["messages"][0]["content"]["text"]
    assert bridge.commands == [{"type": "ping", "params": {}}]


def test_modern_notification_returns_202_with_no_body(http_server):
    server, bridge = http_server
    body = {
        "jsonrpc": "2.0",
        "method": "notifications/cancelled",
        "params": {"requestId": 1, "reason": "done"},
    }

    status, headers, data = _modern_post(server, "notifications/cancelled", body=body)

    assert status == 202
    assert data == b""
    assert "content-type" not in headers
    assert bridge.commands == []


def test_modern_missing_meta_is_rejected_before_dispatch(http_server):
    server, bridge = http_server
    body = {
        "jsonrpc": "2.0",
        "id": 7,
        "method": "tools/list",
        "params": {},
    }
    status, _, reply = _json_response(_modern_post(server, "tools/list", body=body))

    assert status == 400
    assert reply["id"] == 7
    assert reply["error"]["code"] == -32602
    assert "params._meta" in reply["error"]["message"]
    assert bridge.commands == []


def test_modern_partial_meta_names_the_missing_keys(http_server):
    server, _ = http_server
    body = {
        "jsonrpc": "2.0",
        "id": 8,
        "method": "tools/list",
        "params": {
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": MODERN_PROTOCOL_VERSION
            }
        },
    }
    status, _, reply = _json_response(_modern_post(server, "tools/list", body=body))

    assert status == 400
    assert reply["error"]["code"] == -32602
    assert "clientCapabilities" in reply["error"]["message"]


def test_modern_protocol_header_mismatch_is_32020(http_server):
    server, _ = http_server
    body = _modern_body("tools/list", version="2025-11-25")

    status, _, reply = _json_response(_modern_post(server, "tools/list", body=body))

    assert status == 400
    assert reply["error"]["code"] == -32020


def test_modern_method_header_mismatch_is_32020(http_server):
    server, _ = http_server
    status, _, reply = _json_response(
        _modern_post(server, "tools/list", header_method="tools/call")
    )

    assert status == 400
    assert reply["error"]["code"] == -32020


def test_modern_name_header_is_required_and_must_match(http_server):
    server, _ = http_server
    missing = _modern_body("tools/call", {"name": "ping", "arguments": {}})
    status, _, reply = _json_response(_modern_post(server, "tools/call", body=missing))
    assert status == 400
    assert reply["error"]["code"] == -32020

    wrong = _modern_post(
        server,
        "tools/call",
        {"name": "ping", "arguments": {}},
        name="health",
    )
    status, _, reply = _json_response(wrong)
    assert status == 400
    assert reply["error"]["code"] == -32020


def test_modern_name_header_accepts_the_base64_sentinel(http_server):
    server, bridge = http_server
    encoded = base64.b64encode(b"ping").decode("ascii")
    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "ping", "arguments": {}},
            name=f"=?base64?{encoded}?=",
        )
    )

    assert status == 200
    assert reply["result"]["isError"] is False
    assert bridge.commands == [{"type": "ping", "params": {}}]


def test_modern_mcp_param_header_is_refused_for_unannotated_properties(http_server):
    server, bridge = http_server
    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "ping", "arguments": {}},
            name="ping",
            extra_headers={"Mcp-Param-name": "ping"},
        )
    )

    assert status == 400
    assert reply["error"]["code"] == -32020
    assert bridge.commands == []


def test_modern_unknown_method_is_404_with_32601(http_server):
    server, bridge = http_server
    status, _, reply = _json_response(_modern_post(server, "does/not/exist"))

    assert status == 404
    assert reply["error"]["code"] == -32601
    assert bridge.commands == []


def test_modern_ping_is_not_a_method_it_is_not_found(http_server):
    server, _ = http_server
    status, _, reply = _json_response(_modern_post(server, "ping"))

    assert status == 404
    assert reply["error"]["code"] == -32601


# ---------------------------------------------------------------------------
# Legacy era: 2025-11-25, 2025-06-18, 2025-03-26
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("version", LEGACY_PROTOCOL_VERSIONS)
def test_legacy_initialize_handshake_and_tools_list(http_server, version):
    server, bridge = http_server

    status, _, reply = _json_response(
        _legacy_post(
            server,
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "initialize",
                "params": {
                    "protocolVersion": version,
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            },
            version=version,
        )
    )

    assert status == 200
    result = reply["result"]
    assert result["protocolVersion"] == version
    assert result["serverInfo"] == {
        "name": "autodesk-fusion-mcp",
        "version": addon_reporting.package_version(),
    }
    assert set(result["capabilities"]) >= {"tools", "resources", "prompts"}
    assert "resultType" not in result

    status, _, data = _legacy_post(
        server,
        {
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
            "params": {},
        },
        version=version,
    )
    assert status == 202
    assert data == b""

    status, _, reply = _json_response(
        _legacy_post(
            server,
            {"jsonrpc": "2.0", "id": 20, "method": "tools/list", "params": {}},
            version=version,
        )
    )
    assert status == 200
    result = reply["result"]
    assert len(result["tools"]) == 107
    assert "resultType" not in result
    assert "ttlMs" not in result
    assert "cacheScope" not in result
    assert bridge.commands == []


def test_legacy_initialize_without_a_header_is_2025_03_26(http_server):
    server, _ = http_server
    status, _, reply = _json_response(
        _legacy_post(
            server,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "legacy", "version": "1"},
                },
            },
        )
    )

    assert status == 200
    assert reply["result"]["protocolVersion"] == "2025-03-26"


def test_legacy_initialize_negotiates_its_latest_for_an_unknown_offer(http_server):
    server, _ = http_server
    status, _, reply = _json_response(
        _legacy_post(
            server,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "legacy", "version": "1"},
                },
            },
        )
    )

    assert status == 200
    assert reply["result"]["protocolVersion"] == "2025-11-25"


@pytest.mark.parametrize("version", LEGACY_PROTOCOL_VERSIONS)
def test_legacy_tools_call_dispatches(http_server, version):
    server, bridge = http_server
    bridge.reply = {"status": "success", "result": {"ok": True, "pong": True}}
    status, _, reply = _json_response(
        _legacy_post(
            server,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "ping", "arguments": {}},
            },
            version=version,
        )
    )

    assert status == 200
    result = reply["result"]
    assert result["isError"] is False
    assert "**ping** OK" in result["content"][0]["text"]
    assert "resultType" not in result
    assert bridge.commands == [{"type": "ping", "params": {}}]


def test_legacy_unknown_method_stays_http_200_with_32601(http_server):
    server, _ = http_server
    status, _, reply = _json_response(
        _legacy_post(
            server,
            {"jsonrpc": "2.0", "id": 3, "method": "server/discover", "params": {}},
            version="2025-11-25",
        )
    )

    assert status == 200
    assert reply["error"]["code"] == -32601


def test_legacy_ping_uses_the_event_bridge_fast_path():
    """The MCP ping never queues work and never touches Fusion."""
    from addon.server import event_bridge
    from tests.fakes.app import FakeApplication
    from tests.fakes.runtime import fake_runtime

    class Handler:
        def execute_command(self, command):
            return {"ok": True}

    with fake_runtime():
        bridge = event_bridge.EventBridge(FakeApplication.get(), Handler())
        server = StreamableHTTPServer(bridge, host="127.0.0.1", port=0)
        assert server.start() is True
        try:
            status, _, reply = _json_response(
                _legacy_post(
                    server,
                    {"jsonrpc": "2.0", "id": 4, "method": "ping", "params": {}},
                    version="2025-11-25",
                )
            )
            assert status == 200
            assert reply == {"jsonrpc": "2.0", "id": 4, "result": {}}
            assert bridge.queue_depth() == 0
        finally:
            server.stop()
            bridge.stop()


def test_legacy_health_uses_the_shorter_bridge_bound(http_server):
    server, bridge = http_server
    status, _, reply = _json_response(
        _legacy_post(
            server,
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "health", "arguments": {}},
            },
            version="2025-11-25",
        )
    )

    assert status == 200
    assert reply["result"]["isError"] is False
    assert bridge.commands == [{"type": "health", "params": {}}]
    assert bridge.timeouts == [5.0]


# ---------------------------------------------------------------------------
# Rules applied to every version
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("header", [None, MODERN_PROTOCOL_VERSION, "2025-11-25"])
def test_get_and_delete_are_405_with_allow_post(http_server, header):
    server, _ = http_server

    for method in ("GET", "DELETE"):
        headers = {}
        if header is not None:
            headers["MCP-Protocol-Version"] = header
            if header == MODERN_PROTOCOL_VERSION:
                headers["Accept"] = "application/json"
        status, reply_headers, _ = _raw(server, None, method=method, headers=headers)
        assert status == 405
        assert reply_headers.get("allow") == "POST"


@pytest.mark.parametrize(
    "origin",
    ["https://evil.example", "http://127.0.0.1:1", "null"],
)
def test_an_invalid_origin_is_403(http_server, origin):
    server, _ = http_server
    status, _, _ = _modern_post(server, "tools/list", extra_headers={"Origin": origin})
    assert status == 403


def test_loopback_origins_are_allowed(http_server):
    server, _ = http_server
    for origin in (
        f"http://127.0.0.1:{server.port}",
        f"http://localhost:{server.port}",
    ):
        status, _, _ = _modern_post(
            server, "tools/list", extra_headers={"Origin": origin}
        )
        assert status == 200, origin


@pytest.mark.parametrize(
    "accept",
    ["", "text/event-stream", "text/plain"],
)
def test_post_without_json_accept_is_406(http_server, accept):
    server, _ = http_server
    headers = _headers(
        **{"MCP-Protocol-Version": MODERN_PROTOCOL_VERSION, "Mcp-Method": "tools/list"}
    )
    if accept:
        headers["Accept"] = accept
    else:
        headers.pop("Accept", None)
    status, _, _ = _raw(server, _modern_body("tools/list"), headers=headers)
    assert status == 406


def test_json_accept_alone_and_wildcards_are_allowed(http_server):
    server, _ = http_server
    for accept in ("application/json", "application/*", "*/*"):
        headers = _headers(
            **{
                "MCP-Protocol-Version": MODERN_PROTOCOL_VERSION,
                "Mcp-Method": "tools/list",
                "Accept": accept,
            }
        )
        status, _, _ = _raw(server, _modern_body("tools/list"), headers=headers)
        assert status == 200, accept


@pytest.mark.parametrize(
    "version_header", [None, MODERN_PROTOCOL_VERSION, "2025-11-25"]
)
def test_batch_bodies_are_refused_on_every_version(http_server, version_header):
    server, bridge = http_server
    batch = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}},
    ]
    headers = _headers()
    if version_header is not None:
        headers["MCP-Protocol-Version"] = version_header
        if version_header == MODERN_PROTOCOL_VERSION:
            headers["Mcp-Method"] = "tools/list"
            batch = [_modern_body("tools/list"), _modern_body("ping")]
    status, _, reply = _json_response(_raw(server, batch, headers=headers))

    assert status == 400
    assert reply["error"]["code"] == -32600
    assert bridge.commands == []


@pytest.mark.parametrize("version_header", [None, MODERN_PROTOCOL_VERSION])
def test_posted_jsonrpc_responses_are_refused(http_server, version_header):
    server, _ = http_server
    response = {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}
    headers = _headers()
    if version_header is not None:
        headers["MCP-Protocol-Version"] = version_header
    status, _, reply = _json_response(_raw(server, response, headers=headers))

    assert status == 400
    assert reply["error"]["code"] == -32600


@pytest.mark.parametrize("version_header", [None, MODERN_PROTOCOL_VERSION])
def test_malformed_json_is_parse_error(http_server, version_header):
    server, _ = http_server
    headers = _headers()
    if version_header is not None:
        headers["MCP-Protocol-Version"] = version_header
    status, _, reply = _json_response(_raw(server, b"{not json", headers=headers))

    assert status == 400
    assert reply["error"]["code"] == -32700


@pytest.mark.parametrize("version_header", ["2024-11-05", "2099-01-01", "2026-07-29"])
def test_an_unsupported_protocol_header_is_400_32022(http_server, version_header):
    server, _ = http_server
    headers = _headers(**{"MCP-Protocol-Version": version_header})
    status, _, reply = _json_response(
        _raw(
            server,
            {"jsonrpc": "2.0", "id": 9, "method": "tools/list", "params": {}},
            headers=headers,
        )
    )

    assert status == 400
    assert reply["error"]["code"] == -32022
    assert reply["error"]["data"] == {
        "supported": list(SUPPORTED_PROTOCOL_VERSIONS),
        "requested": version_header,
    }


def test_unknown_path_is_404(http_server):
    server, _ = http_server
    status, _, _ = _raw(
        server,
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        path="/other",
    )
    assert status == 404


def test_duplicate_routing_headers_are_refused(http_server):
    server, _ = http_server
    payload = json.dumps(_modern_body("tools/list")).encode("utf-8")
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=_TIMEOUT)
    try:
        connection.putrequest("POST", "/mcp")
        connection.putheader("Accept", "application/json, text/event-stream")
        connection.putheader("Content-Type", "application/json")
        connection.putheader("Content-Length", str(len(payload)))
        connection.putheader("MCP-Protocol-Version", MODERN_PROTOCOL_VERSION)
        connection.putheader("MCP-Protocol-Version", MODERN_PROTOCOL_VERSION)
        connection.putheader("Mcp-Method", "tools/list")
        connection.endheaders(payload)
        response = connection.getresponse()
        data = response.read()
    finally:
        connection.close()

    reply = json.loads(data)
    assert response.status == 400
    assert reply["error"]["code"] == -32020


def test_no_session_id_is_ever_returned(http_server):
    server, _ = http_server
    for response in (
        _modern_post(server, "server/discover"),
        _legacy_post(
            server,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "x", "version": "1"},
                },
            },
            version="2025-11-25",
        ),
    ):
        status, headers, _ = response
        assert status == 200
        assert "mcp-session-id" not in headers


# ---------------------------------------------------------------------------
# Real MCP SDK v2 clients over HTTP
# ---------------------------------------------------------------------------


def _drive_client(server: StreamableHTTPServer, mode: str):
    from mcp.client import Client

    url = f"http://127.0.0.1:{server.port}/mcp"

    async def scenario():
        async with Client(url, mode=mode, read_timeout_seconds=10.0) as client:
            tools = (await client.list_tools()).tools
            result = await client.call_tool("ping", {})
            return client.protocol_version, client.server_info, tools, result

    return asyncio.run(scenario())


def test_the_real_mcp_sdk_connects_in_mode_auto(http_server):
    server, bridge = http_server
    bridge.reply = {"status": "success", "result": {"ok": True, "status": "pong"}}

    protocol_version, server_info, tools, result = _drive_client(server, "auto")

    assert protocol_version == MODERN_PROTOCOL_VERSION
    assert server_info is not None
    assert server_info.name == "autodesk-fusion-mcp"
    assert server_info.version == addon_reporting.package_version()
    assert len(tools) == 107
    assert result.is_error is False
    block = result.content[0]
    assert isinstance(block, mcp_types.TextContent)
    assert "**ping** OK" in block.text
    assert bridge.commands == [{"type": "ping", "params": {}}]


def test_the_real_mcp_sdk_connects_in_mode_legacy(http_server):
    server, bridge = http_server
    bridge.reply = {"status": "success", "result": {"ok": True, "status": "pong"}}

    protocol_version, server_info, tools, result = _drive_client(server, "legacy")

    assert protocol_version == "2025-11-25"
    assert server_info is not None
    assert server_info.name == "autodesk-fusion-mcp"
    assert server_info.version == addon_reporting.package_version()
    assert len(tools) == 107
    assert result.is_error is False
    block = result.content[0]
    assert isinstance(block, mcp_types.TextContent)
    assert block.text.startswith("**ping** OK")
    assert bridge.commands == [{"type": "ping", "params": {}}]


def test_two_http_connections_share_one_event_bridge_queue():
    """Two HTTP clients enqueue through the one process-global EventBridge."""
    from addon.server import event_bridge
    from tests.fakes.app import FakeApplication
    from tests.fakes.runtime import fake_runtime

    executed = []

    class Handler:
        def execute_command(self, command):
            executed.append(command["type"])
            return {"status": "success", "result": {"ok": True}}

    with fake_runtime():
        app = FakeApplication.get()
        bridge = event_bridge.EventBridge(app, Handler())
        server = StreamableHTTPServer(bridge, host="127.0.0.1", port=0)
        assert server.start() is True
        try:
            # Drain the queue in the request thread for this test: no main-thread
            # Fusion event loop is running under the fake runtime.
            app.fireCustomEvent = lambda event_id: bridge.drain_queue()
            statuses = []
            for _ in range(2):
                status, _, reply = _json_response(
                    _modern_post(
                        server,
                        "tools/call",
                        {"name": "health", "arguments": {}},
                        name="health",
                    )
                )
                statuses.append(status)
                assert reply["result"]["isError"] is False
            assert statuses == [200, 200]
            assert executed == ["health", "health"]
            assert server._bridge is bridge
            assert bridge.queue_depth() == 0
        finally:
            server.stop()
            bridge.stop()


def test_concurrent_http_requests_are_served_by_the_threading_server(http_server):
    server, bridge = http_server
    bridge.reply = {"status": "success", "result": {"ok": True}}
    results: list[int] = []

    def request():
        status, _, _ = _modern_post(
            server,
            "tools/call",
            {"name": "ping", "arguments": {}},
            name="ping",
        )
        results.append(status)

    threads = [threading.Thread(target=request) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=_TIMEOUT)
    assert results == [200, 200, 200, 200]


# ---------------------------------------------------------------------------
# Add-in startup wiring
# ---------------------------------------------------------------------------


def _run_addin(monkeypatch, tmp_path, clean_logging, env, http_factory=None, ui=None):
    from addon import AutodeskFusionMCP as addin
    from addon.server import fusion_api
    from tests.fakes.runtime import fake_runtime

    monkeypatch.setattr("addon.server.LOG_PATH", str(tmp_path / "log"))
    for name in (
        "FUSION_MCP_HTTP_HOST",
        "FUSION_MCP_HTTP_PORT",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv(addon_token.TOKEN_ENV, raising=False)
    monkeypatch.setenv(addon_token.TOKEN_FILE_ENV, str(tmp_path / "absent"))
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    for name in (
        "_app",
        "_ui",
        "_log",
        "_http_server",
        "_bridge",
        "_handler",
    ):
        monkeypatch.setattr(addin, name, None)
    if http_factory is not None:
        monkeypatch.setattr(
            "addon.server.http_server.StreamableHTTPServer", http_factory
        )
    with fake_runtime():
        if ui is not None:
            fusion_api.core.Application.get().userInterface = ui
        addin.run(None)
    return addin


def test_run_starts_the_http_endpoint_on_the_defaults(
    monkeypatch, tmp_path, clean_logging, caplog
):
    built = []

    class FakeHTTP:
        def __init__(self, bridge, host, port, token=None):
            self.bridge = bridge
            self.host = host
            self.port = port
            self.token = token
            self.started = False
            self.stopped = False
            built.append(self)

        def start(self):
            self.started = True
            return True

        def stop(self):
            self.stopped = True

    addin = _run_addin(monkeypatch, tmp_path, clean_logging, {}, http_factory=FakeHTTP)

    assert len(built) == 1
    assert built[0].host == DEFAULT_HTTP_HOST
    assert built[0].port == DEFAULT_HTTP_PORT
    assert built[0].token is None
    assert built[0].started is True
    assert addin._http_server is built[0]
    assert not hasattr(addin, "_server"), "only the HTTP endpoint is started"
    assert "Loopback bind - no HTTP token required" in caplog.text

    addin.stop(None)
    assert built[0].stopped is True
    assert addin._http_server is None


def test_run_reads_the_http_env_and_tolerates_a_bad_port(
    monkeypatch, tmp_path, clean_logging
):
    built = []

    class FakeHTTP:
        def __init__(self, bridge, host, port, token=None):
            self.host = host
            self.port = port
            self.token = token
            built.append(self)

        def start(self):
            return True

        def stop(self):
            pass

    addin = _run_addin(
        monkeypatch,
        tmp_path,
        clean_logging,
        {"FUSION_MCP_HTTP_HOST": "127.0.0.2", "FUSION_MCP_HTTP_PORT": "bad"},
        http_factory=FakeHTTP,
    )
    assert built[0].host == "127.0.0.2"
    assert built[0].port == DEFAULT_HTTP_PORT
    addin.stop(None)


def test_a_non_loopback_http_host_disables_http_and_names_init_token(
    monkeypatch, tmp_path, clean_logging, caplog
):
    class _UI:
        def __init__(self):
            self.boxes = []

        def messageBox(self, text):
            self.boxes.append(text)

    ui = _UI()
    addin = _run_addin(
        monkeypatch,
        tmp_path,
        clean_logging,
        {"FUSION_MCP_HTTP_HOST": "0.0.0.0"},
        ui=ui,
    )

    assert addin._http_server is None
    assert "--init-token" in caplog.text
    assert addon_token.TOKEN_FILE_ENV in caplog.text
    assert "Loopback bind" not in caplog.text
    assert len(ui.boxes) == 1
    assert "--init-token" in ui.boxes[0]
    assert addon_token.TOKEN_FILE_ENV in ui.boxes[0]
    addin.stop(None)


# ---------------------------------------------------------------------------
# Additional branch coverage and edge rules
# ---------------------------------------------------------------------------


def test_start_twice_is_one_listener_and_bind_failure_is_logged(monkeypatch, caplog):
    module = addon_http
    bridge = _RecordingBridge()
    first = StreamableHTTPServer(bridge, host="127.0.0.1", port=0)
    assert first.start() is True
    try:
        assert first.start() is False

        def refuse_bind(host, port, owner):
            raise OSError("address in use")

        monkeypatch.setattr(module, "_HTTPServer", refuse_bind)
        second = StreamableHTTPServer(bridge, host="127.0.0.1", port=0)
        with caplog.at_level("ERROR", logger="autodeskfusionmcp.http"):
            assert second.start() is False
        assert "HTTP bind failed" in caplog.text
    finally:
        first.stop()


def test_bad_ids_envelopes_and_unknown_jsonrpc_version_are_invalid_request(
    http_server,
):
    server, _ = http_server
    for body in (
        {"jsonrpc": "2.0", "id": {}, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": None, "method": "tools/list", "params": {}},
        {"jsonrpc": "1.0", "id": 1, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 1, "method": "", "params": {}},
    ):
        headers = _headers(**{"MCP-Protocol-Version": "2025-11-25"})
        status, _, reply = _json_response(_raw(server, body, headers=headers))
        assert status == 400
        assert reply["error"]["code"] == -32600


def test_legacy_initialize_without_a_version_is_invalid_params(http_server):
    server, _ = http_server
    status, _, reply = _json_response(
        _legacy_post(
            server,
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            version="2025-11-25",
        )
    )
    assert status == 200
    assert reply["error"]["code"] == -32602


def test_legacy_ping_reports_a_bridge_error_as_jsonrpc_error(http_server):
    server, bridge = http_server
    bridge.reply = {"status": "error", "error_kind": "TIMEOUT", "message": "late"}
    # ping uses the bridge fast path in EventBridge; a fake bridge can still error.
    original = bridge.submit

    def fail_ping(command, timeout=30.0):
        if command.get("type") == "ping":
            return {"status": "error", "message": "ping failed"}
        return original(command, timeout)

    bridge.submit = fail_ping
    status, _, reply = _json_response(
        _legacy_post(
            server,
            {"jsonrpc": "2.0", "id": 4, "method": "ping", "params": {}},
            version="2025-11-25",
        )
    )
    assert status == 200
    assert reply["error"]["code"] == -32603


def test_legacy_resources_and_prompts_use_the_canonical_surface(http_server):
    server, bridge = http_server
    status, _, reply = _json_response(
        _legacy_post(
            server,
            {"jsonrpc": "2.0", "id": 1, "method": "resources/list", "params": {}},
            version="2025-11-25",
        )
    )
    assert status == 200 and len(reply["result"]["resources"]) == 3

    status, _, reply = _json_response(
        _legacy_post(
            server,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "resources/templates/list",
                "params": {},
            },
            version="2025-11-25",
        )
    )
    assert status == 200 and len(reply["result"]["resourceTemplates"]) == 2

    status, _, reply = _json_response(
        _legacy_post(
            server,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "resources/read",
                "params": {"uri": "autodesk-fusion-mcp://status"},
            },
            version="2025-11-25",
        )
    )
    assert status == 200
    assert json.loads(reply["result"]["contents"][0]["text"])["connected"] is True
    assert bridge.commands == [{"type": "ping", "params": {}}]

    status, _, reply = _json_response(
        _legacy_post(
            server,
            {"jsonrpc": "2.0", "id": 4, "method": "prompts/list", "params": {}},
            version="2025-11-25",
        )
    )
    assert status == 200 and len(reply["result"]["prompts"]) == 3

    status, _, reply = _json_response(
        _legacy_post(
            server,
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "prompts/get",
                "params": {"name": "create-box", "arguments": {"length": "5"}},
            },
            version="2025-11-25",
        )
    )
    assert status == 200
    assert "height=5" in reply["result"]["messages"][0]["content"]["text"]


def test_method_parameter_errors_are_invalid_params(http_server):
    server, _ = http_server
    cases = [
        ("tools/call", {}),
        ("tools/call", {"name": "ping", "arguments": []}),
        ("resources/read", {"uri": 3}),
        ("prompts/get", {"name": 3}),
        ("prompts/get", {"name": "create-box", "arguments": []}),
        ("resources/read", {"uri": "autodesk-fusion-mcp://unknown"}),
        ("prompts/get", {"name": "no-such-prompt"}),
    ]
    for method, params in cases:
        status, _, reply = _json_response(
            _legacy_post(
                server,
                {"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                version="2025-11-25",
            )
        )
        assert status == 200, method
        assert reply["error"]["code"] == -32602, (method, reply)


def test_modern_resources_read_unknown_uri_is_jsonrpc_error(http_server):
    server, _ = http_server
    status, _, reply = _json_response(
        _modern_post(
            server,
            "resources/read",
            {"uri": "autodesk-fusion-mcp://unknown"},
            name="autodesk-fusion-mcp://unknown",
        )
    )
    assert status == 200
    assert reply["error"]["code"] == -32602


def test_a_bridge_exception_becomes_a_formatted_tool_error(http_server):
    server, bridge = http_server

    def explode(command, timeout=30.0):
        raise RuntimeError("bridge exploded")

    bridge.submit = explode
    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "ping", "arguments": {}},
            name="ping",
        )
    )
    assert status == 200
    assert reply["result"]["isError"] is True
    assert "bridge exploded" in reply["result"]["content"][0]["text"]


def test_health_falls_back_for_a_bridge_without_a_timeout_parameter(http_server):
    server, _bridge = http_server

    class OldBridge:
        def __init__(self):
            self.commands = []

        def submit(self, command):
            self.commands.append(command)
            return {"status": "success", "result": {"ok": True}}

    old = OldBridge()
    server._bridge = old
    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "health", "arguments": {}},
            name="health",
        )
    )
    assert status == 200
    assert reply["result"]["isError"] is False
    assert old.commands == [{"type": "health", "params": {}}]


def test_report_issue_is_served_in_process_without_reaching_the_bridge(http_server):
    server, bridge = http_server
    addon_reporting.reset_session()
    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "report_issue", "arguments": {"summary": "test"}},
            name="report_issue",
        )
    )
    assert status == 200
    assert reply["result"]["isError"] is False
    assert bridge.commands == []
    assert "draft_id" in reply["result"]["content"][0]["text"]


def test_annotated_mcp_param_headers_are_validated(http_server, monkeypatch):
    module = addon_http
    server, bridge = http_server
    real = module._tools.get_tool_by_name
    schema = {
        "type": "object",
        "properties": {
            "count": {"type": "integer", "x-mcp-header": "count"},
            "flag": {"type": "boolean", "x-mcp-header": "flag"},
        },
    }
    spec = {"name": "widget", "inputSchema": schema}

    def lookup(name):
        if name == "widget":
            return spec
        return real(name)

    monkeypatch.setattr(module._tools, "get_tool_by_name", lookup)
    monkeypatch.setattr(module._schema_gate, "get_tool_by_name", lookup)

    def call(arguments, extra=None):
        return _json_response(
            _modern_post(
                server,
                "tools/call",
                {"name": "widget", "arguments": arguments},
                name="widget",
                extra_headers=extra,
            )
        )

    status, _, _reply = call(
        {"count": 2, "flag": True},
        {"Mcp-Param-count": "2", "Mcp-Param-flag": "true"},
    )
    assert status == 200
    assert bridge.commands[-1] == {
        "type": "widget",
        "params": {"count": 2, "flag": True},
    }

    assert call({"count": 3}, {"Mcp-Param-count": "2"})[0] == 400
    assert call({"count": 3}, {})[0] == 400
    assert (
        call({"count": 3}, {"Mcp-Param-count": "3", "Mcp-Param-other": "x"})[0] == 400
    )
    assert call({}, {"Mcp-Param-count": "3"})[0] == 400
    assert call({"count": 3}, {"Mcp-Param-count": "=?base64?***?="})[0] == 400
    assert (
        call({"flag": False}, {"Mcp-Param-flag": "false"})[2]["result"]["isError"]
        is False
    )

    payload = json.dumps(
        _modern_body(
            "tools/call",
            {"name": "widget", "arguments": {"count": 2}},
        )
    ).encode("utf-8")
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=_TIMEOUT)
    try:
        connection.putrequest("POST", "/mcp")
        connection.putheader("Accept", "application/json, text/event-stream")
        connection.putheader("Content-Type", "application/json")
        connection.putheader("Content-Length", str(len(payload)))
        connection.putheader("MCP-Protocol-Version", MODERN_PROTOCOL_VERSION)
        connection.putheader("Mcp-Method", "tools/call")
        connection.putheader("Mcp-Name", "widget")
        connection.putheader("Mcp-Param-count", "2")
        connection.putheader("Mcp-Param-count", "2")
        connection.endheaders(payload)
        response = connection.getresponse()
        data = response.read()
    finally:
        connection.close()
    assert response.status == 400
    assert json.loads(data)["error"]["code"] == -32020


def test_mcp_param_header_is_refused_on_non_tool_call_and_unknown_tool(http_server):
    server, _ = http_server
    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/list",
            extra_headers={"Mcp-Param-count": "2"},
        )
    )
    assert status == 400 and reply["error"]["code"] == -32020

    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "no_such_tool", "arguments": {}},
            name="no_such_tool",
            extra_headers={"Mcp-Param-count": "2"},
        )
    )
    assert status == 400 and reply["error"]["code"] == -32020


def test_malformed_base64_name_header_is_a_header_mismatch(http_server):
    server, _ = http_server
    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "ping", "arguments": {}},
            name="=?base64?***?=",
        )
    )
    assert status == 400
    assert reply["error"]["code"] == -32020


def test_unknown_non_post_methods_are_405_and_bad_content_length_is_400(http_server):
    server, _ = http_server
    for method in ("HEAD", "PUT", "PATCH", "OPTIONS"):
        status, headers, _ = _raw(server, None, method=method, headers={})
        assert status == 405, method
        assert headers.get("allow") == "POST"
    status, _, _ = _raw(server, None, method="GET", path="/other", headers={})
    assert status == 404
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=_TIMEOUT)
    try:
        connection.putrequest("POST", "/mcp")
        connection.putheader("Accept", "application/json")
        connection.putheader("Content-Type", "application/json")
        connection.putheader("Content-Length", "nope")
        connection.endheaders()
        response = connection.getresponse()
        response.read()
    finally:
        connection.close()
    assert response.status == 400


def test_a_handler_failure_returns_a_500_jsonrpc_error(http_server, monkeypatch):
    server, _ = http_server

    def boom(raw_headers, body):
        raise RuntimeError("handler exploded")

    monkeypatch.setattr(server, "handle_post", boom)
    status, _, reply = _json_response(_modern_post(server, "tools/list"))
    assert status == 500
    assert reply["error"]["code"] == -32603


# ---------------------------------------------------------------------------
# Review round 1 coverage
# ---------------------------------------------------------------------------


def test_bind_refusal_is_unauthorized_and_names_init_token():
    assert addon_http.bind_refusal is addon_http.http_bind_refusal
    refusal = addon_http.http_bind_refusal("0.0.0.0")
    assert refusal.error_kind == "UNAUTHORIZED"
    assert refusal.error_kind in addon_hints._KNOWN_KINDS
    assert "--init-token" in str(refusal)
    assert "303" not in str(refusal)
    joined = " ".join((str(refusal), *refusal.hints))
    assert "FUSION_MCP_HTTP_HOST" in joined
    assert addon_token.TOKEN_FILE_ENV in joined


def test_allowed_origins_include_the_configured_lan_host():
    server = StreamableHTTPServer(_RecordingBridge(), host="192.168.1.42", port=9877)
    origins = server.allowed_origins()
    assert origins == {
        "http://127.0.0.1:9877",
        "http://localhost:9877",
        "http://192.168.1.42:9877",
    }
    assert server.origin_allowed(["http://192.168.1.42:9877"]) is True
    assert server.origin_allowed(["http://192.168.1.99:9877"]) is False


def test_unsupported_attribute_lookup_raises_attribute_error():
    request = object.__new__(addon_http._MCPRequest)
    assert request.do_NOPE.__func__ is addon_http._MCPRequest._non_post
    with pytest.raises(AttributeError) as raised:
        getattr(request, "missing")  # noqa: B009
    assert "object has no attribute 'missing'" in str(raised.value)


@pytest.mark.parametrize(
    "content_type",
    [None, "", "text/plain", "application/xml"],
)
def test_post_requires_a_json_content_type(http_server, content_type):
    server, _ = http_server
    headers = _headers(
        **{
            "MCP-Protocol-Version": MODERN_PROTOCOL_VERSION,
            "Mcp-Method": "tools/list",
        }
    )
    if content_type is None:
        headers.pop("Content-Type", None)
    else:
        headers["Content-Type"] = content_type
    status, _, _ = _raw(server, _modern_body("tools/list"), headers=headers)
    assert status == 415


def test_post_accepts_json_content_type_with_charset_parameter(http_server):
    server, _ = http_server
    headers = _headers(
        **{
            "MCP-Protocol-Version": MODERN_PROTOCOL_VERSION,
            "Mcp-Method": "tools/list",
            "Content-Type": "application/json; charset=utf-8",
        }
    )
    status, _, _ = _raw(server, _modern_body("tools/list"), headers=headers)
    assert status == 200


def test_oversized_content_length_is_413(http_server):
    server, _ = http_server
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=_TIMEOUT)
    try:
        connection.putrequest("POST", "/mcp")
        connection.putheader("Accept", "application/json")
        connection.putheader("Content-Type", "application/json")
        connection.putheader("Content-Length", str(16 * 1024 * 1024 + 1))
        connection.putheader("MCP-Protocol-Version", MODERN_PROTOCOL_VERSION)
        connection.putheader("Mcp-Method", "tools/list")
        connection.endheaders()
        response = connection.getresponse()
        response.read()
    finally:
        connection.close()
    assert response.status == 413


def test_duplicate_origin_headers_are_403(http_server):
    server, _ = http_server
    payload = json.dumps(_modern_body("tools/list")).encode("utf-8")
    origin = f"http://127.0.0.1:{server.port}"
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=_TIMEOUT)
    try:
        connection.putrequest("POST", "/mcp")
        connection.putheader("Accept", "application/json")
        connection.putheader("Content-Type", "application/json")
        connection.putheader("Content-Length", str(len(payload)))
        connection.putheader("MCP-Protocol-Version", MODERN_PROTOCOL_VERSION)
        connection.putheader("Mcp-Method", "tools/list")
        connection.putheader("Origin", origin)
        connection.putheader("Origin", origin)
        connection.endheaders(payload)
        response = connection.getresponse()
        response.read()
    finally:
        connection.close()
    assert response.status == 403


def test_unknown_tool_without_param_header_is_a_tool_error(http_server):
    server, bridge = http_server
    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "no_such_tool", "arguments": {}},
            name="no_such_tool",
        )
    )
    assert status == 200
    assert reply["result"]["isError"] is True
    assert "Unknown tool: no_such_tool" in reply["result"]["content"][0]["text"]
    assert bridge.commands == []


def test_resources_read_templates_and_a_failing_status_resource(http_server):
    server, bridge = http_server
    bridge.reply = {"status": "success", "result": {"ok": True, "name": "Shaft"}}
    status, _, reply = _json_response(
        _modern_post(
            server,
            "resources/read",
            {"uri": "autodesk-fusion-mcp://body/Shaft"},
            name="autodesk-fusion-mcp://body/Shaft",
        )
    )
    assert status == 200
    payload = json.loads(reply["result"]["contents"][0]["text"])
    assert payload["name"] == "Shaft"
    assert bridge.commands[-1] == {
        "type": "get_object_info",
        "params": {"name": "Shaft"},
    }

    bridge.reply = {"status": "error", "message": "ping failed"}
    status, _, reply = _json_response(
        _modern_post(
            server,
            "resources/read",
            {"uri": "autodesk-fusion-mcp://component/Shaft"},
            name="autodesk-fusion-mcp://component/Shaft",
        )
    )
    assert status == 200
    payload = json.loads(reply["result"]["contents"][0]["text"])
    assert payload == {"error": "ping failed"}

    original = bridge.submit

    def fail_ping(command, timeout=30.0):
        if command.get("type") == "ping":
            return {"status": "error", "message": "ping failed"}
        return original(command, timeout)

    bridge.submit = fail_ping
    status, _, reply = _json_response(
        _modern_post(
            server,
            "resources/read",
            {"uri": "autodesk-fusion-mcp://status"},
            name="autodesk-fusion-mcp://status",
        )
    )
    assert status == 200
    payload = json.loads(reply["result"]["contents"][0]["text"])
    assert payload == {"connected": False, "error": "ping failed"}


@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("resources/read", {"uri": "autodesk-fusion-mcp://status"}),
        ("prompts/get", {"name": "create-box"}),
    ],
)
def test_mcp_name_is_required_for_other_name_bearing_methods(
    http_server, method, params
):
    server, _ = http_server
    status, _, reply = _json_response(_modern_post(server, method, params, name=None))
    assert status == 400
    assert reply["error"]["code"] == -32020


def test_unknown_method_with_param_header_is_still_404(http_server):
    server, _ = http_server
    status, _, reply = _json_response(
        _modern_post(
            server,
            "does/not/exist",
            extra_headers={"Mcp-Param-count": "2"},
        )
    )
    assert status == 404
    assert reply["error"]["code"] == -32601


def test_annotated_tool_with_non_mapping_arguments_skips_header_validation(
    http_server, monkeypatch
):
    module = addon_http
    server, _ = http_server
    real = module._tools.get_tool_by_name
    spec = {
        "name": "widget",
        "inputSchema": {
            "type": "object",
            "properties": {"count": {"type": "integer", "x-mcp-header": "count"}},
        },
    }

    def lookup(name):
        return spec if name == "widget" else real(name)

    monkeypatch.setattr(module._tools, "get_tool_by_name", lookup)
    monkeypatch.setattr(module._schema_gate, "get_tool_by_name", lookup)
    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "widget", "arguments": []},
            name="widget",
            extra_headers={"Mcp-Param-count": "2"},
        )
    )
    assert status == 200
    assert reply["error"]["code"] == -32602


def test_legacy_initialize_tolerates_omitted_client_metadata(http_server):
    server, _ = http_server
    status, _, reply = _json_response(
        _legacy_post(
            server,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25"},
            },
            version="2025-11-25",
        )
    )
    assert status == 200
    assert reply["result"]["protocolVersion"] == "2025-11-25"


def test_report_issue_failure_is_a_formatted_tool_error(http_server, monkeypatch):
    server, bridge = http_server

    def explode(params):
        raise RuntimeError("reporting exploded")

    monkeypatch.setattr(addon_http._reporting, "handle", explode)
    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "report_issue", "arguments": {"summary": "x"}},
            name="report_issue",
        )
    )
    assert status == 200
    result = reply["result"]
    assert result["isError"] is True
    assert "INTERNAL_ERROR" in result["content"][0]["text"]
    assert "reporting exploded" in result["content"][0]["text"]
    assert bridge.commands == []


def test_bridge_error_without_kind_is_classified_and_non_dict_results_handled(
    http_server,
):
    server, bridge = http_server
    bridge.reply = {"status": "error", "message": "Body 'Nope' not found"}
    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "get_object_info", "arguments": {"name": "Nope"}},
            name="get_object_info",
        )
    )
    assert status == 200
    assert reply["result"]["isError"] is True
    assert "BODY_NOT_FOUND" in reply["result"]["content"][0]["text"]

    bridge.reply = {"status": "success", "result": "scalar"}
    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "health", "arguments": {}},
            name="health",
        )
    )
    assert status == 200
    assert reply["result"]["isError"] is False
    assert "value: scalar" in reply["result"]["content"][0]["text"]

    bridge.reply = "not a dict"
    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "health", "arguments": {}},
            name="health",
        )
    )
    assert status == 200
    assert reply["result"]["isError"] is True
    assert "non-object response" in reply["result"]["content"][0]["text"]


def test_format_result_failure_stays_a_tool_result(http_server, monkeypatch):
    server, _ = http_server

    def explode(name, result):
        raise RuntimeError("formatter exploded")

    monkeypatch.setattr(addon_http._surface, "format_result", explode)
    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "ping", "arguments": {}},
            name="ping",
        )
    )
    assert status == 200
    assert reply["result"]["isError"] is True
    assert "formatter exploded" in reply["result"]["content"][0]["text"]


def test_report_issue_calls_are_serialized_across_http_threads(
    http_server, monkeypatch
):
    server, _ = http_server
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def slow(params):
        calls.append(params)
        entered.set()
        release.wait(timeout=5.0)
        return {"ok": True, "draft_id": "d1"}

    monkeypatch.setattr(addon_http._reporting, "handle", slow)
    statuses = []

    def call_report_issue():
        status, _, _ = _modern_post(
            server,
            "tools/call",
            {"name": "report_issue", "arguments": {"summary": "x"}},
            name="report_issue",
        )
        statuses.append(status)

    first = threading.Thread(target=call_report_issue)
    second = threading.Thread(target=call_report_issue)
    first.start()
    try:
        assert entered.wait(timeout=_TIMEOUT)
        second.start()
        assert len(calls) == 1
        import time

        time.sleep(0.1)
        assert len(calls) == 1, "the second report_issue entered without waiting"
    finally:
        release.set()
    first.join(timeout=_TIMEOUT)
    second.join(timeout=_TIMEOUT)
    assert statuses == [200, 200]
    assert len(calls) == 2


def test_method_result_unknown_fallback_is_defensive(http_server):
    server, _ = http_server
    assert server._method_result("no/such/method", {}) == (
        None,
        -32601,
        "Method not found",
    )


def test_ipv6_loopback_allowed_origin_and_bind():
    bridge = _RecordingBridge()
    server = StreamableHTTPServer(bridge, host="::1", port=9877)
    assert server.allowed_origins() == {
        "http://127.0.0.1:9877",
        "http://localhost:9877",
        "http://[::1]:9877",
    }
    probe = socket_probe_ipv6()
    if not probe:
        return
    started = StreamableHTTPServer(bridge, host="::1", port=0)
    assert started.start() is True
    try:
        payload = json.dumps(_modern_body("tools/list")).encode("utf-8")
        headers = _headers(
            **{
                "MCP-Protocol-Version": MODERN_PROTOCOL_VERSION,
                "Mcp-Method": "tools/list",
            }
        )
        connection = http.client.HTTPConnection("::1", started.port, timeout=_TIMEOUT)
        try:
            connection.request("POST", "/mcp", payload, headers)
            response = connection.getresponse()
            data = response.read()
        finally:
            connection.close()
        assert response.status == 200
        assert len(json.loads(data)["result"]["tools"]) == 107
    finally:
        started.stop()


def socket_probe_ipv6() -> bool:
    import socket

    try:
        probe = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    except OSError:
        return False
    try:
        probe.bind(("::1", 0))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def test_a_thread_start_failure_cleans_up_without_raising(monkeypatch, caplog):
    module = addon_http

    class BrokenThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError("no thread")

        def is_alive(self):
            return False

        def join(self, timeout=None):
            pass

    monkeypatch.setattr(module.threading, "Thread", BrokenThread)
    server = StreamableHTTPServer(_RecordingBridge(), host="127.0.0.1", port=0)
    with caplog.at_level("ERROR", logger="autodeskfusionmcp.http"):
        assert server.start() is False
    assert server._httpd is None
    assert "HTTP server thread failed to start" in caplog.text
    server.stop()


def test_a_raising_http_factory_does_not_break_addin_startup(
    monkeypatch, tmp_path, clean_logging, caplog
):
    def broken_factory(*args, **kwargs):
        raise RuntimeError("http factory exploded")

    addin = _run_addin(
        monkeypatch,
        tmp_path,
        clean_logging,
        {},
        http_factory=broken_factory,
    )
    assert addin._http_server is None
    assert "failed to start" in caplog.text
    assert "Loopback bind" not in caplog.text
    addin.stop(None)


def test_prompts_get_internal_error_is_a_jsonrpc_error(http_server, monkeypatch):
    server, _ = http_server

    def explode(name, arguments):
        raise RuntimeError("prompt exploded")

    monkeypatch.setattr(addon_http._surface, "get_prompt", explode)
    status, _, reply = _json_response(
        _modern_post(
            server,
            "prompts/get",
            {"name": "create-box"},
            name="create-box",
        )
    )
    assert status == 200
    assert reply["error"]["code"] == -32603
    assert "prompt exploded" in reply["error"]["message"]


# ---------------------------------------------------------------------------
# Review round 2 coverage
# ---------------------------------------------------------------------------


def test_non_canonical_ipv6_configured_host_is_bracketed_in_origins():
    server = StreamableHTTPServer(_RecordingBridge(), host="0:0:0:0:0:0:0:1", port=9877)
    assert "http://[0:0:0:0:0:0:0:1]:9877" in server.allowed_origins()
    assert "http://[::1]:9877" in server.allowed_origins()
    assert server.origin_allowed(["http://[::1]:9877"]) is True
    assert "http://127.0.0.1:9877" in server.allowed_origins()


def test_duplicate_content_length_is_refused(http_server):
    import socket

    server, _ = http_server
    body = b"{}"
    request = (
        "POST /mcp HTTP/1.1\r\n"
        "Host: 127.0.0.1\r\n"
        "Accept: application/json\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Content-Length: {len(body)}\r\n"
        "MCP-Protocol-Version: 2026-07-28\r\n"
        "Mcp-Method: tools/list\r\n"
        "Connection: close\r\n\r\n"
    ).encode("utf-8") + body
    with socket.create_connection(("127.0.0.1", server.port), timeout=_TIMEOUT) as conn:
        conn.sendall(request)
        response = b""
        while True:
            chunk = conn.recv(4096)
            if not chunk:
                break
            response += chunk
    assert b"400" in response.split(b"\r\n", 1)[0]
    assert b"Multiple Content-Length headers" in response


def test_chunked_request_framing_is_refused(http_server):
    import socket

    server, _ = http_server
    request = (
        "POST /mcp HTTP/1.1\r\n"
        "Host: 127.0.0.1\r\n"
        "Accept: application/json\r\n"
        "Content-Type: application/json\r\n"
        "Transfer-Encoding: chunked\r\n"
        "MCP-Protocol-Version: 2026-07-28\r\n"
        "Mcp-Method: tools/list\r\n"
        "Connection: close\r\n\r\n"
        "0\r\n\r\n"
    ).encode("utf-8")
    with socket.create_connection(("127.0.0.1", server.port), timeout=_TIMEOUT) as conn:
        conn.sendall(request)
        response = b""
        while True:
            chunk = conn.recv(4096)
            if not chunk:
                break
            response += chunk
    assert b"400" in response.split(b"\r\n", 1)[0]
    assert b"Chunked body framing is not supported" in response


def test_a_stalled_request_body_times_out_with_408(http_server, monkeypatch):
    import socket

    server, _ = http_server
    monkeypatch.setattr(addon_http, "_REQUEST_TIMEOUT", 0.5)
    headers = (
        "POST /mcp HTTP/1.1\r\n"
        "Host: 127.0.0.1\r\n"
        "Accept: application/json\r\n"
        "Content-Type: application/json\r\n"
        "Content-Length: 10\r\n"
        "MCP-Protocol-Version: 2026-07-28\r\n"
        "Mcp-Method: tools/list\r\n"
        "Connection: close\r\n\r\n"
    ).encode("utf-8")
    with socket.create_connection(("127.0.0.1", server.port), timeout=_TIMEOUT) as conn:
        conn.sendall(headers)
        conn.settimeout(3.0)
        response = b""
        while True:
            try:
                chunk = conn.recv(4096)
            except ConnectionResetError:
                break
            if not chunk:
                break
            response += chunk
    assert b"408" in response.split(b"\r\n", 1)[0]


@pytest.mark.parametrize(
    "value",
    [
        "=?base64?***?=",
        "=?base64?YR==?=",
        "=?base64?/w==?=",
    ],
)
def test_decode_header_value_rejects_malformed_base64_or_utf8(value):
    assert addon_http._decode_header_value(value) is None


def test_decode_header_value_accepts_valid_plain_and_base64():
    assert addon_http._decode_header_value("plain") == "plain"
    encoded = base64.b64encode(b"ping").decode("ascii")
    assert addon_http._decode_header_value(f"=?base64?{encoded}?=") == "ping"


def test_param_value_matches_integer_decimal_and_overflow_branches():
    assert addon_http._param_value_matches("integer", 42.0, "42.0", "42") is True
    assert addon_http._param_value_matches("integer", 42.0, "42.0", "42.5") is False
    huge = "9" * 5000
    assert addon_http._param_value_matches("integer", 1, "1", huge) is False


def test_empty_error_kind_is_classified_from_the_message(http_server):
    server, bridge = http_server
    bridge.reply = {
        "status": "error",
        "error_kind": "",
        "message": "Body 'Nope' not found",
    }
    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "get_object_info", "arguments": {"name": "Nope"}},
            name="get_object_info",
        )
    )
    assert status == 200
    assert "BODY_NOT_FOUND" in reply["result"]["content"][0]["text"]


def test_journal_snapshot_is_safe_against_concurrent_record(monkeypatch):
    import collections
    import time

    from addon.server import reporting

    reporting.reset_journal()

    class SlowDeque(collections.deque):
        def __init__(self, *args):
            super().__init__(*args)
            self.started = threading.Event()
            self.release = threading.Event()

        def __iter__(self):
            inner = super().__iter__()
            first = next(inner)
            yield first
            self.started.set()
            self.release.wait(timeout=2)
            yield from inner

    from addon.server import reporting_journal

    queue = SlowDeque()
    monkeypatch.setattr(reporting_journal, "_journal", queue)
    reporting.record("seed", {})
    errors: list[Exception] = []
    snapshots: list[list[dict]] = []

    def snapshot():
        try:
            snapshots.append(reporting.journal())
        except Exception as exc:
            errors.append(exc)

    def append():
        try:
            reporting.record("next", {})
        except Exception as exc:
            errors.append(exc)

    reader = threading.Thread(target=snapshot)
    reader.start()
    try:
        assert queue.started.wait(timeout=2)
        writer = threading.Thread(target=append)
        writer.start()
        time.sleep(0.05)
        assert writer.is_alive(), "the writer did not wait for the journal lock"
        queue.release.set()
        reader.join(timeout=2)
        writer.join(timeout=2)
    finally:
        queue.release.set()
    assert errors == []
    assert len(snapshots) == 1 and len(snapshots[0]) == 1
    assert len(reporting.journal()) == 2
    reporting.reset_journal()


# ---------------------------------------------------------------------------
# HTTP bearer auth and LAN policy (#303)
# ---------------------------------------------------------------------------

_TOKEN = "a" * 64


@pytest.fixture
def token_server():
    bridge = _RecordingBridge()
    server = StreamableHTTPServer(bridge, host="127.0.0.1", port=0, token=_TOKEN)
    assert server.start() is True
    try:
        yield server, bridge
    finally:
        server.stop()


def _bearer(value=_TOKEN, scheme="Bearer"):
    return {"Authorization": f"{scheme} {value}"}


def test_loopback_without_token_still_answers_without_authorization(http_server):
    server, bridge = http_server
    status, _, reply = _json_response(_modern_post(server, "tools/list"))
    assert status == 200
    assert len(reply["result"]["tools"]) == 107
    assert server.token is None
    assert bridge.commands == []


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": ""},
        {"Authorization": "Bearer"},
        {"Authorization": "Basic " + _TOKEN},
        _bearer("b" * 64),
        _bearer("short"),
        _bearer(_TOKEN + "x"),
        _bearer("\u00fc" * 64),
    ],
)
def test_missing_or_wrong_bearer_is_401_typed_before_dispatch(token_server, headers):
    server, bridge = token_server
    status, reply_headers, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "ping", "arguments": {}},
            name="ping",
            extra_headers=headers,
        )
    )
    assert status == 401
    assert reply_headers.get("content-type", "").startswith("application/json")
    assert reply_headers.get("www-authenticate") == "Bearer"
    refusal = addon_token.http_token_refusal()
    assert reply == {
        "ok": False,
        "error_kind": refusal.error_kind,
        "error_message": str(refusal),
        "hints": list(refusal.hints),
    }
    joined = reply["error_message"] + " " + " ".join(reply["hints"])
    assert "--init-token" in joined
    assert "Authorization: Bearer" in joined
    assert str(pathlib.Path.home()) not in joined
    assert bridge.commands == [], "nothing may dispatch before auth"
    assert _TOKEN not in json.dumps(reply)


def test_duplicate_authorization_headers_are_401_and_do_not_dispatch(token_server):
    server, bridge = token_server
    payload = json.dumps(
        _modern_body("tools/call", {"name": "ping", "arguments": {}})
    ).encode("utf-8")
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=_TIMEOUT)
    try:
        connection.putrequest("POST", "/mcp")
        connection.putheader("Accept", "application/json")
        connection.putheader("Content-Type", "application/json")
        connection.putheader("Content-Length", str(len(payload)))
        connection.putheader("MCP-Protocol-Version", MODERN_PROTOCOL_VERSION)
        connection.putheader("Mcp-Method", "tools/call")
        connection.putheader("Mcp-Name", "ping")
        connection.putheader("Authorization", f"Bearer {_TOKEN}")
        connection.putheader("Authorization", f"Bearer {_TOKEN}")
        connection.endheaders(payload)
        response = connection.getresponse()
        data = response.read()
    finally:
        connection.close()
    assert response.status == 401
    assert json.loads(data)["error_kind"] == "UNAUTHORIZED"
    assert bridge.commands == []


def test_bearer_scheme_is_case_insensitive(token_server):
    server, _ = token_server
    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/list",
            extra_headers=_bearer(scheme="bearer"),
        )
    )
    assert status == 200
    assert len(reply["result"]["tools"]) == 107


def test_the_correct_bearer_answers_modern_and_legacy_discovery(token_server):
    server, bridge = token_server
    status, _, reply = _json_response(
        _modern_post(server, "server/discover", extra_headers=_bearer())
    )
    assert status == 200
    assert reply["result"]["supportedVersions"] == list(SUPPORTED_PROTOCOL_VERSIONS)

    status, _, reply = _json_response(
        _modern_post(server, "tools/list", extra_headers=_bearer())
    )
    assert status == 200
    assert len(reply["result"]["tools"]) == 107

    status, _, reply = _json_response(
        _legacy_post(
            server,
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25"},
            },
            extra_headers=_bearer(),
        )
    )
    assert status == 200
    assert reply["result"]["protocolVersion"] == "2025-11-25"
    assert bridge.commands == []

    status, _, reply = _json_response(
        _modern_post(
            server,
            "tools/call",
            {"name": "ping", "arguments": {}},
            name="ping",
            extra_headers=_bearer(),
        )
    )
    assert status == 200
    assert reply["result"]["isError"] is False
    assert bridge.commands == [{"type": "ping", "params": {}}]


def test_non_post_requests_require_bearer_when_token_is_configured(token_server):
    server, _ = token_server
    for method in ("GET", "DELETE", "OPTIONS"):
        status, reply_headers, reply = _json_response(
            _raw(server, None, method=method, headers={})
        )
        assert status == 401, method
        assert reply_headers.get("www-authenticate") == "Bearer"
        assert reply["error_kind"] == "UNAUTHORIZED"
        status, headers, _ = _raw(server, None, method=method, headers=_bearer())
        assert status == 405, method
        assert headers.get("allow") == "POST"


def test_path_checks_run_after_bearer_auth(token_server):
    server, _ = token_server
    status, _, _ = _raw(server, b"", path="/other")
    assert status == 401
    status, _, _ = _raw(
        server,
        b"",
        path="/other",
        headers=_headers(**_bearer()),
    )
    assert status == 404
    status, _, _ = _raw(server, None, method="GET", path="/other", headers={})
    assert status == 401
    status, _, _ = _raw(server, None, method="GET", path="/other", headers=_bearer())
    assert status == 404


def test_origin_validation_is_kept_with_bearer_auth(token_server):
    server, _ = token_server
    evil = {"Origin": "https://evil.example", **_bearer()}
    status, _, _ = _modern_post(server, "tools/list", extra_headers=evil)
    assert status == 403
    status, _, reply = _json_response(
        _modern_post(
            server, "tools/list", extra_headers={"Origin": "https://evil.example"}
        )
    )
    assert status == 401
    assert reply["error_kind"] == "UNAUTHORIZED"
    good = {"Origin": f"http://127.0.0.1:{server.port}", **_bearer()}
    status, _, _ = _modern_post(server, "tools/list", extra_headers=good)
    assert status == 200


def test_a_non_loopback_bind_with_a_token_starts_and_logs_it(monkeypatch, caplog):
    class FakeHTTPServer:
        def __init__(self, host, port, owner):
            self.owner = owner
            self.server_address = (host, 51234)
            self.closed = False

        def serve_forever(self, poll_interval=0.05):
            pass

        def shutdown(self):
            pass

        def server_close(self):
            self.closed = True

    built = []

    def make(host, port, owner):
        fake = FakeHTTPServer(host, port, owner)
        built.append(fake)
        return fake

    monkeypatch.setattr(addon_http, "_HTTPServer", make)
    bridge = _RecordingBridge()
    server = StreamableHTTPServer(bridge, host="0.0.0.0", port=0, token=_TOKEN)
    with caplog.at_level("DEBUG"):
        assert server.start() is True
    try:
        assert built and built[0].server_address[0] == "0.0.0.0"
        assert server.port == 51234
        assert server.is_running() is True
    finally:
        server.stop()
    assert built[0].closed is True
    assert _TOKEN not in caplog.text
    assert "HTTP bearer token required" in caplog.text


def test_an_empty_token_is_no_token_for_a_non_loopback_bind(monkeypatch, caplog):
    called = []

    def fake_bind(host, port, owner):
        called.append(host)
        raise OSError("should not bind")

    monkeypatch.setattr(addon_http, "_HTTPServer", fake_bind)
    for blank in ("", "   "):
        server = StreamableHTTPServer(
            _RecordingBridge(), host="0.0.0.0", port=0, token=blank
        )
        with caplog.at_level("ERROR", logger="autodeskfusionmcp.http"):
            assert server.start() is False
        assert server.is_running() is False
    assert called == []
    assert "--init-token" in caplog.text


def test_unsupported_methods_are_gated_before_the_501_branch(token_server):
    server, bridge = token_server
    for method in ("TRACE", "FROB"):
        status, headers, reply = _json_response(
            _raw(server, None, method=method, headers={})
        )
        assert status == 401, method
        assert headers.get("www-authenticate") == "Bearer"
        assert reply["error_kind"] == "UNAUTHORIZED"
        status, headers, _ = _raw(server, None, method=method, headers=_bearer())
        assert status == 405, method
        assert headers.get("allow") == "POST"
    assert bridge.commands == []


def test_malformed_json_and_notifications_are_401_before_any_processing(token_server):
    server, bridge = token_server
    status, _, reply = _json_response(_raw(server, b"{not json", headers=_headers()))
    assert status == 401
    assert reply["error_kind"] == "UNAUTHORIZED"
    status, _, reply = _json_response(
        _raw(
            server,
            b"{not json",
            headers=_headers(**_bearer()),
        )
    )
    assert status == 400
    assert reply["error"]["code"] == -32700
    status, _, _ = _raw(
        server,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers=_headers(),
    )
    assert status == 401
    status, _, _ = _raw(
        server,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers=_headers(**_bearer()),
    )
    assert status == 202
    assert bridge.commands == []


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        (["Bearer token"], "token"),
        (["bearer token"], "token"),
        (["  Bearer   token  "], "token"),
        (["Basic token"], None),
        (["Bearer"], None),
        (["Bearer a b"], None),
        ([""], None),
        ([], None),
        (["Bearer one", "Bearer one"], None),
        (["Bearer one", "Bearer two"], None),
    ],
)
def test_presented_bearer_parses_one_strict_header(headers, expected):
    assert addon_http.presented_bearer(headers) == expected


def test_token_value_never_appears_in_refusal_logs(token_server, caplog):
    server, _ = token_server
    wrong = "b" * 64
    with caplog.at_level("DEBUG"):
        status, _, reply = _json_response(
            _modern_post(
                server,
                "tools/list",
                extra_headers=_bearer(wrong),
            )
        )
    assert status == 401
    body = json.dumps(reply)
    assert _TOKEN not in caplog.text
    assert wrong not in caplog.text
    assert _TOKEN not in body
    assert wrong not in body


def test_run_passes_a_configured_token_to_the_http_listener_without_logging_it(
    monkeypatch, tmp_path, clean_logging, caplog
):
    token_file = tmp_path / "token"
    token_file.write_text(_TOKEN + "\n", encoding="utf-8")
    built = []

    class FakeHTTP:
        def __init__(self, bridge, host, port, token=None):
            self.host = host
            self.port = port
            self.token = token
            self.started = False
            self.stopped = False
            built.append(self)

        def start(self):
            self.started = True
            return True

        def stop(self):
            self.stopped = True

    with caplog.at_level("DEBUG"):
        addin = _run_addin(
            monkeypatch,
            tmp_path,
            clean_logging,
            {"FUSION_MCP_TOKEN_FILE": str(token_file)},
            http_factory=FakeHTTP,
        )

    assert built[0].token == _TOKEN
    assert built[0].started is True
    assert _TOKEN not in caplog.text
    addin.stop(None)


def test_run_non_loopback_http_with_a_token_starts_with_bearer(
    monkeypatch, tmp_path, clean_logging, caplog
):
    token_file = tmp_path / "token"
    token_file.write_text(_TOKEN + "\n", encoding="utf-8")
    built = []

    class FakeHTTP:
        def __init__(self, bridge, host, port, token=None):
            self.host = host
            self.port = port
            self.token = token
            self.started = False
            built.append(self)

        def start(self):
            self.started = True
            return True

        def stop(self):
            pass

    addin = _run_addin(
        monkeypatch,
        tmp_path,
        clean_logging,
        {
            "FUSION_MCP_HTTP_HOST": "0.0.0.0",
            "FUSION_MCP_TOKEN_FILE": str(token_file),
        },
        http_factory=FakeHTTP,
    )
    assert built[0].host == "0.0.0.0"
    assert built[0].token == _TOKEN
    assert built[0].started is True
    assert _TOKEN not in caplog.text
    addin.stop(None)


def test_run_non_loopback_http_refusal_survives_a_ui_without_message_box(
    monkeypatch, tmp_path, clean_logging, caplog
):
    class SilentUI:
        pass

    addin = _run_addin(
        monkeypatch,
        tmp_path,
        clean_logging,
        {"FUSION_MCP_HTTP_HOST": "0.0.0.0"},
        ui=SilentUI(),
    )
    assert addin._http_server is None
    assert "--init-token" in caplog.text
    addin.stop(None)


def test_run_http_start_failure_logs_disabled(
    monkeypatch, tmp_path, clean_logging, caplog
):
    built = []

    class RefusingHTTP:
        def __init__(self, bridge, host, port, token=None):
            self.token = token
            built.append(self)

        def start(self):
            return False

        def stop(self):
            pass

    addin = _run_addin(
        monkeypatch,
        tmp_path,
        clean_logging,
        {},
        http_factory=RefusingHTTP,
    )
    assert built and built[0].token is None
    assert addin._http_server is None
    assert "Streamable HTTP MCP endpoint disabled" in caplog.text
    assert "Loopback bind" not in caplog.text
    addin.stop(None)


def test_run_uses_fusion_mcp_token_env_for_the_http_listener(
    monkeypatch, tmp_path, clean_logging, caplog
):
    built = []

    class FakeHTTP:
        def __init__(self, bridge, host, port, token=None):
            self.port = 0
            self.token = token
            built.append(self)

        def start(self):
            return True

        def stop(self):
            pass

    with caplog.at_level("DEBUG"):
        addin = _run_addin(
            monkeypatch,
            tmp_path,
            clean_logging,
            {addon_token.TOKEN_ENV: _TOKEN},
            http_factory=FakeHTTP,
        )
    assert built[0].token == _TOKEN
    assert _TOKEN not in caplog.text
    addin.stop(None)


def test_run_reads_the_token_once_at_startup(monkeypatch, tmp_path, clean_logging):
    token_file = tmp_path / "token"
    token_file.write_text(_TOKEN + "\n", encoding="utf-8")
    real_read_token = addon_token.read_token
    calls = []

    def counting_read_token():
        calls.append(1)
        return real_read_token()

    monkeypatch.setattr(addon_token, "read_token", counting_read_token)

    class FakeHTTP:
        def __init__(self, bridge, host, port, token=None):
            self.port = 0
            self.token = token

        def start(self):
            return True

        def stop(self):
            pass

    addin = _run_addin(
        monkeypatch,
        tmp_path,
        clean_logging,
        {"FUSION_MCP_TOKEN_FILE": str(token_file)},
        http_factory=FakeHTTP,
    )
    assert calls == [1]
    addin.stop(None)
