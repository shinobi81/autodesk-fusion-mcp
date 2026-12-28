#!/usr/bin/env python3
"""Check every ``adsk`` name the add-in uses against the Fusion that is running.

A fake proves the *shape* of a call.  It cannot prove the name exists: the surface
family shipped green tests over ``FlangeFeatures.createInput`` and
``features.bendFeatures``, neither of which any Fusion build has, and a trim test
(since deleted with the helpers it covered) asserted
``PointContainment.InsidePointContainment`` when the member is
``PointInsidePointContainment``.  Each of those was a name this repo invented, and each
was found by reading Fusion rather than by reading the tests.

So ask Fusion.  This sends one ``execute_code`` tool call through the add-in's
embedded Streamable HTTP endpoint (``FUSION_MCP_HTTP_HOST`` / ``FUSION_MCP_HTTP_PORT``,
default ``http://127.0.0.1:9877/mcp``) that walks every ``adsk.<dotted.path>``
reference under ``addon/server`` and reports the ones the live module does not have,
with the file and line each came from.  A missing name is a failure: the add-in would
raise ``AttributeError`` the first time that command ran.

    uv run python scripts/check_fusion_api.py
    uv run python scripts/check_fusion_api.py --host 127.0.0.1 --port 9877

``--check`` is accepted for symmetry with ``reload_addin.py``; there is nothing to
change, so it is the only thing this script ever does.

It proves *names*, not arities or argument types: ``createInput(edge, 1.0)`` against a
signature that takes ``(edges, distance)`` passes here and fails in Fusion.  Those cases
still need the call itself, which is why ``AGENTS.md`` asks for a live call on every
add-in change.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from autodesk_fusion_mcp.errors import FusionError
from autodesk_fusion_mcp.http_client import HttpConnection

SERVER = Path(__file__).resolve().parent.parent / "addon" / "server"

#: The audit, run inside Fusion.  ``Path.read_text`` on the checkout is deliberate: the
#: add-in already runs from that tree (``reload_addin.py`` checks which), so the files
#: it is checking are the files Fusion executes.
AUDIT = """
import json, pathlib, re, sys
import adsk, adsk.core, adsk.fusion, adsk.cam

root = pathlib.Path({server!r})
pattern = re.compile(r"\\badsk\\.((?:[A-Za-z_]\\w*)(?:\\.[A-Za-z_]\\w*)*)")
missing, refs = [], 0
for path in sorted(root.glob("*.py")):
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        for chain in pattern.findall(line):
            refs += 1
            node = adsk
            for part in chain.split("."):
                if not hasattr(node, part):
                    missing.append(f"{{path.name}}:{{lineno}} adsk.{{chain}}")
                    break
                node = getattr(node, part)
json.dumps({{"refs": refs, "missing": sorted(missing), "version": app.version}})
"""


def _audit(host: str | None, port: int | None) -> tuple[int, dict | None]:
    """Send the audit to Fusion and return (exit code, its report)."""
    if host is not None and port is not None:
        connection = HttpConnection(host=host, port=port)
    elif host is not None:
        connection = HttpConnection(host=host)
    elif port is not None:
        connection = HttpConnection(port=port)
    else:
        connection = HttpConnection()
    try:
        connected = connection.connect()
    except FusionError as refused:
        # The endpoint refused the bearer token (#303), which is not "not connected":
        # naming the kind and hints tells the operator which file to look at.
        print(f"{refused.error_kind}: {refused}", file=sys.stderr)
        for hint in refused.hints:
            print(f"  {hint}", file=sys.stderr)
        return 1, None
    if not connected:
        print(
            f"not connected: is the AutodeskFusionMCP add-in answering at "
            f"{connection.endpoint}?",
            file=sys.stderr,
        )
        return 1, None

    try:
        reply = connection.call_tool_fields(
            "execute_code", {"code": AUDIT.format(server=str(SERVER))}
        )
    except (FusionError, ConnectionError) as exc:
        print(f"the audit did not run: {exc}", file=sys.stderr)
        if isinstance(exc, FusionError):
            for hint in exc.hints:
                print(f"  {hint}", file=sys.stderr)
        return 1, None
    finally:
        connection.disconnect()

    if not reply.get("executed"):
        print(f"the audit did not run: {reply}", file=sys.stderr)
        return 1, None

    result = reply.get("result")
    if isinstance(result, str) and result.strip().startswith("{"):
        # ``execute_code`` returns the script's last expression; the audit returns JSON
        # as its value, which the HTTP endpoint renders as text before we parse it.
        try:
            result = json.loads(result)
        except json.JSONDecodeError:
            result = None
    elif not isinstance(result, dict):
        result = None
    return (0 if result else 1), result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check every adsk name the add-in uses against the running Fusion"
    )
    parser.add_argument(
        "--host", help="HTTP endpoint host (default: FUSION_MCP_HTTP_HOST or loopback)"
    )
    parser.add_argument(
        "--port",
        type=int,
        help="HTTP endpoint port (default: FUSION_MCP_HTTP_PORT or 9877)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="accepted for symmetry with reload_addin.py; nothing is ever changed",
    )
    args = parser.parse_args(argv)

    code, report = _audit(args.host, args.port)
    if report is None:
        return code

    print(f"Fusion {report['version']}: {report['refs']} adsk reference(s) checked")
    if report["missing"]:
        print(
            f"{len(report['missing'])} name(s) Fusion does not have:",
            file=sys.stderr,
        )
        for finding in report["missing"]:
            print(f"  {finding}", file=sys.stderr)
        return 1

    print("no invented names: every one exists in this Fusion")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
