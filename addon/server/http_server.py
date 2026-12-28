"""Stateless Streamable HTTP MCP endpoint inside the add-in (#300).

Stdlib only: Fusion's embedded interpreter cannot import the package's ``mcp`` or
``jsonschema`` wheels, so this module owns the JSON-RPC/HTTP subset and drives the
canonical tool registry, schema gate, surface formatting and reporting modules.  All
non-``ping`` work is dispatched through :class:`EventBridge` to Fusion's main thread,
exactly as the TCP socket does.

The endpoint serves both protocol eras on one path (``/mcp``):

* modern ``2026-07-28``: stateless per-request ``_meta`` envelope, ``server/discover``,
  header validation, ``resultType`` and cache hints;
* legacy ``2025-11-25`` / ``2025-06-18`` / ``2025-03-26``: stateless ``initialize``
  with no ``Mcp-Session-Id``, ``notifications/initialized`` -> 202, classic shapes.

It is loopback-only until the bearer-auth follow-up (#303): a non-loopback
``FUSION_MCP_HTTP_HOST`` logs a refusal and disables this listener without touching
startup or the legacy TCP socket.

JSON responses give no stream to observe a client disconnect while a handler waits
on the bridge; a disconnect is noticed only when the response write fails, after the
command may already have run.  Callers check ``get_scene_info`` before retrying, and
mutations are never retried by this server.
"""

from __future__ import annotations

import base64
import inspect
import json
import re
import socket
import threading
import traceback
import urllib.parse
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import get_logger
from . import hints as _hints
from . import mcp_surface as _surface
from . import reporting as _reporting
from . import schema_gate as _schema_gate
from . import token as _token
from . import tools as _tools

log = get_logger("http")

#: The HTTP endpoint's own environment variables, separate from the TCP socket's
#: ``FUSION_MCP_HOST`` / ``FUSION_MCP_PORT``.
HTTP_HOST_ENV = "FUSION_MCP_HTTP_HOST"
HTTP_PORT_ENV = "FUSION_MCP_HTTP_PORT"

DEFAULT_HTTP_HOST = "127.0.0.1"
DEFAULT_HTTP_PORT = 9877
DEFAULT_HTTP_PATH = "/mcp"

MODERN_PROTOCOL_VERSION = "2026-07-28"
LEGACY_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
SUPPORTED_PROTOCOL_VERSIONS = (MODERN_PROTOCOL_VERSION, *LEGACY_PROTOCOL_VERSIONS)
DEFAULT_LEGACY_PROTOCOL_VERSION = "2025-03-26"
LATEST_HANDSHAKE_VERSION = "2025-11-25"

SERVER_NAME = "autodesk-fusion-mcp"
SERVER_INFO_META = "io.modelcontextprotocol/serverInfo"
PROTOCOL_VERSION_META = "io.modelcontextprotocol/protocolVersion"
CLIENT_CAPABILITIES_META = "io.modelcontextprotocol/clientCapabilities"

_HEALTH_TIMEOUT = 5.0
_MAX_BODY_BYTES = 16 * 1024 * 1024

# JSON-RPC and MCP error codes.
_PARSE_ERROR = -32700
_INVALID_REQUEST = -32600
_METHOD_NOT_FOUND = -32601
_INVALID_PARAMS = -32602
_INTERNAL_ERROR = -32603
_HEADER_MISMATCH = -32020
_UNSUPPORTED_PROTOCOL_VERSION = -32022

_NAME_BEARING_METHODS = {
    "tools/call": "name",
    "prompts/get": "name",
    "resources/read": "uri",
}

_MODERN_METHODS = frozenset(
    {
        "server/discover",
        "tools/list",
        "tools/call",
        "resources/list",
        "resources/templates/list",
        "resources/read",
        "prompts/list",
        "prompts/get",
    }
)
_LEGACY_METHODS = frozenset(
    {
        "initialize",
        "ping",
        "tools/list",
        "tools/call",
        "resources/list",
        "resources/templates/list",
        "resources/read",
        "prompts/list",
        "prompts/get",
    }
)
_CACHEABLE_METHODS = frozenset(
    {
        "server/discover",
        "tools/list",
        "resources/list",
        "resources/templates/list",
        "resources/read",
        "prompts/list",
    }
)

_ROUTING_HEADERS = frozenset({"mcp-protocol-version", "mcp-method", "mcp-name"})
_B64_SENTINEL = re.compile(r"^=\?base64\?(?P<payload>.*)\?=$")
_CANONICAL_DECIMAL = re.compile(r"^-?[0-9]+(\.[0-9]+)?$")


def bind_refusal(host: str) -> _hints.Refusal:
    """Why a non-loopback HTTP host is refused in phase 1 (#303 owns the fix)."""
    return _hints.Refusal(
        "UNAUTHORIZED",
        f"Refusing to listen for Streamable HTTP on {host}: phase 1 is loopback only "
        "(#303)",
        hints=(
            "Leave FUSION_MCP_HTTP_HOST unset or set it to a loopback address "
            "(127.0.0.1, localhost, ::1).",
            "Non-loopback HTTP requires bearer authentication (#303); the legacy TCP "
            "socket is unaffected.",
        ),
    )


def _decode_header_value(value: str | None) -> str | None:
    """Inverse of the client's ``=?base64?...?=`` header sentinel."""
    if value is None:
        return None
    match = _B64_SENTINEL.fullmatch(value)
    if match is None:
        return value
    payload = match.group("payload")
    try:
        decoded = base64.b64decode(payload, validate=True)
    except ValueError:
        return None
    if base64.b64encode(decoded).decode("ascii") != payload:
        return None
    try:
        return decoded.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _accepts_json(accept: str | None) -> bool:
    """Whether the client's Accept header lists ``application/json`` (or a wildcard)."""
    if not accept:
        return False
    types = [
        media.strip().split(";", 1)[0].strip().lower() for media in accept.split(",")
    ]
    return (
        "*/*" in types
        or "application/*" in types
        or "application/json" in types
    )


def _x_mcp_header_map(schema: object) -> dict[tuple[str, ...], str]:
    """Map annotated property paths to their ``Mcp-Param-*`` tokens."""
    found: dict[tuple[str, ...], str] = {}

    def walk(node: object, path: tuple[str, ...]) -> None:
        if not isinstance(node, dict):
            return
        token = node.get("x-mcp-header")
        if path and isinstance(token, str):
            found[path] = token
        properties = node.get("properties")
        if isinstance(properties, dict):
            for name, sub in properties.items():
                if isinstance(name, str):
                    walk(sub, (*path, name))

    walk(schema, ())
    return found


def _value_at_path(arguments: object, path: tuple[str, ...]) -> object:
    node = arguments
    for key in path:
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node


def _render_header_scalar(value: object) -> str | None:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int, float)):
        return str(value)
    return None


def _param_value_matches(
    prop_type: object, value: object, rendered: str, decoded: str
) -> bool:
    if (
        prop_type == "integer"
        and not isinstance(value, bool)
        and isinstance(value, (int, float))
        and (isinstance(value, int) or value.is_integer())
        and _CANONICAL_DECIMAL.fullmatch(decoded) is not None
    ):
        whole, _, fraction = decoded.partition(".")
        if fraction and set(fraction) != {"0"}:
            return False
        try:
            return int(whole) == int(value)
        except ValueError:
            return False
    return decoded == rendered


class StreamableHTTPServer:
    """Loopback HTTP server speaking stateless MCP over POST ``/mcp``."""

    def __init__(
        self,
        event_bridge,
        host: str = DEFAULT_HTTP_HOST,
        port: int = DEFAULT_HTTP_PORT,
        path: str = DEFAULT_HTTP_PATH,
    ):
        self.host = host
        self.port = port
        self.path = path
        self._bridge = event_bridge
        self._httpd: _HTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._running = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> bool:
        if self._running:
            return False
        if not _token.is_loopback(self.host):
            refusal = bind_refusal(self.host)
            log.error("%s", refusal)
            for hint in refusal.hints:
                log.error("  %s", hint)
            return False
        try:
            httpd = _HTTPServer(self.host, self.port, self)
        except Exception as exc:
            log.error("HTTP bind failed on %s:%s: %s", self.host, self.port, exc)
            return False
        self._httpd = httpd
        self.port = httpd.server_address[1]
        self._running = True
        self._thread = threading.Thread(
            target=httpd.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self._thread.start()
        log.info(
            "Streamable HTTP MCP endpoint listening on http://%s:%s%s",
            self.host,
            self.port,
            self.path,
        )
        return True

    def stop(self) -> None:
        self._running = False
        httpd = self._httpd
        if httpd is not None:
            with suppress(Exception):
                httpd.shutdown()
            with suppress(Exception):
                httpd.server_close()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        self._httpd = None
        log.info("HTTP server stopped")

    def is_running(self) -> bool:
        return self._running

    # ------------------------------------------------------------------
    # Origin / accept checks
    # ------------------------------------------------------------------

    def allowed_origins(self) -> set[str]:
        hosts = {"127.0.0.1", "localhost"}
        configured = (self.host or "").strip().lower()
        if configured:
            hosts.add(f"[{configured}]" if configured == "::1" else configured)
        return {f"http://{host}:{self.port}" for host in hosts}

    def origin_allowed(self, origins: list[str]) -> bool:
        if not origins:
            return True
        if len(origins) != 1:
            return False
        return origins[0].strip().lower() in self.allowed_origins()

    # ------------------------------------------------------------------
    # Request processing (called by the request handler thread)
    # ------------------------------------------------------------------

    def handle_post(
        self, raw_headers: list[tuple[str, str]], body: bytes
    ) -> tuple[int, str | None, bytes, dict[str, str]]:
        """Process one POST and return ``(status, content_type, body, headers)``."""
        values: dict[str, list[str]] = {}
        for name, value in raw_headers:
            values.setdefault(name.lower(), []).append(value)

        def first(name: str) -> str | None:
            found = values.get(name.lower())
            return found[0] if found else None

        try:
            decoded = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return self._json_error(
                400, _PARSE_ERROR, "Parse error", None
            )

        if not isinstance(decoded, dict):
            return self._json_error(
                400,
                _INVALID_REQUEST,
                "Body must be a single JSON-RPC request or notification object",
                None,
            )

        request_id = decoded.get("id")
        has_id = "id" in decoded
        if has_id and not self._valid_id(request_id):
            return self._json_error(
                400, _INVALID_REQUEST, "Invalid request id", None
            )
        method = decoded.get("method")
        if not isinstance(method, str) or not method:
            return self._json_error(
                400,
                _INVALID_REQUEST,
                "Body must be a single JSON-RPC request or notification object",
                request_id if has_id else None,
                id_is_present=has_id,
            )
        if decoded.get("jsonrpc") != "2.0":
            return self._json_error(
                400,
                _INVALID_REQUEST,
                "jsonrpc must be '2.0'",
                request_id if has_id else None,
                id_is_present=has_id,
            )

        version_header = first("mcp-protocol-version")
        if (
            version_header is not None
            and version_header not in SUPPORTED_PROTOCOL_VERSIONS
        ):
            return self._json_error(
                400,
                _UNSUPPORTED_PROTOCOL_VERSION,
                "Unsupported protocol version",
                request_id if has_id else None,
                data={
                    "supported": list(SUPPORTED_PROTOCOL_VERSIONS),
                    "requested": version_header,
                },
                id_is_present=has_id,
            )

        # Notifications (including legacy notifications/initialized) are acknowledged
        # with 202 and never dispatched.
        if not has_id:
            return 202, None, b"", {}

        if version_header == MODERN_PROTOCOL_VERSION:
            return self._handle_modern(
                decoded, request_id, method, values, first
            )
        legacy_version = (
            version_header
            if version_header in LEGACY_PROTOCOL_VERSIONS
            else DEFAULT_LEGACY_PROTOCOL_VERSION
        )
        return self._handle_legacy(
            decoded, request_id, method, legacy_version
        )

    @staticmethod
    def _valid_id(value: object) -> bool:
        return value is None or (
            isinstance(value, (str, int)) and not isinstance(value, bool)
        )

    # ------------------------------------------------------------------
    # Modern 2026-07-28
    # ------------------------------------------------------------------

    def _handle_modern(
        self,
        decoded: dict,
        request_id: object,
        method: str,
        values: dict[str, list[str]],
        first,
    ) -> tuple[int, str | None, bytes, dict[str, str]]:
        for name in _ROUTING_HEADERS:
            if len(values.get(name, [])) > 1:
                return self._json_error(
                    400,
                    _HEADER_MISMATCH,
                    f"{name} header appears more than once",
                    request_id,
                )

        params = decoded.get("params")
        meta = params.get("_meta") if isinstance(params, dict) else None
        if not isinstance(meta, dict):
            return self._json_error(
                400,
                _INVALID_PARAMS,
                "params._meta must be an object carrying the required "
                f"{PROTOCOL_VERSION_META!r} and {CLIENT_CAPABILITIES_META!r} "
                "envelope keys",
                request_id,
            )
        missing = [
            key
            for key in (PROTOCOL_VERSION_META, CLIENT_CAPABILITIES_META)
            if key not in meta
        ]
        if missing:
            return self._json_error(
                400,
                _INVALID_PARAMS,
                "params._meta is missing the required envelope key(s): "
                + ", ".join(missing),
                request_id,
            )

        envelope_version = meta[PROTOCOL_VERSION_META]
        version_header = first("mcp-protocol-version")
        if version_header is None or version_header != envelope_version:
            return self._json_error(
                400,
                _HEADER_MISMATCH,
                "mcp-protocol-version header does not match the request "
                "envelope's protocol version",
                request_id,
            )
        method_header = first("mcp-method")
        if method_header != method:
            return self._json_error(
                400,
                _HEADER_MISMATCH,
                "mcp-method header does not match the request body's method",
                request_id,
            )
        name_key = _NAME_BEARING_METHODS.get(method)
        if name_key is not None:
            body_params = params if isinstance(params, dict) else {}
            body_value = body_params.get(name_key)
            if body_value is not None and (
                _decode_header_value(first("mcp-name")) != body_value
            ):
                return self._json_error(
                    400,
                    _HEADER_MISMATCH,
                    "mcp-name header does not match the request body's "
                    f"{name_key!r} parameter",
                    request_id,
                )
        if not isinstance(envelope_version, str):
            return self._json_error(
                400,
                _INVALID_PARAMS,
                "the protocol-version envelope value must be a string",
                request_id,
            )
        if envelope_version not in SUPPORTED_PROTOCOL_VERSIONS:
            return self._json_error(
                400,
                _UNSUPPORTED_PROTOCOL_VERSION,
                "Unsupported protocol version",
                request_id,
                data={
                    "supported": list(SUPPORTED_PROTOCOL_VERSIONS),
                    "requested": envelope_version,
                },
            )

        param_error = self._check_mcp_param_headers(
            method, params if isinstance(params, dict) else {}, values
        )
        if param_error is not None:
            return self._json_error(
                400, _HEADER_MISMATCH, param_error, request_id
            )

        if method not in _MODERN_METHODS:
            return self._json_error(
                404, _METHOD_NOT_FOUND, "Method not found", request_id
            )

        result, error_code, error_message = self._method_result(
            method, params if isinstance(params, dict) else {}
        )
        if error_code is not None:
            return self._json_error(
                200, error_code, error_message or "", request_id
            )
        assert result is not None
        payload = dict(result)
        payload["resultType"] = "complete"
        if method in _CACHEABLE_METHODS:
            payload["ttlMs"] = 0
            payload["cacheScope"] = "private"
        payload["_meta"] = {SERVER_INFO_META: self._server_info()}
        return self._json_result(request_id, payload)

    def _check_mcp_param_headers(
        self,
        method: str,
        params: dict,
        values: dict[str, list[str]],
    ) -> str | None:
        template_headers = {
            name: entries
            for name, entries in values.items()
            if name.startswith("mcp-param-")
        }
        if method != "tools/call":
            if not template_headers:
                return None
            name = next(iter(template_headers))
            return f"Mcp-Param-{name[len('mcp-param-'):]} header is not valid here"
        tool_name = params.get("name")
        spec = (
            _tools.get_tool_by_name(tool_name)
            if isinstance(tool_name, str)
            else None
        )
        if spec is None:
            if not template_headers:
                return None
            name = next(iter(template_headers))
            return (
                f"Mcp-Param-{name[len('mcp-param-'):]} header is not declared by "
                "the tool schema"
            )
        annotations = _x_mcp_header_map(spec.get("inputSchema") or {})
        if not template_headers and not annotations:
            return None
        declared = {}
        for path, token in annotations.items():
            declared[f"mcp-param-{token.lower()}"] = (path, token)
        for header_name, entries in template_headers.items():
            display = "Mcp-Param-" + header_name[len("mcp-param-") :]
            if len(entries) > 1:
                return f"{display} header appears more than once"
            if header_name not in declared:
                return f"{display} header is not declared by the tool schema"
        arguments = params.get("arguments")
        if not isinstance(arguments, dict):
            arguments = {}
        schema_properties = self._properties_by_path(
            spec.get("inputSchema") or {}
        )
        for header_name, (path, token) in declared.items():
            display = f"Mcp-Param-{token}"
            raw = values.get(header_name, [None])[0]
            value = _value_at_path(arguments, path)
            argument = ".".join(path)
            if value is None:
                if raw is not None:
                    return (
                        f"{display} header is present but the request body's "
                        f"{argument!r} argument is absent"
                    )
                continue
            rendered = _render_header_scalar(value)
            if rendered is None:
                if raw is not None:
                    return (
                        f"{display} header does not match the request body's "
                        f"{argument!r} argument"
                    )
                continue
            if raw is None:
                return (
                    f"{display} header is missing but the request body's "
                    f"{argument!r} argument is present"
                )
            decoded = _decode_header_value(raw)
            if decoded is None:
                return (
                    f"{display} header carries a malformed base64 sentinel value"
                )
            prop_type = (schema_properties.get(path) or {}).get("type")
            if not _param_value_matches(prop_type, value, rendered, decoded):
                return (
                    f"{display} header does not match the request body's "
                    f"{argument!r} argument"
                )
        return None

    @staticmethod
    def _properties_by_path(schema: object) -> dict[tuple[str, ...], dict]:
        found: dict[tuple[str, ...], dict] = {}

        def walk(node: object, path: tuple[str, ...]) -> None:
            if not isinstance(node, dict):
                return
            properties = node.get("properties")
            if isinstance(properties, dict):
                for name, sub in properties.items():
                    if isinstance(name, str) and isinstance(sub, dict):
                        found[(*path, name)] = sub
                        walk(sub, (*path, name))

        walk(schema, ())
        return found

    # ------------------------------------------------------------------
    # Legacy 2025-11-25 / 2025-06-18 / 2025-03-26
    # ------------------------------------------------------------------

    def _handle_legacy(
        self,
        decoded: dict,
        request_id: object,
        method: str,
        legacy_version: str,
    ) -> tuple[int, str | None, bytes, dict[str, str]]:
        params = decoded.get("params")
        if not isinstance(params, dict):
            params = {}
        if method == "initialize":
            requested = params.get("protocolVersion")
            if not isinstance(requested, str):
                return self._json_error(
                    200,
                    _INVALID_PARAMS,
                    "initialize requires a string protocolVersion",
                    request_id,
                )
            negotiated = (
                requested
                if requested in LEGACY_PROTOCOL_VERSIONS
                else LATEST_HANDSHAKE_VERSION
            )
            return self._json_result(
                request_id,
                {
                    "protocolVersion": negotiated,
                    "capabilities": self._capabilities(),
                    "serverInfo": self._server_info(),
                },
            )
        if method == "ping":
            envelope = self._submit({"type": "ping", "params": {}})
            if envelope.get("status") == "error":
                return self._json_error(
                    200,
                    _INTERNAL_ERROR,
                    str(envelope.get("message") or "ping failed"),
                    request_id,
                )
            return self._json_result(request_id, {})
        if method not in _LEGACY_METHODS:
            return self._json_error(
                200, _METHOD_NOT_FOUND, "Method not found", request_id
            )
        result, error_code, error_message = self._method_result(method, params)
        if error_code is not None:
            return self._json_error(
                200, error_code, error_message or "", request_id
            )
        assert result is not None
        return self._json_result(request_id, result)

    # ------------------------------------------------------------------
    # Method dispatch shared by both eras
    # ------------------------------------------------------------------

    def _method_result(
        self, method: str, params: dict
    ) -> tuple[dict | None, int | None, str | None]:
        if method == "server/discover":
            return (
                {
                    "supportedVersions": list(SUPPORTED_PROTOCOL_VERSIONS),
                    "capabilities": self._capabilities(),
                },
                None,
                None,
            )
        if method == "tools/list":
            return {"tools": _tools.list_tools()}, None, None
        if method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str):
                return None, _INVALID_PARAMS, "tools/call requires a string name"
            arguments = params.get("arguments")
            if arguments is not None and not isinstance(arguments, dict):
                return (
                    None,
                    _INVALID_PARAMS,
                    "tools/call arguments must be an object",
                )
            return (
                self._call_tool(name, arguments or {}),
                None,
                None,
            )
        if method == "resources/list":
            return {"resources": _surface.list_resources()}, None, None
        if method == "resources/templates/list":
            return (
                {"resourceTemplates": _surface.list_resource_templates()},
                None,
                None,
            )
        if method == "resources/read":
            uri = params.get("uri")
            if not isinstance(uri, str):
                return (
                    None,
                    _INVALID_PARAMS,
                    "resources/read requires a string uri",
                )
            try:
                wire = _surface.read_resource(uri, self._resource_fetch)
            except _hints.Refusal as exc:
                return None, _INVALID_PARAMS, str(exc)
            except Exception as exc:
                return None, _INTERNAL_ERROR, str(exc) or type(exc).__name__
            return wire, None, None
        if method == "prompts/list":
            return {"prompts": _surface.list_prompts()}, None, None
        if method == "prompts/get":
            name = params.get("name")
            if not isinstance(name, str):
                return (
                    None,
                    _INVALID_PARAMS,
                    "prompts/get requires a string name",
                )
            arguments = params.get("arguments")
            if arguments is not None and not isinstance(arguments, dict):
                return (
                    None,
                    _INVALID_PARAMS,
                    "prompts/get arguments must be an object",
                )
            try:
                wire = _surface.get_prompt(name, arguments or {})
            except _hints.Refusal as exc:
                return None, _INVALID_PARAMS, str(exc)
            return wire, None, None
        return None, _METHOD_NOT_FOUND, "Method not found"

    # ------------------------------------------------------------------
    # Tool execution (the embedded equivalent of server._send)
    # ------------------------------------------------------------------

    def _call_tool(self, name: str, arguments: dict) -> dict:
        if _tools.get_tool_by_name(name) is None:
            return _surface.unknown_tool_result(name)
        result, error = self._send_command(name, arguments)
        if error is not None:
            return _surface.format_fusion_error(
                name,
                error["error_kind"],
                error["error_message"],
                error["hints"],
                error["traceback"],
            )
        assert result is not None
        try:
            return _surface.format_result(name, result)
        except Exception as exc:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": f"Error ({name}): {type(exc).__name__}: {exc}",
                    }
                ],
                "isError": True,
            }

    def _send_command(
        self, name: str, params: dict | None
    ) -> tuple[dict | None, dict | None]:
        if params is None:
            params = {}
        spec = _tools.get_tool_by_name(name) or {}
        declared = set((spec.get("inputSchema") or {}).get("properties") or ())
        params = {
            key: value
            for key, value in params.items()
            if value is not None or key not in declared
        }
        refusal = _schema_gate.schema_refusal(name, params)
        if refusal is not None:
            if name != "report_issue":
                _reporting.record(
                    name,
                    params,
                    error_kind=str(refusal["error_kind"]),
                    error_message=str(refusal["error_message"]),
                    hints=list(refusal["hints"]),
                )
            return refusal, None
        if name == "report_issue":
            try:
                result = _reporting.handle(params)
            except Exception as exc:
                result = {
                    "ok": False,
                    "error_kind": "INTERNAL_ERROR",
                    "error_message": str(exc) or type(exc).__name__,
                    "hints": list(_hints._KIND_HINTS["INTERNAL_ERROR"]),
                    "traceback": traceback.format_exc(),
                }
            return result, None
        try:
            envelope = self._submit({"type": name, "params": params})
        except Exception as exc:
            failed_kind, failed_hints = _hints.classify(exc)
            message = str(exc) or type(exc).__name__
            _reporting.record(
                name,
                params,
                error_kind=failed_kind,
                error_message=message,
                hints=list(failed_hints),
            )
            return None, {
                "error_kind": failed_kind,
                "error_message": message,
                "hints": list(failed_hints),
                "traceback": traceback.format_exc(),
            }
        if envelope.get("status") == "error":
            message = str(envelope.get("message") or "Unknown error")
            error_kind = envelope.get("error_kind")
            raw_hints = envelope.get("hints")
            if error_kind is None:
                classified_kind, classified_hints = _hints.classify(message)
                error_kind = classified_kind
                if raw_hints is None:
                    raw_hints = classified_hints
            error_hints = list(raw_hints or [])
            traceback_text = str(envelope.get("traceback") or "")
            _reporting.record(
                name,
                params,
                error_kind=str(error_kind),
                error_message=message,
                hints=error_hints,
                traceback_text=traceback_text,
            )
            return None, {
                "error_kind": str(error_kind),
                "error_message": message,
                "hints": error_hints,
                "traceback": traceback_text,
            }
        result = envelope.get("result", {})
        if not isinstance(result, dict):
            result = {"value": result}
        _reporting.record(name, params, result=result)
        return result, None

    def _resource_fetch(
        self, command: str, params: dict | None = None
    ) -> tuple[dict | None, str | None]:
        result, error = self._send_command(command, params or {})
        if error is not None:
            return None, error["error_message"]
        return result, None

    def _submit(self, command: dict) -> dict:
        submit = self._bridge.submit
        if command.get("type") == "health":
            try:
                parameters = inspect.signature(submit).parameters
                accepts_timeout = "timeout" in parameters or any(
                    parameter.kind == inspect.Parameter.VAR_KEYWORD
                    for parameter in parameters.values()
                )
            except (TypeError, ValueError):
                accepts_timeout = True
            if accepts_timeout:
                return submit(command, timeout=_HEALTH_TIMEOUT)
        return submit(command)

    # ------------------------------------------------------------------
    # Response helpers
    # ------------------------------------------------------------------

    def _server_info(self) -> dict:
        return {
            "name": SERVER_NAME,
            "version": _reporting.package_version(),
        }

    @staticmethod
    def _capabilities() -> dict:
        return {"tools": {}, "resources": {}, "prompts": {}}

    @staticmethod
    def _json_result(
        request_id: object, result: dict
    ) -> tuple[int, str, bytes, dict[str, str]]:
        payload = {"jsonrpc": "2.0", "id": request_id, "result": result}
        return (
            200,
            "application/json",
            json.dumps(payload).encode("utf-8"),
            {},
        )

    @staticmethod
    def _json_error(
        status: int,
        code: int,
        message: str,
        request_id: object,
        *,
        data: object = None,
        id_is_present: bool = True,
    ) -> tuple[int, str, bytes, dict[str, str]]:
        error: dict = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        payload: dict = {
            "jsonrpc": "2.0",
            "id": request_id if id_is_present else None,
            "error": error,
        }
        return (
            status,
            "application/json",
            json.dumps(payload).encode("utf-8"),
            {},
        )


class _HTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, host: str, port: int, owner: StreamableHTTPServer):
        if ":" in host:
            self.address_family = socket.AF_INET6
        else:
            self.address_family = socket.AF_INET
        self.owner = owner
        super().__init__((host, port), _MCPRequest)


class _MCPRequest(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AutodeskFusionMCP/0.22"

    @property
    def owner(self) -> StreamableHTTPServer:
        return self.server.owner  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: object) -> None:
        log.debug("%s - %s", self.address_string(), format % args)

    def _headers_pairs(self) -> list[tuple[str, str]]:
        return list(self.headers.items())

    def _send(
        self,
        status: int,
        content_type: str | None,
        body: bytes,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.close_connection = True
        self.send_response(status)
        if content_type is not None:
            self.send_header("Content-Type", content_type)
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if body and self.command != "HEAD":
            with suppress(OSError):
                self.wfile.write(body)

    def _check_origin(self) -> bool:
        origins = self.headers.get_all("Origin") or []
        if self.owner.origin_allowed(origins):
            return True
        self._send(403, "text/plain; charset=utf-8", b"Invalid Origin header")
        return False

    def do_POST(self) -> None:
        try:
            if not self._check_origin():
                return
            path = urllib.parse.urlsplit(self.path).path
            if path != self.owner.path:
                self._send(404, "text/plain; charset=utf-8", b"Not Found")
                return
            if not _accepts_json(self.headers.get("Accept")):
                self._send(406, None, b"")
                return
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = -1
            if length < 0 or length > _MAX_BODY_BYTES:
                self._send(400, "text/plain; charset=utf-8", b"Invalid body length")
                return
            body = self.rfile.read(length) if length else b""
            status, content_type, payload, extra = self.owner.handle_post(
                self._headers_pairs(), body
            )
            self._send(status, content_type, payload, extra)
        except Exception:
            log.error("HTTP handler error:\n%s", traceback.format_exc())
            status, content_type, payload, extra = self.owner._json_error(
                500, _INTERNAL_ERROR, "Internal server error", None
            )
            self._send(status, content_type, payload, extra)

    def _non_post(self) -> None:
        if not self._check_origin():
            return
        path = urllib.parse.urlsplit(self.path).path
        if path != self.owner.path:
            self._send(404, "text/plain; charset=utf-8", b"Not Found")
            return
        self._send(
            405,
            "text/plain; charset=utf-8",
            b"Method Not Allowed",
            {"Allow": "POST"},
        )

    def do_GET(self) -> None:
        self._non_post()

    def do_DELETE(self) -> None:
        self._non_post()

    def do_HEAD(self) -> None:
        self._non_post()

    def do_PUT(self) -> None:
        self._non_post()

    def do_PATCH(self) -> None:
        self._non_post()

    def do_OPTIONS(self) -> None:
        self._non_post()
