"""Structured error type shared by the HTTP client and the MCP server layer."""

from __future__ import annotations


class FusionError(RuntimeError):
    """Structured error reported by the add-in (or a timed-out command).

    ``traceback`` is the add-in's own, when the envelope carried one: it names the
    add-in line that failed, which no client-side traceback can.  A transport timeout
    has no envelope to take one from, so it keeps the empty default.
    """

    def __init__(
        self,
        message: str,
        error_kind: str = "UNKNOWN",
        hints: list[str] | None = None,
        traceback: str = "",
    ):
        super().__init__(message)
        self.error_kind = error_kind
        self.hints = hints or []
        self.traceback = traceback
