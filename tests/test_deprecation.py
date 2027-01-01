"""The 0.24.0 removal cannot silently come back or lose its HTTP endpoint.

0.23.0 deprecated the legacy TCP socket and the socket-backed stdio sidecar for one
minor; 0.24.0 removes them. This module pins that removal: the files are gone, the CLI
rejects the removed mode with the HTTP endpoint named, a bare invocation starts no
server, and no tracked page or source still advertises the removed transport outside
the history records that document the migration.
"""

from __future__ import annotations

import pathlib
import re
import subprocess

import pytest
from click.testing import CliRunner

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
ENDPOINT = "http://127.0.0.1:9877/mcp"
REMOVAL = "0.24.0"
THIS_FILE = "tests/test_deprecation.py"

#: Documents that record what past releases said, and the guard itself (which has to
#: spell the removed terms to forbid them). Everything else is live source or docs.
HISTORY_DOCUMENTS = {
    "CHANGELOG.md",
    "docs/DEPRECATIONS.md",
    THIS_FILE,
}

REMOVED_PATHS = (
    "addon/server/socket_server.py",
    "src/autodesk_fusion_mcp/connection.py",
    "tests/test_connection.py",
    "tests/test_addon_socket.py",
    "devcontainer/fusion-mcp-wrapper.sh",
    "fuzz/fuzz_socket_framing.py",
    "fuzz/_bridge.py",
)

#: Each phrase would tell a reader the removed transport is still available.
FORBIDDEN = (
    "--mode socket",
    "--mode=socket",
    "FusionConnection",
    "FUSION_MCP_HOST",
    "FUSION_MCP_PORT",
    "socket_server",
    "legacy TCP",
)

#: The one live line allowed to name the removed flag: the CLI's own rejection
#: message, which exists so a stale invocation says what replaced it.
ALLOWED_REMOVAL_LINES = {
    "src/autodesk_fusion_mcp/server.py": "--mode socket was removed in 0.24.0",
}

#: Word-bounded so an unrelated number or hash containing 9876 is not a finding.
PORT_PATTERN = re.compile(r"\b9876\b")


def _read(relative: str) -> str:
    return (REPO_ROOT / relative).read_text(encoding="utf-8")


def _tracked_files() -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert listed.returncode == 0, listed.stderr
    return [path for path in listed.stdout.split("\0") if path]


def _forbidden_findings(relative: str, text: str) -> list[str]:
    """Every live line naming the removed transport, as ``path:line: phrase``."""
    findings: list[str] = []
    allowed = ALLOWED_REMOVAL_LINES.get(relative)
    for number, line in enumerate(text.splitlines(), start=1):
        lowered = line.lower()
        for phrase in FORBIDDEN:
            if phrase.lower() in lowered:
                if phrase == "--mode socket" and allowed and allowed in line:
                    continue
                findings.append(f"{relative}:{number}: still names {phrase!r}")
        if PORT_PATTERN.search(line):
            findings.append(f"{relative}:{number}: still names port 9876")
    return findings


@pytest.mark.parametrize("relative", REMOVED_PATHS)
def test_the_removed_transport_files_are_gone(relative: str):
    assert not (REPO_ROOT / relative).exists(), (
        f"{relative} is part of the removed legacy transport and must not return"
    )


def test_the_guard_flags_a_live_advertisement_and_allows_only_the_cli_refusal():
    assert _forbidden_findings("README.md", "run --mode socket to connect") != []
    assert _forbidden_findings("README.md", "run --mode=socket to connect") != []
    assert _forbidden_findings("README.md", "connect to 9876") != []
    assert _forbidden_findings("uv.lock", "hash 198760") == []
    assert (
        _forbidden_findings("src/autodesk_fusion_mcp/server.py", "--mode socket") != []
    )
    assert (
        _forbidden_findings(
            "src/autodesk_fusion_mcp/server.py",
            '            "--mode socket was removed in 0.24.0: the Fusion add-in',
        )
        == []
    )
    assert (
        _forbidden_findings(
            "README.md",
            "--mode socket was removed in 0.24.0",
        )
        != []
    )
    mixed = _forbidden_findings(
        "src/autodesk_fusion_mcp/server.py",
        "--mode socket was removed in 0.24.0; use --mode=socket instead",
    )
    assert mixed == ["src/autodesk_fusion_mcp/server.py:1: still names '--mode=socket'"]


def test_no_tracked_source_or_doc_advertises_the_removed_transport():
    """History pages may narrate the removal; no other page may advertise it."""
    offenders: list[str] = []
    for relative in _tracked_files():
        if relative in HISTORY_DOCUMENTS:
            continue
        path = REPO_ROOT / relative
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError, OSError:
            continue
        offenders.extend(_forbidden_findings(relative, text))

    assert offenders == [], "; ".join(offenders)


@pytest.mark.parametrize(
    "relative",
    (
        "README.md",
        "AGENTS.md",
        "CONTRIBUTING.md",
        "docs/ARCHITECTURE.md",
        "docs/DEPRECATIONS.md",
        "docs/TESTING.md",
        "SECURITY.md",
        "llms.txt",
        "devcontainer/README.md",
        "scripts/install-addon.sh",
    ),
)
def test_live_pages_name_the_http_endpoint(relative: str):
    text = _read(relative)
    assert ENDPOINT in text or "9877/mcp" in text, (
        f"{relative} must name the Streamable HTTP endpoint"
    )


def test_deprecation_doc_keeps_the_023_migration_note_as_history():
    doc = _read("docs/DEPRECATIONS.md")
    assert "0.23.0" in doc
    assert REMOVAL in doc
    assert ENDPOINT in doc
    assert "--mode socket" in doc, "the history must say what was removed"
    assert "9876" in doc, "the history must say what port was removed"
    assert "--mode mock" in doc


def test_readme_client_section_defaults_to_the_lazy_stdio_proxy():
    readme = _read("README.md")
    quick_start = readme.split("## What it can do", 1)[0]
    assert ENDPOINT in quick_start
    assert "--install-addon" in quick_start
    client_section = readme.split("### Your MCP client", 1)[1].split("### Across", 1)[0]
    default_part = client_section.split("Zero-process alternative", 1)[0]
    client_code = "".join(default_part.split("```")[1::2])
    assert "uvx autodesk-fusion-mcp --mode proxy" in client_code
    assert (
        "claude mcp add autodesk-fusion-mcp -- uvx autodesk-fusion-mcp --mode proxy"
        in client_code
    )
    assert '"command": "uvx"' in client_code
    assert '"args": ["autodesk-fusion-mcp", "--mode", "proxy"]' in client_code
    assert ENDPOINT not in client_code
    # The raw HTTP URL stays documented as the zero-process alternative.
    assert '"type": "http"' in client_section
    assert "claude mcp add --transport http" in client_section
    assert '"url": "http://127.0.0.1:9877/mcp"' in client_section
    assert '"type": "stdio"' in client_code


def _clear_endpoint_env(monkeypatch) -> None:
    monkeypatch.delenv("FUSION_MCP_HTTP_HOST", raising=False)
    monkeypatch.delenv("FUSION_MCP_HTTP_PORT", raising=False)


def _block_server_start(monkeypatch, message: str) -> None:
    from autodesk_fusion_mcp import server

    class NoRun:
        def run(self, *args, **kwargs):
            pytest.fail("must not enter the stdio loop")

    monkeypatch.setattr(server, "build_server", lambda *a, **k: pytest.fail(message))
    monkeypatch.setattr(server, "anyio", NoRun())


@pytest.mark.parametrize(
    "args",
    [["--mode", "socket"], ["--mode=socket"]],
    ids=["separate", "equals"],
)
def test_socket_mode_is_rejected_with_the_http_endpoint_and_no_traceback(
    monkeypatch, args
):
    from autodesk_fusion_mcp import server

    _clear_endpoint_env(monkeypatch)
    _block_server_start(monkeypatch, "--mode socket must not start a server")
    result = CliRunner().invoke(server.main, args)

    assert result.exit_code == 2
    assert ENDPOINT in result.output
    assert "--mode proxy" in result.output
    assert "Traceback" not in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)


def test_no_mode_starts_no_server_and_names_the_http_endpoint(monkeypatch):
    from autodesk_fusion_mcp import server

    _clear_endpoint_env(monkeypatch)
    _block_server_start(monkeypatch, "no mode must not start a server")
    result = CliRunner().invoke(server.main, [])

    assert result.exit_code == 2
    assert ENDPOINT in result.output
    assert "--mode proxy" in result.output
    assert "no live stdio" not in result.output
    assert "Traceback" not in result.output


def test_an_unknown_mode_is_rejected_with_the_http_endpoint(monkeypatch):
    from autodesk_fusion_mcp import server

    _clear_endpoint_env(monkeypatch)
    _block_server_start(monkeypatch, "unknown mode must not start a server")
    result = CliRunner().invoke(server.main, ["--mode", "bogus"])

    assert result.exit_code == 2
    assert ENDPOINT in result.output
    assert "Traceback" not in result.output


def test_socket_mode_rejection_uses_the_configured_http_endpoint(monkeypatch):
    from autodesk_fusion_mcp import server

    _block_server_start(monkeypatch, "--mode socket must not start a server")
    monkeypatch.setenv("FUSION_MCP_HTTP_HOST", "10.0.0.5")
    monkeypatch.setenv("FUSION_MCP_HTTP_PORT", "9999")
    result = CliRunner().invoke(server.main, ["--mode", "socket"])

    assert result.exit_code == 2
    assert "http://10.0.0.5:9999/mcp" in result.output
