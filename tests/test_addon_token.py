"""The secret in front of the add-in socket: where it lives, refusals, writing it.

One shared secret for one trusted LAN (#253).  The module under test is canonical in the
add-in (`addon/server/token.py`) and adopted by the package
(`src/autodesk_fusion_mcp/token.py`), so these tests are the contract for both ends: the
filename, the two environment variables, the comparison and the two refusals.

The comparison is the security-relevant part, and the reasons it is a function rather
than an ``==`` at the call site are all covered here: ``hmac.compare_digest`` raises on
a value that is not a string and on a non-ASCII one, and the socket accepts anything a
client can frame.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from click.testing import CliRunner

from addon.server import hints as addon_hints
from addon.server import token
from autodesk_fusion_mcp import token as package_token
from autodesk_fusion_mcp.server import main

REPO_ROOT = Path(__file__).resolve().parents[1]

#: A token of the documented shape: 32 bytes, as hex.
_HEX = "a" * 64


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home directory of its own, with neither token variable set."""
    monkeypatch.delenv(token.TOKEN_ENV, raising=False)
    monkeypatch.delenv(token.TOKEN_FILE_ENV, raising=False)
    # ``Path.home()`` reads HOME on POSIX and USERPROFILE on Windows.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return tmp_path


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Where the token is read from
# ---------------------------------------------------------------------------


def test_the_default_path_is_the_home_directory(home):
    assert token.token_path() == home / token.TOKEN_FILENAME


def test_the_file_variable_points_the_path_somewhere_else(home, monkeypatch, tmp_path):
    elsewhere = tmp_path / "secrets" / "token"
    monkeypatch.setenv(token.TOKEN_FILE_ENV, str(elsewhere))

    assert token.token_path() == elsewhere


def test_a_tilde_in_the_file_variable_is_expanded(home, monkeypatch):
    monkeypatch.setenv(token.TOKEN_FILE_ENV, "~/secrets/token")

    assert token.token_path() == home / "secrets" / "token"


def test_the_token_variable_wins_over_the_file(home, monkeypatch):
    """Containerised setups pass the secret in; it must not be read from disk."""
    _write(home / token.TOKEN_FILENAME, "f" * 64)
    monkeypatch.setenv(token.TOKEN_ENV, _HEX)

    assert token.read_token() == _HEX


def test_the_file_is_read_when_no_variable_is_set(home):
    _write(home / token.TOKEN_FILENAME, _HEX)

    assert token.read_token() == _HEX


def test_a_trailing_newline_is_tolerated(home):
    """An editor that appends one must not make the token unusable."""
    _write(home / token.TOKEN_FILENAME, _HEX + "\n")

    assert token.read_token() == _HEX


@pytest.mark.parametrize("content", ["", "\n", "   \n\t"])
def test_a_blank_file_reads_as_not_configured(home, content):
    _write(home / token.TOKEN_FILENAME, content)

    assert token.read_token() is None


def test_a_blank_variable_is_not_a_token(home, monkeypatch):
    """``FUSION_MCP_TOKEN=""`` is a variable that was set to nothing, not a secret."""
    monkeypatch.setenv(token.TOKEN_ENV, "")

    assert token.read_token() is None


def test_a_missing_file_reads_as_not_configured(home):
    assert token.read_token() is None


def test_an_unreadable_file_is_reported_and_reads_as_not_configured(home, caplog):
    """A directory where the token should be is a misconfiguration, not a secret."""
    (home / token.TOKEN_FILENAME).mkdir()

    with caplog.at_level("WARNING", logger="autodeskfusionmcp.token"):
        assert token.read_token() is None

    assert any("socket token file" in record.message for record in caplog.records), (
        "a file that cannot be read must be logged, not silently ignored"
    )


# ---------------------------------------------------------------------------
# What a bind is allowed to do
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1", "LOCALHOST"])
def test_loopback_needs_no_token(home, host):
    """No existing single-machine install changes behaviour."""
    assert token.bind_token(host) == (None, None)


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.42", "fusion-box"])
def test_a_non_loopback_bind_without_a_token_is_refused(home, host):
    configured, refusal = token.bind_token(host)

    assert configured is None
    assert refusal is not None
    assert refusal.error_kind == "UNAUTHORIZED"
    assert host in str(refusal)
    assert "--init-token" in str(refusal)
    assert refusal.hints, "a refusal with no hints is the failure mode this tree bans"


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.42"])
def test_a_non_loopback_bind_with_a_token_starts_and_requires_it(home, host):
    _write(home / token.TOKEN_FILENAME, _HEX)

    assert token.bind_token(host) == (_HEX, None)


def test_a_loopback_bind_with_a_token_requires_it(home):
    """The file is the operator's statement that a secret exists, loopback or not."""
    _write(home / token.TOKEN_FILENAME, _HEX)

    assert token.bind_token("127.0.0.1") == (_HEX, None)


def test_bind_token_can_be_judged_from_a_mapping(home):
    """The seam for tests: the policy judged from its arguments, no env read."""
    environ = {token.TOKEN_ENV: "  " + _HEX + "\n"}

    assert token.bind_token("0.0.0.0", environ) == (_HEX, None)

    refused_token, refusal = token.bind_token("0.0.0.0", {})
    assert refused_token is None
    assert refusal is not None, "no token past loopback is a refusal, not a warning"
    assert str(refusal) == str(token.bind_refusal("0.0.0.0"))

    assert token.bind_token("127.0.0.1", {}) == (None, None)


def test_the_start_up_refusal_names_the_path_the_variable_and_the_way_out(
    home, monkeypatch, tmp_path
):
    monkeypatch.setenv(token.TOKEN_FILE_ENV, str(tmp_path / "t"))

    refusal = token.bind_refusal("0.0.0.0")

    joined = " ".join((str(refusal), *refusal.hints))
    assert str(tmp_path / "t") in joined
    assert token.TOKEN_FILE_ENV in joined
    assert "FUSION_MCP_HOST" in joined


# ---------------------------------------------------------------------------
# The comparison
# ---------------------------------------------------------------------------


def test_the_right_token_is_accepted():
    assert token.presented_ok(_HEX, _HEX) is True


@pytest.mark.parametrize(
    "presented",
    [
        "b" * 64,  # the same length, a different value
        _HEX[:-1],  # shorter
        _HEX + "a",  # longer
        "",
        None,
        123,
        b"a" * 64,  # bytes are not the str the frame carries
        "ü" * 64,  # non-ASCII: compare_digest raises TypeError on these
    ],
)
def test_nothing_but_the_right_token_is_accepted(presented):
    assert token.presented_ok(presented, _HEX) is False


def test_a_token_is_compared_in_constant_time():
    """The reason this is a function: no ``==`` at the call site to regress."""
    source = Path(token.__file__).read_text(encoding="utf-8")

    assert "hmac.compare_digest" in source
    assert "== expected" not in source


# ---------------------------------------------------------------------------
# The refusals
# ---------------------------------------------------------------------------


def test_the_wire_refusal_names_the_file_the_variable_and_the_flag(home, monkeypatch):
    monkeypatch.setenv(token.TOKEN_FILE_ENV, str(Path("~").expanduser() / "t"))

    refusal = token.token_refusal()

    assert refusal.error_kind == "UNAUTHORIZED"
    assert refusal.error_kind in addon_hints._KNOWN_KINDS
    joined = " ".join((str(refusal), *refusal.hints))
    assert "--init-token" in joined
    assert token.TOKEN_FILE_ENV in joined
    assert token.TOKEN_ENV in joined


def test_the_wire_refusal_does_not_distinguish_missing_from_wrong():
    """One sentence for every fault, so a probe learns nothing it did not know.

    The refusal is built per connection with no argument, which is what makes that
    structural rather than a promise: there is no fault flag to leak.
    """
    assert str(token.token_refusal()) == str(token.token_refusal())


# ---------------------------------------------------------------------------
# Writing the token
# ---------------------------------------------------------------------------


def test_writing_creates_a_32_byte_hex_token(home):
    status, message = token.write_token()

    path = home / token.TOKEN_FILENAME
    assert status == 0
    assert str(path) in message
    written = path.read_text(encoding="utf-8").strip()
    assert len(written) == 64
    assert all(character in "0123456789abcdef" for character in written)


@pytest.mark.skipif(os.name == "nt", reason="Windows reports no POSIX mode bits")
def test_the_written_file_is_readable_by_its_owner_only(home):
    token.write_token()

    mode = stat.S_IMODE((home / token.TOKEN_FILENAME).stat().st_mode)
    assert mode == 0o600, oct(mode)


def test_an_existing_token_is_not_overwritten_without_force(home):
    path = _write(home / token.TOKEN_FILENAME, _HEX)

    status, message = token.write_token()

    assert status == 1
    assert "--force" in message
    assert path.read_text(encoding="utf-8") == _HEX, "the existing secret was lost"


def test_force_replaces_the_existing_token(home):
    path = _write(home / token.TOKEN_FILENAME, _HEX)

    status, _message = token.write_token(force=True)

    assert status == 0
    assert path.read_text(encoding="utf-8") != _HEX


def test_a_missing_directory_is_reported_rather_than_created(home):
    """Creating parents silently puts a secret where the operator did not ask for it."""
    status, message = token.write_token(home / "nope" / "token")

    assert status == 1
    assert str(home / "nope") in message


# ---------------------------------------------------------------------------
# The flag that writes it
# ---------------------------------------------------------------------------


def test_the_init_token_flag_writes_the_file_and_exits_zero(home):
    result = CliRunner().invoke(main, ["--init-token"])

    assert result.exit_code == 0, result.output
    assert (home / token.TOKEN_FILENAME).is_file()
    assert result.output.strip(), "the flag must say where it wrote the token"


def test_the_init_token_flag_refuses_to_replace_a_secret(home):
    _write(home / token.TOKEN_FILENAME, _HEX)

    result = CliRunner().invoke(main, ["--init-token"])

    assert result.exit_code == 1
    assert "--force" in result.output
    assert (home / token.TOKEN_FILENAME).read_text(encoding="utf-8") == _HEX


def test_the_force_flag_replaces_it(home):
    _write(home / token.TOKEN_FILENAME, _HEX)

    result = CliRunner().invoke(main, ["--init-token", "--force"])

    assert result.exit_code == 0, result.output
    assert (home / token.TOKEN_FILENAME).read_text(encoding="utf-8") != _HEX


def test_force_without_init_token_is_a_usage_error(home):
    """Same rule ``--addin-dir`` follows: a flag that would do nothing is refused."""
    result = CliRunner().invoke(main, ["--force"])

    assert result.exit_code == 2
    assert "--init-token" in result.output


# ---------------------------------------------------------------------------
# One copy
# ---------------------------------------------------------------------------


def test_the_package_reads_the_add_ins_objects():
    from autodesk_fusion_mcp import _canonical

    canonical = _canonical.load("token")

    assert package_token.read_token is canonical.read_token
    assert package_token.presented_ok is canonical.presented_ok
    assert package_token.TOKEN_FILENAME is canonical.TOKEN_FILENAME


def test_the_add_in_judges_the_bind_before_it_builds_a_server():
    """The refusal branch returns before a server exists, so no port is held.

    ``run()`` needs Fusion, so this is a source read: the property is the ordering of
    two statements - ``bind_token(host)`` judged first, and the refusal returning before
    ``AutodeskFusionMCPServer`` is constructed with the token it resolved.
    """
    source = (REPO_ROOT / "addon" / "AutodeskFusionMCP.py").read_text(encoding="utf-8")
    judged = source.index("bind_token(host)")
    built = source.index("AutodeskFusionMCPServer(")

    assert judged < built, "the bind must be judged before a server is built"
    branch = source[judged:built]
    assert "return" in branch, "a refused start must not reach the server"
    assert "messageBox" in branch, "the operator reads it in a message box"
    assert "token=socket_token" in source, "the resolved token arming the gate"
