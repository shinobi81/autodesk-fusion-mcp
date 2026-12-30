"""The ``report_issue`` two-phase surface: draft, confirm, and the state they share.

``handle`` is the request entry point and ``reset_session`` clears the shared state.
Pending drafts and filed fingerprints live here and are guarded by this module's
own lock, not by the HTTP server's, so the state stays coherent for every caller
(embedded HTTP endpoint, mock-mode server, scripts); a confirmation cannot file the
same draft twice, and a failure is not refiled while its URL is remembered (within
``FILED_LIMIT``).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from .reporting_draft import build_draft, package_version, template_url
from .reporting_filing import PostResult, RunResult, _repo, file_issue
from .reporting_journal import journal, reset_journal

# --- the two-phase gate ------------------------------------------------------


# How many drafts may wait for a human, and how many filings a session remembers. A
# draft nobody confirmed is dropped, because the journal can print it again — so that
# is the small map. The filed map is bounded too, only so a long session cannot grow
# without limit: what it loses is its oldest fingerprint, and the cost of that is a
# second issue for a failure last filed this many filings ago.
PENDING_LIMIT: int = 8
FILED_LIMIT: int = 64

_pending: dict[str, dict[str, Any]] = {}
_filed: dict[str, str] = {}
_state_lock = threading.Lock()

_NO_DRAFT_HINT = (
    "Call report_issue without confirmed to print the draft, then pass the draft_id "
    "it returned."
)


def reset_session() -> None:
    """Forget the session: the journal, the drafts awaiting a human, and the filings."""
    with _state_lock:
        reset_journal()
        _pending.clear()
        _filed.clear()


def _trim(store: dict[str, Any], limit: int) -> None:
    """Drop the oldest entries of an insertion-ordered map until it fits ``limit``."""
    while len(store) > limit:
        del store[next(iter(store))]


def _no_draft(error_message: str) -> dict[str, Any]:
    """The one answer this gate refuses with: no live draft behind that confirmation."""
    return {
        "ok": False,
        "error_kind": "INVALID_INPUT",
        "error_message": error_message,
        "hints": [_NO_DRAFT_HINT],
        "traceback": "",
    }


def _print_draft(params: dict[str, Any], *, repo: str) -> dict[str, Any]:
    """Build the draft, keep it for the confirmation, and return it for the human.

    The caller holds ``_state_lock``: the draft is inserted into ``_pending`` and its
    ``already_filed`` is read from ``_filed``, both under the one lock.
    """
    entries = journal()
    version = package_version()
    draft = build_draft(params, entries=entries, version=version, repo=repo)
    fingerprint = draft["fingerprint"]
    draft["already_filed"] = _filed.get(fingerprint) if fingerprint else None
    # The confirmation carries a draft id and nothing else, so the prose the issue is
    # assembled from is kept beside it: the second call has no ``expected`` or
    # ``actual`` of its own to offer the form link.
    _pending[draft["draft_id"]] = {
        **draft,
        "expected": str(params.get("expected") or "").strip(),
        "actual": str(params.get("actual") or "").strip(),
        "version": version,
    }
    _trim(_pending, PENDING_LIMIT)
    return draft


def handle(
    params: dict[str, Any],
    *,
    mode: str = "http",
    run: Callable[[list[str]], RunResult] | None = None,
    post: Callable[[str, dict[str, Any], str], PostResult] | None = None,
    repo: str | None = None,
) -> dict[str, Any]:
    """``report_issue``'s two phases: print the draft, then file the approved one.

    The first call — ``confirmed`` falsy — assembles the draft from the journal and
    files nothing: the gate exists so the human reads the text before it leaves the
    machine. It answers a ``draft_id``, and that id is the only evidence the second
    call accepts that this text was printed at all, so a confirmation carrying a
    missing, unknown or already used id is refused instead of filing.

    A failure this session already filed is not filed twice while its URL is remembered
    (within ``FILED_LIMIT``): the draft carries that issue's URL as ``already_filed``,
    and confirming it answers ``filed: false`` with the same URL. A draft built from no
    recorded failure has no fingerprint, and every such report files — two "the geometry
    came out wrong" reports are two problems.

    ``mode`` changes only the last step. Mock mode answers the filing itself, with
    ``via: "mock"``, so the whole flow is rehearsable without a repository; it never
    reaches ``file_issue`` and never reaches the network.  The whole call holds
    ``_state_lock``, so one confirmation cannot race another over the pending draft,
    and cannot file the same failure twice while its URL is remembered;
    ``http_server``'s own lock only serializes HTTP callers and is not what protects
    this state.  A confirmed non-mock filing can
    therefore hold the lock for up to the two bounded ``gh``/API attempts (~40 s),
    the same worst-case wait the HTTP endpoint already imposed.
    """
    with _state_lock:
        repo = repo or _repo()

        if not params.get("confirmed"):
            return _print_draft(params, repo=repo)

        draft_id = str(params.get("draft_id") or "")
        draft = _pending.pop(draft_id, None)
        if draft is None:
            return _no_draft(
                "no draft is pending for that draft_id"
                if draft_id
                else "confirmed=true needs the draft_id the draft call returned"
            )

        # Read the filed map rather than the draft's own ``already_filed``: the draft
        # was printed earlier in the session, and this is the answer that decides
        # whether to file.
        fingerprint = draft["fingerprint"]
        filed_url = _filed.get(fingerprint) if fingerprint else None
        if filed_url is not None:
            return {
                "ok": True,
                "filed": False,
                "already_filed": filed_url,
                "reason": "this failure was already filed in this session",
                "url": filed_url,
                "via": "none",
            }

        if mode == "mock":
            result: dict[str, Any] = {
                "ok": True,
                "filed": True,
                "url": f"https://github.com/{repo}/issues/1",
                "issue_number": 1,
                "via": "mock",
            }
        else:
            result = file_issue(
                repo,
                title=draft["title"],
                body=draft["body"],
                url=template_url(
                    repo,
                    title=draft["title"],
                    steps=draft["steps"],
                    expected=draft["expected"],
                    actual=draft["actual"],
                    fusion_build=draft["fusion_build"],
                    tool=draft["tool"],
                    version=draft["version"],
                ),
                run=run,
                post=post,
            )

        # An empty URL remembers nothing: a filing this session cannot name is not one
        # the next draft may answer as already filed, so a second attempt is still
        # allowed.
        filed_url = str(result.get("url") or "")
        if result.get("filed") and fingerprint and filed_url:
            _filed[fingerprint] = filed_url
            _trim(_filed, FILED_LIMIT)
        return result
