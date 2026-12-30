"""The one place personal data is removed from a ``report_issue`` report.

``scrub`` removes home paths, absolute and design-file paths, the machine name and the
user name, returning the text and a count per rule that fired so the draft can tell the
human exactly what was taken out.  Drafts use it, and so does filing's refusal reason.
It depends on no other reporting module.
"""

from __future__ import annotations

import getpass
import re
import socket
from pathlib import Path

# What each rule is called on the human's screen, and the order the draft lists them
# in. A count the draft cannot label would vanish from that screen, so this is the
# single source of labels: `scrub` returns its keys and nothing else.
REDACTION_LABELS: dict[str, str] = {
    "home": "home directory → ~",
    "host": "machine name → <host>",
    "user": "user name → <user>",
    "path": "absolute path → its file name",
    "design": "design file path → <path>",
}

# A design file's path carries the customer's project names, so the whole path becomes
# a placeholder. These run before the path rule, which would otherwise leave the
# design's name behind as a file name. The home pass has already run, so the second
# form — a path under `~` — has to be matched too, and a name with a space or an
# apostrophe in it ("Bracket v3.f3d", "Bob's Bracket.f3d") is the normal case, not the
# exception, so the body stops only at a double quote or a newline. A design on a
# network share arrives as a UNC root, which has neither drive letter nor tilde, and
# it is the server or share name that would otherwise escape. A `file:` URI, RFC 8089's
# relative and absolute forms alike, is named as a design path even when the path behind
# it is a POSIX one. IGNORECASE because the extension of a `.F3D` on a case-insensitive
# filesystem is the same design. The lookbehind keeps a root from being the tail of
# something else, and the two forms need different sets. The drive form excludes
# `\w . ~ -` — the `s` of `https://` is the case that carries it — but deliberately
# neither `/` nor `:`, since `X:/` after a slash is still a path
# (`file:///D:/proj/Bob's Bracket.f3d`) and a `:` in front of a drive root is a scheme's
# colon (`file:C:/proj/Bracket v3.f3d`), not the root's. The POSIX form excludes both,
# since its root is a bare `/` and the `//` of a URL is not a path root; its `:` is what
# keeps `https://x.test/a.f3d` a URL.
_DESIGN_PATTERNS = (
    re.compile(
        r"(?<![\w.~-])(?:[A-Za-z]:[\\/]|~[\\/]|\\\\[A-Za-z0-9.$_-]+[\\/]|file:(?://)?)"
        r'[^"\n]*?\.(?:f3d|f3z|f3dhub)\b',
        re.IGNORECASE,
    ),
    re.compile(r'(?<![\w.~:/-])(?:~/|/)[^"\n]*?\.(?:f3d|f3z|f3dhub)\b', re.IGNORECASE),
)

# Any other absolute path keeps only its last component: the file name is what makes a
# traceback readable, the directories above it are what name a person or a project.
# `~` is excluded because the home pass already left it there on purpose — the tilde
# says "under home" without saying whose. A UNC root is absolute too, and the server and
# the share above the file name are network identity, so it is reduced the same way.
# A directory with a space in it is the normal case on Windows (`My Client`,
# `Autodesk Fusion`), so the directories above the file name may cross a space: a
# pattern that stopped at the first one would leave the rest of the directory behind,
# which is the leak it exists to close. What such a chain may *not* cross is a `:`, a
# `/`, or a second path — measured on 2706.1.17, a middle that could cross anything ran
# to the last separator on the line, so
# `Fillet1 / Compute Failed // ASM_BL_SETBACK_TOO_LARGE` arrived as `Fillet1 chamfer …`:
# the diagnostic code, the only useful part of the message, was deleted as if it were a
# directory. A `:` starts a scheme or a second drive root; the POSIX form stops the same
# way, at a `/` followed by a space or by another `/`, so a URL and a sentence's slash
# survive while a directory whose name has a space is still crossed.
# Both forms require a final component, so a bare `/` is never rewritten to nothing.
_PATH_PATTERNS = (
    re.compile(
        r"(?<![~\w])(?:[A-Za-z]:[\\/]|\\\\[A-Za-z0-9.$_-]+[\\/])"
        r'(?:[^"\\:\n]*\\)*[^\s"\'\\]+'
    ),
    re.compile(r'(?<![\w.~:/-])/(?:[^/\n]*/(?![\s/]))*[^\s"\'/\]]+'),
)


def _file_name(match: re.Match[str]) -> str:
    """The last component of an absolute path, or `<path>` when it has none."""
    name = re.split(r"[\\/]", match.group(0))[-1]
    return name or "<path>"


def _replace_literal(text: str, value: str, placeholder: str) -> tuple[str, int]:
    """Replace *value* only outside the placeholders this module produced.

    `<path>`, `<host>` and `<user>` contain ordinary letters, so a host or user
    name that matches part of one (`pat` inside `<path>`) must not rewrite the
    placeholder itself; that keeps scrubbing an already-scrubbed text unchanged.
    """
    parts = re.split(r"(<(?:path|host|user)>)", text)
    count = 0
    for index in range(0, len(parts), 2):
        hits = parts[index].count(value)
        if hits:
            count += hits
            parts[index] = parts[index].replace(value, placeholder)
    return "".join(parts), count


def scrub(
    text: str,
    *,
    home: str | None = None,
    user: str | None = None,
    host: str | None = None,
) -> tuple[str, dict[str, int]]:
    """Remove personal data from `text`, returning it with a count per rule that fired.

    The three identities default to this machine's, read here rather than at import so
    a test can name its own. The counts are keyed by ``REDACTION_LABELS`` and list only
    the rules that fired, in its order, so the draft can tell the human exactly what
    was taken out.
    """
    if home is None:
        home = str(Path.home())
    if user is None:
        user = getpass.getuser()
    if host is None:
        host = socket.gethostname()

    fired: dict[str, int] = {}

    # 1. The home directory keeps its shape but loses the name. Both spellings of the
    #    separator, since a path reaches a message either way.
    if home:
        for variant in dict.fromkeys((home, home.replace("\\", "/"))):
            fired["home"] = fired.get("home", 0) + text.count(variant)
            text = text.replace(variant, "~")

    # 2. A design file's whole path becomes a placeholder, before the path rule below
    #    can leave the design's name behind as a file name.
    for pattern in _DESIGN_PATTERNS:
        text, count = pattern.subn("<path>", text)
        fired["design"] = fired.get("design", 0) + count

    # 3. Any other absolute path keeps only its file name.
    for pattern in _PATH_PATTERNS:
        text, count = pattern.subn(_file_name, text)
        fired["path"] = fired.get("path", 0) + count

    # 4. The machine and the account, matched literally. Host first: a user name is
    #    very often a prefix of the host name, and rewriting the shorter one first
    #    would leave the host half-replaced. A one- or two-letter name is skipped — it
    #    would rewrite ordinary prose instead of an identity.
    for key, value in (("host", host), ("user", user)):
        if value and len(value) >= 3:
            text, count = _replace_literal(text, value, f"<{key}>")
            fired[key] = fired.get(key, 0) + count

    counts = {key: fired[key] for key in REDACTION_LABELS if fired.get(key)}
    return text, counts
