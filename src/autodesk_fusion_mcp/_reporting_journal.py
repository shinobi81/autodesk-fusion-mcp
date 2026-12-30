"""The add-in's ``report_issue`` journal, imported by path.

``addon/server/reporting_journal.py`` is the one deque and lock; this module is the
package's name for it (see ``_canonical``).

``reporting`` is the caller-facing facade; this shim keeps the canonical-file
import route uniform for tests and type checking.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._canonical import adopt

if TYPE_CHECKING:
    # For the checker only: these names arrive at runtime through ``adopt`` below.
    from addon.server.reporting_journal import *  # noqa: F403

adopt(globals(), "reporting_journal")
