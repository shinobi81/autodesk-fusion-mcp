"""
AutodeskFusionMCP Add-in (v2)

Registers a CustomEvent so all Fusion API calls run on the main thread.
A TCP socket server (daemon thread) accepts JSON commands and dispatches
them through an EventBridge.  A stdlib-only Streamable HTTP MCP endpoint
serves MCP clients on 127.0.0.1:9877/mcp (FUSION_MCP_HTTP_HOST /
FUSION_MCP_HTTP_PORT override).

Host/port override via env vars FUSION_MCP_HOST and FUSION_MCP_PORT.
Set FUSION_MCP_HOST=0.0.0.0 to expose the add-in on all interfaces for
cross-machine setups (MCP server on a different host).  Any host other than
loopback requires a token: the TCP socket refuses to start without one, and
every connection must present it before a command is dispatched (#253).  The
Streamable HTTP endpoint uses the same token: when one exists every request
must present `Authorization: Bearer <token>` (loopback included), a
non-loopback FUSION_MCP_HTTP_HOST without one disables only that listener,
and loopback with no token needs nothing (#303).  Create the token with
`autodesk-fusion-mcp --init-token`; the file is
`~/.autodesk-fusion-mcp-token` unless FUSION_MCP_TOKEN_FILE says otherwise.
"""

import os
import traceback

# Globals — prevent GC of handler / server references
_app = None
_ui = None
_bridge = None
_server = None
_http_server = None
_handler = None
_log = None


def _message_box(text: str) -> None:
    """Show *text* in Fusion's UI when the interface exposes a message box."""
    box = getattr(_ui, "messageBox", None)
    if callable(box):
        box(text)


def run(context) -> None:
    global _app, _ui, _bridge, _server, _http_server, _handler, _log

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
        from .server.socket_server import AutodeskFusionMCPServer

        configure()
        _app = fusion_api.core.Application.get()
        _ui = _app.userInterface

        _log = get_logger("main")

        host = os.environ.get("FUSION_MCP_HOST", "127.0.0.1")
        # Tolerant on purpose, and the same contract as the server's
        # connection.default_port: a typo must not stop the add-in from starting
        # while the server quietly falls back to the same 9876.  The two halves
        # cannot share code - different interpreter, different install - so they
        # agree by test (tests/test_addon_sources.py reads both spellings).
        try:
            port = int(os.environ.get("FUSION_MCP_PORT", "9876"))
        except ValueError:
            # Logged, not silent: a typo leaves the add-in on 9876 while the
            # server falls back to the same port, and the log is where anyone
            # looks first when the two halves disagree about where to listen.
            _log.warning(
                "Invalid FUSION_MCP_PORT %r - falling back to 9876",
                os.environ.get("FUSION_MCP_PORT"),
            )
            port = 9876

        # Read once, here: both listeners share this token decision and no token file
        # is read twice.  ``bind_policy`` judges the TCP host before a socket exists, so
        # a refused TCP start holds no port and builds no server; an HTTP refusal later
        # leaves the already-started TCP listener running by design.  A loopback bind
        # with no token configured answers (None, None), which is every existing
        # single-machine install, unchanged.
        configured_token = _token.read_token()
        socket_token, refusal = _token.bind_policy(host, configured_token)
        if refusal is not None:
            _log.error("%s", refusal)
            for hint in refusal.hints:
                _log.error("  %s", hint)
            _message_box(
                "AutodeskFusionMCP failed to start:\n\n"
                + "\n".join((str(refusal), *refusal.hints))
            )
            return

        _handler = CommandHandler()
        _bridge = EventBridge(_app, _handler)
        _server = AutodeskFusionMCPServer(
            _bridge, host=host, port=port, token=socket_token
        )
        _server.start()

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
        http_token, http_refusal = _token.bind_policy(
            http_host, configured_token, http=True
        )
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
                    _log.warning(
                        "Streamable HTTP MCP endpoint disabled; TCP socket continues "
                        "on %s:%s",
                        host,
                        port,
                    )
            except Exception:
                _http_server = None
                _log.error(
                    "Streamable HTTP MCP endpoint failed to start:\n%s",
                    traceback.format_exc(),
                )

        _log.info(
            "AutodeskFusionMCP loaded - server on %s:%s  (log: %s)",
            host,
            port,
            LOG_PATH,
        )
        if _http_server is not None:
            display_host = f"[{http_host}]" if ":" in http_host else http_host
            _log.info(
                "Streamable HTTP MCP endpoint on http://%s:%s/mcp",
                display_host,
                _http_server.port,
            )
        if socket_token is not None:
            _log.info("Socket token required on every connection")
        else:
            _log.info("Loopback bind - no socket token required")

    except Exception:
        msg = traceback.format_exc()
        _message_box(f"AutodeskFusionMCP failed to start:\n{msg}")
        print(f"AutodeskFusionMCP startup error:\n{msg}")


def stop(context) -> None:
    global _app, _ui, _bridge, _server, _http_server, _handler, _log

    try:
        if _http_server:
            _http_server.stop()
        if _server:
            _server.stop()
        if _bridge:
            _bridge.stop()
    except Exception:
        traceback.print_exc()

    if _log:
        _log.info("AutodeskFusionMCP stopped")

    _server = None
    _http_server = None
    _bridge = None
    _handler = None
