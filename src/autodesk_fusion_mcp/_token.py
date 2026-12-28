"""The add-in's one shared secret for the TCP socket and Streamable HTTP.

The add-in's ``addon/server/token.py`` is the one copy: the filename, the two
environment variables, the comparison and the refusals. This module is the package's
name for it, imported rather than generated (see ``_canonical``), so the two ends
cannot disagree about where the secret lives.

Private, like ``_rules`` and ``_mutation_commands``: ``hints`` is the one canonical
table a caller is meant to import, and nothing outside ``connection`` and ``server``
needs the token module.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._canonical import adopt

if TYPE_CHECKING:
    # For the checker only: these names arrive at runtime through ``adopt`` below.
    from addon.server.token import *  # noqa: F403

adopt(globals(), "token")
