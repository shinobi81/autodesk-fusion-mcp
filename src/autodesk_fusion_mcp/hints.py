"""Error classification for Fusion API failures.

The add-in's ``addon/server/hints.py`` is the one copy of the table; this module is the
package's name for it, imported rather than generated (see ``_canonical``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._canonical import adopt

if TYPE_CHECKING:
    # For the checker only: these names arrive at runtime through ``adopt`` below.
    # ``import *`` skips ``_KIND_HINTS``, which ``server.py`` reads, so it is bound by
    # name here - an import it never mentioned reads as unused to a linter.
    from addon.server import hints as _canonical_hints
    from addon.server.hints import *  # noqa: F403

    _KIND_HINTS = _canonical_hints._KIND_HINTS
    _KNOWN_KINDS = _canonical_hints._KNOWN_KINDS

adopt(globals(), "hints")
