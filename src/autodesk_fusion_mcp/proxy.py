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

import errno
import json
import socket
import threading
import traceback
from typing import Protocol

from . import _mcp_surface
from . import hints as _hints
from .http_client import HttpConnection, HttpProtocolError

_STATUS_URI = next(
    definition["uri"]
    for definition in _mcp_surface.RESOURCES
    if definition["uri"].rsplit("/", 1)[-1] == "status"
)

#: The canonical ``NOT_CONNECTED`` advice, read once so a missing table entry is
#: an import error here instead of an empty hint list on a live failure.
_NOT_CONNECTED_HINTS = list(_hints._KIND_HINTS["NOT_CONNECTED"])
_UNREACHABLE_ERRNOS = frozenset(
    value
    for name in (
        "ENETUNREACH",
        "EHOSTUNREACH",
        "ENETDOWN",
        "EHOSTDOWN",
        "EADDRNOTAVAIL",
    )
    if (value := getattr(errno, name, None)) is not None
)


class Connection(Protocol):
    """What the transport needs of its HTTP client: one stateless request."""

    def request(
        self,
        method: str,
        params: dict | None = None,
        *,
        timeout: float | None = None,
    ) -> dict:
        # An abstract member: raising is what a Protocol body does, and unlike
        # `pass` it satisfies the declared return type.  `...` said the same thing
        # but CodeQL reads it as a statement with no effect.
        raise NotImplementedError


def knows_resource(uri: str) -> bool:
    """Whether the canonical surface defines *uri*, resource templates included."""
    if any(definition["uri"] == uri for definition in _mcp_surface.list_resources()):
        return True
    return any(pattern.match(uri) for pattern in _mcp_surface.RESOURCE_TEMPLATES)


def _failure_fields(exc: BaseException) -> tuple[str, str, list[str], str]:
    """``(error_kind, message, hints, traceback)`` for a call that could not finish."""
    if isinstance(exc, HttpProtocolError):
        # Already typed by the add-in's reply: an HTTP 401, a JSON-RPC error, or a
        # malformed response the client refused.  A typed kind with no hints from
        # the wire falls back to the canonical table for that kind.
        hints = list(exc.hints) or list(_hints._KIND_HINTS.get(exc.error_kind, []))
        return exc.error_kind, str(exc), hints, ""
    if isinstance(exc, ConnectionError):
        message = str(exc) or type(exc).__name__
        cause = exc.__cause__
        if isinstance(cause, TimeoutError):
            return "TIMEOUT", message, list(_hints.REQUEST_TIMEOUT_HINTS), ""
        if isinstance(cause, (ConnectionRefusedError, socket.gaierror)) or (
            isinstance(cause, OSError) and cause.errno in _UNREACHABLE_ERRNOS
        ):
            return "NOT_CONNECTED", message, list(_NOT_CONNECTED_HINTS), ""
        # A connection that dropped after the request was sent may have applied
        # the call, so the advice is verify-first, not retry.
        return "NOT_CONNECTED", message, list(_hints.CONNECTION_LOST_HINTS), ""
    # Anything else is a defect in this proxy, not an input problem.  A synthetic
    # exception (never raised) has no traceback, and format_exc would print a
    # bogus NoneType: None for it.
    message = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
    trace = (
        "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        if exc.__traceback__ is not None
        else ""
    )
    return (
        "INTERNAL_ERROR",
        message,
        list(_hints._KIND_HINTS["INTERNAL_ERROR"]),
        trace,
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


def _contents_valid(value: dict) -> bool:
    """Whether *value* carries a well-formed MCP resource contents list.

    ``mimeType`` is required because the add-in's ``read_resource`` always sets
    it and ``server._relay_resource`` indexes the wire item's ``mimeType``.
    """
    contents = value.get("contents")
    if not isinstance(contents, list):
        return False
    return all(
        isinstance(item, dict)
        and isinstance(item.get("uri"), str)
        and isinstance(item.get("text"), str)
        and isinstance(item.get("mimeType"), str)
        for item in contents
    )


def _blocks_valid(value: dict) -> bool:
    """Whether *value* carries well-formed MCP tool content blocks."""
    content = value.get("content")
    if not isinstance(content, list):
        return False
    for block in content:
        if not isinstance(block, dict):
            return False
        kind = block.get("type")
        if kind == "text":
            if not isinstance(block.get("text"), str):
                return False
        elif kind == "image":
            if not isinstance(block.get("data"), str) or not isinstance(
                block.get("mimeType"), str
            ):
                return False
        else:
            return False
    return True


def _malformed_result_wire(name: str, what: str) -> dict:
    """A malformed reply as an INTERNAL_ERROR result without a missing traceback."""
    return _mcp_surface.format_fusion_error(
        name,
        "INTERNAL_ERROR",
        f"the add-in answered a malformed {what}",
        list(_hints.MALFORMED_RESULT_HINTS),
        "",
    )


class ProxyTransport:
    """The add-in's HTTP endpoint, dialled only inside a call.

    The connection is minted on the first request, and each request opens one
    stateless HTTP call; listing and the session handshake never touch it.
    *connection* is a seam for tests.  Server handlers run each request in a
    worker thread; the lock guards only minting, so concurrent calls are not
    serialised behind one HTTP round trip.
    """

    def __init__(self, connection: Connection | None = None) -> None:
        self._connection = connection
        self._lock = threading.Lock()

    def _request(self, method: str, params: dict) -> dict:
        with self._lock:
            connection = self._connection
            if connection is None:
                connection = HttpConnection()
                self._connection = connection
        return connection.request(method, params)

    def call_tool(self, name: str, arguments: dict) -> dict:
        """Relay one ``tools/call`` and return the add-in's wire result."""
        try:
            result = self._request("tools/call", {"name": name, "arguments": arguments})
        except Exception as exc:
            return failure_wire(name, exc)
        if not isinstance(result, dict) or not _blocks_valid(result):
            return _malformed_result_wire(name, "tools/call result")
        return result

    def read_resource(self, uri: str) -> dict:
        """Relay one ``resources/read``; a failed dial degrades to an error document."""
        try:
            result = self._request("resources/read", {"uri": uri})
        except Exception as exc:
            return _degraded_wire(uri, _failure_fields(exc)[1])
        if not isinstance(result, dict) or not _contents_valid(result):
            return _degraded_wire(
                uri, "INTERNAL_ERROR: the add-in answered a malformed resource result"
            )
        return result
