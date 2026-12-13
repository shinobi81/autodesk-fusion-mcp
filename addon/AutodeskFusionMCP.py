"""
AutodeskFusionMCP Add-in (v2)

Registers a CustomEvent so all Fusion API calls run on the main thread.
A TCP socket server (daemon thread) accepts JSON commands and dispatches
them through an EventBridge.

Host/port override via env vars FUSION_MCP_HOST and FUSION_MCP_PORT.
Set FUSION_MCP_HOST=0.0.0.0 to expose the add-in on all interfaces for
cross-machine setups (MCP server on a different host).  Any host other than
loopback requires a socket token: the add-in refuses to start without one, and
every connection must present it before a command is dispatched (#253).  Create
it with `autodesk-fusion-mcp --init-token`; the file is
`~/.autodesk-fusion-mcp-token` unless FUSION_MCP_TOKEN_FILE says otherwise.
"""

import os
import traceback

# Globals — prevent GC of handler / server references
_app = None
_ui = None
_bridge = None
_server = None
_handler = None
_log = None


def run(context) -> None:
    global _app, _ui, _bridge, _server, _handler, _log

    try:
        # Late imports so the add-in folder is on sys.path.  ``fusion_api`` is the
        # add-in's one import site for Autodesk's API, and ``configure()`` wires the log
        # handlers - both moved out of module scope so the add-in can be imported
        # outside Fusion (by the test suite).
        from .server import LOG_PATH, configure, fusion_api, get_logger
        from .server import token as _token
        from .server.command_handler import CommandHandler
        from .server.event_bridge import EventBridge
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

        # Read once, here.  ``bind_token`` judges the host and the environment before a
        # socket exists, so a misconfigured start holds no port and builds no server -
        # and a loopback bind with no token configured answers (None, None), which is
        # every existing single-machine install, unchanged.
        socket_token, refusal = _token.bind_token(host)
        if refusal is not None:
            _log.error("%s", refusal)
            for hint in refusal.hints:
                _log.error("  %s", hint)
            if _ui:
                _ui.messageBox(f"AutodeskFusionMCP failed to start:\n\n{refusal}")
            return

        _handler = CommandHandler()
        _bridge = EventBridge(_app, _handler)
        _server = AutodeskFusionMCPServer(
            _bridge, host=host, port=port, token=socket_token
        )
        _server.start()

        _log.info(
            "AutodeskFusionMCP loaded - server on %s:%s  (log: %s)",
            host,
            port,
            LOG_PATH,
        )
        if socket_token is not None:
            _log.info("Socket token required on every connection")
        else:
            _log.info("Loopback bind - no socket token required")

    except Exception:
        msg = traceback.format_exc()
        if _ui:
            _ui.messageBox(f"AutodeskFusionMCP failed to start:\n{msg}")
        print(f"AutodeskFusionMCP startup error:\n{msg}")


def stop(context) -> None:
    global _app, _ui, _bridge, _server, _handler, _log

    try:
        if _server:
            _server.stop()
        if _bridge:
            _bridge.stop()
    except Exception:
        traceback.print_exc()

    if _log:
        _log.info("AutodeskFusionMCP stopped")

    _server = None
    _bridge = None
    _handler = None
