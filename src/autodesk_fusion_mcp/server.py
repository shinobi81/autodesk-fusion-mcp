"""
Autodesk Fusion MCP Server — CLI and stdio transports.

The Fusion add-in serves MCP itself on its embedded Streamable HTTP endpoint
(``http://127.0.0.1:9877/mcp``).  The package CLI serves MCP over stdio in two
modes: ``--mode mock``, the opt-in development fixture without Fusion running,
and ``--mode proxy``, the lazy bridge that dials the add-in's endpoint only when
a tool or resource is actually read.  ``--install-addon`` / ``--init-token``
remain one-shot commands.
"""

import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TypedDict

import anyio
import click
import mcp.types as types
from mcp.server import Server, ServerRequestContext
from mcp.shared.exceptions import MCPError

from . import (
    _dispatch,
    _mcp_surface,
    _schema_gate,
    _token,
    addon_install,
    proxy,
    reporting,
    startup,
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


def _deliver(mode: str, command_type: str, params: dict) -> dict:
    """Hand a validated call to mock mode, and to nothing else.

    Split out of :func:`_send` so the journal wraps a routed call in exactly one
    place: what this answers is what ``_send`` records.
    """
    if mode != "mock":
        raise ValueError(
            f"Unsupported mode {mode!r}: only mock mode uses the in-process dispatch"
        )
    return mock_command(command_type, params)


def _error_envelope(exc: BaseException) -> dict:
    """The failure record mock mode's journal stores for a delivery that raised."""
    if isinstance(exc, FusionError):
        return _dispatch.failure_envelope(
            exc.error_kind, str(exc), exc.hints, exc.traceback
        )
    return _dispatch.failure_envelope("INTERNAL_ERROR", str(exc))


def _send(mode: str, command_type: str, params: dict | None = None) -> dict:
    """Route a command through mock mode via the shared dispatch, journalling it.

    The filter, schema gate, ``report_issue`` interception, journal and envelopes are
    the add-in's canonical ``dispatch.py``; this adapter supplies mock mode's
    delivery and converts the outcome to mock mode's return-or-raise convention.
    """
    outcome = _dispatch.dispatch_call(
        command_type,
        params,
        deliver=lambda command, values: _deliver(mode, command, values),
        schema_refusal=_schema_refusal,
        reporting_module=reporting,
        report_mode=mode,
        error_builder=_error_envelope,
    )
    if outcome.exception is not None:
        raise outcome.exception
    if outcome.error is not None:
        return _dispatch.failure_envelope(
            str(outcome.error.get("error_kind") or "UNKNOWN"),
            str(outcome.error.get("error_message") or ""),
            list(outcome.error.get("hints") or []),
            str(outcome.error.get("traceback") or ""),
        )
    assert outcome.result is not None
    return outcome.result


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
# :func:`build_server` is four calls.  ``mode`` belongs to the two families that
# execute a command; templates and prompts are static.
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


async def _relay_call(
    transport: proxy.ProxyTransport, name: str, arguments: dict
) -> types.CallToolResult:
    """Relay one call off the event loop and convert the wire result for the SDK."""
    wire = await anyio.to_thread.run_sync(transport.call_tool, name, arguments)
    return types.CallToolResult(
        content=_wire_blocks(wire["content"]),
        is_error=bool(wire.get("isError")),
    )


async def _relay_resource(
    transport: proxy.ProxyTransport, uri: str
) -> types.ReadResourceResult:
    """Relay one resource read off the event loop; unknown URIs refused locally."""
    if not proxy.knows_resource(uri):
        raise MCPError(types.INVALID_PARAMS, f"Unknown resource: {uri}")
    wire = await anyio.to_thread.run_sync(transport.read_resource, uri)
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


def _register_tools(
    mode: str, transport: proxy.ProxyTransport | None = None
) -> _ToolHandlers:
    """Advertise the tool list, and route each call to mock or the proxy."""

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
            if transport is not None:
                return await _relay_call(transport, name, params.arguments or {})
            result = _send(mode, name, params.arguments or {})
        except FusionError as exc:
            # Structured failure surfaced by a routed call.
            return _fusion_error_result(name, exc)
        except Exception as exc:
            content: list[types.ContentBlock] = [
                types.TextContent(
                    type="text",
                    text=f"Error ({name}): {exc}\n\nUnexpected error in {mode} mode.",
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


def _register_resources(
    mode: str, transport: proxy.ProxyTransport | None = None
) -> _ResourceHandlers:
    """The three fixed URIs, read through mock, the proxy, or degraded to an error."""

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
        """``(result, None)`` from the route, or ``(None, error)`` after dropping it.

        One boundary for five reads instead of five copies of it: a resource must
        degrade to an error document rather than raise into the protocol.  The
        failure is returned beside the payload, not as a key inside it: a successful
        result that happens to carry an "error" field would otherwise read as a
        failed read.
        """
        try:
            return _send(mode, command, params), None
        except Exception as exc:
            return None, str(exc)

    async def read_resource(
        ctx: ServerRequestContext, params: types.ReadResourceRequestParams
    ) -> types.ReadResourceResult:
        if transport is not None:
            return await _relay_resource(transport, params.uri)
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


def build_server(mode: str) -> Server:
    """Build the MCP server: tool, resource, template and prompt handlers.

    Extracted from :func:`main` so the wiring is reachable without the CLI:
    an in-process client session can drive it through the real protocol.
    ``mode`` selects the transport: ``mock`` routes calls through :func:`_send`,
    ``proxy`` relays calls and resource reads through the add-in's HTTP endpoint.
    """

    transport = proxy.ProxyTransport() if mode == "proxy" else None
    handlers: _Handlers = {
        **_register_tools(mode, transport),
        **_register_resources(mode, transport),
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
    type=str,
    default=None,
    metavar="[mock|proxy]",
    help=(
        "'mock' runs the opt-in stdio fixture without Fusion; 'proxy' serves MCP "
        "over stdio and dials the add-in's HTTP endpoint only when a tool is called "
        "or a resource is read"
    ),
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
        "Create the add-in shared token (mode 0600) and exit. Required for any HTTP "
        "bind other than loopback; the add-in and HTTP clients read the same file, "
        "and clients send it as Authorization: Bearer <token>."
    ),
)
@click.option(
    "--force",
    is_flag=True,
    help="With --init-token: replace an existing token file.",
)
@click.option(
    "--fusion-status",
    is_flag=True,
    help=(
        "Report whether Fusion and the add-in are ready, without starting or "
        "changing anything; print one of ready, fusion_down, "
        "fusion_up_addin_down, starting_or_unknown, other_endpoint, "
        "remote_or_unsupported."
    ),
)
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    help="With --fusion-status or --ensure-running: print one JSON object.",
)
@click.option(
    "--ensure-running",
    is_flag=True,
    help=(
        "After the human agrees: enable Run on Startup, start Fusion and the add-in "
        "if needed, and exit 0 only when the endpoint answers and persistence is "
        "confirmed."
    ),
)
@click.option(
    "--allow-restart-fusion",
    is_flag=True,
    help=(
        "With --ensure-running: allow a graceful close and relaunch of a running "
        "Fusion when the add-in cannot be started in place; aborts on a save prompt."
    ),
)
@click.pass_context
def main(
    ctx: click.Context,
    install_addon: bool,
    addin_dir: Path | None,
    init_token: bool,
    force: bool,
    fusion_status: bool,
    json_output: bool,
    ensure_running: bool,
    allow_restart_fusion: bool,
    mode: str | None,
) -> int:
    """Autodesk Fusion MCP Server — install its add-in and serve MCP over stdio."""
    # Refused rather than ignored: a command that exits after discarding the path looks
    # like an install that happened somewhere else.
    if addin_dir is not None and not install_addon:
        raise click.UsageError(
            "--addin-dir is only used by --install-addon: drop it, or pass "
            "--install-addon to copy the add-in into that folder"
        )
    if force and not init_token:
        raise click.UsageError(
            "--force is only used by --init-token: drop it, or pass --init-token to "
            "replace the token file"
        )
    if json_output and not (fusion_status or ensure_running):
        raise click.UsageError(
            "--json is only used by --fusion-status or --ensure-running: drop it, "
            "or pass one of those flags"
        )
    if allow_restart_fusion and not ensure_running:
        raise click.UsageError(
            "--allow-restart-fusion is only used by --ensure-running: drop it, or "
            "pass --ensure-running"
        )
    if fusion_status and ensure_running:
        raise click.UsageError(
            "--fusion-status and --ensure-running are separate commands: pass only "
            "one of them"
        )
    if (fusion_status or ensure_running) and (install_addon or init_token):
        raise click.UsageError(
            "--fusion-status and --ensure-running are separate commands from "
            "--install-addon and --init-token: pass only one action"
        )
    # `ctx.exit`, not `return`: a standalone command's return value is not its exit
    # status, and each answer below is the exit status the shell reads.  The token
    # writer's own status is 0 written, 1 refused - so `--force` is the only way to
    # rotate a secret by accident, and it is spelled out.
    if fusion_status:
        report = startup.check_status()
        click.echo(report.to_json() if json_output else report.render())
        ctx.exit(0)
    if ensure_running:
        outcome = startup.ensure_running(allow_restart_fusion=allow_restart_fusion)
        click.echo(outcome.to_json() if json_output else outcome.render())
        ctx.exit(0 if outcome.ok else 1)
    if install_addon:
        ctx.exit(addon_install.install_addon(addin_dir=addin_dir))
    if init_token:
        status, message = _token.write_token(force=force)
        click.echo(message)
        ctx.exit(status)
    if mode == "socket":
        raise click.UsageError(
            "--mode socket was removed in 0.24.0: the Fusion add-in serves MCP over "
            f"Streamable HTTP at {format_endpoint()}. Use '--mode proxy' for the "
            "lazy stdio bridge, '--mode mock' for the development fixture, or "
            "--install-addon / --init-token."
        )
    if mode is None:
        raise click.UsageError(
            "No --mode given: point MCP clients at the add-in's Streamable HTTP "
            f"endpoint {format_endpoint()}, or run the lazy stdio proxy with "
            "--mode proxy. Use --install-addon, --init-token, or --mode mock."
        )
    if mode not in ("mock", "proxy"):
        raise click.UsageError(
            f"Unknown --mode {mode!r}: only 'mock' and 'proxy' are available. The "
            f"add-in serves MCP over Streamable HTTP at {format_endpoint()}."
        )
    app = build_server(mode)

    # ── run ──────────────────────────────────────────────────────────

    from mcp.server.stdio import stdio_server

    async def arun():
        async with stdio_server() as streams:
            await app.run(streams[0], streams[1], app.create_initialization_options())

    anyio.run(arun)
    return 0
