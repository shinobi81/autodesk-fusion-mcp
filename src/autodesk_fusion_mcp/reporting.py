"""``report_issue``, imported from the add-in's canonical file.

``addon/server/reporting.py`` is the one copy: the journal, scrubber, draft and filing
path live in the add-in so the embedded endpoint and the stdio sidecar share them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._canonical import adopt

if TYPE_CHECKING:
    # For the checker only: these names arrive at runtime through ``adopt`` below.
    from addon.server import reporting as _canonical_reporting
    from addon.server.reporting import *  # noqa: F403

    _post = _canonical_reporting._post
    _repo = _canonical_reporting._repo
    _run = _canonical_reporting._run

adopt(globals(), "reporting")
