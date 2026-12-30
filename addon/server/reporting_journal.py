"""The in-memory journal ``report_issue`` drafts from.

A deque of the last ``JOURNAL_LIMIT`` routed calls: arguments and failure envelope,
never a tool's answer, which can be an entire design tree.  It is never written to disk
and it dies with the process (Fusion's or the standalone server's).  The lock guards
only the deque; ``record``'s ``try`` keeps a journal failure from failing the routed
call.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any

# How many calls the journal remembers. Enough to describe "what did you do before
# this failed", short enough that the draft built from it stays a readable issue.
JOURNAL_LIMIT = 20

_journal: deque[dict[str, Any]] = deque(maxlen=JOURNAL_LIMIT)
_journal_lock = threading.Lock()


def record(
    tool: str,
    params: dict[str, Any],
    *,
    result: dict[str, Any] | None = None,
    error_kind: str = "",
    error_message: str = "",
    hints: list[str] | None = None,
    traceback_text: str = "",
) -> None:
    """Journal one routed call: its name, its arguments and, on failure, the envelope.

    The arguments are copied and ``image_base64`` is dropped from them: a rendered view
    is megabytes of the user's design and never belongs in a journal. A success keeps
    nothing from what the tool answered — a ``get_scene_info`` reply is a whole design
    tree — with one exception, ``app_version``: one version string from ``health``,
    which the issue body needs to name the Fusion build.
    """
    # A journal entry is never worth failing a tool call over. This runs on the hot path
    # of every routed call, outside any `try`: a raise here would reach `call_tool`'s
    # generic handler and turn a call that had already succeeded into an error result. A
    # reply whose `hints` is not a list is such a raise (`list(7)`), and so is anything
    # else unforeseen below.
    try:
        stored = {key: value for key, value in params.items() if key != "image_base64"}
        app_version = str(result.get("app_version") or "") if result is not None else ""

        if result is not None:
            # A handler failure arrives as `ok: false` inside a successful reply, never
            # as an exception: its envelope is the only place the add-in's traceback
            # exists.
            ok = result.get("ok") is not False
            if not ok:
                error_kind = str(result.get("error_kind") or "")
                error_message = str(result.get("error_message") or "")
                hints = list(result.get("hints") or [])
                traceback_text = str(result.get("traceback") or "")
        else:
            ok = error_kind == ""

        if ok:
            error_kind, error_message, hints, traceback_text = "", "", [], ""

        entry: dict[str, Any] = {
            "tool": tool,
            "params": stored,
            "ok": ok,
            "error_kind": error_kind,
            "error_message": error_message,
            "hints": list(hints or []),
            "traceback": traceback_text,
            "ts": time.time(),
        }
        if app_version:
            entry["app_version"] = app_version
        with _journal_lock:
            _journal.append(entry)
    except Exception:
        return


def journal() -> list[dict[str, Any]]:
    """The journalled calls, oldest first. A copy: clearing it does not forget them."""
    with _journal_lock:
        return list(_journal)


def reset_journal() -> None:
    """Forget every journalled call."""
    with _journal_lock:
        _journal.clear()
