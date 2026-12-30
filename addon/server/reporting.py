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

This file re-exports their names unchanged so existing callers keep the same API: a
journal entry is memory-only, ``scrub`` runs before anything is shown or leaves the
process, nothing leaves the process until the user confirms a live draft id, and
``file_issue`` tries ``gh``, then a token, then the prefilled form link.
"""

from __future__ import annotations

from .reporting_draft import _CLAUSE_LIMIT as _CLAUSE_LIMIT
from .reporting_draft import _COMPONENT as _COMPONENT
from .reporting_draft import _FAILED_HERE as _FAILED_HERE
from .reporting_draft import _MARKER as _MARKER
from .reporting_draft import _NO_FAILURE_ENVELOPE as _NO_FAILURE_ENVELOPE
from .reporting_draft import _NO_STEPS as _NO_STEPS
from .reporting_draft import _SUMMARY_LIMIT as _SUMMARY_LIMIT
from .reporting_draft import _TRACEBACK_LIMIT as _TRACEBACK_LIMIT
from .reporting_draft import _TRUNCATED as _TRUNCATED
from .reporting_draft import MANIFEST_PATH as MANIFEST_PATH
from .reporting_draft import PREFILLED_FIELDS as PREFILLED_FIELDS
from .reporting_draft import STEP_PARAM_LIMIT as STEP_PARAM_LIMIT
from .reporting_draft import STEPS_LIMIT as STEPS_LIMIT
from .reporting_draft import TEMPLATE_FIELDS as TEMPLATE_FIELDS
from .reporting_draft import _body as _body
from .reporting_draft import _envelope as _envelope
from .reporting_draft import _render_params as _render_params
from .reporting_draft import _title as _title
from .reporting_draft import _traceback_tail as _traceback_tail
from .reporting_draft import build_draft as build_draft
from .reporting_draft import package_version as package_version
from .reporting_draft import template_url as template_url
from .reporting_filing import _ISSUE_URL as _ISSUE_URL
from .reporting_filing import _NO_CREDENTIALS as _NO_CREDENTIALS
from .reporting_filing import _NOT_AUTHENTICATED as _NOT_AUTHENTICATED
from .reporting_filing import _REASON_LIMIT as _REASON_LIMIT
from .reporting_filing import DEFAULT_REPO as DEFAULT_REPO
from .reporting_filing import FILE_TIMEOUT as FILE_TIMEOUT
from .reporting_filing import REPO_ENV as REPO_ENV
from .reporting_filing import PostResult as PostResult
from .reporting_filing import RunResult as RunResult
from .reporting_filing import _authenticated as _authenticated
from .reporting_filing import _json_object as _json_object
from .reporting_filing import _not_filed as _not_filed
from .reporting_filing import _post as _post
from .reporting_filing import _reason as _reason
from .reporting_filing import _repo as _repo
from .reporting_filing import _run as _run
from .reporting_filing import file_issue as file_issue
from .reporting_journal import JOURNAL_LIMIT as JOURNAL_LIMIT
from .reporting_journal import _journal as _journal
from .reporting_journal import _journal_lock as _journal_lock
from .reporting_journal import journal as journal
from .reporting_journal import record as record
from .reporting_journal import reset_journal as reset_journal
from .reporting_scrub import _DESIGN_PATTERNS as _DESIGN_PATTERNS
from .reporting_scrub import _PATH_PATTERNS as _PATH_PATTERNS
from .reporting_scrub import REDACTION_LABELS as REDACTION_LABELS
from .reporting_scrub import _file_name as _file_name
from .reporting_scrub import scrub as scrub
from .reporting_surface import _NO_DRAFT_HINT as _NO_DRAFT_HINT
from .reporting_surface import FILED_LIMIT as FILED_LIMIT
from .reporting_surface import PENDING_LIMIT as PENDING_LIMIT
from .reporting_surface import _filed as _filed
from .reporting_surface import _no_draft as _no_draft
from .reporting_surface import _pending as _pending
from .reporting_surface import _print_draft as _print_draft
from .reporting_surface import _state_lock as _state_lock
from .reporting_surface import _trim as _trim
from .reporting_surface import handle as handle
from .reporting_surface import reset_session as reset_session
