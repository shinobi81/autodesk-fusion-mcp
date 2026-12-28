"""The secret in front of the add-in's listeners: where it lives, refusals, writing it.

One shared secret for one trusted LAN (#253, #303).  The module under test is
canonical in the add-in (`addon/server/token.py`) and adopted by the package
(`src/autodesk_fusion_mcp/_token.py`), so these tests are the contract for both ends:
the filename, the two environment variables, the comparison and the refusal factories.

The comparison is the security-relevant part, and the reasons it is a function rather
than an ``==`` at the call site are all covered here: ``hmac.compare_digest`` raises on
a value that is not a string and on a non-ASCII one, and the socket accepts anything a
client can frame.
"""

from __future__ import annotations

import ast
import inspect
import os
import stat
from pathlib import Path

import pytest
from click.testing import CliRunner

from addon.server import hints as addon_hints
from addon.server import token
from autodesk_fusion_mcp.server import main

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
    """``FUSION_MCP_TOKEN=""`` falls through to the file, which may hold a secret."""
    _write(home / token.TOKEN_FILENAME, _HEX)
    monkeypatch.setenv(token.TOKEN_ENV, "")

    assert token.read_token() == _HEX

    monkeypatch.setenv(token.TOKEN_ENV, "   ")
    assert token.read_token() == _HEX


def test_a_missing_file_reads_as_not_configured(home):
    assert token.read_token() is None


def test_a_file_that_is_not_utf8_reads_as_not_configured(home, caplog):
    """UTF-16 with a byte-order mark is what a copied token file often is.

    ``UnicodeDecodeError`` is a ``ValueError``, not an ``OSError``: uncaught it reached
    the add-in's start-up handler as a codec traceback instead of the ``--init-token``
    sentence - on loopback too, where the file is irrelevant - and the client's every
    call answered "Make sure Fusion is running".
    """
    (home / token.TOKEN_FILENAME).write_bytes(b"\xff\xfea\x00b\x00")

    with caplog.at_level("WARNING", logger="autodeskfusionmcp.token"):
        assert token.read_token() is None

    assert any(
        "Cannot read the token file" in record.message for record in caplog.records
    )


def test_an_unreadable_file_is_reported_and_reads_as_not_configured(home, caplog):
    """A directory where the token should be is a misconfiguration, not a secret."""
    (home / token.TOKEN_FILENAME).mkdir()

    with caplog.at_level("WARNING", logger="autodeskfusionmcp.token"):
        assert token.read_token() is None

    assert any(
        "Cannot read the token file" in record.message for record in caplog.records
    ), "a file that cannot be read must be logged, not silently ignored"


# ---------------------------------------------------------------------------
# What a bind is allowed to do
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "host", ["127.0.0.1", "127.0.0.2", "localhost", "::1", "LOCALHOST"]
)
def test_loopback_needs_no_token(home, host):
    """No existing single-machine install changes behaviour.

    ``127.0.0.2`` is in the parametrize because the whole of ``127.0.0.0/8`` is
    loopback: a set of literals would have refused to start a bind that worked before.
    """
    assert token.bind_token(host) == (None, None)


@pytest.mark.parametrize("host", ["0.0.0.0", "10.0.0.1", "example.com", ""])
def test_a_name_that_is_not_local_is_not_loopback(home, host):
    assert token.is_loopback(host) is False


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


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2", "localhost", "::1"])
def test_http_loopback_without_a_token_needs_none(home, host):
    assert token.http_bind_token(host) == (None, None)


def test_http_loopback_with_a_token_requires_it(home):
    _write(home / token.TOKEN_FILENAME, _HEX)

    assert token.http_bind_token("127.0.0.1") == (_HEX, None)


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.42"])
def test_http_non_loopback_with_a_token_starts_and_requires_it(home, host):
    _write(home / token.TOKEN_FILENAME, _HEX)

    assert token.http_bind_token(host) == (_HEX, None)


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.42", "fusion-box"])
def test_http_non_loopback_without_a_token_is_refused(home, host):
    configured, refusal = token.http_bind_token(host)

    assert configured is None
    assert refusal is not None
    assert refusal.error_kind == "UNAUTHORIZED"
    assert host in str(refusal)
    assert "--init-token" in str(refusal)
    joined = " ".join((str(refusal), *refusal.hints))
    assert "FUSION_MCP_HTTP_HOST" in joined
    assert "Bearer" in joined


def test_http_bind_token_can_be_judged_from_a_mapping(home):
    assert token.http_bind_token("0.0.0.0", {token.TOKEN_ENV: _HEX}) == (
        _HEX,
        None,
    )

    configured, refusal = token.http_bind_token("0.0.0.0", {})
    assert configured is None
    assert refusal is not None
    assert str(refusal) == str(token.http_bind_refusal("0.0.0.0"))
    assert token.http_bind_token("127.0.0.1", {}) == (None, None)


def test_bind_policy_resolves_both_surfaces_from_one_token(home):
    assert token.bind_policy("127.0.0.1", None) == (None, None)
    assert token.bind_policy("0.0.0.0", _HEX) == (_HEX, None)
    assert token.bind_policy("127.0.0.1", _HEX) == (_HEX, None)
    assert token.bind_policy("127.0.0.1", None, http=True) == (None, None)
    assert token.bind_policy("0.0.0.0", _HEX, http=True) == (_HEX, None)

    for blank in ("", "   "):
        assert token.bind_policy("127.0.0.1", blank) == (None, None)
        configured, refusal = token.bind_policy("0.0.0.0", blank)
        assert configured is None
        assert refusal is not None
        assert refusal.error_kind == "UNAUTHORIZED"
        assert refusal.hints == token.bind_refusal("0.0.0.0").hints
        configured, refusal = token.bind_policy("0.0.0.0", blank, http=True)
        assert configured is None
        assert refusal is not None
        assert refusal.error_kind == "UNAUTHORIZED"
        assert refusal.hints == token.http_bind_refusal("0.0.0.0").hints

    configured, refusal = token.bind_policy("0.0.0.0", None)
    assert configured is None
    assert refusal is not None
    assert str(refusal) == str(token.bind_refusal("0.0.0.0"))
    assert refusal.error_kind == token.bind_refusal("0.0.0.0").error_kind
    assert refusal.hints == token.bind_refusal("0.0.0.0").hints

    configured, refusal = token.bind_policy("0.0.0.0", None, http=True)
    assert configured is None
    assert refusal is not None
    assert str(refusal) == str(token.http_bind_refusal("0.0.0.0"))
    assert refusal.error_kind == "UNAUTHORIZED"
    assert refusal.hints == token.http_bind_refusal("0.0.0.0").hints


def test_the_http_start_up_refusal_names_the_http_variable_and_way_out(
    home, monkeypatch, tmp_path
):
    monkeypatch.setenv(token.TOKEN_FILE_ENV, str(tmp_path / "t"))

    refusal = token.http_bind_refusal("0.0.0.0")
    joined = " ".join((str(refusal), *refusal.hints))

    assert refusal.error_kind == "UNAUTHORIZED"
    assert str(tmp_path / "t") in joined
    assert token.TOKEN_FILE_ENV in joined
    assert f"{token.TOKEN_ENV} overrides" in joined
    assert "FUSION_MCP_HTTP_HOST" in joined
    assert "--init-token" in joined
    assert "Bearer" in joined
    assert "HTTP clients both read" not in joined
    assert "configure the HTTP client" in joined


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
    """The reason this is a function: no ``==`` at the call site to regress.

    Read from the AST rather than by searching for one spelling, because
    ``expected == presented`` compares as badly as the other order.
    """
    source = Path(token.__file__).read_text(encoding="utf-8")
    assert "hmac.compare_digest" in source

    tree = ast.parse(source)
    compared = {
        ast.unparse(node)
        for node in ast.walk(tree)
        if isinstance(node, ast.Compare)
        and any(isinstance(operator, ast.Eq) for operator in node.ops)
        and {"presented", "expected"}
        <= {name.id for name in ast.walk(node) if isinstance(name, ast.Name)}
    }
    assert compared == set(), compared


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
    assert f"{token.TOKEN_ENV} overrides" in joined
    assert str(Path.home()) not in joined


def test_the_wire_refusal_takes_no_fault_to_distinguish():
    """One sentence for every fault, so a probe learns nothing it did not know.

    What makes that structural is the signature: there is no argument a caller could
    use to ask for this fault or that one.  Asserting two calls agree would pass for
    any implementation, including one that took a flag and ignored it here.
    """
    assert inspect.signature(token.token_refusal).parameters == {}


def test_the_http_wire_refusal_names_bearer_and_does_not_leak_the_home_path(home):
    refusal = token.http_token_refusal()
    joined = " ".join((str(refusal), *refusal.hints))

    assert refusal.error_kind == "UNAUTHORIZED"
    assert "--init-token" in joined
    assert "Authorization: Bearer" in joined
    assert f"{token.TOKEN_ENV} on the add-in supplies" in joined
    assert f"{token.TOKEN_FILE_ENV} overrides" in joined
    assert str(Path.home()) not in joined
    assert "socket token" not in str(refusal)
    assert inspect.signature(token.http_token_refusal).parameters == {}


# ---------------------------------------------------------------------------
# Writing the token
# ---------------------------------------------------------------------------


class _OsProxy:
    """The real ``os`` module, with the named attributes replaced.

    ``token.os`` *is* ``os``, so patching an attribute on it changes that function for
    everything running in the process - including the rest of the suite for the
    duration of one test.  A proxy keeps the patch inside the module under test while
    everything it does not override (``environ``, ``name``, the ``O_*`` flags) is the
    real thing, so the test exercises production's own logic rather than a stub's.
    """

    def __init__(self, **overrides):
        self._overrides = overrides

    def __getattr__(self, name):
        if name in self._overrides:
            return self._overrides[name]
        return getattr(os, name)


def _token_os(monkeypatch, **overrides) -> None:
    monkeypatch.setattr(token, "os", _OsProxy(**overrides))


class _RefusingHandle:
    """A file object whose write fails the way a full disk does.

    It owns the descriptor the way a real file object does: ``__exit__`` closes it
    through the *real* ``os.close``, so a test that also records ``token.os.close`` can
    tell production's closes from the file object's.
    """

    def __init__(self, descriptor: int):
        self._descriptor = descriptor

    def __enter__(self) -> "_RefusingHandle":
        return self

    def __exit__(self, *_exc) -> None:
        # None, not False: a falsy answer lets the write's OSError reach
        # ``write_token``, which is the arm this stand-in exists to drive.
        os.close(self._descriptor)
        return None

    def write(self, _text: str) -> int:
        raise OSError("no space left on device")


def _recording_close(closed: list[int]):
    """``os.close`` that records the descriptor and then closes it for real.

    Recording alone would leak the fd the test is about, and closing alone could not
    prove production closed it - the two together pin both facts.
    """

    def close(descriptor: int) -> None:
        closed.append(descriptor)
        os.close(descriptor)

    return close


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


def test_a_platform_that_will_not_wrap_the_descriptor_is_reported(
    home, monkeypatch, tmp_path
):
    """``os.fdopen`` raising after the create answers a sentence, not a traceback.

    This is the arm where the descriptor is still ours: the stand-in below keeps
    ``os.close`` real, so failing to wrap it would leak an fd as well as go
    unreported.
    """

    def refuses(*args, **kwargs):
        raise OSError("too many open files")

    closed: list[int] = []
    _token_os(monkeypatch, fdopen=refuses, close=_recording_close(closed))

    status, message = token.write_token(tmp_path / "token")

    assert status == 1
    assert "Cannot write" in message
    assert str(tmp_path / "token") in message
    assert closed, "the descriptor this arm owns must be closed, not leaked"


def test_a_write_that_fails_after_the_open_is_reported(home, monkeypatch):
    """The other arm: the file object owns the descriptor, so nothing re-closes it.

    Reaching for ``os.close`` on this path would close a descriptor the ``with`` block
    already closed - and, if another thread had opened a file in between, its file.
    """
    closed: list[int] = []
    _token_os(
        monkeypatch,
        fdopen=lambda descriptor, *args, **kwargs: _RefusingHandle(descriptor),
        close=_recording_close(closed),
    )

    status, message = token.write_token()

    assert status == 1
    assert "Cannot write" in message
    assert closed == [], "the file object owns this descriptor; production closed it"


def test_a_mode_the_platform_refuses_is_logged_not_raised(home, monkeypatch, caplog):
    """Windows has no POSIX bits; a ``chmod`` that fails must not lose the token.

    The file is already written and is the secret the operator asked for, so the refusal
    is a warning: returning 1 would tell them the write failed when it did not.
    """

    def refuses(*args, **kwargs):
        raise OSError("operation not permitted")

    _token_os(monkeypatch, chmod=refuses)

    with caplog.at_level("WARNING", logger="autodeskfusionmcp.token"):
        status, _message = token.write_token()

    assert status == 0
    assert "Cannot set mode" in caplog.text
    assert (home / token.TOKEN_FILENAME).is_file()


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
# The add-in's start-up refusal
# ---------------------------------------------------------------------------


class _RecordingUI:
    """Fusion's ``userInterface``, or the one method ``run()`` calls on it."""

    def __init__(self):
        self.boxes: list[str] = []

    def messageBox(self, text: str) -> None:
        self.boxes.append(text)


#: What the recording constructor returns, so a construction is visible in the
#: add-in's own global: ``None`` would leave ``_server`` None either way.
_BUILT = object()


def test_run_refuses_a_public_bind_without_a_token(
    monkeypatch, tmp_path, clean_logging
):
    """The refusal the operator sees, driven through ``run()`` rather than read.

    ``run()`` is importable outside Fusion by design, and the fake API supplies
    ``userInterface``, so this branch is behaviour and not a source shape.  It pins the
    three things that matter: the message box carries the sentence naming the flag, no
    server is constructed (a refused start holds no port), and the add-in records no
    server at all.

    ``run()`` writes its own globals, so they are ``monkeypatch``'d first and restored
    whatever it leaves behind; ``clean_logging`` owns the handlers and the level
    ``configure()`` installs.
    """
    from addon import AutodeskFusionMCP as addin
    from addon.server import fusion_api, socket_server
    from tests.fakes.runtime import fake_runtime

    ui = _RecordingUI()
    built: list[dict] = []
    monkeypatch.setattr("addon.server.LOG_PATH", str(tmp_path / "log"))
    monkeypatch.setenv("FUSION_MCP_HOST", "0.0.0.0")
    monkeypatch.delenv(token.TOKEN_ENV, raising=False)
    monkeypatch.setenv(token.TOKEN_FILE_ENV, str(tmp_path / "absent"))
    for name in ("_app", "_ui", "_log", "_server", "_bridge", "_handler"):
        monkeypatch.setattr(addin, name, None)
    # A constructor that records instead of binding: the assertion is that it never
    # runs, which no listener on this machine could show.
    monkeypatch.setattr(
        socket_server,
        "AutodeskFusionMCPServer",
        lambda *args, **kwargs: built.append(kwargs) or _BUILT,
    )

    with fake_runtime():
        fusion_api.core.Application.get().userInterface = ui
        addin.run(None)

    assert built == [], "a refused start must not construct a server"
    assert addin._server is None, "a construction would have left the sentinel here"
    assert len(ui.boxes) == 1, ui.boxes
    assert "--init-token" in ui.boxes[0]
    assert token.TOKEN_FILE_ENV in ui.boxes[0]
