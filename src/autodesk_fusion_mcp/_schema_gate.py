"""The add-in's stdlib schema gate, imported by path.

``addon/server/schema_gate.py`` is the one validator; this module is the package's
name for it (see ``_canonical``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._canonical import adopt

if TYPE_CHECKING:
    # For the checker only: these names arrive at runtime through ``adopt`` below.
    from addon.server.schema_gate import *  # noqa: F403

adopt(globals(), "schema_gate")
