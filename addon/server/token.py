"""The one shared secret in front of the add-in's listeners, and the file it lives in.

The TCP socket and the Streamable HTTP endpoint accept any client that can reach them,
which is harmless while they bind loopback and is an unauthenticated write path into
the user's design as soon as a host names anything else (#253, #303).  So a
non-loopback bind requires a token: the add-in refuses to start a TCP bind without one
and disables an HTTP bind without one, the socket refuses every connection whose first
frame is not it, the HTTP endpoint refuses every request without
``Authorization: Bearer <token>``, and the MCP server presents the socket token once
per connection.

This file is canonical — the addon is installed into Fusion's AddIns folder at deploy
time and cannot import from the MCP server package, so
``src/autodesk_fusion_mcp/_token.py`` imports this file by path (see
``src/autodesk_fusion_mcp/_canonical.py``).  The filename, the two environment
variables, the comparison and the refusals exist once, so the two ends cannot disagree
about where the secret is.

I/O is here on purpose: ``rules.py`` is pure because the handler calls it on Fusion's
main thread, while this module is touched at start-up and at connect time.  The policy
functions are still judged without a socket: :func:`presented_ok` from its two
arguments, :func:`bind_policy` from a host and an already-read token, and
:func:`bind_token` / :func:`http_bind_token` from the host and either the mapping they
are handed or the environment they read.
"""

from __future__ import annotations

import hmac
import ipaddress
import logging
import os
import secrets
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path

# ``_hints.Refusal``, not a by-name import: the add-in reloads its modules in place,
# and ``hints.classify`` tests ``isinstance`` against the fresh class.
from . import hints as _hints

log = logging.getLogger("autodeskfusionmcp.token")

#: The token itself.  Wins over the file, for containerised setups.
TOKEN_ENV = "FUSION_MCP_TOKEN"

#: Where the token file is, when it is not the default below.
TOKEN_FILE_ENV = "FUSION_MCP_TOKEN_FILE"

#: The default path, in the user's home directory — the same place every other tool of
#: this shape keeps a secret.
TOKEN_FILENAME = ".autodesk-fusion-mcp-token"

#: Bytes of entropy in a written token.  Hex, so the file is 64 characters.
TOKEN_BYTES = 32

#: The mode the file is created with: its owner reads it, nobody else does.
TOKEN_MODE = 0o600

#: The host *names* that are this machine.  "localhost" on Windows resolves to ::1
#: first; the name is accepted for the token decision whatever it resolves to, because
#: the point of the set is that a host the operator *believes* is local is treated as
#: local.  Addresses are not listed here: :func:`is_loopback` asks ``ipaddress``, so
#: every loopback address counts, not just the one literal this file could name.
LOOPBACK_HOSTS = frozenset({"localhost"})


def token_path() -> Path:
    """The token file's path: ``FUSION_MCP_TOKEN_FILE``, else the home directory.

    ``expanduser`` so ``FUSION_MCP_TOKEN_FILE=~/secret`` means what it reads as.
    Reached per call rather than captured at import, so a test - or an operator's
    second environment - is answered by the environment it asked in.
    """
    override = os.environ.get(TOKEN_FILE_ENV)
    if override:
        return Path(override).expanduser()
    return Path.home() / TOKEN_FILENAME


def _read_token_file() -> str | None:
    """The file's token, or None when there is no usable one.

    A file that cannot be read is logged and treated as absent: the consequence is the
    safe one (a non-loopback bind refuses to start), and start-up is where someone is
    looking.  An empty or whitespace-only file is not a secret.

    ``UnicodeDecodeError`` is caught with ``OSError`` because it is what a token copied
    through ``Set-Content`` or ``echo >`` produces — UTF-16 with a byte-order mark —
    and it is a ``ValueError``, not an ``OSError``: uncaught it reached the add-in's
    start-up handler as a codec traceback instead of the ``--init-token`` sentence,
    on loopback too, where the file is irrelevant.
    """
    path = token_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        log.warning("Cannot read the token file %s: %s", path, exc)
        return None
    return text.strip() or None


def read_token() -> str | None:
    """The configured token, or None.

    ``FUSION_MCP_TOKEN`` first, then the file.  A variable set to nothing is not a
    token: it falls through to the file, the configuration a reader would expect.
    """
    value = os.environ.get(TOKEN_ENV)
    if value and value.strip():
        return value.strip()
    return _read_token_file()


def is_loopback(host: str) -> bool:
    """Whether *host* is this machine: a loopback address, or one of the names.

    ``ipaddress`` rather than a set of literals, so ``127.0.0.2`` — the whole of
    ``127.0.0.0/8`` is loopback, on Windows and on Linux — and ``::1`` are local
    without this file having to list every address that could be written.  A host
    name that is not in :data:`LOOPBACK_HOSTS` needs a token even when it resolves to
    loopback: whether a DNS answer still points at this machine when the check runs is
    not something a start-up refusal should depend on.
    """
    name = (host or "").strip().lower()
    if name in LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _configured_token(environ: Mapping[str, str] | None) -> str | None:
    """The token from *environ* when given, else from the environment and file."""
    if environ is not None:
        value = environ.get(TOKEN_ENV)
        return value.strip() if value and value.strip() else None
    return read_token()


def bind_policy(
    host: str, token: str | None, *, http: bool = False
) -> tuple[str | None, _hints.Refusal | None]:
    """The token this bind must require, or the refusal it earns instead.

    Returns ``(token, None)`` when the bind may start, and ``(None, refusal)`` when it
    may not.  Three outcomes, and the middle one keeps existing installs working:

    - loopback and no token → ``(None, None)``: the gate is off, exactly as before.
    - any host with a token → ``(token, None)``: the gate requires that token.
    - non-loopback and no token → ``(None, refusal)``: the TCP listener does not start
      and the HTTP listener disables itself.

    *token* is the already-resolved secret, so one startup read serves both listeners.
    *http* selects the HTTP refusal text; the policy and secret are the same.
    """
    if isinstance(token, str):
        token = token.strip()
    if token:
        return token, None
    if is_loopback(host):
        return None, None
    return None, http_bind_refusal(host) if http else bind_refusal(host)


def bind_token(
    host: str, environ: Mapping[str, str] | None = None
) -> tuple[str | None, _hints.Refusal | None]:
    """The token the TCP socket bind requires, or the refusal it earns.

    *environ* is a seam for the start-up tests; production reads the process environment
    through :func:`read_token`.
    """
    return bind_policy(host, _configured_token(environ))


def http_bind_token(
    host: str, environ: Mapping[str, str] | None = None
) -> tuple[str | None, _hints.Refusal | None]:
    """The token a Streamable HTTP bind requires, or the refusal it earns.

    The policy and the secret are the socket's (:func:`bind_token`); only the refusal
    text differs, because the operator's way out is the HTTP endpoint's own variable.
    """
    return bind_policy(host, _configured_token(environ), http=True)


def presented_ok(presented: object, expected: str) -> bool:
    """Whether *presented* is the token, compared in constant time.

    A function rather than an ``==`` at the call site for two reasons: the comparison
    is the part an edit could weaken, and ``hmac.compare_digest`` raises ``TypeError``
    on a value that is not a string and on a non-ASCII one — while the socket accepts
    whatever a client can frame, so a list or a ``ü`` must be a *refusal*, not an
    ``UNKNOWN`` with a traceback.
    """
    if not isinstance(presented, str) or not isinstance(expected, str):
        return False
    try:
        return hmac.compare_digest(presented, expected)
    except TypeError:
        return False


def bind_refusal(host: str) -> _hints.Refusal:
    """The start-up refusal a non-loopback bind without a token earns.

    Its message names the flag, because the operator reads it in a message box rather
    than in the log: ``--init-token`` is the one action that clears it.
    """
    return _hints.Refusal(
        "UNAUTHORIZED",
        f"Refusing to listen on {host} without a socket token - run "
        "`autodesk-fusion-mcp --init-token`, then restart the add-in",
        hints=(
            f"It is written to {token_path()} ({TOKEN_FILE_ENV} overrides the path).",
            f"The add-in and the MCP server both read that file; {TOKEN_ENV} overrides "
            "it with the value.",
            "Or leave FUSION_MCP_HOST unset to serve loopback only, which needs no "
            "token.",
        ),
    )


def http_bind_refusal(host: str) -> _hints.Refusal:
    """The start-up refusal a non-loopback HTTP bind without a token earns."""
    return _hints.Refusal(
        "UNAUTHORIZED",
        f"Refusing to listen for Streamable HTTP on {host} without a token - run "
        "`autodesk-fusion-mcp --init-token`, then restart the add-in",
        hints=(
            f"It is written to {token_path()} ({TOKEN_FILE_ENV} overrides the path).",
            f"The add-in reads that file; configure the HTTP client to send the value "
            f"as `Authorization: Bearer <token>` on every HTTP request. {TOKEN_ENV} "
            "overrides the file with the value.",
            "Or leave FUSION_MCP_HTTP_HOST unset to serve loopback only, which needs "
            "no token.",
            "The legacy TCP socket keeps its own FUSION_MCP_HOST bind and token check.",
        ),
    )


def http_token_refusal() -> _hints.Refusal:
    """The HTTP 401 refusal for a missing or wrong bearer token.

    Same ``UNAUTHORIZED`` family as :func:`token_refusal`, with transport-appropriate
    wording and no absolute home path in the hints: a 401 reaches unauthenticated
    clients over the LAN, and the username/path is not theirs to learn.
    """
    return _hints.Refusal(
        "UNAUTHORIZED",
        "The Fusion add-in requires a bearer token and this HTTP request did not "
        "present it",
        hints=(
            "Create it once with `autodesk-fusion-mcp --init-token`, then restart the "
            "add-in.",
            f"Send it on every request as `Authorization: Bearer <token>`; "
            f"{TOKEN_ENV} on the add-in supplies the value and {TOKEN_FILE_ENV} "
            "overrides the path.",
            "The token file lives in the add-in user's home directory unless "
            f"{TOKEN_FILE_ENV} points elsewhere.",
        ),
    )


def token_refusal() -> _hints.Refusal:
    """The wire refusal an unauthenticated connection earns, whatever its fault.

    One sentence for a missing token, a wrong one and one of the wrong length: a probe
    learns only what the operator already knows - that a token is required - and the
    hints point at the one file both ends read.  Built with no argument, so there is no
    fault flag a later edit could leak.
    """
    return _hints.Refusal(
        "UNAUTHORIZED",
        "The Fusion add-in requires a socket token and this connection did not "
        "present it",
        hints=(
            "Create it once with `autodesk-fusion-mcp --init-token`, then restart the "
            "add-in.",
            "The token file lives in the add-in user's home directory unless "
            f"{TOKEN_FILE_ENV} points elsewhere.",
            f"{TOKEN_ENV} overrides the file with the value, for containers.",
        ),
    )


def write_token(
    path: Path | None = None, *, force: bool = False
) -> tuple[int, str]:
    """Create the token file.  Returns ``(exit status, the sentence to print)``.

    ``O_CREAT | O_EXCL`` rather than ``exists()`` then a write: the check and the create
    are one atomic step, so a token created by a concurrent run is still not overwritten
    without ``--force``.  The mode is passed to ``os.open`` and re-applied, because a
    file an earlier run created is not re-moded by ``O_CREAT``.

    The path is printed and the token is not: a secret echoed to a terminal lands in
    the scrollback and in any transcript of it, and neither end needs the value typed -
    both read the file.
    """
    target = Path(path) if path is not None else token_path()
    token = secrets.token_hex(TOKEN_BYTES)
    flags = os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if force else os.O_EXCL)
    try:
        descriptor = os.open(target, flags, TOKEN_MODE)
    except FileExistsError:
        return 1, f"{target} already exists - pass --force to replace it"
    except OSError as exc:
        return 1, f"Cannot write {target}: {exc}"
    # Two arms, because they own the descriptor differently: a platform that will not
    # wrap it leaves the fd ours to close, while a failed *write* is closed by the file
    # object - closing it again there could close another thread's file.
    try:
        handle = os.fdopen(descriptor, "w", encoding="utf-8", newline="\n")
    except OSError as exc:
        with suppress(OSError):
            os.close(descriptor)
        return 1, f"Cannot write {target}: {exc}"
    try:
        with handle:
            handle.write(token + "\n")
    except OSError as exc:
        return 1, f"Cannot write {target}: {exc}"
    # Best effort: Windows has no POSIX mode bits, and refusing the whole write because
    # a platform cannot express the mode would leave the file at whatever O_CREAT made.
    try:
        os.chmod(target, TOKEN_MODE)
    except OSError as exc:
        log.warning("Cannot set mode %o on %s: %s", TOKEN_MODE, target, exc)
    # The mode is claimed only where the platform has one: Windows carries POSIX bits
    # through ``os.chmod`` only as far as the read-only flag, so the file inherits the
    # folder's ACL there and "(mode 600)" would be a promise the platform never made.
    where = "" if os.name == "nt" else f" (mode {TOKEN_MODE:o})"
    return 0, (
        f"Wrote {target}{where}.  The add-in and the MCP server read it; HTTP clients "
        "send the value as `Authorization: Bearer <token>`.  Restart the add-in to "
        "load it."
    )
