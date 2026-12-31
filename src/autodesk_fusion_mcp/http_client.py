"""Client for the add-in's embedded Streamable HTTP MCP endpoint.

The add-in serves MCP over ``POST /mcp`` on ``FUSION_MCP_HTTP_HOST`` /
``FUSION_MCP_HTTP_PORT`` (default ``127.0.0.1:9877``).  This module is the package's
counterpart for scripts and monitoring: it speaks the stateless legacy protocol
version (``2025-11-25``) with direct JSON-RPC requests and sends
``Authorization: Bearer <token>`` whenever the shared token is configured, through the
same ``_token`` module the add-in uses.

The endpoint returns each tool result as the canonical MCP text rendering, so
:meth:`HttpConnection.call_tool_fields` parses the ``key: value`` lines the scripts
need (health, audit, reload) back out of that wire text.
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import re
from itertools import count

from . import _token
from .errors import FusionError
from .hints import classify as _classify

log = logging.getLogger("autodesk_fusion_mcp.http_client")


class HttpProtocolError(FusionError):
    """An HTTP, JSON-RPC or malformed tool-result failure, not a rendered error."""


DEFAULT_HTTP_HOST = "127.0.0.1"
DEFAULT_HTTP_PORT = 9877
DEFAULT_HTTP_PATH = "/mcp"
HTTP_HOST_ENV = "FUSION_MCP_HTTP_HOST"
HTTP_PORT_ENV = "FUSION_MCP_HTTP_PORT"
PROTOCOL_VERSION = "2025-11-25"

_PING_TIMEOUT = 5.0
_TIMEOUT = 45.0
_HEALTH_TIMEOUT = 5.0

_ERROR_HEADER = re.compile(r"^\*\*(?P<name>.+)\*\* ERROR \((?P<kind>[^()]+)\)$")
_INTEGER = re.compile(r"^-?[0-9]+$")
_FLOAT = re.compile(r"^-?[0-9]+\.[0-9]+$")


def default_host() -> str:
    """The embedded HTTP endpoint's host: ``FUSION_MCP_HTTP_HOST``, else loopback."""
    return os.environ.get(HTTP_HOST_ENV, DEFAULT_HTTP_HOST)


def default_port() -> int:
    """``FUSION_MCP_HTTP_PORT`` as an int, or 9877 with a warning if it is not one."""
    raw = os.environ.get(HTTP_PORT_ENV, str(DEFAULT_HTTP_PORT))
    try:
        return int(raw)
    except ValueError:
        log.warning(
            "Invalid %s %r — falling back to %s", HTTP_PORT_ENV, raw, DEFAULT_HTTP_PORT
        )
        return DEFAULT_HTTP_PORT


def format_endpoint(
    host: str | None = None,
    port: int | None = None,
    path: str = DEFAULT_HTTP_PATH,
) -> str:
    """The endpoint URL, bracketing IPv6 literals and reading unset values from env."""
    chosen_host = default_host() if host is None else host
    chosen_port = default_port() if port is None else port
    display = (
        f"[{chosen_host}]"
        if ":" in chosen_host and not chosen_host.startswith("[")
        else chosen_host
    )
    return f"http://{display}:{chosen_port}{path}"


def _coerce_value(text: str) -> object:
    """Coerce the scalar spellings the MCP text renderer emits for Python values."""
    if text == "None":
        return None
    if text == "True":
        return True
    if text == "False":
        return False
    if _INTEGER.fullmatch(text):
        return int(text)
    if _FLOAT.fullmatch(text):
        return float(text)
    return text


def _parse_fields(text: str) -> dict:
    """Read the ``  key: value`` lines of a successful MCP tool result."""
    fields: dict = {}
    for line in text.splitlines()[1:]:
        if not line.startswith("  ") or line.startswith("    "):
            continue
        body = line[2:]
        if body in ("hints:", "deltas:"):
            continue
        if ": " not in body:
            continue
        key, value = body.split(": ", 1)
        fields[key] = _coerce_value(value)
    return fields


def _parse_error(name: str, text: str) -> FusionError:
    """Rebuild a typed error from the canonical ``**tool** ERROR`` rendering."""
    lines = text.splitlines()
    header = _ERROR_HEADER.match(lines[0]) if lines else None
    if header is None:
        message = text.strip() or f"{name} failed"
        # The endpoint renders an unregistered tool as ``Unknown tool: <name>``;
        # map it to the same UNKNOWN_COMMAND kind the add-in's handler uses.
        classified_text = message.replace("Unknown tool:", "Unknown command:")
        fallback_kind, fallback_hints = _classify(classified_text)
        return FusionError(
            message, error_kind=fallback_kind, hints=list(fallback_hints)
        )
    kind = header.group("kind")
    message = lines[1].strip() if len(lines) > 1 else ""
    hints: list[str] = []
    traceback_text = ""
    index = 2
    while index < len(lines):
        stripped = lines[index].strip()
        if stripped == "hints:":
            index += 1
            while index < len(lines) and lines[index].startswith("    - "):
                hints.append(lines[index][6:])
                index += 1
            continue
        if stripped == "traceback:":
            traceback_text = "\n".join(lines[index + 1 :])
            break
        index += 1
    return FusionError(message, error_kind=kind, hints=hints, traceback=traceback_text)


def _first_text(result: dict) -> str:
    """The first text content block of an MCP ``CallToolResult``."""
    content = result.get("content")
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                return str(block.get("text", ""))
    raise HttpProtocolError(
        "Fusion HTTP endpoint returned a tool result with no text content",
        error_kind="INTERNAL_ERROR",
    )


class HttpConnection:
    """Stateless client for the add-in's Streamable HTTP MCP endpoint."""

    def __init__(
        self,
        host: str | None = None,
        port: int | None = None,
        path: str = DEFAULT_HTTP_PATH,
        token: str | None = None,
        timeout: float = _TIMEOUT,
    ):
        chosen_host = default_host() if host is None else host
        if chosen_host.startswith("[") and chosen_host.endswith("]"):
            chosen_host = chosen_host[1:-1]
        self.host = chosen_host
        self.port = default_port() if port is None else port
        self.path = path
        #: Explicit secret or None to resolve per request from ``FUSION_MCP_TOKEN``
        #: and the shared token file.
        self.token = token
        self.timeout = timeout
        self._connected = False
        # ``itertools.count`` is atomic per step, so concurrent requests cannot
        # share a JSON-RPC id without a lock.
        self._next_id = count(1)

    @property
    def endpoint(self) -> str:
        """The configured URL, for messages."""
        return format_endpoint(self.host, self.port, self.path)

    def connect(self) -> bool:
        """Verify the endpoint answers (and the token, when one is configured)."""
        if self._connected:
            return True
        try:
            self._request("ping", {}, timeout=_PING_TIMEOUT)
        except ConnectionError as exc:
            log.error("Failed to connect: %s", exc)
            return False
        self._connected = True
        log.info("Connected to Fusion HTTP endpoint at %s", self.endpoint)
        return True

    def disconnect(self) -> None:
        """Mark the logical connection closed; HTTP itself has no persistent socket."""
        self._connected = False

    def reconnect(self) -> bool:
        """Reset the logical connection and verify the endpoint again."""
        self.disconnect()
        return self.connect()

    @property
    def connected(self) -> bool:
        return self._connected

    def ping(self) -> bool:
        """Whether the HTTP endpoint answers its protocol ping."""
        try:
            self._request("ping", {}, timeout=_PING_TIMEOUT)
            return True
        except Exception:
            return False

    def health(self, timeout: float = _HEALTH_TIMEOUT) -> dict:
        """The add-in's ``health`` tool result as parsed fields."""
        fields = self.call_tool_fields("health", {}, timeout=timeout)
        fields.setdefault("ok", True)
        return fields

    def request(
        self,
        method: str,
        params: dict | None = None,
        *,
        timeout: float | None = None,
    ) -> dict:
        """Send one JSON-RPC request and return the raw ``result`` object.

        The endpoint is stateless, so no handshake or session precedes a call;
        ``--mode proxy`` relays ``tools/call`` and ``resources/read`` through this.
        """
        return self._request(
            method,
            params or {},
            timeout=self.timeout if timeout is None else timeout,
        )

    def call_tool_fields(
        self,
        name: str,
        arguments: dict | None = None,
        *,
        timeout: float | None = None,
    ) -> dict:
        """Call one MCP tool and parse its successful text result into fields."""
        result = self._request(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
            timeout=self.timeout if timeout is None else timeout,
        )
        text = _first_text(result)
        if result.get("isError"):
            raise _parse_error(name, text)
        return _parse_fields(text)

    def _request(self, method: str, params: dict, *, timeout: float) -> dict:
        """Send one JSON-RPC request and return its ``result`` object."""
        payload = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": next(self._next_id),
                "method": method,
                "params": params,
            }
        ).encode("utf-8")
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
        }
        token = self.token if self.token is not None else _token.read_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        connection = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            connection.request("POST", self.path, body=payload, headers=headers)
            response = connection.getresponse()
            data = response.read()
            status = response.status
        except (OSError, http.client.HTTPException) as exc:
            raise ConnectionError(
                f"HTTP request to {self.endpoint} failed: {exc}"
            ) from exc
        finally:
            connection.close()
        return self._parse_response(status, data)

    def _parse_response(self, status: int, data: bytes) -> dict:
        """Decode one HTTP response, mapping HTTP faults to ``HttpProtocolError``."""
        try:
            body = json.loads(data.decode("utf-8")) if data else {}
        except UnicodeDecodeError, ValueError:
            body = None
        if status == 401:
            typed = body if isinstance(body, dict) else {}
            message = str(
                typed.get("error_message")
                or f"Fusion HTTP endpoint refused the request (HTTP {status})"
            )
            kind = str(typed.get("error_kind") or "UNAUTHORIZED")
            raw_hints = typed.get("hints")
            hints = list(raw_hints) if isinstance(raw_hints, list) else []
            raise HttpProtocolError(message, error_kind=kind, hints=hints)
        if status != 200:
            message = self._error_message(status, body)
            kind, classified_hints = _classify(message)
            hints = (
                list(body["hints"])
                if isinstance(body, dict) and isinstance(body.get("hints"), list)
                else list(classified_hints)
            )
            if isinstance(body, dict) and isinstance(body.get("error_kind"), str):
                kind = body["error_kind"]
            raise HttpProtocolError(message, error_kind=kind, hints=hints)
        if not isinstance(body, dict):
            raise HttpProtocolError(
                f"Fusion HTTP endpoint sent a non-JSON reply (HTTP {status})",
                error_kind="UNKNOWN",
            )
        if isinstance(body.get("error"), dict):
            error = body["error"]
            message = str(error.get("message") or "JSON-RPC error")
            kind, hints = _classify(message)
            raise HttpProtocolError(message, error_kind=kind, hints=list(hints))
        result = body.get("result")
        if not isinstance(result, dict):
            raise HttpProtocolError(
                "Fusion HTTP endpoint answered without a result object",
                error_kind="UNKNOWN",
            )
        return result

    @staticmethod
    def _error_message(status: int, body: object) -> str:
        if isinstance(body, dict):
            error = body.get("error")
            if isinstance(error, dict) and error.get("message"):
                return str(error["message"])
            if body.get("error_message"):
                return str(body["error_message"])
        return f"Fusion HTTP endpoint returned HTTP {status}"
