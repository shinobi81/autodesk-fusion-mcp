"""The add-in's canonical MCP reply, resource and prompt definitions, by path.

``addon/server/mcp_surface.py`` is the one copy; this module is the package's name
for it (see ``_canonical``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._canonical import adopt

if TYPE_CHECKING:
    # For the checker only: these names arrive at runtime through ``adopt`` below.
    from addon.server.mcp_surface import *  # noqa: F403

adopt(globals(), "mcp_surface")
