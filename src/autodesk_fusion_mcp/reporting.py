"""``report_issue``, imported from the add-in's canonical file.

``addon/server/reporting.py`` is the one facade: it re-exports the public names of the
journal, scrubber, draft, filing and surface modules, which live in the add-in so the
embedded endpoint and the package's mock mode share them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._canonical import adopt

if TYPE_CHECKING:
    # For the checker only: these names arrive at runtime through ``adopt`` below.
    from addon.server.reporting import *  # noqa: F403

adopt(globals(), "reporting")
