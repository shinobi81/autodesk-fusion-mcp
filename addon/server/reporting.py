"""``report_issue``: public facade over journal, scrubber, draft, filing and surface.

The module is canonical in the add-in: the embedded MCP endpoint and the package's
mock-mode stdio fixture both reach this file, so a report made through either sees the
same journal, scrubber and filing path.  Nothing here or in its split modules touches
Fusion's API; they import only the standard library.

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

This file re-exports the caller-facing names unchanged: the public functions and
constants (except ``MANIFEST_PATH``, which lives in ``reporting_draft``) keep their
signatures, defaults, reply keys and error messages, and scrub output apart from the
placeholder-preservation fix in ``reporting_scrub``.  Private helpers, imported stdlib
modules and the runtime session state (``_journal``, ``_pending``, ``_filed``) are not
re-exported.  Composition is wired in the owning submodule, so patch
``reporting_surface.file_issue``, ``reporting_draft.scrub`` or
``reporting_draft.MANIFEST_PATH`` there, not on this facade.  A journal entry is
memory-only, ``scrub`` runs before anything is shown or leaves the process, nothing
leaves the process until the user confirms a live draft id, and ``file_issue`` tries
``gh``, then a token, then the prefilled form link.
"""

from __future__ import annotations

from .reporting_draft import PREFILLED_FIELDS as PREFILLED_FIELDS
from .reporting_draft import STEP_PARAM_LIMIT as STEP_PARAM_LIMIT
from .reporting_draft import STEPS_LIMIT as STEPS_LIMIT
from .reporting_draft import TEMPLATE_FIELDS as TEMPLATE_FIELDS
from .reporting_draft import build_draft as build_draft
from .reporting_draft import package_version as package_version
from .reporting_draft import template_url as template_url
from .reporting_filing import DEFAULT_REPO as DEFAULT_REPO
from .reporting_filing import FILE_TIMEOUT as FILE_TIMEOUT
from .reporting_filing import REPO_ENV as REPO_ENV
from .reporting_filing import PostResult as PostResult
from .reporting_filing import RunResult as RunResult
from .reporting_filing import file_issue as file_issue
from .reporting_journal import JOURNAL_LIMIT as JOURNAL_LIMIT
from .reporting_journal import journal as journal
from .reporting_journal import record as record
from .reporting_journal import reset_journal as reset_journal
from .reporting_scrub import REDACTION_LABELS as REDACTION_LABELS
from .reporting_scrub import scrub as scrub
from .reporting_surface import FILED_LIMIT as FILED_LIMIT
from .reporting_surface import PENDING_LIMIT as PENDING_LIMIT
from .reporting_surface import handle as handle
from .reporting_surface import reset_session as reset_session
