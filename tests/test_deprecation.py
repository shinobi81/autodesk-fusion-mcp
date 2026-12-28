"""The 0.23.0 migration window cannot silently lose its removal note or URL.

The CLI warning itself is asserted beside the CLI surface; this module guards the
documents so a later edit cannot re-advertise the deprecated stdio sidecar as the
default or drop the 0.24.0 removal note, and pins the tooling fate table that 0.23.x
tells readers to plan around.
"""

from __future__ import annotations

import pathlib

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
ENDPOINT = "http://127.0.0.1:9877/mcp"
REMOVAL = "0.24.0"


def _read(relative: str) -> str:
    return (REPO_ROOT / relative).read_text(encoding="utf-8")


def test_readme_quick_start_uses_http_and_keeps_the_install_step():
    readme = _read("README.md")
    quick_start = readme.split("## What it can do", 1)[0]

    assert ENDPOINT in quick_start
    assert "--install-addon" in quick_start
    assert "--mode socket" not in quick_start, (
        "the quick start must not advertise the deprecated stdio sidecar as a step"
    )


def test_readme_naming_the_deprecated_path_points_at_the_removal_and_url():
    readme = _read("README.md")

    assert "docs/DEPRECATIONS.md" in readme
    assert "--mode socket" in readme
    assert REMOVAL in readme
    assert ENDPOINT in readme
    client_section = readme.split("### Your MCP client", 1)[1].split("### Across", 1)[0]
    client_code = "".join(client_section.split("```")[1::2])
    assert '"type": "http"' in client_code
    assert "claude mcp add --transport http" in client_code
    assert '"url": "http://127.0.0.1:9877/mcp"' in client_code
    assert '"type": "stdio"' not in client_code
    assert '"command"' not in client_code
    assert "uvx" not in client_code
    assert "--mode socket" not in client_code


def test_deprecation_doc_carries_the_window_steps_and_tooling_fate():
    doc = _read("docs/DEPRECATIONS.md")

    for needle in (
        ENDPOINT,
        REMOVAL,
        "--mode socket",
        "--mode mock",
        "--install-addon",
        "FUSION_MCP_HTTP_HOST",
        "FUSION_MCP_HTTP_PORT",
        "Authorization: Bearer <token>",
    ):
        assert needle in doc, needle
    for tool in (
        "connection.py",
        "FusionConnection",
        "health_check.py",
        "reload_addin.py",
        "check_fusion_api.py",
        "install-addon.sh",
        "devcontainer/fusion-mcp-wrapper.sh",
        "docs/TESTING.md",
        "addon/server/socket_server.py",
        "src/autodesk_fusion_mcp/server.py",
        "fuzz/fuzz_socket_framing.py",
    ):
        assert tool in doc, f"the tooling fate table dropped {tool}"

    assert "**0.24.0** removes" in doc
    assert "the TCP socket" in doc


def test_architecture_agents_llms_and_tooling_pages_keep_the_http_default():
    for relative in (
        "docs/ARCHITECTURE.md",
        "AGENTS.md",
        "llms.txt",
        "docs/TESTING.md",
        "devcontainer/README.md",
        "scripts/install-addon.sh",
    ):
        text = _read(relative)
        assert ENDPOINT in text, f"{relative} does not name the HTTP endpoint"
        assert REMOVAL in text, f"{relative} does not name the removal release"
        assert "deprecated" in text.lower(), relative


def test_the_deprecated_command_warning_names_the_endpoint_and_removal(monkeypatch):
    from autodesk_fusion_mcp import server

    monkeypatch.delenv("FUSION_MCP_HTTP_HOST", raising=False)
    monkeypatch.delenv("FUSION_MCP_HTTP_PORT", raising=False)
    warning = server.socket_deprecation_warning()

    assert ENDPOINT in warning
    assert REMOVAL in warning
    assert "--mode socket" in warning
