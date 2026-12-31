"""The add-in entry point starts once per Fusion process, even with duplicate rows."""

from __future__ import annotations

import sys
from typing import Any

from addon import AutodeskFusionMCP as addin
from addon.server import token
from tests.fakes.runtime import fake_runtime

_BUILT: list[Any] = []


class _FakeHTTP:
    def __init__(self, bridge, host, port, token=None):
        self.host = host
        self.port = port
        self.token = token
        self.stopped = False
        _BUILT.append(self)

    def start(self):
        return True

    def stop(self):
        self.stopped = True


def test_a_second_run_without_stop_is_a_no_op_and_stop_releases_ownership(
    monkeypatch, tmp_path, clean_logging
):
    _BUILT.clear()
    monkeypatch.setattr("addon.server.LOG_PATH", str(tmp_path / "log"))
    monkeypatch.delenv("FUSION_MCP_HTTP_HOST", raising=False)
    monkeypatch.delenv("FUSION_MCP_HTTP_PORT", raising=False)
    monkeypatch.delenv(token.TOKEN_ENV, raising=False)
    monkeypatch.setenv(token.TOKEN_FILE_ENV, str(tmp_path / "absent"))
    monkeypatch.setattr("addon.server.http_server.StreamableHTTPServer", _FakeHTTP)
    for name in ("_app", "_ui", "_log", "_http_server", "_bridge", "_handler"):
        monkeypatch.setattr(addin, name, None)
    if hasattr(sys, "_autodesk_fusion_mcp_owner"):
        delattr(sys, "_autodesk_fusion_mcp_owner")

    with fake_runtime():
        addin.run(None)
        addin.run(None)
        assert len(_BUILT) == 1

        addin.stop(None)
        assert not hasattr(sys, "_autodesk_fusion_mcp_owner")
        addin.run(None)
        assert len(_BUILT) == 2
        addin.stop(None)


def test_a_non_owner_stop_does_not_clear_the_owner_marker(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(sys, "_autodesk_fusion_mcp_owner", sentinel, raising=False)
    for name in ("_app", "_ui", "_log", "_http_server", "_bridge", "_handler"):
        monkeypatch.setattr(addin, name, None)

    addin.stop(None)

    assert sys._autodesk_fusion_mcp_owner is sentinel
