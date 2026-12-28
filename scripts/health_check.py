#!/usr/bin/env python3
"""Poll Fusion's main thread and report; never pretend to fix it.

Uses the add-in's embedded Streamable HTTP endpoint (``FUSION_MCP_HTTP_HOST`` /
``FUSION_MCP_HTTP_PORT``, default ``http://127.0.0.1:9877/mcp``); the legacy TCP socket
and ``--mode socket`` are deprecated through 0.23.x and removed in 0.24.0.
``ping`` is answered by the HTTP handler thread before a command is queued, so a
Fusion blocked on a modal dialog still answers ``pong``.  ``health`` is a normal queued
command: its reply proves the *main thread* executed something, and it carries the app
version, the open document and how many commands are waiting behind the poll.

    uv run python scripts/health_check.py                  # one poll
    uv run python scripts/health_check.py --interval 5 -n 12   # watch for a minute
    uv run python scripts/health_check.py --json           # machine-readable lines

Exit codes are the contract, because a supervisor scripts against them:

    0  the main thread answered
    1  it did not answer inside the bound (wedged, or a modal dialog is up front), or it
       answered with a failure (`error_kind` says which)
    2  there is no add-in to ask (nothing listening on the port) - `argparse` also
       exits 2 on a usage error, so read the message, not only the code
    3  the add-in is running but has no `health` command: reload or restart it

In a multi-poll run (`-n` above 1) the exit code is the *first* failure, not the last
poll's: a run that saw a wedge did see it.

What this cannot do, and does not pretend to:

* **Reload or restart Fusion.**  ``scripts/reload_addin.py`` is itself a main-thread
  command, so it cannot run while the thread it would fix is blocked - and a process
  that kills Fusion takes the user's unsaved document with it.
* **Tell a busy thread from a dead one.**  A long CAM run looks exactly like a wedge
  from here.  ``queue_depth`` rising over several polls is the hint that it is working
  through a backlog rather than stuck, which is why every poll prints it.
"""

from __future__ import annotations

import argparse
import json
import sys
import time

from autodesk_fusion_mcp.errors import FusionError
from autodesk_fusion_mcp.http_client import HttpConnection


def poll(connection: HttpConnection, timeout: float) -> tuple[int, dict]:
    """One health call; returns (exit code, what to print)."""
    try:
        reply = connection.health(timeout=timeout)
    except FusionError as exc:
        # A structured refusal from the add-in.  The common one in the field is an
        # add-in loaded before this command existed: a "reload it", not a wedge.
        if exc.error_kind == "UNKNOWN_COMMAND":
            return 3, {
                "answered": False,
                "error_kind": exc.error_kind,
                "error": "the running add-in has no `health`: reload or restart it",
            }
        # A 401 is answered by the HTTP gate, not the main thread.
        answered = exc.error_kind != "UNAUTHORIZED"
        return 1, {
            "answered": answered,
            "ok": False,
            "error_kind": exc.error_kind,
            "error": str(exc),
        }
    except ValueError as exc:
        return 1, {"answered": False, "error_kind": "BAD_REPLY", "error": str(exc)}
    except ConnectionError as exc:
        # The HTTP request timed out before the main thread answered, or the endpoint
        # was unreachable - a wedge, a busy thread, or a lost connection.
        return 1, {"answered": False, "error_kind": "NO_ANSWER", "error": str(exc)}
    if reply.get("ok") is not True:
        # The add-in answered with a *failure* inside its envelope; `send_command`
        # only raises for transport-level errors, so this is the only place that sees
        # it.  The thread did answer, which is why `answered` stays true: a supervisor
        # must be able to tell this from a wedge.
        return 1, {
            "answered": True,
            "ok": False,
            "error_kind": reply.get("error_kind"),
            "error": reply.get("error_message"),
        }
    return 0, {
        "answered": True,
        "ok": True,
        "app_version": reply.get("app_version"),
        "active_document": reply.get("active_document"),
        "queue_depth": reply.get("queue_depth"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Poll Fusion's main thread.")
    parser.add_argument(
        "--host",
        default=None,
        help="HTTP endpoint host (env FUSION_MCP_HTTP_HOST; default 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        default=None,
        type=int,
        help="HTTP endpoint port (env FUSION_MCP_HTTP_PORT; default 9877)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=5.0,
        help="seconds to wait for the main thread to answer (default 5)",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=0.0,
        help="seconds between polls (default: once)",
    )
    parser.add_argument(
        "-n", "--count", type=int, default=1, help="number of polls (default 1)"
    )
    parser.add_argument(
        "--json", action="store_true", help="one JSON object per poll, for a supervisor"
    )
    args = parser.parse_args(argv)
    if args.interval < 0:
        parser.error("--interval must be zero or more seconds")
    if args.count < 1:
        parser.error("--count must be at least 1")

    # The package's own defaults apply only when the key is absent: a `None` reaches
    # `s.connect((None, None))` and swallows the TypeError into "not connected".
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
        # The endpoint answered and refused the request (#253/#303): it is up and the
        # bearer token is wrong or missing, which is a different report from "nothing
        # is listening" and carries the sentence and hints that fix it.
        print(f"{refused.error_kind}: {refused}", file=sys.stderr)
        for hint in refused.hints:
            print(f"  {hint}", file=sys.stderr)
        return 1
    if not connected:
        print(
            f"no add-in answering at {connection.endpoint}",
            file=sys.stderr,
        )
        print("start Fusion and run the AutodeskFusionMCP add-in", file=sys.stderr)
        return 2

    code = 0
    try:
        for index in range(max(1, args.count)):
            if index:
                time.sleep(args.interval)
            poll_code, report = poll(connection, args.timeout)
            code = code or poll_code  # the first failure is the answer to "is it alive"
            if args.json:
                print(json.dumps(report))
            elif report["answered"] and report.get("ok", True):
                print(
                    f"ok  version={report['app_version']}  "
                    f"document={report['active_document']}  "
                    f"queue_depth={report['queue_depth']}"
                )
            elif report["answered"]:
                # The main thread answered and the command failed - not a wedge.
                print(
                    f"FAILED ({report.get('error_kind')}): {report.get('error')}",
                    file=sys.stderr,
                )
            else:
                print(
                    f"NO ANSWER ({report.get('error_kind')}): {report.get('error')}",
                    file=sys.stderr,
                )
            if not report["answered"] and report.get("error_kind") == "NO_ANSWER":
                print(
                    "ping is answered by the HTTP handler thread, so it may still "
                    f"reply; the main thread did not answer within {args.timeout}s.",
                    file=sys.stderr,
                )
    finally:
        connection.disconnect()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
