"""Parity between the two transports that share the canonical dispatch layer.

``server._send`` and ``StreamableHTTPServer._send_command`` keep their own delivery
and return conventions, but the argument filter, schema gate, in-process
``report_issue`` interception, journal and failure envelopes live once, in
``addon/server/dispatch.py``.  These tests drive both adapters over the shared cases
and compare what they answer and what they journal.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from addon.server import http_server as addon_http
from addon.server import reporting as addon_reporting
from addon.server.http_server import StreamableHTTPServer
from autodesk_fusion_mcp import reporting, server
from autodesk_fusion_mcp.errors import FusionError
from autodesk_fusion_mcp.mock import mock_command

_ENVELOPE_KEYS = ("ok", "error_kind", "error_message", "hints")


class _Bridge:
    """A recording bridge that can answer a fixed reply or build one per command."""

    def __init__(self, reply: dict | Callable[[dict], dict] | None = None):
        self.commands: list[dict] = []
        self.reply: dict | Callable[[dict], dict] = (
            reply if reply is not None else {"status": "success", "result": {}}
        )

    def submit(self, command: dict, timeout: float = 30.0) -> dict:
        self.commands.append(command)
        if isinstance(self.reply, dict):
            return self.reply
        return self.reply(command)


def _mock_bridge() -> _Bridge:
    return _Bridge(
        reply=lambda command: {
            "status": "success",
            "result": mock_command(command["type"], command.get("params") or {}),
        }
    )


def _addon_call(
    bridge: _Bridge, name: str, params: dict
) -> tuple[dict | None, dict | None]:
    return StreamableHTTPServer(bridge)._send_command(name, params)


def _journals() -> tuple[list[dict], list[dict]]:
    return (
        [
            {k: v for k, v in entry.items() if k != "ts"}
            for entry in reporting.journal()
        ],
        [
            {k: v for k, v in entry.items() if k != "ts"}
            for entry in addon_reporting.journal()
        ],
    )


@pytest.fixture(autouse=True)
def _clean_sessions():
    reporting.reset_session()
    addon_reporting.reset_session()
    yield
    reporting.reset_session()
    addon_reporting.reset_session()


@pytest.mark.parametrize(
    ("name", "params"),
    [
        ("ping", None),
        ("draw_rectangle", {"width": 1, "height": 1, "sketch_name": None}),
        ("draw_rectangle", {"width": 1, "height": 1, "sketch_nam": None}),
        ("draw_rectangle", {"width": None, "height": 1}),
        ("extrude", {"height": 1.0, "direction": "both"}),
    ],
)
def test_filter_and_gate_parity(name, params):
    package_result = server._send("mock", name, params)
    bridge = _mock_bridge()
    addon_params = {} if params is None else params
    addon_result, error = _addon_call(bridge, name, addon_params)

    assert error is None
    assert addon_result == package_result
    package_journal, addon_journal = _journals()
    assert addon_journal == package_journal
    if params is None:
        assert bridge.commands == [{"type": "ping", "params": {}}]


def test_report_issue_interception_parity():
    package_result = server._send("mock", "report_issue", {})
    bridge = _Bridge()
    addon_result, error = _addon_call(bridge, "report_issue", {})

    assert error is None
    assert addon_result is not None
    assert bridge.commands == []
    assert package_result["draft"] is True
    assert addon_result["draft"] is True
    assert package_result["title"] == addon_result["title"]
    assert package_result["steps"] == addon_result["steps"]
    assert reporting.journal() == []
    assert addon_reporting.journal() == []


def test_report_issue_failure_parity(monkeypatch):
    def explode(*_args, **_kwargs):
        raise RuntimeError("draft boom")

    monkeypatch.setattr(reporting, "handle", explode)
    monkeypatch.setattr(addon_reporting, "handle", explode)
    package_result = server._send("mock", "report_issue", {})
    bridge = _Bridge()
    addon_result, error = _addon_call(bridge, "report_issue", {})

    assert error is None
    assert addon_result is not None
    assert bridge.commands == []
    for key in _ENVELOPE_KEYS:
        assert addon_result[key] == package_result[key]
    assert "RuntimeError: draft boom" in package_result["traceback"]
    assert "RuntimeError: draft boom" in addon_result["traceback"]
    assert reporting.journal() == []
    assert addon_reporting.journal() == []


def test_refused_report_issue_is_not_journaled_on_either_transport(monkeypatch):
    refused = {
        "ok": False,
        "error_kind": "INVALID_INPUT",
        "error_message": "summary is required",
        "hints": ["say what went wrong"],
        "traceback": "",
    }
    monkeypatch.setattr(server, "_schema_refusal", lambda *_: dict(refused))
    monkeypatch.setattr(
        addon_http._schema_gate, "schema_refusal", lambda *_: dict(refused)
    )

    package_result = server._send("mock", "report_issue", {})
    addon_result, error = _addon_call(_Bridge(), "report_issue", {})

    assert error is None
    assert addon_result == package_result == refused
    assert reporting.journal() == []
    assert addon_reporting.journal() == []


def test_delivery_error_journal_and_envelope_parity(monkeypatch):
    error_kind = "REGEN_FAILED"
    message = "boom"
    hints = ["try again"]
    traceback_text = "Traceback (most recent call last):\n  boom"

    def broken(*_args, **_kwargs):
        raise FusionError(message, error_kind, hints, traceback_text)

    monkeypatch.setattr(server, "_deliver", broken)
    with pytest.raises(FusionError) as raised:
        server._send("mock", "ping", None)
    package_journal, _ = _journals()

    bridge = _Bridge(
        reply={
            "status": "error",
            "error_kind": error_kind,
            "message": message,
            "hints": hints,
            "traceback": traceback_text,
        }
    )
    result, error = _addon_call(bridge, "ping", {})

    assert result is None
    assert error is not None
    assert error == {
        "error_kind": error_kind,
        "error_message": message,
        "hints": hints,
        "traceback": traceback_text,
    }
    assert raised.value.error_kind == error["error_kind"]
    assert str(raised.value) == error["error_message"]
    assert raised.value.hints == error["hints"]
    assert raised.value.traceback == error["traceback"]
    _, addon_journal = _journals()
    assert addon_journal == package_journal


def test_success_journal_parity():
    package_result = server._send("mock", "get_scene_info", None)
    addon_result, error = _addon_call(_mock_bridge(), "get_scene_info", {})

    assert error is None
    assert addon_result == package_result
    package_journal, addon_journal = _journals()
    assert addon_journal == package_journal
    assert addon_journal[-1]["ok"] is True
    assert "bodies" not in addon_journal[-1]
