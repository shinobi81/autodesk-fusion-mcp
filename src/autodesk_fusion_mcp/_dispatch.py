"""The shared transport dispatch, imported from the add-in's canonical file.

``addon/server/dispatch.py`` is the one copy: the argument filter, schema gate,
in-process ``report_issue`` route, journaling and envelope construction live in the
add-in so both the embedded endpoint and the package share them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._canonical import adopt

if TYPE_CHECKING:
    # For the checker only: these names arrive at runtime through ``adopt`` below.
    from addon.server.dispatch import *  # noqa: F403

adopt(globals(), "dispatch")
