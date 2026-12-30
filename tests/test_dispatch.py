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

from addon.server import dispatch as addon_dispatch
from addon.server import http_server as addon_http
from addon.server import reporting as addon_reporting
from addon.server.http_server import StreamableHTTPServer
from autodesk_fusion_mcp import _dispatch as package_dispatch
from autodesk_fusion_mcp import hints as package_hints
from autodesk_fusion_mcp import reporting, server
from autodesk_fusion_mcp.errors import FusionError
from autodesk_fusion_mcp.mock import mock_command

_ENVELOPE_KEYS = ("ok", "error_kind", "error_message", "hints")
_FAILURE_KEYS = (*_ENVELOPE_KEYS, "traceback")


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


class _RawBridge:
    """A bridge whose reply is not even an envelope object."""

    def __init__(self, reply: object):
        self.commands: list[dict] = []
        self.reply = reply

    def submit(self, command: dict, timeout: float = 30.0) -> object:
        self.commands.append(command)
        return self.reply


def _mock_bridge() -> _Bridge:
    return _Bridge(
        reply=lambda command: {
            "status": "success",
            "result": mock_command(command["type"], command.get("params") or {}),
        }
    )


def _addon_call(
    bridge: _Bridge | _RawBridge, name: str, params: dict | None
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
    ("name", "params", "refused", "expected_params", "expected_error"),
    [
        ("ping", None, False, {}, None),
        (
            "draw_rectangle",
            {"width": 1, "height": 1, "sketch_name": None},
            False,
            {"width": 1, "height": 1},
            None,
        ),
        (
            "draw_rectangle",
            {"width": 1, "height": 1, "sketch_nam": None},
            True,
            None,
            "sketch_nam",
        ),
        ("draw_rectangle", {"width": None, "height": 1}, True, None, "width"),
        ("extrude", {"height": 1.0, "direction": "both"}, True, None, "direction"),
    ],
)
def test_filter_and_gate_parity(name, params, refused, expected_params, expected_error):
    package_result = server._send("mock", name, params)
    bridge = _mock_bridge()
    addon_result, error = _addon_call(bridge, name, params)

    assert error is None
    assert addon_result is not None
    assert addon_result == package_result
    assert (package_result.get("ok") is False) is refused
    package_journal, addon_journal = _journals()
    assert addon_journal == package_journal
    if refused:
        assert bridge.commands == [], "a refused call must not reach delivery"
        assert expected_error in addon_result["error_message"]
    else:
        assert bridge.commands == [
            {"type": name, "params": expected_params},
        ]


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
    expected = {
        "ok": False,
        "error_kind": "INTERNAL_ERROR",
        "error_message": "draft boom",
        "hints": list(package_hints._KIND_HINTS["INTERNAL_ERROR"]),
    }
    for result in (package_result, addon_result):
        assert set(result) == set(_FAILURE_KEYS)
        assert {key: result[key] for key in _ENVELOPE_KEYS} == expected
        assert "RuntimeError: draft boom" in result["traceback"]
    assert reporting.journal() == []
    assert addon_reporting.journal() == []


def test_report_issue_mode_routing_parity(monkeypatch):
    """Pins the adapter's mode kwarg routing, not the filing itself."""

    package_calls: list[tuple[dict, dict]] = []
    addon_calls: list[tuple[dict, dict]] = []

    def package_handle(params, **kwargs):
        package_calls.append((dict(params), kwargs))
        return {"ok": True, "filed": False}

    def addon_handle(params, **kwargs):
        addon_calls.append((dict(params), kwargs))
        return {"ok": True, "filed": False}

    monkeypatch.setattr(reporting, "handle", package_handle)
    monkeypatch.setattr(addon_reporting, "handle", addon_handle)
    body = {"confirmed": True, "draft_id": "d1"}
    package_result = server._send("mock", "report_issue", body)
    bridge = _Bridge()
    addon_result, error = _addon_call(bridge, "report_issue", body)

    assert error is None
    assert package_result == {"ok": True, "filed": False}
    assert addon_result == {"ok": True, "filed": False}
    assert bridge.commands == []
    assert package_calls == [(body, {"mode": "mock"})]
    assert addon_calls == [(body, {})]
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


def test_refusal_journal_omits_traceback_even_when_refusal_carries_one(monkeypatch):
    refused = {
        "ok": False,
        "error_kind": "INVALID_INPUT",
        "error_message": "summary is required",
        "hints": ["say what went wrong"],
        "traceback": "Traceback (must not enter the journal)",
    }
    monkeypatch.setattr(server, "_schema_refusal", lambda *_: dict(refused))
    monkeypatch.setattr(
        addon_http._schema_gate, "schema_refusal", lambda *_: dict(refused)
    )

    package_result = server._send("mock", "ping", None)
    addon_result, error = _addon_call(_Bridge(), "ping", None)

    assert error is None
    assert addon_result == package_result == refused
    assert reporting.journal()[-1]["traceback"] == ""
    assert addon_reporting.journal()[-1]["traceback"] == ""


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
    assert package_journal[-1]["traceback"] == traceback_text
    _, addon_journal = _journals()
    assert addon_journal == package_journal
    assert addon_journal[-1]["traceback"] == traceback_text


def test_package_non_fusion_exception_journals_internal_error(monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("mock exploded")

    monkeypatch.setattr(server, "_deliver", broken)
    with pytest.raises(RuntimeError, match="mock exploded"):
        server._send("mock", "ping", None)

    entry = reporting.journal()[-1]
    assert entry["ok"] is False
    assert entry["error_kind"] == "INTERNAL_ERROR"
    assert entry["error_message"] == "mock exploded"
    assert entry["hints"] == []
    assert entry["traceback"] == ""


def test_addon_bridge_exception_returns_traceback_but_journals_without_it():
    def explode(_command):
        raise RuntimeError("no active design")

    bridge = _Bridge(reply=explode)
    result, error = _addon_call(bridge, "ping", {})

    assert result is None
    assert error is not None
    assert error["error_kind"] == "NO_ACTIVE_DESIGN"
    assert error["error_message"] == "no active design"
    assert error["hints"], "the NO_ACTIVE_DESIGN rule supplies hints"
    assert "RuntimeError: no active design" in error["traceback"]
    entry = addon_reporting.journal()[-1]
    assert entry["ok"] is False
    assert entry["error_kind"] == "NO_ACTIVE_DESIGN"
    assert entry["error_message"] == "no active design"
    assert entry["hints"] == error["hints"]
    assert entry["traceback"] == ""


def test_addon_non_object_bridge_reply_error_record_and_journal():
    result, error = _addon_call(_RawBridge("not a dict"), "ping", {})
    expected_hints = list(package_hints._KIND_HINTS["INTERNAL_ERROR"])
    message = "bridge returned a non-object response: str"

    assert result is None
    assert error == {
        "error_kind": "INTERNAL_ERROR",
        "error_message": message,
        "hints": expected_hints,
        "traceback": "",
    }
    entry = addon_reporting.journal()[-1]
    assert entry["ok"] is False
    assert entry["error_kind"] == "INTERNAL_ERROR"
    assert entry["error_message"] == message
    assert entry["hints"] == expected_hints
    assert entry["traceback"] == ""


def test_addon_status_error_without_kind_or_hints_is_classified():
    message = "Body 'Nope' not found"
    bridge = _Bridge(reply={"status": "error", "message": message})
    result, error = _addon_call(bridge, "get_object_info", {"name": "Nope"})

    assert result is None
    assert error is not None
    assert error["error_kind"] == "BODY_NOT_FOUND"
    assert error["error_message"] == message
    assert error["hints"], "the BODY_NOT_FOUND rule supplies hints"
    assert error["traceback"] == ""
    entry = addon_reporting.journal()[-1]
    assert entry["ok"] is False
    assert entry["error_kind"] == "BODY_NOT_FOUND"
    assert entry["error_message"] == message
    assert entry["hints"] == error["hints"]
    assert entry["traceback"] == ""


def test_success_journal_parity():
    package_result = server._send("mock", "get_scene_info", None)
    addon_result, error = _addon_call(_mock_bridge(), "get_scene_info", {})

    assert error is None
    assert addon_result == package_result
    package_journal, addon_journal = _journals()
    assert addon_journal == package_journal
    assert addon_journal[-1]["ok"] is True
    assert "bodies" not in addon_journal[-1]


def test_both_adapters_delegate_to_the_canonical_dispatch(monkeypatch):
    package_calls: list[tuple[str, dict | None, dict]] = []
    addon_calls: list[tuple[str, dict | None, dict]] = []
    real_package = package_dispatch.dispatch_call
    real_addon = addon_dispatch.dispatch_call

    def spy_package(name, params, **kwargs):
        package_calls.append((name, params, dict(kwargs)))
        return real_package(name, params, **kwargs)

    def spy_addon(name, params, **kwargs):
        addon_calls.append((name, params, dict(kwargs)))
        return real_addon(name, params, **kwargs)

    monkeypatch.setattr(package_dispatch, "dispatch_call", spy_package)
    monkeypatch.setattr(addon_dispatch, "dispatch_call", spy_addon)

    server._send("mock", "ping", None)
    adapter = StreamableHTTPServer(_mock_bridge())
    adapter._send_command("ping", None)

    assert len(package_calls) == 1
    assert package_calls[0][:2] == ("ping", None)
    package_kwargs = package_calls[0][2]
    assert package_kwargs["report_mode"] == "mock"
    assert package_kwargs["error_builder"] is server._error_envelope
    assert package_kwargs["reporting_module"] is reporting
    assert package_kwargs["schema_refusal"] is server._schema_refusal
    assert len(addon_calls) == 1
    assert addon_calls[0][:2] == ("ping", None)
    addon_kwargs = addon_calls[0][2]
    assert addon_kwargs["journal_error_traceback"] is False
    assert addon_kwargs["report_lock"] is adapter._report_lock
    assert addon_kwargs["reporting_module"] is addon_reporting
    assert addon_kwargs["schema_refusal"] is addon_http._schema_gate.schema_refusal


def test_package_adapter_returns_a_delivery_failure_record(monkeypatch):
    failure = {
        "error_kind": "TIMEOUT",
        "error_message": "timed out",
        "hints": ["retry"],
        "traceback": "",
    }
    monkeypatch.setattr(
        server,
        "_deliver",
        lambda *args, **kwargs: package_dispatch.DeliveryFailure(failure),
    )

    result = server._send("mock", "ping", None)

    assert set(result) == set(_FAILURE_KEYS)
    assert result == {"ok": False, **failure}
    assert result["ok"] is False
    entry = reporting.journal()[-1]
    assert entry["ok"] is False
    assert entry["error_kind"] == "TIMEOUT"
    assert entry["error_message"] == "timed out"
    assert entry["hints"] == ["retry"]
