"""
Autodesk Fusion MCP Server — stdio transport.

Bridges MCP clients ↔ Fusion add-in via the legacy TCP socket on 127.0.0.1.
The default transport from 0.23.0 is the add-in's embedded Streamable HTTP endpoint
(``http://127.0.0.1:9877/mcp``); ``--mode socket`` remains through 0.23.x as a
deprecated compatibility path with a stderr warning and is removed in 0.24.0.
Supports ``--mode mock`` as an opt-in development fixture without Fusion running.
"""

import logging
import traceback
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TypedDict

import anyio
import click
import mcp.types as types
from mcp.server import Server, ServerRequestContext
from mcp.shared.exceptions import MCPError

from . import _mcp_surface, _schema_gate, _token, addon_install, reporting
from . import hints as _hints
from .connection import (
    _DEFAULT_HOST,
    _DEFAULT_PORT,
    default_host,
    default_port,
    get_connection,
    reset_connection,
)
from .errors import FusionError
from .http_client import format_endpoint
from .mock import mock_command
from .tools import get_tool_by_name, get_tool_list

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
log = logging.getLogger("autodesk_fusion_mcp.server")


# The gate lives in the add-in's stdlib-only canonical module; the name stays at
# module scope so existing callers and tests patch it here.
_schema_refusal = _schema_gate.schema_refusal


def socket_deprecation_warning() -> str:
    """The stderr-only warning for the 0.23.x ``--mode socket`` compatibility path."""
    return (
        "DeprecationWarning: --mode socket and the TCP stdio sidecar are deprecated "
        "in 0.23.0 and will be removed in 0.24.0. Point your MCP client at the "
        f"add-in's Streamable HTTP endpoint {format_endpoint()} instead."
    )


def _deliver(
    mode: str,
    command_type: str,
    params: dict,
    *,
    host: str = _DEFAULT_HOST,
    port: int = _DEFAULT_PORT,
) -> dict:
    """Hand a validated call to mock mode or to the socket, and to nothing else.

    Split out of :func:`_send` so the journal wraps a routed call in exactly one
    place: what this answers is what ``_send`` records.
    """
    if mode == "mock":
        return mock_command(command_type, params)
    conn = get_connection(host=host, port=port)
    if command_type == "health":
        # Its own bound and no retries: the generic 45 s x 3 is longer than a supervisor
        # will wait for the thread that is supposed to answer.
        return conn.health()
    return conn.send_command(command_type, params)


def _send(
    mode: str,
    command_type: str,
    params: dict | None = None,
    *,
    host: str = _DEFAULT_HOST,
    port: int = _DEFAULT_PORT,
) -> dict:
    """Route a command through either the real TCP connection or mock, journalling it.

    The tool's schema is enforced first, so neither mode sees arguments it
    declares invalid.  ``params=None`` is what some callers pass; validating it
    as ``None`` against the schema's ``{"type": "object"}`` would refuse
    ``ping``, so it is normalised to ``{}`` before validation.  An explicit
    ``null`` for a declared optional property means the same as omitting it, so
    that ``None`` is dropped and the handler's default applies; a required
    property left ``null`` is still refused as missing.  Only declared keys are
    dropped: an undeclared key stays in the call, so ``additionalProperties:
    false`` still refuses it by name however its value is spelled.

    Every call this function answers or fails is journalled once — the refusal, the
    add-in's error, the dead socket and the successful reply alike — because the
    journal is what ``report_issue`` prints to the human.  ``report_issue`` itself is
    the one exception, on the refusal path as much as on the draft one.
    """
    if params is None:
        params = {}
    spec = get_tool_by_name(command_type) or {}
    declared = set((spec.get("inputSchema") or {}).get("properties") or ())
    params = {
        name: value
        for name, value in params.items()
        if value is not None or name not in declared
    }
    refusal = _schema_refusal(command_type, params)
    if refusal is not None:
        # Fusion never saw this call and it is still part of the story a report tells:
        # the arguments are what the agent tried, and the message is why it stopped.
        # A refused `report_issue` is the exception: its arguments are the agent's own
        # prose, which journalling would put into the next draft's steps.
        if command_type != "report_issue":
            reporting.record(
                command_type,
                params,
                error_kind=str(refusal["error_kind"]),
                error_message=str(refusal["error_message"]),
                hints=list(refusal["hints"]),
            )
        return refusal
    if command_type == "report_issue":
        # Intercepted after the gate and before the mode split, so each mode journals
        # its own calls and the draft is built from them — mock mode rehearses the
        # whole two-phase flow with no repository behind it. (The `mock._DISPATCH`
        # entry serves callers that go straight to `mock_command`; an MCP client takes
        # this branch.) Never journalled itself: a report must not become a step of the
        # next draft.
        try:
            return reporting.handle(params, mode=mode)
        except Exception as exc:
            # The one route that never touches Fusion, and so the one place a raise
            # must not reach `call_tool`'s generic handler: that answers "make sure
            # Fusion is running" and resets a connection this path never opened.
            # The traceback is the one the hint tells the human to report, and a bare
            # exception carries no text, so its type name stands in for one.
            return {
                "ok": False,
                "error_kind": "INTERNAL_ERROR",
                "error_message": str(exc) or type(exc).__name__,
                "hints": list(_hints._KIND_HINTS["INTERNAL_ERROR"]),
                "traceback": traceback.format_exc(),
            }
    try:
        result = _deliver(mode, command_type, params, host=host, port=port)
    except FusionError as exc:
        reporting.record(
            command_type,
            params,
            error_kind=exc.error_kind,
            error_message=str(exc),
            hints=exc.hints,
            traceback_text=exc.traceback,
        )
        raise
    except Exception as exc:
        reporting.record(
            command_type, params, error_kind="NO_CONNECTION", error_message=str(exc)
        )
        raise
    reporting.record(command_type, params, result=result)
    return result


def _wire_blocks(content: list[dict]) -> list[types.ContentBlock]:
    """Convert canonical MCP content dictionaries into SDK content blocks."""
    blocks: list[types.ContentBlock] = []
    for block in content:
        if block["type"] == "image":
            blocks.append(
                types.ImageContent(
                    type="image",
                    data=block["data"],
                    mime_type=block["mimeType"],
                )
            )
        else:
            blocks.append(types.TextContent(type="text", text=block["text"]))
    return blocks


def _fusion_error_result(name: str, exc: FusionError) -> types.CallToolResult:
    """Render a structured add-in error as a tool result with ``is_error``."""
    wire = _mcp_surface.format_fusion_error(
        name, exc.error_kind, str(exc), list(exc.hints or []), exc.traceback or ""
    )
    return types.CallToolResult(content=_wire_blocks(wire["content"]), is_error=True)


def _format_result(
    name: str,
    result: dict | object,
) -> list[types.ContentBlock] | types.CallToolResult:
    """Render an addon/mock result into MCP content blocks from canonical data."""
    wire = _mcp_surface.format_result(name, result)
    blocks = _wire_blocks(wire["content"])
    if wire["isError"]:
        return types.CallToolResult(content=blocks, is_error=True)
    return blocks


# ── resources ────────────────────────────────────────────────────────
# Definitions and payloads are canonical in ``addon/server/mcp_surface.py``; the
# handlers below only convert them to the SDK's resource types and route reads.


# ── registration ─────────────────────────────────────────────────────
# One function per family, so the wiring reads a family at a time and
# :func:`build_server` is four calls.  ``mode``/``host``/``port`` belong to the two
# families that reach Fusion; templates and prompts are static.
type _ListHandler[Result] = Callable[
    [ServerRequestContext, types.PaginatedRequestParams | None],
    Awaitable[Result],
]


class _ToolHandlers(TypedDict):
    on_list_tools: _ListHandler[types.ListToolsResult]
    on_call_tool: Callable[
        [ServerRequestContext, types.CallToolRequestParams],
        Awaitable[types.CallToolResult],
    ]


class _ResourceHandlers(TypedDict):
    on_list_resources: _ListHandler[types.ListResourcesResult]
    on_read_resource: Callable[
        [ServerRequestContext, types.ReadResourceRequestParams],
        Awaitable[types.ReadResourceResult],
    ]


class _TemplateHandlers(TypedDict):
    on_list_resource_templates: _ListHandler[types.ListResourceTemplatesResult]


class _PromptHandlers(TypedDict):
    on_list_prompts: _ListHandler[types.ListPromptsResult]
    on_get_prompt: Callable[
        [ServerRequestContext, types.GetPromptRequestParams],
        Awaitable[types.GetPromptResult],
    ]


class _Handlers(
    _ToolHandlers,
    _ResourceHandlers,
    _TemplateHandlers,
    _PromptHandlers,
):
    """Every handler :func:`build_server` passes to ``Server(...)``.

    TypedDicts rather than ``dict[str, Any]``: the checker then compares each
    handler's signature with the ``on_*`` parameter the SDK declares, instead of
    accepting any callable under any keyword.
    """


def _register_tools(mode: str, host: str, port: int) -> _ToolHandlers:
    """Advertise the tool list, and route each call through :func:`_send`."""

    async def list_tools(
        ctx: ServerRequestContext, params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        return types.ListToolsResult(tools=get_tool_list())

    async def call_tool(
        ctx: ServerRequestContext, params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        name = params.name
        if get_tool_by_name(name) is None:
            wire = _mcp_surface.unknown_tool_result(name)
            return types.CallToolResult(
                content=_wire_blocks(wire["content"]), is_error=True
            )

        try:
            result = _send(mode, name, params.arguments or {}, host=host, port=port)
        except FusionError as exc:
            # Structured failure from the add-in (or a non-retried
            # mutation timeout) — the connection itself is healthy.
            return _fusion_error_result(name, exc)
        except Exception as exc:
            reset_connection()
            content: list[types.ContentBlock] = [
                types.TextContent(
                    type="text",
                    text=f"Error ({name}): {exc}\n\n"
                    "Make sure Fusion is running and the "
                    "AutodeskFusionMCP add-in is started.",
                )
            ]
            return types.CallToolResult(
                content=content,
                is_error=True,
            )

        # v2 no longer turns a handler exception into an is_error result, so the
        # formatting stays inside the tool-result contract too: a bug there is an
        # error the caller reads, not a JSON-RPC internal error it cannot.
        try:
            formatted = _format_result(name, result)
        except Exception as exc:
            return types.CallToolResult(
                content=[
                    types.TextContent(
                        type="text", text=f"Error ({name}): {type(exc).__name__}: {exc}"
                    )
                ],
                is_error=True,
            )
        if isinstance(formatted, types.CallToolResult):
            return formatted
        return types.CallToolResult(content=formatted)

    return {"on_list_tools": list_tools, "on_call_tool": call_tool}


def _register_resources(mode: str, host: str, port: int) -> _ResourceHandlers:
    """The three fixed URIs, read from the add-in or degraded to an error."""

    async def list_resources(
        ctx: ServerRequestContext, params: types.PaginatedRequestParams | None
    ) -> types.ListResourcesResult:
        return types.ListResourcesResult(
            resources=[
                types.Resource(
                    uri=definition["uri"],
                    name=definition["name"],
                    description=definition["description"],
                    mime_type=definition["mimeType"],
                )
                for definition in _mcp_surface.list_resources()
            ]
        )

    def _read(
        command: str, params: dict | None = None
    ) -> tuple[dict | None, str | None]:
        """``(result, None)`` from the add-in, or ``(None, error)`` after dropping it.

        One boundary for five reads instead of five copies of it: a failure must
        reset the connection exactly once, and a resource must degrade to an error
        document rather than raise into the protocol.  The failure is returned
        beside the payload, not as a key inside it: a successful result that
        happens to carry an "error" field would otherwise read as a dead socket.
        """
        try:
            return _send(mode, command, params, host=host, port=port), None
        except Exception as exc:
            reset_connection()
            return None, str(exc)

    async def read_resource(
        ctx: ServerRequestContext, params: types.ReadResourceRequestParams
    ) -> types.ReadResourceResult:
        try:
            wire = _mcp_surface.read_resource(params.uri, _read)
        except _mcp_surface.UnknownResource as exc:
            raise MCPError(types.INVALID_PARAMS, str(exc)) from None
        return types.ReadResourceResult(
            contents=[
                types.TextResourceContents(
                    uri=item["uri"],
                    text=item["text"],
                    mime_type=item["mimeType"],
                )
                for item in wire["contents"]
            ]
        )

    return {
        "on_list_resources": list_resources,
        "on_read_resource": read_resource,
    }


def _register_templates() -> _TemplateHandlers:
    """Advertise the templates the read dispatches on, so both tables agree."""

    async def list_resource_templates(
        ctx: ServerRequestContext, params: types.PaginatedRequestParams | None
    ) -> types.ListResourceTemplatesResult:
        return types.ListResourceTemplatesResult(
            resource_templates=[
                types.ResourceTemplate(
                    uri_template=definition["uriTemplate"],
                    name=definition["name"],
                    description=definition["description"],
                    mime_type=definition["mimeType"],
                )
                for definition in _mcp_surface.list_resource_templates()
            ]
        )

    return {"on_list_resource_templates": list_resource_templates}


# ── prompts ─────────────────────────────────────────────────────────


def _prompt_from_definition(definition: dict) -> types.Prompt:
    return types.Prompt(
        name=definition["name"],
        description=definition["description"],
        arguments=[
            types.PromptArgument(
                name=argument["name"],
                description=argument["description"],
                required=argument.get("required", False),
            )
            for argument in definition.get("arguments", [])
        ],
    )


def _register_prompts() -> _PromptHandlers:
    """Advertise the workflow prompts, and render one on request."""

    async def list_prompts(
        ctx: ServerRequestContext, params: types.PaginatedRequestParams | None
    ) -> types.ListPromptsResult:
        return types.ListPromptsResult(
            prompts=[
                _prompt_from_definition(definition)
                for definition in _mcp_surface.list_prompts()
            ]
        )

    async def get_prompt(
        ctx: ServerRequestContext, params: types.GetPromptRequestParams
    ) -> types.GetPromptResult:
        try:
            wire = _mcp_surface.get_prompt(params.name, params.arguments or {})
        except _mcp_surface.UnknownPrompt as exc:
            raise MCPError(types.INVALID_PARAMS, str(exc)) from None
        message = wire["messages"][0]
        return types.GetPromptResult(
            description=wire["description"],
            messages=[
                types.PromptMessage(
                    role="user",
                    content=types.TextContent(
                        type="text", text=message["content"]["text"]
                    ),
                )
            ],
        )

    return {"on_list_prompts": list_prompts, "on_get_prompt": get_prompt}


def build_server(mode: str, host: str, port: int) -> Server:
    """Build the MCP server: tool, resource, template and prompt handlers.

    Extracted from :func:`main` so the wiring is reachable without the CLI:
    an in-process client session can drive it through the real protocol.
    ``mode``/``host``/``port`` are forwarded to :func:`_send`.
    """

    handlers: _Handlers = {
        **_register_tools(mode, host, port),
        **_register_resources(mode, host, port),
        **_register_templates(),
        **_register_prompts(),
    }
    return Server(
        "autodesk-fusion-mcp", version=reporting.package_version(), **handlers
    )


@click.command()
# Keep the "unknown" fallback when distribution metadata is missing.
@click.version_option(version=reporting.package_version())
@click.option(
    "--mode",
    type=click.Choice(["socket", "mock"]),
    default="socket",
    help=(
        "'socket' connects over the deprecated TCP socket (removed in 0.24.0), "
        "'mock' returns test data"
    ),
)
@click.option(
    "--host",
    type=str,
    default=default_host,
    help=(
        "Deprecated TCP-socket host for --mode socket (env: FUSION_MCP_HOST). "
        "Use the Windows LAN IP when the MCP server runs on a different machine."
    ),
)
@click.option(
    "--port",
    type=int,
    default=default_port,
    help=("Deprecated TCP-socket port for --mode socket (env: FUSION_MCP_PORT)"),
)
@click.option(
    "--install-addon",
    is_flag=True,
    help="Copy the add-in into Fusion's AddIns folder, then exit.",
)
@click.option(
    "--addin-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Override the AddIns directory.",
)
@click.option(
    "--init-token",
    is_flag=True,
    help=(
        "Create the add-in shared token (mode 0600) and exit. Required for any bind "
        "other than loopback; the add-in and this package's socket client read the "
        "same file, and HTTP clients send it as Authorization: Bearer <token>."
    ),
)
@click.option(
    "--force",
    is_flag=True,
    help="With --init-token: replace an existing token file.",
)
@click.pass_context
def main(
    ctx: click.Context,
    install_addon: bool,
    addin_dir: Path | None,
    init_token: bool,
    force: bool,
    mode: str,
    host: str,
    port: int,
) -> int:
    """Autodesk Fusion MCP Server — connects MCP clients to Fusion."""
    # Refused rather than ignored: a server that starts after discarding the path looks
    # like an install that happened somewhere else.
    if addin_dir is not None and not install_addon:
        raise click.UsageError(
            "--addin-dir is only used by --install-addon: drop it to start the server, "
            "or pass --install-addon to copy the add-in into that folder"
        )
    if force and not init_token:
        raise click.UsageError(
            "--force is only used by --init-token: drop it to start the server, or "
            "pass --init-token to replace the token file"
        )
    # `ctx.exit`, not `return`: a standalone command's return value is not its exit
    # status, and each answer below is the exit status the shell reads.  The token
    # writer's own status is 0 written, 1 refused - so `--force` is the only way to
    # rotate a secret by accident, and it is spelled out.
    if install_addon:
        ctx.exit(addon_install.install_addon(addin_dir=addin_dir))
    if init_token:
        status, message = _token.write_token(force=force)
        click.echo(message)
        ctx.exit(status)
    if mode == "socket":
        # stderr only: stdout is the MCP stdio channel and must stay protocol-only.
        click.echo(socket_deprecation_warning(), err=True)
    app = build_server(mode, host, port)

    # ── run ──────────────────────────────────────────────────────────

    from mcp.server.stdio import stdio_server

    async def arun():
        async with stdio_server() as streams:
            await app.run(streams[0], streams[1], app.create_initialization_options())

    anyio.run(arun)
    return 0
