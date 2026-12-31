"""Lazy stdio-to-HTTP transport for ``--mode proxy``.

``--mode proxy`` answers the MCP handshake, the tool list, the resource lists,
the prompts and the local unknown-tool/unknown-resource refusals from this
package's canonical tables, so a client session starts and discovers tools with
Fusion closed.  Only a call — ``tools/call`` or ``resources/read`` — dials the
add-in's Streamable HTTP endpoint, through :class:`HttpConnection`.  The add-in
dispatches the call itself (argument filter, schema gate, ``report_issue``
interception and journal all run in the process that sees the real calls) and
its rendered wire result is relayed unchanged.  HTTP is stateless, so the first
call after Fusion starts succeeds with no reconnect step.
"""

from __future__ import annotations

import json
import traceback
from typing import Protocol

from . import _mcp_surface
from . import hints as _hints
from .http_client import HttpConnection, HttpProtocolError

_STATUS_URI = "autodesk-fusion-mcp://status"

#: The canonical ``NOT_CONNECTED`` advice, read once so a missing table entry is
#: an import error here instead of an empty hint list on a live failure.
_NOT_CONNECTED_HINTS = list(_hints._KIND_HINTS["NOT_CONNECTED"])


class Connection(Protocol):
    """What the transport needs of its HTTP client: one stateless request."""

    def request(
        self,
        method: str,
        params: dict | None = None,
        *,
        timeout: float | None = None,
    ) -> dict: ...


def knows_resource(uri: str) -> bool:
    """Whether the canonical surface defines *uri*, resource templates included."""
    if any(definition["uri"] == uri for definition in _mcp_surface.list_resources()):
        return True
    return any(pattern.match(uri) for pattern in _mcp_surface.RESOURCE_TEMPLATES)


def _failure_fields(exc: BaseException) -> tuple[str, str, list[str], str]:
    """``(error_kind, message, hints, traceback)`` for a call that could not finish."""
    if isinstance(exc, HttpProtocolError):
        # Already typed by the add-in's reply: a HTTP 401, a JSON-RPC error, or a
        # malformed response the client refused.
        return exc.error_kind, str(exc), list(exc.hints), ""
    if isinstance(exc, ConnectionError):
        message = str(exc) or type(exc).__name__
        if isinstance(exc.__cause__, TimeoutError):
            return "TIMEOUT", message, list(_hints._KIND_HINTS["TIMEOUT"]), ""
        return "NOT_CONNECTED", message, list(_NOT_CONNECTED_HINTS), ""
    # Anything else is a defect in this proxy, not an input problem.
    message = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
    return (
        "INTERNAL_ERROR",
        message,
        list(_hints._KIND_HINTS["INTERNAL_ERROR"]),
        traceback.format_exc(),
    )


def failure_wire(name: str, exc: BaseException) -> dict:
    """Render a failed dial as the canonical ``isError`` tool-result wire."""
    kind, message, hints, trace = _failure_fields(exc)
    return _mcp_surface.format_fusion_error(name, kind, message, hints, trace)


def _degraded_wire(uri: str, message: str) -> dict:
    """The JSON error document a failed resource read degrades to."""
    payload = (
        {"connected": False, "error": message}
        if uri == _STATUS_URI
        else {"error": message}
    )
    return {
        "contents": [
            {
                "uri": uri,
                "text": json.dumps(payload, indent=2),
                "mimeType": "application/json",
            }
        ]
    }


class ProxyTransport:
    """The add-in's HTTP endpoint, dialled only inside a call.

    Construction touches no socket: the connection is stateless and opened by
    each request, which is what keeps listing and the session handshake free of
    Fusion.  *connection* is a seam for tests.
    """

    def __init__(self, connection: Connection | None = None) -> None:
        self._connection = connection if connection is not None else HttpConnection()

    def call_tool(self, name: str, arguments: dict) -> dict:
        """Relay one ``tools/call`` and return the add-in's wire result."""
        try:
            result = self._connection.request(
                "tools/call", {"name": name, "arguments": arguments}
            )
        except Exception as exc:
            return failure_wire(name, exc)
        if not isinstance(result, dict) or not isinstance(result.get("content"), list):
            return failure_wire(
                name, TypeError("the add-in answered a malformed tools/call result")
            )
        return result

    def read_resource(self, uri: str) -> dict:
        """Relay one ``resources/read``; a failed dial degrades to an error document."""
        try:
            result = self._connection.request("resources/read", {"uri": uri})
        except Exception as exc:
            return _degraded_wire(uri, _failure_fields(exc)[1])
        if not isinstance(result, dict) or not isinstance(result.get("contents"), list):
            return _degraded_wire(
                uri, "INTERNAL_ERROR: the add-in answered a malformed resource result"
            )
        return result
