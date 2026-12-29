"""The add-in's tool registry, imported by path.

``addon/server/tools.py`` is the one registry; this module is the package's name for
it (see ``_canonical``).  The MCP SDK's ``types.Tool`` conversion stays here because
the add-in's interpreter has no ``mcp`` package.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import mcp.types as types

from ._canonical import adopt

if TYPE_CHECKING:
    # For the checker only: these names arrive at runtime through ``adopt`` below.
    from addon.server import tools as _canonical_tools
    from addon.server.tools import *  # noqa: F403

    # A star import never carries underscore names, so the annotation tables are
    # bound by name here for the type checker - the same shape `hints.py` and
    # `_rules.py` use for their underscore names.
    _DESTRUCTIVE = _canonical_tools._DESTRUCTIVE
    _IDEMPOTENT = _canonical_tools._IDEMPOTENT
    _READ_ONLY = _canonical_tools._READ_ONLY

    # Ruff treats a star-import name as undefined on explicit use; this binding
    # gives it a name in the checker.
    TOOLS = _canonical_tools.TOOLS

adopt(globals(), "tools")


def get_tool_list() -> list[types.Tool]:
    """Convert the canonical registry's plain dicts to MCP ``types.Tool`` objects."""
    result = []
    for tool in TOOLS:
        ann = tool.get("annotations")
        result.append(
            types.Tool(
                name=tool["name"],
                title=tool["title"],
                description=tool["description"],
                input_schema=tool["inputSchema"],
                annotations=types.ToolAnnotations(**ann) if ann else None,
            )
        )
    return result
