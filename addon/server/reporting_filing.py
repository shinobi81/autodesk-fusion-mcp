"""Best-effort network filing for an approved ``report_issue`` draft.

This is the only reporting module that shells out (``gh``) or opens an HTTP request
(``urllib``).  The child-process calls go through the injectable ``run`` seam and the
HTTP request through ``post`` on ``file_issue``, so tests never touch the network or a
real ``gh``; ``gh`` is located with ``shutil.which``.  This module reads the credential
from the process environment only when the filing call actually runs.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from .reporting_scrub import scrub

# --- filing ------------------------------------------------------------------


# Where a report goes unless `FUSION_MCP_ISSUE_REPO` names somewhere else: the
# repository this server was published from. A fork reports to itself by setting it.
DEFAULT_REPO: str = "shinobi81/autodesk-fusion-mcp"
REPO_ENV: str = "FUSION_MCP_ISSUE_REPO"
# Both attempts are bounded here, and this is the only bound the filing path has: one
# ``gh`` filing is up to two stages — ``gh auth status``, then ``gh issue create`` —
# so a confirmed report can take ~40 s before it answers, and the server adds no
# timeout of its own on top of that. A human is waiting on the answer, and a
# credential helper waiting on a prompt must not hold the tool call open longer.
FILE_TIMEOUT: float = 20.0
_REASON_LIMIT = 500
_ISSUE_URL = re.compile(r"https://\S+/issues/(\d+)")
_NO_CREDENTIALS = "no gh on PATH and no GH_TOKEN or GITHUB_TOKEN"
# The other way to hold no credential: `gh` is installed and `gh auth status` refused,
# so there is something to fix that `_NO_CREDENTIALS` would send the human past.
_NOT_AUTHENTICATED = "gh is not authenticated, and no GH_TOKEN or GITHUB_TOKEN is set"

RunResult = subprocess.CompletedProcess[str]
PostResult = tuple[int, dict[str, Any]]


def _repo() -> str:
    """The repository a report is filed against."""
    return os.environ.get(REPO_ENV) or DEFAULT_REPO


def _run(args: list[str]) -> RunResult:
    """Run one ``gh`` command, bounded, reporting a timeout as a failed attempt.

    A ``TimeoutExpired`` leaving this module would be an exception on a tool that
    promises data, so it becomes a return code of ``-1`` with its cause in stderr —
    the same shape a failed command takes, which the caller already answers.
    """
    try:
        return subprocess.run(
            args, capture_output=True, text=True, timeout=FILE_TIMEOUT, check=False
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            args=args,
            returncode=-1,
            stdout="",
            stderr=f"timed out after {FILE_TIMEOUT:g} s",
        )


def _json_object(raw: bytes) -> dict[str, Any]:
    """An API answer's body as an object; anything else is not data we can read."""
    try:
        payload = json.loads(raw)
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _post(url: str, payload: dict[str, Any], token: str) -> PostResult:
    """POST one issue to the API and answer its status with the decoded body.

    GitHub refuses with a 4xx and a JSON ``message``, so an ``HTTPError`` is an answer
    rather than a failure: it is decoded like any other and its status is what tells
    the caller the issue was not filed.
    """
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=FILE_TIMEOUT) as response:
            return response.status, _json_object(response.read())
    except urllib.error.HTTPError as error:
        return error.code, _json_object(error.read())


def _reason(text: str) -> str:
    """A command's or an API's own words, as one line a human can read."""
    line = " ".join(text.split())
    return line if len(line) <= _REASON_LIMIT else line[:_REASON_LIMIT] + "…"


def _not_filed(
    reason: str, via: str, url: str, *, status: int | None = None
) -> dict[str, Any]:
    """The one shape every attempt that filed nothing answers with.

    The reason is scrubbed here rather than at each call site: it is a command's stderr
    or an API's message, which names a config directory or a remote as readily as the
    rest of this module's text does.
    """
    result: dict[str, Any] = {
        "ok": True,
        "filed": False,
        "reason": scrub(reason)[0],
        "via": via,
        "url": url,
    }
    if status is not None:
        result["status"] = status
    return result


def _authenticated(run: Callable[[list[str]], RunResult], gh_path: str) -> bool:
    """Whether ``gh auth status`` answers clean. A binary that cannot run is not.

    ``ValueError`` as well as ``OSError`` because ``subprocess.run(text=True)`` decodes
    the child's output with the locale's encoding: a ``gh`` that writes a byte the
    console's cp1252 cannot decode raises ``UnicodeDecodeError``, a ``ValueError``,
    out of the run.
    """
    try:
        return run([gh_path, "auth", "status"]).returncode == 0
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


def file_issue(
    repo: str,
    *,
    title: str,
    body: str,
    url: str,
    run: Callable[[list[str]], RunResult] | None = None,
    post: Callable[[str, dict[str, Any], str], PostResult] | None = None,
) -> dict[str, Any]:
    """File one issue: ``gh`` if it is installed and authenticated, then a token.

    ``url`` is the prefilled form link built by ``template_url``, and it is the answer
    to every attempt that filed nothing — a human can always finish the job by hand,
    so a missing credential or a refusal degrades instead of failing.

    Each credential gets one attempt and only one: a ``gh create`` that failed must not
    be retried through the token, since a network error is not a reason to file the same
    issue twice. ``run`` and ``post`` are the seams — no test shells out or reaches
    the network. The token comes from this process's environment, the same place
    ``_repo`` reads the repository from, so one call cannot mix two environments.
    """
    run = _run if run is None else run
    post = _post if post is None else post

    gh_path = shutil.which("gh")
    if gh_path and _authenticated(run, gh_path):
        try:
            completed = run(
                [
                    gh_path,
                    "issue",
                    "create",
                    "--repo",
                    repo,
                    "--title",
                    title,
                    "--body",
                    body,
                ]
            )
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            return _not_filed(f"gh could not run: {error}", "gh", url)
        match = _ISSUE_URL.search(completed.stdout)
        if completed.returncode == 0 and match:
            return {
                "ok": True,
                "filed": True,
                "url": match.group(0),
                "issue_number": int(match.group(1)),
                "via": "gh",
            }
        # A zero exit with no URL in it names no issue to show the human, so it is not
        # a filing either.
        said = _reason(completed.stderr or completed.stdout) or "gh said nothing"
        return _not_filed(f"gh could not file the issue: {said}", "gh", url)

    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        # `gh_path` is set here, so `gh` is installed and its auth check refused: the
        # reason names the thing the human can fix, which is not `gh`'s absence.
        reason = _NOT_AUTHENTICATED if gh_path else _NO_CREDENTIALS
        return _not_filed(reason, "none", url)

    try:
        status, answer = post(
            f"https://api.github.com/repos/{repo}/issues",
            {"title": title, "body": body},
            token,
        )
    except (OSError, ValueError) as error:
        return _not_filed(f"the GitHub API could not be reached: {error}", "token", url)
    if status == 201:
        return {
            "ok": True,
            "filed": True,
            "url": str(answer.get("html_url") or ""),
            "issue_number": int(answer.get("number") or 0),
            "via": "token",
        }
    said = _reason(str(answer.get("message") or "no message")) or "no message"
    return _not_filed(
        f"the GitHub API answered {status}: {said}", "token", url, status=status
    )
