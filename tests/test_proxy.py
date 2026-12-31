"""The lazy stdio proxy (``--mode proxy``): list without Fusion, dial on call.

Most cases drive the package's stdio server in-process (``mcp.client.Client``)
against the real ``StreamableHTTPServer`` on an ephemeral loopback port, with a
recording bridge in place of Fusion's EventBridge, so the proxy and the add-in
negotiate the same wire the HTTP clients use.  The port defaults to a closed one:
listing must not dial it, and a call against it must answer ``NOT_CONNECTED``.
"""

from __future__ import annotations

import asyncio
import base64
import errno
import json
import pathlib
import socket
import sys
import threading
from typing import Any, cast

import mcp.types as types
import pytest
from mcp.client import Client
from mcp.shared.exceptions import MCPError

from autodesk_fusion_mcp import hints, http_client, proxy
from autodesk_fusion_mcp import server as server_module
from autodesk_fusion_mcp.http_client import HttpProtocolError
from autodesk_fusion_mcp.tools import TOOLS

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from addon.server.http_server import StreamableHTTPServer  # noqa: E402

# A wiring regression that never returns should fail the job, not hang it.
READ_TIMEOUT = 10.0


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class RecordingBridge:
    """Stands in for the EventBridge: records commands and answers canned replies."""

    def __init__(self) -> None:
        self.commands: list[dict] = []
        self.reply: dict = {
            "status": "success",
            "result": {"ok": True, "status": "pong"},
        }

    def submit(self, command: dict, timeout: float = 30.0) -> dict:
        self.commands.append(command)
        return self.reply


class RunningEndpoint:
    """A real add-in HTTP endpoint on a chosen port, started as a context manager."""

    def __init__(self, port: int, token: str | None = None) -> None:
        self.bridge = RecordingBridge()
        self.server = StreamableHTTPServer(
            self.bridge, host="127.0.0.1", port=port, token=token
        )

    def __enter__(self) -> RunningEndpoint:
        assert self.server.start() is True
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.server.stop()


@pytest.fixture(autouse=True)
def isolated_endpoint_env(tmp_path, monkeypatch):
    """Point the proxy at a closed free port and keep any real token out."""
    monkeypatch.delenv(http_client.HTTP_HOST_ENV, raising=False)
    monkeypatch.setenv(http_client.HTTP_PORT_ENV, str(_free_port()))
    monkeypatch.delenv("FUSION_MCP_TOKEN", raising=False)
    monkeypatch.setenv("FUSION_MCP_TOKEN_FILE", str(tmp_path / "absent"))


def use_port(monkeypatch, port: int) -> None:
    monkeypatch.setenv(http_client.HTTP_PORT_ENV, str(port))


def drive(check):
    """Run ``check`` against one in-process proxy session."""

    async def scenario():
        mcp_server = server_module.build_server("proxy")
        async with Client(
            mcp_server, mode="auto", read_timeout_seconds=READ_TIMEOUT
        ) as session:
            return await check(session)

    return asyncio.run(scenario())


def leaf_errors(exc: BaseException) -> list[BaseException]:
    """Every leaf exception of a BaseExceptionGroup (3.11+) chain."""
    if not isinstance(exc, BaseExceptionGroup):
        return [exc]
    return [leaf for child in exc.exceptions for leaf in leaf_errors(child)]


class TestLocalSurface:
    """Everything but a call is answered from the package, with no endpoint up."""

    def test_lists_tools_resources_templates_and_prompts_with_the_port_closed(self):
        async def check(session):
            return (
                (await session.list_tools()).tools,
                (await session.list_resources()).resources,
                (await session.list_resource_templates()).resource_templates,
                (await session.list_prompts()).prompts,
            )

        tools, resources, templates, prompts = drive(check)

        assert {tool.name for tool in tools} == {tool["name"] for tool in TOOLS}
        assert {str(resource.uri) for resource in resources} == {
            "autodesk-fusion-mcp://status",
            "autodesk-fusion-mcp://design",
            "autodesk-fusion-mcp://parameters",
        }
        assert {template.uri_template for template in templates} == {
            "autodesk-fusion-mcp://body/{name}",
            "autodesk-fusion-mcp://component/{name}",
        }
        assert {prompt.name for prompt in prompts} == {
            "create-box",
            "model-threaded-bolt",
            "sheet-metal-enclosure",
        }

    def test_listing_never_dials_or_even_mints_the_connection(self, monkeypatch):
        dials: list[str] = []
        constructed: list[object] = []

        class SpyConnection:
            def request(self, method, params=None, *, timeout=None):
                dials.append(method)
                return {"ok": True}

        def factory():
            connection = SpyConnection()
            constructed.append(connection)
            return connection

        monkeypatch.setattr(proxy, "HttpConnection", factory)

        async def check(session):
            await session.list_tools()
            await session.list_resources()
            await session.list_resource_templates()
            await session.list_prompts()

        drive(check)

        assert dials == []
        assert constructed == []

    def test_an_unknown_tool_is_refused_locally(self):
        result = drive(lambda session: session.call_tool("no_such_tool", {}))

        assert result.is_error is True
        assert result.content[0].text == "Unknown tool: no_such_tool"

    def test_an_unknown_resource_is_refused_locally_as_invalid_params(
        self, monkeypatch
    ):
        monkeypatch.setattr(
            proxy, "HttpConnection", lambda: pytest.fail("must not dial")
        )

        async def check(session):
            return await session.read_resource("autodesk-fusion-mcp://nope")

        with pytest.raises(Exception) as caught:
            drive(check)
        errors = [e for e in leaf_errors(caught.value) if isinstance(e, MCPError)]
        assert len(errors) == 1, errors
        assert errors[0].code == types.INVALID_PARAMS
        assert str(errors[0]) == "Unknown resource: autodesk-fusion-mcp://nope"


class TestDialOnCall:
    """A call is what dials; a closed port is failure data, not a session error."""

    def test_call_with_port_closed_is_not_connected_and_the_next_call_recovers(
        self, monkeypatch
    ):
        port = _free_port()
        use_port(monkeypatch, port)
        endpoint = RunningEndpoint(port)

        async def check(session):
            down = await session.call_tool("ping", {})
            assert endpoint.server.start() is True
            try:
                up = await session.call_tool("ping", {})
            finally:
                endpoint.server.stop()
            return down, up

        down, up = drive(check)

        assert down.is_error is True
        down_text = down.content[0].text
        assert down_text.startswith("**ping** ERROR (NOT_CONNECTED)")
        assert f"http://127.0.0.1:{port}/mcp" in down_text
        assert "Start Fusion" in down_text
        assert "need no restart once it answers" in down_text
        assert up.is_error is False
        assert up.content[0].text == "**ping** OK\n  status: pong"

    def test_a_success_result_is_relayed_as_the_addin_rendered_it(self, monkeypatch):
        port = _free_port()
        use_port(monkeypatch, port)
        endpoint = RunningEndpoint(port)
        endpoint.bridge.reply = {
            "status": "success",
            "result": {
                "ok": True,
                "status": "pong",
                "body_count": 2,
                "deltas": {
                    "body_count_before": 1,
                    "body_count_after": 2,
                    "body_count_delta": 1,
                },
            },
        }

        with endpoint:
            result = drive(lambda session: session.call_tool("ping", {}))

        assert result.is_error is False
        text = result.content[0].text
        assert text.startswith("**ping** OK\n")
        assert "  body_count: 2" in text
        assert "    body_count: 1 → 2 (Δ+1)" in text
        assert endpoint.bridge.commands[-1] == {"type": "ping", "params": {}}

    def test_an_addin_error_envelope_is_relayed_with_its_kind_and_hints(
        self, monkeypatch
    ):
        port = _free_port()
        use_port(monkeypatch, port)
        endpoint = RunningEndpoint(port)
        endpoint.bridge.reply = {
            "status": "error",
            "error_kind": "REGEN_FAILED",
            "message": "fillet failed to regenerate",
            "hints": ["undo the last step", "try a smaller radius"],
            "traceback": "Traceback: boom",
        }

        with endpoint:
            result = drive(lambda session: session.call_tool("ping", {}))

        assert result.is_error is True
        text = result.content[0].text
        assert text.startswith("**ping** ERROR (REGEN_FAILED)")
        assert "fillet failed to regenerate" in text
        assert "    - undo the last step" in text
        assert "Traceback: boom" in text

    def test_the_addins_schema_gate_refuses_before_the_bridge(self, monkeypatch):
        port = _free_port()
        use_port(monkeypatch, port)
        endpoint = RunningEndpoint(port)

        with endpoint:
            result = drive(
                lambda session: session.call_tool(
                    "extrude", {"height": 1.0, "direction": "both"}
                )
            )

        assert result.is_error is True
        text = result.content[0].text
        assert text.startswith("**extrude** ERROR (INVALID_INPUT)")
        assert "Unknown direction: 'both'" in text
        assert endpoint.bridge.commands == []

    def test_a_render_view_image_block_is_relayed(self, monkeypatch):
        port = _free_port()
        use_port(monkeypatch, port)
        endpoint = RunningEndpoint(port)
        png = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode("ascii")
        endpoint.bridge.reply = {
            "status": "success",
            "result": {
                "ok": True,
                "image_base64": png,
                "image_format": "png",
                "width": 1024,
            },
        }

        with endpoint:
            result = drive(lambda session: session.call_tool("render_view", {}))

        assert result.is_error is False
        assert len(result.content) == 2
        assert result.content[0].type == "text"
        assert result.content[1].type == "image"
        assert result.content[1].data == png
        assert result.content[1].mime_type == "image/png"

    def test_a_bearer_401_is_relayed_as_unauthorized_and_the_token_unblocks_it(
        self, monkeypatch
    ):
        port = _free_port()
        use_port(monkeypatch, port)
        endpoint = RunningEndpoint(port, token="s3cret")

        with endpoint:
            denied = drive(lambda session: session.call_tool("ping", {}))
            monkeypatch.setenv("FUSION_MCP_TOKEN", "s3cret")
            allowed = drive(lambda session: session.call_tool("ping", {}))

        assert denied.is_error is True
        denied_text = denied.content[0].text
        assert denied_text.startswith("**ping** ERROR (UNAUTHORIZED)")
        assert "Authorization: Bearer" in denied_text
        assert allowed.is_error is False
        assert allowed.content[0].text == "**ping** OK\n  status: pong"

    @pytest.mark.parametrize(
        "uri",
        [
            "autodesk-fusion-mcp://status",
            "autodesk-fusion-mcp://design",
            "autodesk-fusion-mcp://body/Shaft",
        ],
    )
    def test_a_known_resource_read_degrades_to_json_when_the_endpoint_is_closed(
        self, uri: str
    ):
        async def check(session):
            return await session.read_resource(uri)

        payload = json.loads(drive(check).contents[0].text)

        if uri.endswith("://status"):
            assert payload["connected"] is False
            assert "error" in payload
        else:
            assert set(payload) == {"error"}

    def test_known_resources_are_relayed_from_the_endpoint(self, monkeypatch):
        port = _free_port()
        use_port(monkeypatch, port)
        endpoint = RunningEndpoint(port)
        endpoint.bridge.reply = {
            "status": "success",
            "result": {"ok": True, "design_name": "Plate"},
        }

        async def check(session):
            status = await session.read_resource("autodesk-fusion-mcp://status")
            design = await session.read_resource("autodesk-fusion-mcp://design")
            body = await session.read_resource("autodesk-fusion-mcp://body/Shaft")
            return status, design, body

        with endpoint:
            status, design, body = drive(check)

        status_payload = json.loads(status.contents[0].text)
        assert status_payload["connected"] is True
        assert status_payload["ping"] == {"ok": True, "design_name": "Plate"}
        design_payload = json.loads(design.contents[0].text)
        assert design_payload == {"ok": True, "design_name": "Plate"}
        body_payload = json.loads(body.contents[0].text)
        assert body_payload == {"ok": True, "design_name": "Plate"}


class FailingConnection:
    """A connection seam that raises one chosen exception on every request."""

    def __init__(self, exc: BaseException) -> None:
        self.exc = exc

    def request(self, method, params=None, *, timeout=None):
        raise self.exc


class CannedConnection:
    """A connection seam that answers one canned result to every request."""

    def __init__(self, result: object) -> None:
        self.result = result

    def request(
        self, method: str, params: dict | None = None, *, timeout: float | None = None
    ) -> dict:
        # Deliberately can lie: the tests below hand it malformed payloads.
        return cast(dict, self.result)


class TestFailureMapping:
    @pytest.mark.parametrize(
        "result",
        [
            "not a dict",
            {"content": "not a list"},
            {"content": ["not a dict"]},
            {"content": [{"type": "text"}]},
            {"content": [{"type": "image", "data": "x"}]},
            {"content": [{"type": "audio"}]},
        ],
    )
    def test_a_malformed_tool_result_is_an_internal_error(self, result):
        transport = proxy.ProxyTransport(CannedConnection(result))

        wire = transport.call_tool("ping", {})

        text = wire["content"][0]["text"]
        assert text.startswith("**ping** ERROR (INTERNAL_ERROR)")
        assert "malformed tools/call result" in text
        assert "invalid MCP result" in text
        assert "Report it with the traceback" not in text
        assert "NoneType: None" not in text
        assert "traceback:" not in text

    @pytest.mark.parametrize(
        "result",
        [
            "not a dict",
            {"contents": "not a list"},
            {"contents": ["not a dict"]},
            {"contents": [{"uri": "autodesk-fusion-mcp://design", "text": "{}"}]},
        ],
    )
    def test_a_malformed_resource_result_degrades_to_json(self, result):
        transport = proxy.ProxyTransport(CannedConnection(result))

        wire = transport.read_resource("autodesk-fusion-mcp://design")

        payload = json.loads(wire["contents"][0]["text"])
        assert "malformed resource result" in payload["error"]

    def test_a_connection_refusal_is_not_connected(self):
        exc = ConnectionError(
            "HTTP request to http://127.0.0.1:9877/mcp failed: "
            "[Errno 111] Connection refused"
        )
        exc.__cause__ = ConnectionRefusedError("refused")
        transport = proxy.ProxyTransport(FailingConnection(exc))

        wire = transport.call_tool("ping", {})

        assert wire["isError"] is True
        text = wire["content"][0]["text"]
        assert text.startswith("**ping** ERROR (NOT_CONNECTED)")
        assert "Start Fusion" in text

    def test_a_name_resolution_failure_is_not_connected(self):
        exc = ConnectionError("HTTP request to http://bad-host:9877/mcp failed")
        exc.__cause__ = socket.gaierror("Name or service not known")
        transport = proxy.ProxyTransport(FailingConnection(exc))

        wire = transport.call_tool("ping", {})

        text = wire["content"][0]["text"]
        assert text.startswith("**ping** ERROR (NOT_CONNECTED)")
        assert "Start Fusion" in text

    @pytest.mark.parametrize(
        "name",
        ["ENETUNREACH", "EHOSTUNREACH", "ENETDOWN", "EHOSTDOWN", "EADDRNOTAVAIL"],
    )
    def test_an_unreachable_network_is_not_connected(self, name):
        code = getattr(errno, name, None)
        if code is None:
            pytest.skip(f"no {name} on this platform")
        exc = ConnectionError("HTTP request to http://10.255.255.1:9877/mcp failed")
        exc.__cause__ = OSError(code, name)
        transport = proxy.ProxyTransport(FailingConnection(exc))

        wire = transport.call_tool("ping", {})

        text = wire["content"][0]["text"]
        assert text.startswith("**ping** ERROR (NOT_CONNECTED)")
        assert "Start Fusion" in text

    def test_a_dropped_connection_warns_to_check_the_scene(self):
        exc = ConnectionError(
            "HTTP request to http://127.0.0.1:9877/mcp failed: remote end closed"
        )
        exc.__cause__ = ConnectionResetError("reset")
        transport = proxy.ProxyTransport(FailingConnection(exc))

        wire = transport.call_tool("ping", {})

        text = wire["content"][0]["text"]
        assert text.startswith("**ping** ERROR (NOT_CONNECTED)")
        assert "Run get_scene_info before retrying" in text
        assert "Start Fusion" not in text

    def test_a_timed_out_dial_is_a_timeout(self):
        exc = ConnectionError(
            "HTTP request to http://127.0.0.1:9877/mcp failed: timed out"
        )
        exc.__cause__ = TimeoutError("timed out")
        transport = proxy.ProxyTransport(FailingConnection(exc))

        wire = transport.call_tool("ping", {})

        text = wire["content"][0]["text"]
        assert text.startswith("**ping** ERROR (TIMEOUT)")
        assert "Client stopped waiting" in text
        assert "get_scene_info" in text
        assert "10 s queued" not in text

    def test_a_typed_protocol_error_keeps_its_kind_and_hints(self):
        exc = HttpProtocolError(
            "the endpoint refused the request",
            error_kind="UNAUTHORIZED",
            hints=["present a token"],
        )
        transport = proxy.ProxyTransport(FailingConnection(exc))

        wire = transport.call_tool("ping", {})

        text = wire["content"][0]["text"]
        assert text.startswith("**ping** ERROR (UNAUTHORIZED)")
        assert "    - present a token" in text

    def test_a_typed_protocol_error_without_hints_falls_back_to_the_table(self):
        exc = HttpProtocolError(
            "the endpoint refused the request", error_kind="UNAUTHORIZED"
        )
        transport = proxy.ProxyTransport(FailingConnection(exc))

        wire = transport.call_tool("ping", {})

        text = wire["content"][0]["text"]
        assert text.startswith("**ping** ERROR (UNAUTHORIZED)")
        assert "Authorization: Bearer" in text

    def test_an_unexpected_transport_exception_is_an_internal_error(self):
        transport = proxy.ProxyTransport(FailingConnection(RuntimeError("boom")))

        wire = transport.call_tool("ping", {})

        text = wire["content"][0]["text"]
        assert text.startswith("**ping** ERROR (INTERNAL_ERROR)")
        assert "RuntimeError: boom" in text
        assert "Traceback" in text


_REFUSED_WINDOWS = (
    "HTTP request to http://127.0.0.1:9877/mcp failed: "
    + "[WinError 10061] No connection could be made because the target machine "
    + "actively refused it"
)
_REFUSED_POSIX = (
    "HTTP request to http://127.0.0.1:9877/mcp failed: "
    + "[Errno 111] Connection refused"
)


@pytest.mark.parametrize("message", [_REFUSED_WINDOWS, _REFUSED_POSIX])
def test_a_refused_connection_classifies_as_not_connected_with_table_hints(message):
    kind, kind_hints = hints.classify(message)

    assert kind == "NOT_CONNECTED"
    assert kind_hints == list(hints._KIND_HINTS["NOT_CONNECTED"])


def test_a_numbered_fusion_error_stays_fusion_refused():
    kind, kind_hints = hints.classify("3 : connection refused")

    assert kind == "FUSION_REFUSED"
    assert kind_hints == [
        "Fusion refused the call and gave no cause this server recognises.",
        "Check the design's state and the arguments, then retry or change it.",
    ]


def test_the_connection_protocol_body_is_abstract():
    connection = cast(proxy.Connection, object())
    request = cast(Any, proxy.Connection.request)

    with pytest.raises(NotImplementedError):
        request(connection, "ping")


def test_listing_answers_while_a_call_waits_on_the_addin(monkeypatch):
    """The relay runs off the event loop, so a slow call does not freeze the server."""
    release = threading.Event()
    started = threading.Event()

    class BlockingConnection:
        def request(self, method, params=None, *, timeout=None):
            started.set()
            assert release.wait(timeout=READ_TIMEOUT)
            return {
                "content": [{"type": "text", "text": "**ping** OK"}],
                "isError": False,
            }

    monkeypatch.setattr(proxy, "HttpConnection", BlockingConnection)

    async def scenario():
        mcp_server = server_module.build_server("proxy")
        async with Client(
            mcp_server, mode="auto", read_timeout_seconds=READ_TIMEOUT
        ) as session:
            call = asyncio.create_task(session.call_tool("ping", {}))
            while not started.is_set():
                await asyncio.sleep(0.01)
            tools = await asyncio.wait_for(session.list_tools(), timeout=2.0)
            release.set()
            result = await call
            return tools, result

    try:
        tools, result = asyncio.run(asyncio.wait_for(scenario(), timeout=READ_TIMEOUT))
    finally:
        release.set()

    assert len(tools.tools) == len(TOOLS)
    assert result.is_error is False


def test_two_calls_reach_the_addin_concurrently(monkeypatch):
    """The transport lock guards minting only; calls do not queue behind each other."""
    release = threading.Event()
    both_started = threading.Event()
    lock = threading.Lock()
    in_flight: list[str] = []

    class BlockingConnection:
        def request(self, method, params=None, *, timeout=None):
            with lock:
                in_flight.append(method)
                if len(in_flight) == 2:
                    both_started.set()
            assert release.wait(timeout=READ_TIMEOUT)
            return {
                "content": [{"type": "text", "text": "**ping** OK"}],
                "isError": False,
            }

    monkeypatch.setattr(proxy, "HttpConnection", BlockingConnection)

    async def scenario():
        mcp_server = server_module.build_server("proxy")
        async with Client(
            mcp_server, mode="auto", read_timeout_seconds=READ_TIMEOUT
        ) as session:
            calls = [
                asyncio.create_task(session.call_tool("ping", {})),
                asyncio.create_task(session.call_tool("ping", {})),
            ]
            while not both_started.is_set():
                await asyncio.sleep(0.01)
            release.set()
            return await asyncio.gather(*calls)

    try:
        results = asyncio.run(asyncio.wait_for(scenario(), timeout=READ_TIMEOUT))
    finally:
        release.set()

    assert [result.is_error for result in results] == [False, False]
    assert in_flight == ["tools/call", "tools/call"]
