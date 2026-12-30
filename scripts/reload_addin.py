#!/usr/bin/env python3
"""Reload the add-in's handler modules, then prove the running class is those files.

The add-in loads ``command_handler`` from the checkout and keeps it in memory, so a
``git pull`` changes what is on disk and nothing about what Fusion executes.  Worse,
``inspect.getsource`` reads *from disk*: asking the running handler to describe itself
answers with the new file even when the loaded class is old, which is how a live check
can pass for days after a merge that was never loaded.

So the check is not "do the files look right" but "does the running class have exactly
the methods the files declare".  Those methods need not sit on one class in one file: a
base plus a mixin per domain is the layout the check is built for, so it reads one
module at a time (``COMMAND_MODULES``) and one class at a time, up ``cls.__mro__``.  A
merge that adds or removes a method is caught.

The loaded file's path is asked for and printed **before** anything that changes state
is sent: ``reload_handler`` re-executes whichever tree the running add-in loaded, not
the one the reader is standing in, so a copy in the AddIns folder masquerading as the
checkout is refused - nothing reloaded, exit 1, both trees named - rather than narrated
afterwards.  ``--check`` changes nothing and stops on the same mismatch.

    uv run python scripts/reload_addin.py            # reload, then verify
    uv run python scripts/reload_addin.py --check    # verify only, change nothing

The script speaks to the add-in's embedded Streamable HTTP endpoint
(``FUSION_MCP_HTTP_HOST`` / ``FUSION_MCP_HTTP_PORT``, default
``http://127.0.0.1:9877/mcp``).  ``reload_handler`` is an internal main-thread command
rather than an MCP tool, so the reload is sent as one ``execute_code`` call that
locates the running add-in's bridge and invokes ``reload_handler`` on Fusion's main
thread.

``reload_handler`` re-executes ``RELOAD_ORDER``: the sibling modules a handler module
imports at module scope, the canonical MCP surface and dispatch modules (``tools``,
``schema_gate``, ``mcp_surface``, the ``reporting*`` modules, ``dispatch``), then
``COMMAND_MODULES``, that list being base first and ``command_handler`` last.  It
does **not** reload ``event_bridge``,
``http_server`` or ``token`` (nor the entry module ``AutodeskFusionMCP.py``): a
change in any of them still needs the add-in stopped and restarted.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

from autodesk_fusion_mcp.errors import FusionError
from autodesk_fusion_mcp.http_client import HttpConnection

SERVER = Path(__file__).resolve().parent.parent / "addon" / "server"
HANDLER = SERVER / "command_handler.py"

#: The modules under ``addon/server/`` that declare command methods, in reload order:
#: anything the next module inherits from first, ``command_handler`` last, because a
#: module re-executed after its importer leaves the importer holding the old class.
#: The add-in keeps its own copy - it cannot import this file - and
#: ``tests/test_reload_addin.py`` fails if the two disagree.
COMMAND_MODULES: tuple[str, ...] = (
    "handler_base",
    "handler_assembly",
    "handler_sketch",
    "handler_features",
    "handler_surface",
    "handler_primitives",
    "handler_scene",
    "handler_export",
    "handler_cam",
    "command_handler",
)

#: Every module ``reload_handler`` re-executes, in order.  The printed success line is
#: this tuple, so a module added to the reload is named in one place.
RELOAD_ORDER: tuple[str, ...] = (
    "hints",
    "rules",
    "hole_geometry",
    "parameter_units",
    "mutation_commands",
    # ``handler_cam`` imports this at module scope, so a reload has to re-execute it
    # too - otherwise an edit to the tool JSON keeps serving the loaded copy.
    "cam_tool",
    # The canonical MCP surface and dispatch: tools/schema_gate/mcp_surface and the
    # reporting* modules are read by the embedded HTTP endpoint; the package's mock
    # mode also reads tools/schema_gate, dispatch and the mcp_surface/reporting* shims.
    # ``reporting`` is a facade over focused modules, reloaded in dependency order so
    # the facade re-binds the fresh pieces. The embedded HTTP server module itself is
    # not reloaded - it needs an add-in restart.
    "tools",
    "schema_gate",
    "mcp_surface",
    "reporting_journal",
    "reporting_scrub",
    "reporting_draft",
    "reporting_filing",
    "reporting_surface",
    "reporting",
    "dispatch",
    *COMMAND_MODULES,
)

#: Sent as one ``execute_code`` call: find the running add-in bridge in ``sys.modules``
#: and ask it to reload on Fusion's main thread.  The reply is JSON so the HTTP text
#: rendering carries a machine-readable result.
RELOAD_CODE = """import json, sys
bridge = None
for module in list(sys.modules.values()):
    candidate = getattr(module, "_bridge", None)
    if candidate is not None and hasattr(candidate, "reload_handler"):
        bridge = candidate
        break
if bridge is None:
    raise RuntimeError("no add-in bridge with reload_handler is loaded")
bridge.reload_handler()
json.dumps({"reloaded": True})
"""


def _execute_json(connection: HttpConnection, code: str) -> dict:
    """Run *code* over HTTP and decode the JSON string it returns."""
    fields = connection.call_tool_fields("execute_code", {"code": code})
    if not fields.get("executed"):
        raise SystemExit(f"the add-in did not execute the script: {fields}")
    raw = fields.get("result")
    if isinstance(raw, dict):
        return raw
    try:
        result = json.loads(raw) if isinstance(raw, str) else None
    except json.JSONDecodeError:
        result = None
    if not isinstance(result, dict):
        raise SystemExit(f"the add-in returned an unreadable result: {raw!r}")
    return result


def _is_command_class(name: str) -> bool:
    """Whether a class called *name* declares methods the running class answers.

    "Ends with ``Commands``" alone is not enough: a base class is not named that way,
    and its methods are on ``CommandHandler`` too, so they would read as drift.
    """
    return "Handler" in name or name.endswith("Commands")


def declared_methods(sources: dict[str, str]) -> set[str]:
    """The command methods *sources* declare, dunders excluded.

    *sources* maps a filename under ``addon/server/`` to its text.  Every module in
    ``COMMAND_MODULES`` has to be in it, and has to declare a command class: a check
    that quietly read five of six modules, or found no class in one of them, would pass
    for ever without comparing the commands it exists to compare.
    """
    required = {f"{stem}.py" for stem in COMMAND_MODULES}
    absent = sorted(required - set(sources))
    if absent:
        raise SystemExit(
            f"{', '.join(absent)} named in COMMAND_MODULES but never read; "
            "this check would be vacuous"
        )

    declared: set[str] = set()
    for filename, source in sources.items():
        classes = [
            node
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.ClassDef) and _is_command_class(node.name)
        ]
        if not classes and filename in required:
            raise SystemExit(
                f"{filename} declares no command class; this check would be vacuous"
            )
        declared.update(
            item.name
            for node in classes
            for item in node.body
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
            and not item.name.startswith("__")
        )
    return declared


def compare(declared: set[str], loaded: set[str]) -> tuple[set[str], set[str]]:
    """``(missing, extra)`` - what the files have that the running class does not.

    ``missing`` is the dangerous direction: a file is newer and Fusion is executing the
    old class.  ``extra`` means the add-in is running code that is no longer on disk,
    which is the same problem seen from the other side.
    """
    return declared - loaded, loaded - declared


def loaded_class(connection: HttpConnection) -> dict:
    """Ask the add-in which file it loaded and which methods its class has."""
    # ``cls.__mro__`` with ``vars``, not ``dir(cls)`` alone: a method inherited from a
    # base or a mixin has to count, and taking ``vars`` per class is what keeps the
    # class's attribute tables (_VIEW_DIRS, _MUTATION_COMMANDS, ...) out - ``dir()``
    # lists those, and the first version reported them as "extra".
    code = (
        "import json, sys\n"
        "mods = [m for n, m in sys.modules.items()\n"
        '        if n.endswith("command_handler") and getattr(m, "__file__", None)]\n'
        "if not mods:\n"
        '    raise RuntimeError("no command_handler module is loaded")\n'
        "cls = mods[0].CommandHandler\n"
        "json.dumps({\n"
        '    "file": mods[0].__file__,\n'
        '    "methods": sorted(\n'
        "        {\n"
        "            name\n"
        "            for klass in cls.__mro__\n"
        "            for name in vars(klass)\n"
        '            if callable(getattr(cls, name)) and not name.startswith("__")\n'
        "        }\n"
        "    ),\n"
        "})\n"
    )
    return _execute_json(connection, code)


def is_this_checkout(path: str | None) -> bool:
    """Whether the file the add-in reports loading is this checkout's handler.

    Only ``command_handler`` has a path of its own: the domain modules are reached
    through it, so a different ``command_handler.py`` is a different tree, and one the
    reload must not touch.  An empty *path* - a module that cannot say where it came
    from - is not this checkout either: it cannot be identified, so it is refused.
    """
    if not path:
        return False
    return Path(path).resolve() == HANDLER.resolve()


def main(argv: list[str] | None = None) -> int:
    # A literal, not the module docstring's first line: under ``python -OO``
    # ``__doc__`` is ``None``, and ``(None or "").splitlines()[0]`` raises IndexError
    # before the script reaches the add-in.  ``main`` needs no help text from it.
    parser = argparse.ArgumentParser(description="Reload the add-in and verify it.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify only: do not reload the handler modules",
    )
    parser.add_argument(
        "--host",
        default=None,
        help="HTTP endpoint host (env FUSION_MCP_HTTP_HOST; default 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="HTTP endpoint port (env FUSION_MCP_HTTP_PORT; default 9877)",
    )
    args = parser.parse_args(argv)

    connection = HttpConnection(
        **{
            key: value
            for key, value in (("host", args.host), ("port", args.port))
            if value is not None
        }
    )
    try:
        connected = connection.connect()
    except FusionError as refused:
        # A bearer-token refusal (#303) arrives here rather than as "not connected":
        # the endpoint answered, so name the kind and hints instead of Fusion.
        print(f"{refused.error_kind}: {refused}", file=sys.stderr)
        for hint in refused.hints:
            print(f"  {hint}", file=sys.stderr)
        return 1
    if not connected:
        print(
            f"not connected: is the AutodeskFusionMCP add-in answering at "
            f"{connection.endpoint}?",
            file=sys.stderr,
        )
        return 1

    try:
        # Asked first, and the answer decides whether anything else is sent: a reload
        # re-executes the modules of whichever tree the add-in loaded, so a bare run
        # from another checkout used to rewrite that tree and report it on the way out.
        loaded = loaded_class(connection)
        print(f"add-in loaded: {loaded['file'] or '(a file it cannot name)'}")
        if not is_this_checkout(loaded["file"]):
            print(
                f"not this checkout: {SERVER} - the running add-in loaded "
                f"{loaded['file'] or 'a file it cannot name'}; reloading it would "
                "re-execute that tree's modules. Nothing was reloaded. Start the "
                "add-in from this checkout, or run this script from the tree it "
                "loaded.",
                file=sys.stderr,
            )
            return 1

        if not args.check:
            reply = _execute_json(connection, RELOAD_CODE)
            if not reply.get("reloaded"):
                print(f"reload refused: {reply}", file=sys.stderr)
                return 1
            print(f"reloaded: {', '.join(RELOAD_ORDER)}")
            print(
                "  not reloaded: event_bridge, http_server, token "
                "(restart the add-in for those, and for a new token)"
            )
            # Read again: the comparison is against the class the reload produced, not
            # the one it replaced, which is the whole point of reloading first.
            loaded = loaded_class(connection)
    except (FusionError, ConnectionError) as exc:
        # A fused add-in raises rather than replying: a TIMEOUT or UNKNOWN_COMMAND
        # arrives as FusionError, and a dropped HTTP request as ConnectionError. Both
        # are "could not check", not a traceback for the reader.
        print(f"the add-in did not answer: {exc}", file=sys.stderr)
        return 1
    finally:
        connection.disconnect()

    sources: dict[str, str] = {}
    for stem in COMMAND_MODULES:
        path = SERVER / f"{stem}.py"
        # A module named but missing is left out of the mapping rather than raised on
        # here: ``declared_methods`` names every one of them in a single line, instead
        # of the reader meeting a FileNotFoundError traceback half-way through.
        if path.is_file():
            sources[path.name] = path.read_text(encoding="utf-8")
    declared = declared_methods(sources)
    missing, extra = compare(declared, set(loaded["methods"]))

    print(f"comparing with: {', '.join(sources)} in {SERVER}")
    if missing:
        print(f"MISSING from the running class: {', '.join(sorted(missing))}")
    if extra:
        print(f"EXTRA in the running class:     {', '.join(sorted(extra))}")
    if missing or extra:
        print(
            "\nThe running class is not these files. Reload with "
            "`uv run python scripts/reload_addin.py`, or restart the add-in if the "
            "change is in event_bridge.py, http_server.py or token.py.",
            file=sys.stderr,
        )
        return 1

    print(f"ok: {len(declared)} method names match; bodies are not compared")
    print("    (edit a method body and this still says ok until you reload)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
