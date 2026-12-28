"""``scripts/check_fusion_api.py`` now audits through the embedded HTTP endpoint.

The audit itself runs inside Fusion, so these cases pin the client half: which
connection it builds, how it reads the execute_code JSON result, and the exit codes
the contributor workflow relies on.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib

from autodesk_fusion_mcp.errors import FusionError

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _load():
    path = ROOT / "scripts" / "check_fusion_api.py"
    spec = importlib.util.spec_from_file_location("check_fusion_api", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CHECK = _load()

REPORT = {"refs": 12, "missing": [], "version": "2707.1.38"}


class FakeConnection:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.host = kwargs.get("host", "127.0.0.1")
        self.port = kwargs.get("port", 9877)
        self.connected = False
        self.raises_connect: FusionError | None = None
        self.raises_call: FusionError | None = None
        self.reply: dict = {
            "executed": True,
            "result": json.dumps(REPORT),
            "output": "",
        }

    @property
    def endpoint(self) -> str:
        return f"http://{self.host}:{self.port}/mcp"

    def connect(self) -> bool:
        if self.raises_connect is not None:
            raise self.raises_connect
        self.connected = True
        return True

    def disconnect(self) -> None:
        self.connected = False

    def call_tool_fields(self, name, params=None, *, timeout=None) -> dict:
        assert name == "execute_code"
        assert params is not None and "addon" in params["code"]
        if self.raises_call is not None:
            raise self.raises_call
        return self.reply


def _install(monkeypatch, connection):
    calls: list[dict] = []

    def factory(**kwargs):
        calls.append(kwargs)
        connection.kwargs = kwargs
        return connection

    monkeypatch.setattr(CHECK, "HttpConnection", factory)
    return calls


def test_audit_parses_the_execute_code_json_report(monkeypatch):
    connection = FakeConnection()
    calls = _install(monkeypatch, connection)

    code, report = CHECK._audit(None, None)

    assert (code, report) == (0, REPORT)
    assert calls == [{}]
    assert connection.connected is False


def test_audit_passes_explicit_host_and_port(monkeypatch):
    connection = FakeConnection()
    calls = _install(monkeypatch, connection)

    CHECK._audit("10.0.0.5", 9999)

    assert calls == [{"host": "10.0.0.5", "port": 9999}]


def test_audit_reports_a_token_refusal_with_hints(monkeypatch, capsys):
    connection = FakeConnection()
    connection.raises_connect = FusionError(
        "bearer token required", "UNAUTHORIZED", ["run --init-token"]
    )
    _install(monkeypatch, connection)

    code, report = CHECK._audit(None, None)

    assert (code, report) == (1, None)
    captured = capsys.readouterr()
    assert "UNAUTHORIZED" in captured.err
    assert "run --init-token" in captured.err


def test_audit_reports_not_connected(monkeypatch, capsys):
    class Disconnected(FakeConnection):
        def connect(self):
            return False

    _install(monkeypatch, Disconnected())

    code, report = CHECK._audit(None, None)

    assert (code, report) == (1, None)
    assert "not connected" in capsys.readouterr().err


def test_audit_reports_a_tool_error_and_hints(monkeypatch, capsys):
    connection = FakeConnection()
    connection.raises_call = FusionError("boom", "SCRIPT_ERROR", ["fix the script"])
    _install(monkeypatch, connection)

    code, report = CHECK._audit(None, None)

    assert (code, report) == (1, None)
    captured = capsys.readouterr()
    assert "the audit did not run: boom" in captured.err
    assert "fix the script" in captured.err


def test_audit_refuses_an_unexecuted_script(monkeypatch, capsys):
    connection = FakeConnection()
    connection.reply = {"executed": False, "result": None}
    _install(monkeypatch, connection)

    code, report = CHECK._audit(None, None)

    assert (code, report) == (1, None)
    assert "the audit did not run" in capsys.readouterr().err


def test_audit_returns_no_report_for_unreadable_json(monkeypatch):
    connection = FakeConnection()
    connection.reply = {"executed": True, "result": "not json"}
    _install(monkeypatch, connection)

    code, report = CHECK._audit(None, None)

    assert (code, report) == (1, None)


def test_main_prints_the_clean_audit(monkeypatch, capsys):
    connection = FakeConnection()
    _install(monkeypatch, connection)

    assert CHECK.main([]) == 0

    out = capsys.readouterr().out
    assert "Fusion 2707.1.38: 12 adsk reference(s) checked" in out
    assert "no invented names" in out


def test_main_reports_missing_names_and_exits_one(monkeypatch, capsys):
    connection = FakeConnection()
    connection.reply = {
        "executed": True,
        "result": json.dumps(
            {"refs": 2, "missing": ["x.py:1 adsk.Nope"], "version": "2707.1.38"}
        ),
    }
    _install(monkeypatch, connection)

    assert CHECK.main([]) == 1

    err = capsys.readouterr().err
    assert "1 name(s) Fusion does not have" in err
    assert "x.py:1 adsk.Nope" in err


def test_main_keeps_the_report_dict_if_the_client_parsed_it(monkeypatch, capsys):
    connection = FakeConnection()
    connection.reply = {"executed": True, "result": REPORT}
    _install(monkeypatch, connection)

    assert CHECK.main([]) == 0
    assert "Fusion 2707.1.38" in capsys.readouterr().out
