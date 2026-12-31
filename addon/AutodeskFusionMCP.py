"""
AutodeskFusionMCP Add-in (v2)

Registers a CustomEvent so all Fusion API calls run on the main thread.
A stdlib-only Streamable HTTP MCP endpoint serves MCP clients on
127.0.0.1:9877/mcp (FUSION_MCP_HTTP_HOST / FUSION_MCP_HTTP_PORT override),
dispatching JSON commands through an EventBridge.

Set FUSION_MCP_HTTP_HOST=0.0.0.0 to expose the add-in on all interfaces for
cross-machine setups (MCP client on a different host).  Any host other than
loopback requires a token: a non-loopback FUSION_MCP_HTTP_HOST without one
disables that listener, and when a token exists every request must present
`Authorization: Bearer <token>` (loopback included).  Loopback with no token
needs nothing (#253, #303).  Create the token with
`autodesk-fusion-mcp --init-token`; the file is
`~/.autodesk-fusion-mcp-token` unless FUSION_MCP_TOKEN_FILE says otherwise.
"""

import os
import sys
import traceback

#: Process-wide marker on sys: two registered copies of this add-in (a symlinked
#: dev install plus a direct registration is the measured state) must not start two
#: HTTP servers or two command handlers.  Cleared by the owner in stop().
_OWNER_ATTR = "_autodesk_fusion_mcp_owner"
_OWNER_SENTINEL = object()

# Globals — prevent GC of handler / server references
_app = None
_ui = None
_bridge = None
_http_server = None
_handler = None
_log = None


def _message_box(text: str) -> None:
    """Show *text* in Fusion's UI when the interface exposes a message box."""
    box = getattr(_ui, "messageBox", None)
    if callable(box):
        box(text)


def run(context) -> None:
    global _app, _ui, _bridge, _http_server, _handler, _log

    # Another copy of the add-in already owns this Fusion process: do nothing, so
    # the second registration cannot fail the endpoint bind or double the handler.
    if getattr(sys, _OWNER_ATTR, None) is not None:
        return
    setattr(sys, _OWNER_ATTR, _OWNER_SENTINEL)

    try:
        # Late imports so the add-in folder is on sys.path.  ``fusion_api`` is the
        # add-in's one import site for Autodesk's API, and ``configure()`` wires the log
        # handlers - both moved out of module scope so the add-in can be imported
        # outside Fusion (by the test suite).
        from .server import LOG_PATH, configure, fusion_api, get_logger
        from .server import token as _token
        from .server.command_handler import CommandHandler
        from .server.event_bridge import EventBridge
        from .server.http_server import (
            DEFAULT_HTTP_HOST,
            DEFAULT_HTTP_PORT,
            HTTP_HOST_ENV,
            HTTP_PORT_ENV,
            StreamableHTTPServer,
        )

        configure()
        _app = fusion_api.core.Application.get()
        _ui = _app.userInterface

        _log = get_logger("main")
        _handler = CommandHandler()
        _bridge = EventBridge(_app, _handler)

        # Read the token once, here: one decision serves the endpoint and no token file
        # is read twice.  A loopback bind with no token configured answers (None, None),
        # which is every existing single-machine install, unchanged.
        configured_token = _token.read_token()

        http_host = os.environ.get(HTTP_HOST_ENV, DEFAULT_HTTP_HOST)
        try:
            http_port = int(os.environ.get(HTTP_PORT_ENV, str(DEFAULT_HTTP_PORT)))
        except ValueError:
            _log.warning(
                "Invalid %s %r - falling back to %s",
                HTTP_PORT_ENV,
                os.environ.get(HTTP_PORT_ENV),
                DEFAULT_HTTP_PORT,
            )
            http_port = DEFAULT_HTTP_PORT
        http_token, http_refusal = _token.bind_policy(http_host, configured_token)
        if http_refusal is not None:
            _log.error("Streamable HTTP MCP endpoint disabled: %s", http_refusal)
            for hint in http_refusal.hints:
                _log.error("  %s", hint)
            _message_box(
                "AutodeskFusionMCP Streamable HTTP endpoint disabled:\n\n"
                + "\n".join((str(http_refusal), *http_refusal.hints))
            )
            _http_server = None
        else:
            try:
                _candidate = StreamableHTTPServer(
                    _bridge, host=http_host, port=http_port, token=http_token
                )
                if _candidate.start():
                    _http_server = _candidate
                else:
                    _http_server = None
                    _log.warning("Streamable HTTP MCP endpoint disabled")
            except Exception:
                _http_server = None
                _log.error(
                    "Streamable HTTP MCP endpoint failed to start:\n%s",
                    traceback.format_exc(),
                )

        _log.info("AutodeskFusionMCP loaded  (log: %s)", LOG_PATH)
        if _http_server is not None:
            display_host = f"[{http_host}]" if ":" in http_host else http_host
            _log.info(
                "Streamable HTTP MCP endpoint on http://%s:%s/mcp",
                display_host,
                _http_server.port,
            )
            if http_token is not None:
                _log.info("HTTP bearer token required on every request")
            else:
                _log.info("Loopback bind - no HTTP token required")

    except Exception:
        if getattr(sys, _OWNER_ATTR, None) is _OWNER_SENTINEL:
            delattr(sys, _OWNER_ATTR)
        msg = traceback.format_exc()
        _message_box(f"AutodeskFusionMCP failed to start:\n{msg}")
        print(f"AutodeskFusionMCP startup error:\n{msg}")


def stop(context) -> None:
    global _app, _ui, _bridge, _http_server, _handler, _log

    owned = getattr(sys, _OWNER_ATTR, None) is _OWNER_SENTINEL
    try:
        if _http_server:
            _http_server.stop()
        if _bridge:
            _bridge.stop()
    except Exception:
        traceback.print_exc()

    if _log:
        _log.info("AutodeskFusionMCP stopped")

    _http_server = None
    _bridge = None
    _handler = None
    if owned and getattr(sys, _OWNER_ATTR, None) is _OWNER_SENTINEL:
        delattr(sys, _OWNER_ATTR)
