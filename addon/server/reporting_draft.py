"""Draft composition: the title, body, steps and form link a human approves.

``build_draft`` turns journalled entries plus the agent's prose into the exact text the
prefilled issue form and the filing call carry.  The body, the title and each returned
step pass through ``scrub`` once, so the agent's prose is covered like the envelope.
The raw failure fingerprint is computed before scrubbing so dedupe does not move when
the redaction table changes.
"""

from __future__ import annotations

import hashlib
import json
import platform
import re
import secrets
import urllib.parse
from pathlib import Path
from typing import Any

from .reporting_scrub import REDACTION_LABELS, scrub

# --- the draft ---------------------------------------------------------------

# How many calls the body lists, and how much of one call's arguments it shows. A step
# reads as the call it was (`draw_rectangle(width=5, height=3)`), because that is what
# the human retypes; `STEP_PARAM_LIMIT` caps the arguments of one step, applied once in
# `_render_params`.
STEPS_LIMIT: int = 10
STEP_PARAM_LIMIT: int = 2000

_TRUNCATED = "… (truncated)"
_FAILED_HERE = "   ← failed here"
_CLAUSE_LIMIT = 72
_SUMMARY_LIMIT = 80
_TRACEBACK_LIMIT = 4000
_MARKER = "<!-- filed from autodesk-fusion-mcp, with the user's approval -->"
_NO_STEPS = "(no tool calls recorded in this session)"
_NO_FAILURE_ENVELOPE = (
    "No failure was recorded: this report describes something the envelope "
    "does not show."
)
# The form's own first component option, which is the half this module files from.
_COMPONENT = "MCP server (Python side)"
TEMPLATE_FIELDS: frozenset[str] = frozenset(
    {
        "fusion-build",
        "component",
        "tool",
        "version",
        "steps",
        "expected",
        "actual",
        "log",
    }
)
# Everything but the log is prefilled on the link: a log is a file the human attaches
# if they choose, and the form says so.
PREFILLED_FIELDS: frozenset[str] = TEMPLATE_FIELDS - {"log"}


#: The Fusion manifest beside ``server/`` is the one version record both halves
#: ship: a wheel keeps it at the package's addon root, a checkout at ``addon/``.
MANIFEST_PATH = Path(__file__).resolve().parent.parent / "AutodeskFusionMCP.manifest"


def package_version() -> str:
    """The add-in/server version from the manifest, read rather than typed."""
    try:
        data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "unknown"
    version = data.get("version") if isinstance(data, dict) else None
    return version if isinstance(version, str) and version.strip() else "unknown"


def _render_params(params: dict[str, Any]) -> str:
    """A call's arguments as call syntax: ``key=<json value>``, comma-joined, capped.

    A rendered view is up to 2 MB of the user's design and never belongs in a draft, so
    the one key ``record`` already drops from the journal is dropped here too: a draft
    is built from the list of entries it is handed, whoever handed it over.
    """
    rendered = ", ".join(
        f"{key}={json.dumps(value, sort_keys=True, default=str)}"
        for key, value in sorted(params.items())
        if key != "image_base64"
    )
    return (
        rendered
        if len(rendered) <= STEP_PARAM_LIMIT
        else rendered[:STEP_PARAM_LIMIT] + _TRUNCATED
    )


def _title(failure: dict[str, Any] | None, summary: str) -> str:
    """What the issue is called: the failure, or the human's own summary.

    The message is cut at its first sentence, and the whole `` — clause`` part is
    dropped when there is nothing to put there: `fillet: REGEN_FAILED — ` reads as a
    broken title, not as a truncated one.
    """
    if failure is None:
        return summary[:_SUMMARY_LIMIT] or "Problem report"
    head = f"{failure.get('tool', '')}: {failure.get('error_kind', '')}"
    clause = re.split(r"[.\n]", str(failure.get("error_message") or ""), maxsplit=1)[
        0
    ].strip()
    return f"{head} — {clause[:_CLAUSE_LIMIT]}" if clause else head


def _traceback_tail(text: str) -> str:
    """The last 4000 characters of a traceback, from a line boundary.

    The last frames are the ones nearest the failure, so the head is what goes first —
    and the body says so, since a traceback that starts on a `File` line otherwise
    reads as a complete one.
    """
    if len(text) <= _TRACEBACK_LIMIT:
        return text
    head, newline, tail = text[-_TRACEBACK_LIMIT:].partition("\n")
    return "(earlier frames dropped)\n" + (tail if newline else head)


def _envelope(failure: dict[str, Any] | None) -> str:
    """The failure as data: the three fields, its hints and its traceback."""
    if failure is None:
        return f"### Envelope\n{_NO_FAILURE_ENVELOPE}"
    fields = ["ok: false", f"error_kind: {failure.get('error_kind', '')}"]
    message = str(failure.get("error_message") or "")
    if message:
        fields.append(f"error_message: {message}")
    lines = ["### Envelope", " · ".join(fields)]
    hints = [str(hint) for hint in failure.get("hints") or []]
    if hints:
        lines.append("hints:")
        lines.extend(f"  - {hint}" for hint in hints)
    traceback_text = str(failure.get("traceback") or "")
    if traceback_text:
        lines.extend(("traceback:", _traceback_tail(traceback_text)))
    return "\n".join(lines)


def _body(
    *,
    failure: dict[str, Any] | None,
    summary: str,
    expected: str,
    actual: str,
    steps: list[str],
    version: str,
    fusion_build: str,
) -> str:
    """The issue body, assembled from the blocks a maintainer reads in order."""
    blocks = [_MARKER]
    if failure is not None:
        tool_line = (
            f"**Tool:** {failure.get('tool', '')} — `{failure.get('error_kind', '')}`"
        )
        message = str(failure.get("error_message") or "")
        blocks.append(f"{tool_line}\n{message}" if message else tool_line)
    prose = [
        f"**{label}:** {value}"
        for label, value in (
            ("Summary", summary),
            ("Expected", expected),
            ("Actual", actual),
        )
        if value
    ]
    if prose:
        blocks.append("\n".join(prose))
    numbered = "\n".join(f"{number}. {step}" for number, step in enumerate(steps, 1))
    blocks.append(f"### Steps to reproduce\n{numbered or _NO_STEPS}")
    blocks.append(_envelope(failure))
    blocks.append(
        f"### Environment\nserver {version} · Python {platform.python_version()}"
        f" · {platform.system()} · Fusion {fusion_build}"
    )
    return "\n\n".join(blocks)


def build_draft(
    params: dict[str, Any],
    *,
    entries: list[dict[str, Any]],
    version: str,
    repo: str,
    home: str | None = None,
    user: str | None = None,
    host: str | None = None,
) -> dict[str, Any]:
    """Assemble the title and body that would be filed, from journalled ``entries``.

    ``params`` is the agent's side of the report: ``summary``, ``expected``, ``actual``
    and ``failure_index``. The last three keyword arguments are the scrubber's own, so a
    test can hand it paths that are not this machine's.

    The whole assembled body, the title and each returned step go through ``scrub`` once
    each — the agent's prose included, since a leak the tests cannot see is the failure
    this feature would be blamed for. ``**Redacted:**`` is appended afterwards, so its
    placeholders are never counted as their own redaction.

    A draft with no failure in ``entries`` carries ``fingerprint: None``: there is no
    failure to deduplicate, so every such report files. ``tool`` and ``fusion_build``
    are returned beside the text they were taken from, because the prefilled form link
    names both.
    """
    positions = [
        index for index, entry in enumerate(entries) if entry.get("ok") is False
    ]
    position = None
    if positions:
        index = min(max(int(params.get("failure_index") or 0), 0), len(positions) - 1)
        position = positions[-1 - index]
    failure = entries[position] if position is not None else None

    # The calls that led to the reported failure, or every call when the problem is not
    # a failure at all — an agent can report wrong geometry.
    window = (entries if position is None else entries[: position + 1])[-STEPS_LIMIT:]
    steps = [
        f"{entry.get('tool', '')}({_render_params(entry.get('params') or {})})"
        + (_FAILED_HERE if position is not None and offset == len(window) - 1 else "")
        for offset, entry in enumerate(window)
    ]

    summary = str(params.get("summary") or "").strip()
    expected = str(params.get("expected") or "").strip()
    actual = str(params.get("actual") or "").strip()
    # The build is what `health` answered in this session, and unknown when it did not:
    # a guessed Fusion version sends a maintainer after the wrong build.
    fusion_build = next(
        (
            str(entry["app_version"])
            for entry in reversed(entries)
            if entry.get("app_version")
        ),
        "unknown",
    )

    body = _body(
        failure=failure,
        summary=summary,
        expected=expected,
        actual=actual,
        steps=steps,
        version=version,
        fusion_build=fusion_build,
    )
    title = _title(failure, summary)
    body, body_counts = scrub(body, home=home, user=user, host=host)
    title, title_counts = scrub(title, home=home, user=user, host=host)
    # `steps` and `title` leave the draft as fields of their own, so each is scrubbed
    # here too: a raw home path in a step argument would otherwise reach whoever renders
    # it. A step is one line of the body scrubbed above, so its counts are already in
    # `body_counts`; counting them again would report the same redaction twice.
    steps = [scrub(step, home=home, user=user, host=host)[0] for step in steps]
    counts = {
        key: body_counts.get(key, 0) + title_counts.get(key, 0)
        for key in REDACTION_LABELS
        if body_counts.get(key) or title_counts.get(key)
    }
    redactions = [f"{REDACTION_LABELS[key]} ({count})" for key, count in counts.items()]
    if redactions:
        body = f"{body}\n\n**Redacted:** {', '.join(redactions)}"

    # Raw values, before the scrub: dedupe answers "this session already filed this
    # one", which must not move when the redaction table does. A draft with no failure
    # carries no fingerprint at all: every such report would otherwise share one key,
    # and the second "the geometry came out wrong" of a session would be answered as
    # already filed instead of filing.
    fingerprint: str | None = None
    tool = str(failure.get("tool") or "") if failure is not None else ""
    if failure is not None:
        error_kind = str(failure.get("error_kind") or "")
        error_message = str(failure.get("error_message") or "")[:200]
        fingerprint = hashlib.sha256(
            f"{tool}\x00{error_kind}\x00{error_message}".encode()
        ).hexdigest()[:16]

    return {
        "ok": True,
        "draft": True,
        "draft_id": secrets.token_hex(4),
        "title": title,
        "body": body,
        "redactions": redactions,
        "steps": steps,
        # The two facts the form link names, beside the draft that already says them
        # in its body, so a caller filing this draft does not rebuild the selection.
        "tool": tool,
        "fusion_build": fusion_build,
        "would_run": (
            f"gh issue create --repo {repo} --title {title!r} --body <the body above>"
        ),
        "fingerprint": fingerprint,
        "already_filed": None,
    }


def template_url(
    repo: str,
    *,
    title: str,
    steps: list[str],
    expected: str,
    actual: str,
    fusion_build: str,
    tool: str,
    version: str,
) -> str:
    """The prefilled ``bug_report.yml`` link, for when nothing can file the issue.

    ``blank_issues_enabled: false`` means a bare ``issues/new?title=…`` lands on the
    chooser, so the fallback still saves the typing: every field but the log is filled
    from the draft. ``PREFILLED_FIELDS`` says which, and a test holds it against the
    shipped form.

    The title, expected, actual and each step go through ``scrub`` first; the other
    fields are caller-supplied identifiers. A URL is not a private channel — it lands in
    browser history, a screenshot and the clipboard — so raw prose must not reach it,
    whoever built the link. Text already scrubbed comes out unchanged: the placeholders
    these rules leave behind are not shapes they match again.
    """
    title = scrub(title)[0]
    expected = scrub(expected)[0]
    actual = scrub(actual)[0]
    steps = [scrub(step)[0] for step in steps]
    query = urllib.parse.urlencode(
        {
            "title": title,
            "fusion-build": fusion_build,
            "component": _COMPONENT,
            "tool": tool,
            "version": version,
            "steps": "\n".join(steps),
            "expected": expected,
            "actual": actual,
        }
    )
    return f"https://github.com/{repo}/issues/new?template=bug_report.yml&{query}"
