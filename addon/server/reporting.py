"""``report_issue``: public facade over journal, scrubber, draft, filing and surface.

The module is canonical in the add-in: the embedded MCP endpoint and the package's
mock/stdio server both reach this file, so a report made through either sees the same
journal, scrubber and filing path.  Nothing here touches Fusion's API, and it imports
only the standard library.

The implementation is split by concern so each piece stays readable and testable on
its own:

* ``reporting_journal`` — the memory-only deque and its lock: ``record``, ``journal``,
  ``reset_journal`` and ``JOURNAL_LIMIT``.
* ``reporting_scrub`` — the one place personal data is removed: ``scrub`` and
  ``REDACTION_LABELS``.
* ``reporting_draft`` — ``build_draft``, the title/body/steps and fingerprint, plus
  ``template_url`` and the manifest version.
* ``reporting_filing`` — the only network module: ``file_issue`` with its injectable
  ``run``/``post`` seams and the ``gh``/token fallback chain.
* ``reporting_surface`` — the two-phase ``handle`` and the pending/filed state, under
  its own lock.

This file re-exports the caller-facing names unchanged.  The public functions and
constants keep their signatures, defaults, reply keys, scrub output and error messages;
the state itself lives in the owning submodule, so a test that rebinds private state or
``MANIFEST_PATH`` patches ``reporting_journal``, ``reporting_surface`` or
``reporting_draft`` rather than this facade; private helpers and imported stdlib modules
are not re-exported.  A journal entry is memory-only, ``scrub``
runs before anything is shown or leaves the process, nothing leaves the process until
the user confirms a live draft id, and ``file_issue`` tries ``gh``, then a token, then
the prefilled form link.
"""

from __future__ import annotations

from .reporting_draft import (
    PREFILLED_FIELDS,
    STEP_PARAM_LIMIT,
    STEPS_LIMIT,
    TEMPLATE_FIELDS,
    build_draft,
    package_version,
    template_url,
)
from .reporting_filing import (
    DEFAULT_REPO,
    FILE_TIMEOUT,
    REPO_ENV,
    PostResult,
    RunResult,
    file_issue,
)
from .reporting_journal import JOURNAL_LIMIT, journal, record, reset_journal
from .reporting_scrub import REDACTION_LABELS, scrub
from .reporting_surface import FILED_LIMIT, PENDING_LIMIT, handle, reset_session

__all__ = [
    "DEFAULT_REPO",
    "FILED_LIMIT",
    "FILE_TIMEOUT",
    "JOURNAL_LIMIT",
    "PENDING_LIMIT",
    "PREFILLED_FIELDS",
    "REDACTION_LABELS",
    "REPO_ENV",
    "STEPS_LIMIT",
    "STEP_PARAM_LIMIT",
    "TEMPLATE_FIELDS",
    "PostResult",
    "RunResult",
    "build_draft",
    "file_issue",
    "handle",
    "journal",
    "package_version",
    "record",
    "reset_journal",
    "reset_session",
    "scrub",
    "template_url",
]
