"""The consent-gated startup helper: status classification, manifest, launch, UI.

Every test here runs without Fusion.  Real HTTP endpoints on ephemeral loopback
ports cover the wire cases; platform behaviour is exercised through the seams in
``_startup_platform`` so the same suite runs on Linux, Windows and macOS.
"""

from __future__ import annotations

import errno
import json
import shutil
import socket
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from click.testing import CliRunner

from autodesk_fusion_mcp import _startup_platform, _token, startup
from autodesk_fusion_mcp import server as server_module
from autodesk_fusion_mcp.errors import FusionError
from autodesk_fusion_mcp.http_client import HttpProtocolError
from autodesk_fusion_mcp.server import main

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from addon.server.http_server import StreamableHTTPServer  # noqa: E402


class _Bridge:
    def submit(self, command: dict, timeout: float = 30.0) -> dict:
        return {"status": "success", "result": {"ok": True, "status": "pong"}}


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _endpoint(port: int, token: str | None = None):
    return StreamableHTTPServer(_Bridge(), host="127.0.0.1", port=port, token=token)


@pytest.fixture
def clean_env(monkeypatch, tmp_path):
    monkeypatch.delenv("FUSION_MCP_HTTP_HOST", raising=False)
    monkeypatch.delenv("FUSION_MCP_HTTP_PORT", raising=False)
    monkeypatch.delenv(_token.TOKEN_ENV, raising=False)
    monkeypatch.setenv(_token.TOKEN_FILE_ENV, str(tmp_path / "absent"))


@pytest.fixture
def live_endpoint(clean_env):
    server = _endpoint(0)
    assert server.start() is True
    try:
        yield server
    finally:
        server.stop()


class TestStatus:
    def test_ready_when_the_endpoint_answers_ping(self, live_endpoint):
        report = startup.check_status(
            host="127.0.0.1", port=live_endpoint.port, system="windows"
        )

        assert report.status == "ready"
        assert report.probe == "ready"
        assert report.endpoint == f"http://127.0.0.1:{live_endpoint.port}/mcp"

    def test_a_token_armed_endpoint_is_probed_with_the_configured_token(
        self, clean_env, monkeypatch
    ):
        port = _free_port()
        server = _endpoint(port, token="secret-token")
        assert server.start() is True
        try:
            monkeypatch.setenv(_token.TOKEN_ENV, "secret-token")
            ready = startup.check_status(host="127.0.0.1", port=port, system="windows")

            monkeypatch.delenv(_token.TOKEN_ENV)
            refused = startup.check_status(
                host="127.0.0.1", port=port, system="windows"
            )
        finally:
            server.stop()

        assert ready.status == "ready"
        assert refused.status == "other_endpoint"
        assert "UNAUTHORIZED" in refused.detail

    def test_fusion_up_addin_down_when_process_alive_and_endpoint_silent(
        self, clean_env, monkeypatch
    ):
        monkeypatch.setattr(
            startup,
            "probe_endpoint",
            lambda *a, **k: startup.ProbeResult("timeout", "timed out"),
        )
        monkeypatch.setattr(
            startup,
            "process_snapshot",
            lambda *a, **k: startup.ProcessSnapshot(
                fusion_running=True, launcher_running=True, enumerated=True
            ),
        )

        report = startup.check_status(
            host="127.0.0.1", port=_free_port(), system="windows"
        )

        assert report.status == "fusion_up_addin_down"
        assert report.fusion_running is True
        assert report.probe == "timeout"

    def test_fusion_down_when_process_absent_and_endpoint_silent(
        self, clean_env, monkeypatch
    ):
        monkeypatch.setattr(
            startup,
            "probe_endpoint",
            lambda *a, **k: startup.ProbeResult("timeout", "timed out"),
        )
        monkeypatch.setattr(
            startup,
            "process_snapshot",
            lambda *a, **k: startup.ProcessSnapshot(
                fusion_running=False, launcher_running=False, enumerated=True
            ),
        )

        report = startup.check_status(
            host="127.0.0.1", port=_free_port(), system="windows"
        )

        assert report.status == "fusion_down"
        assert report.fusion_running is False

    def test_launcher_alive_without_fusion_is_starting_not_down(
        self, clean_env, monkeypatch
    ):
        monkeypatch.setattr(
            startup,
            "probe_endpoint",
            lambda *a, **k: startup.ProbeResult("timeout", "timed out"),
        )
        monkeypatch.setattr(
            startup,
            "process_snapshot",
            lambda *a, **k: startup.ProcessSnapshot(
                fusion_running=False, launcher_running=True, enumerated=True
            ),
        )

        report = startup.check_status(
            host="127.0.0.1", port=_free_port(), system="windows"
        )

        assert report.status == "starting_or_unknown"

    def test_an_unavailable_process_scan_is_starting_or_unknown_never_down(
        self, clean_env, monkeypatch
    ):
        monkeypatch.setattr(
            startup,
            "probe_endpoint",
            lambda *a, **k: startup.ProbeResult("refused", "refused"),
        )
        monkeypatch.setattr(
            startup,
            "process_snapshot",
            lambda *a, **k: startup.ProcessSnapshot(
                fusion_running=None,
                launcher_running=False,
                enumerated=False,
                detail="ps failed",
            ),
        )

        report = startup.check_status(
            host="127.0.0.1", port=_free_port(), system="windows"
        )

        assert report.status == "starting_or_unknown"
        assert "ps failed" in report.detail

    def test_a_non_mcp_listener_is_other_endpoint(self, clean_env):
        port = _free_port()

        class Other(BaseHTTPRequestHandler):
            def do_POST(self):
                body = b"not json"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        httpd = HTTPServer(("127.0.0.1", port), Other)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            report = startup.check_status(host="127.0.0.1", port=port, system="windows")
        finally:
            httpd.shutdown()
            httpd.server_close()

        assert report.status == "other_endpoint"

    def test_non_loopback_host_is_remote_or_unsupported(self, clean_env):
        report = startup.check_status(host="192.168.1.20", port=9877, system="windows")

        assert report.status == "remote_or_unsupported"

    def test_unsupported_platform_is_remote_or_unsupported(self, clean_env):
        report = startup.check_status(host="127.0.0.1", port=9877, system="linux")

        assert report.status == "remote_or_unsupported"

    def test_json_rendering_carries_the_classification(self, live_endpoint):
        report = startup.check_status(
            host="127.0.0.1", port=live_endpoint.port, system="windows"
        )

        payload = json.loads(report.to_json())

        assert payload["status"] == "ready"
        assert payload["probe"] == "ready"
        assert payload["fusion_running"] is None


class TestCliSurface:
    def test_fusion_status_prints_the_status_and_exits_zero(self, monkeypatch):
        seen = []

        def fake_status(**kwargs):
            seen.append(kwargs)
            return startup.StatusReport(
                status="fusion_down",
                endpoint="http://127.0.0.1:9877/mcp",
                platform="windows",
                fusion_running=False,
                launcher_running=False,
                probe="timeout",
                detail="Fusion is not running",
            )

        monkeypatch.setattr(startup, "check_status", fake_status)
        result = CliRunner().invoke(main, ["--fusion-status"])

        assert result.exit_code == 0, result.output
        assert result.output.splitlines()[0] == "fusion_down"
        assert seen == [{}]

    def test_fusion_status_json_prints_one_object(self, monkeypatch):
        monkeypatch.setattr(
            startup,
            "check_status",
            lambda **kwargs: startup.StatusReport(
                status="ready",
                endpoint="http://127.0.0.1:9877/mcp",
                platform="windows",
                fusion_running=True,
                launcher_running=False,
                probe="ready",
                detail="pong",
            ),
        )
        result = CliRunner().invoke(main, ["--fusion-status", "--json"])

        assert result.exit_code == 0, result.output
        assert json.loads(result.output)["status"] == "ready"

    def test_ensure_running_exits_zero_on_success(self, monkeypatch):
        calls = []

        def fake_ensure(**kwargs):
            calls.append(kwargs)
            return startup.EnsureResult(
                ok=True,
                reason="ready",
                message="endpoint answered and Run on Startup is enabled",
                endpoint="http://127.0.0.1:9877/mcp",
                steps=["probed", "ticked"],
            )

        monkeypatch.setattr(startup, "ensure_running", fake_ensure)
        result = CliRunner().invoke(
            main, ["--ensure-running", "--allow-restart-fusion"]
        )

        assert result.exit_code == 0, result.output
        assert result.output.splitlines()[0] == "ok"
        assert calls == [{"allow_restart_fusion": True}]

    def test_ensure_running_exits_nonzero_with_structured_reason(self, monkeypatch):
        monkeypatch.setattr(
            startup,
            "ensure_running",
            lambda **kwargs: startup.EnsureResult(
                ok=False,
                reason="manifest_not_writable",
                message="cannot write manifest",
                endpoint="http://127.0.0.1:9877/mcp",
            ),
        )
        result = CliRunner().invoke(main, ["--ensure-running"])

        assert result.exit_code != 0
        assert result.output.splitlines()[0] == "error: manifest_not_writable"
        assert "cannot write manifest" in result.output

    @pytest.mark.parametrize(
        ("args", "needle"),
        [
            (["--json"], "--fusion-status"),
            (["--allow-restart-fusion"], "--ensure-running"),
            (
                ["--fusion-status", "--ensure-running"],
                "only one",
            ),
        ],
    )
    def test_new_flags_refuse_nonsense_combinations(self, args, needle):
        result = CliRunner().invoke(main, args)

        assert result.exit_code == 2
        assert needle in result.output

    def test_fusion_status_is_one_shot_and_starts_no_server(self, monkeypatch):
        monkeypatch.setattr(
            startup,
            "check_status",
            lambda **kwargs: startup.StatusReport(
                status="ready",
                endpoint="e",
                platform="windows",
                fusion_running=True,
                launcher_running=False,
                probe="ready",
                detail="",
            ),
        )
        monkeypatch.setattr(
            server_module,
            "build_server",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("started a server")),
        )
        result = CliRunner().invoke(main, ["--fusion-status", "--mode", "proxy"])

        assert result.exit_code == 0, result.output
        assert result.output.splitlines()[0] == "ready"


class TestManifest:
    def test_rewrites_run_on_startup_preserving_every_other_field(self, tmp_path):
        manifest = tmp_path / "AutodeskFusionMCP.manifest"
        original = {
            "autodeskProduct": "Fusion",
            "type": "addin",
            "id": "76196c3d-7465-4e7f-964c-3535c78246f1",
            "author": "Faust Machines",
            "version": "0.25.0",
            "runOnStartup": False,
            "supportedOS": "windows|mac",
            "editEnabled": True,
        }
        manifest.write_text(json.dumps(original), encoding="utf-8")

        result = startup.enable_run_on_startup_manifest(manifest)

        assert result.ok is True
        assert result.changed is True
        assert result.reason == "ready"
        written = json.loads(manifest.read_text(encoding="utf-8"))
        assert written["runOnStartup"] is True
        for key, value in original.items():
            if key != "runOnStartup":
                assert written[key] == value
        assert list(manifest.parent.glob(f".{manifest.name}.*")) == []

    def test_an_already_enabled_manifest_is_not_rewritten(self, tmp_path):
        manifest = tmp_path / "AutodeskFusionMCP.manifest"
        manifest.write_text(
            json.dumps({"id": "x", "runOnStartup": True}), encoding="utf-8"
        )
        before = manifest.stat().st_mtime_ns

        result = startup.enable_run_on_startup_manifest(manifest)

        assert result.ok is True
        assert result.changed is False
        assert manifest.stat().st_mtime_ns == before

    def test_a_read_only_manifest_is_refused_as_not_writable(self, tmp_path):
        manifest = tmp_path / "AutodeskFusionMCP.manifest"
        manifest.write_text(
            json.dumps({"id": "x", "runOnStartup": False}), encoding="utf-8"
        )
        manifest.chmod(0o444)
        try:
            result = startup.enable_run_on_startup_manifest(manifest)
        finally:
            manifest.chmod(0o644)

        assert result.ok is False
        assert result.reason == "manifest_not_writable"
        assert "runOnStartup" in manifest.read_text(encoding="utf-8")
        assert json.loads(manifest.read_text(encoding="utf-8"))["runOnStartup"] is False

    def test_a_missing_manifest_is_refused(self, tmp_path):
        result = startup.enable_run_on_startup_manifest(tmp_path / "absent.manifest")

        assert result.ok is False
        assert result.reason == "manifest_not_found"

    def test_invalid_json_is_refused_without_writing(self, tmp_path):
        manifest = tmp_path / "AutodeskFusionMCP.manifest"
        manifest.write_text("{not json", encoding="utf-8")

        result = startup.enable_run_on_startup_manifest(manifest)

        assert result.ok is False
        assert result.reason == "manifest_invalid"
        assert manifest.read_text(encoding="utf-8") == "{not json"

    def test_a_symlinked_installed_folder_reports_its_real_target(self, tmp_path):
        checkout = tmp_path / "checkout-addon"
        checkout.mkdir()
        manifest = checkout / "AutodeskFusionMCP.manifest"
        manifest.write_text(
            json.dumps({"id": "x", "runOnStartup": False}), encoding="utf-8"
        )
        addins = tmp_path / "AddIns"
        addins.mkdir()
        link = addins / "AutodeskFusionMCP"
        try:
            link.symlink_to(checkout, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"symlink not permitted here: {exc}")

        result = startup.enable_run_on_startup_manifest(
            link / "AutodeskFusionMCP.manifest"
        )

        assert result.ok is True
        assert result.target == str(manifest.resolve())
        assert json.loads(manifest.read_text(encoding="utf-8"))["runOnStartup"] is True

    def test_installed_manifest_path_prefers_an_existing_standard_windows_path(
        self, tmp_path
    ):
        tail = "Autodesk/Autodesk Fusion 360/API/AddIns"
        target = tmp_path / tail / "AutodeskFusionMCP" / "AutodeskFusionMCP.manifest"
        target.parent.mkdir(parents=True)
        target.write_text("{}", encoding="utf-8")

        found = startup.installed_manifest_path(
            environ={"APPDATA": str(tmp_path)},
            system="windows",
            addin_name="AutodeskFusionMCP",
        )

        assert found == target

    def test_installed_manifest_path_tries_the_mas_container_on_darwin(self):
        short_root = Path(tempfile.mkdtemp(prefix="mas"))
        try:
            home = short_root / "home"
            tail = "Library/Application Support/Autodesk/Autodesk Fusion 360/API/AddIns"
            container = (
                home / "Library/Containers/com.autodesk.mas.fusion360/Data" / tail
            )
            target = container / "AutodeskFusionMCP" / "AutodeskFusionMCP.manifest"
            target.parent.mkdir(parents=True)
            target.write_text("{}", encoding="utf-8")

            found = startup.installed_manifest_path(
                environ={"HOME": str(home)},
                system="darwin",
                addin_name="AutodeskFusionMCP",
            )
        finally:
            shutil.rmtree(short_root, ignore_errors=True)

        assert found == target

    def test_installed_manifest_path_without_the_env_root_is_none(self):
        assert (
            startup.installed_manifest_path(
                environ={}, system="windows", addin_name="AutodeskFusionMCP"
            )
            is None
        )
        assert (
            startup.installed_manifest_path(
                environ={}, system="linux", addin_name="AutodeskFusionMCP"
            )
            is None
        )


class _FakeConnection:
    def __init__(self, fields=None, exc=None):
        self.fields = fields
        self.exc = exc
        self.calls = []

    def call_tool_fields(self, name, arguments, *, timeout=None):
        self.calls.append((name, arguments, timeout))
        if self.exc is not None:
            raise self.exc
        return self.fields


class TestApiTick:
    def test_success_reports_the_matching_entries(self):
        connection = _FakeConnection(
            {
                "executed": True,
                "result": json.dumps(
                    {
                        "matches": [
                            {
                                "name": "AutodeskFusionMCP",
                                "id": "abc",
                                "folder": "/addon",
                                "before": False,
                                "after": True,
                                "changed": True,
                                "isRunning": True,
                                "location": 3,
                            }
                        ],
                        "error": None,
                    }
                ),
            }
        )

        result = startup.ensure_script_run_on_startup(
            addin_name="AutodeskFusionMCP",
            addin_id="abc",
            folder="/Installed/AutodeskFusionMCP",
            connection=connection,
        )

        assert result.ok is True
        assert result.reason == "ready"
        assert result.matches[0]["after"] is True
        assert connection.calls[0][0] == "execute_code"
        assert "app.scripts" in connection.calls[0][1]["code"]

    def test_no_matching_entry_is_a_structured_failure(self):
        connection = _FakeConnection(
            {"executed": True, "result": json.dumps({"matches": [], "error": None})}
        )

        result = startup.ensure_script_run_on_startup(
            addin_name="AutodeskFusionMCP",
            addin_id="abc",
            folder="/addin",
            connection=connection,
        )

        assert result.ok is False
        assert result.reason == "script_entry_not_found"

    def test_unconfirmed_after_value_fails(self):
        connection = _FakeConnection(
            {
                "executed": True,
                "result": json.dumps(
                    {
                        "matches": [{"after": False, "folder": "/addin"}],
                        "error": None,
                    }
                ),
            }
        )

        result = startup.ensure_script_run_on_startup(
            addin_name="AutodeskFusionMCP",
            addin_id="abc",
            folder="/addin",
            connection=connection,
        )

        assert result.ok is False
        assert result.reason == "run_on_startup_not_confirmed"

    @pytest.mark.parametrize(
        ("fields", "reason"),
        [
            ({"executed": False}, "api_tick_failed"),
            ({"executed": True, "result": "not json"}, "api_result_unreadable"),
            (
                {"executed": True, "result": json.dumps(["not", "dict"])},
                "api_result_unreadable",
            ),
        ],
    )
    def test_bad_tool_result_is_a_structured_failure(self, fields, reason):
        result = startup.ensure_script_run_on_startup(
            addin_name="AutodeskFusionMCP",
            addin_id="abc",
            folder="/addin",
            connection=_FakeConnection(fields),
        )

        assert result.ok is False
        assert result.reason == reason

    def test_a_transport_failure_is_a_structured_failure(self):
        result = startup.ensure_script_run_on_startup(
            addin_name="AutodeskFusionMCP",
            addin_id="abc",
            folder="/addin",
            connection=_FakeConnection(
                exc=FusionError("timed out", error_kind="TIMEOUT")
            ),
        )

        assert result.ok is False
        assert result.reason == "api_tick_failed"
        assert "timed out" in result.message

    def test_a_connection_drop_during_tick_is_structured(self):
        result = startup.ensure_script_run_on_startup(
            addin_name="AutodeskFusionMCP",
            addin_id="abc",
            folder="/addin",
            connection=_FakeConnection(exc=ConnectionError("connection reset")),
        )
        assert result.ok is False
        assert result.reason == "api_tick_failed"
        assert "connection reset" in result.message

    def test_a_failing_duplicate_entry_is_reported_not_hidden(self, tmp_path):
        class Script:
            name = "AutodeskFusionMCP"
            id = "abc"
            folder = str(tmp_path)
            isAddIn = True
            isRunning = True
            isRunOnStartup = False
            location = 2

        class ExplodingScript(Script):
            @property
            def isRunOnStartup(self):
                return False

            @isRunOnStartup.setter
            def isRunOnStartup(self, value):
                raise RuntimeError("cannot set")

        class App:
            pass

        app = App()
        app.scripts = [Script(), ExplodingScript()]

        code = startup.build_api_tick_script(
            addin_name="AutodeskFusionMCP",
            addin_id="abc",
            folder=str(tmp_path),
        )
        import ast

        tree = ast.parse(code)
        last = tree.body[-1]
        assert isinstance(last, ast.Expr)
        tree.body[-1] = ast.Assign(
            targets=[ast.Name(id="_result", ctx=ast.Store())],
            value=last.value,
        )
        ast.fix_missing_locations(tree)
        namespace = {"app": app}
        exec(compile(tree, "<script>", "exec"), namespace)
        payload = json.loads(namespace["_result"])
        assert len(payload["matches"]) == 2
        assert any(item.get("after") is False for item in payload["matches"])

    def test_the_generated_script_matches_canonically_and_only_ticks_matches(
        self, tmp_path
    ):
        target = tmp_path / "Installed" / "AutodeskFusionMCP"
        other = tmp_path / "Other" / "AutodeskFusionMCP"
        target.mkdir(parents=True)
        other.mkdir(parents=True)

        class Script:
            def __init__(self, name, id, folder, is_addin=True):
                self.name = name
                self.id = id
                self.folder = str(folder)
                self.isAddIn = is_addin
                self.isRunning = True
                self.isRunOnStartup = False
                self.location = 3

        matched_good = Script("AutodeskFusionMCP", "abc", target)
        matched_already = Script("AutodeskFusionMCP", "abc", target)
        matched_already.isRunOnStartup = True
        wrong_folder = Script("AutodeskFusionMCP", "abc", other)
        wrong_name = Script("OtherAddIn", "abc", target)
        wrong_id = Script("AutodeskFusionMCP", "different", target)

        class Scripts:
            def __init__(self, items):
                self.items = items

            def __iter__(self):
                return iter(self.items)

        class App:
            scripts = Scripts(
                [matched_good, matched_already, wrong_folder, wrong_name, wrong_id]
            )

        script = startup.build_api_tick_script(
            addin_name="AutodeskFusionMCP",
            addin_id="abc",
            folder=str(target),
        )
        import ast

        tree = ast.parse(script)
        last = tree.body[-1]
        assert isinstance(last, ast.Expr)
        tree.body[-1] = ast.Assign(
            targets=[ast.Name(id="_result", ctx=ast.Store())],
            value=last.value,
        )
        ast.fix_missing_locations(tree)
        namespace = {"app": App()}
        exec(compile(tree, "<script>", "exec"), namespace)
        payload = json.loads(namespace["_result"])

        assert matched_good.isRunOnStartup is True
        assert matched_already.isRunOnStartup is True
        assert wrong_folder.isRunOnStartup is False
        assert wrong_name.isRunOnStartup is False
        assert wrong_id.isRunOnStartup is False
        assert len(payload["matches"]) == 2
        assert {item["folder"] for item in payload["matches"]} == {str(target)}


class TestEnsureRunning:
    @pytest.fixture
    def manifest(self, tmp_path):
        path = tmp_path / "AutodeskFusionMCP.manifest"
        path.write_text(
            json.dumps(
                {
                    "id": "76196c3d-7465-4e7f-964c-3535c78246f1",
                    "version": "0.25.0",
                    "runOnStartup": False,
                }
            ),
            encoding="utf-8",
        )
        return path

    def _status(self, status, *, probe="timeout", fusion=True):
        return startup.StatusReport(
            status=status,
            endpoint="http://127.0.0.1:9877/mcp",
            platform="windows",
            fusion_running=fusion,
            launcher_running=False,
            probe=probe,
            detail=f"{status} detail",
        )

    def _setup(self, monkeypatch, status, manifest, *, ready_after=True):
        events = []
        monkeypatch.setattr(startup, "check_status", lambda **kwargs: status)
        monkeypatch.setattr(
            startup, "installed_manifest_path", lambda **kwargs: manifest
        )
        monkeypatch.setattr(
            startup,
            "_poll_endpoint",
            lambda *a, **k: (
                ready_after,
                startup.ProbeResult("ready" if ready_after else "timeout", "poll"),
                12.5,
            ),
        )
        monkeypatch.setattr(
            startup,
            "discover_launcher",
            lambda system, environ: _startup_platform.LaunchTarget(
                kind="windows_ini_launcher",
                path=Path("C:/stub/FusionLauncher.exe"),
                target=Path("C:/payload/Fusion360.exe"),
            ),
        )

        def launch(target, system, environ):
            events.append(("launch", target.kind))

        monkeypatch.setattr(startup, "launch_target", launch)

        def tick(**kwargs):
            events.append(("tick", kwargs["addin_id"]))
            return startup.ScriptTickResult(
                ok=True,
                reason="ready",
                message="confirmed",
                matches=[
                    {
                        "name": kwargs["addin_name"],
                        "id": kwargs["addin_id"],
                        "folder": kwargs["folder"],
                        "after": True,
                    }
                ],
            )

        monkeypatch.setattr(startup, "ensure_script_run_on_startup", tick)
        monkeypatch.setattr(
            startup,
            "try_start_addin",
            lambda *a, **k: startup.UiAutomationResult(
                True, "ui_started", "clicked Run"
            ),
        )
        monkeypatch.setattr(
            startup,
            "graceful_restart_fusion",
            lambda *a, **k: startup.RestartOutcome(
                True, "restart_ready", "closed cleanly"
            ),
        )
        monkeypatch.setattr(
            startup,
            "process_snapshot",
            lambda system: startup.ProcessSnapshot(
                True, False, True, detail="process evidence"
            ),
        )
        return events

    def test_ready_ensures_manifest_and_ticks_the_matching_script(
        self, monkeypatch, manifest
    ):
        events = self._setup(
            monkeypatch, self._status("ready", probe="ready"), manifest
        )

        outcome = startup.ensure_running(host="127.0.0.1", port=9877, system="windows")

        assert outcome.ok is True
        assert outcome.reason == "ready"
        assert outcome.restarted is False
        assert json.loads(manifest.read_text(encoding="utf-8"))["runOnStartup"] is True
        assert events == [("tick", "76196c3d-7465-4e7f-964c-3535c78246f1")]
        assert outcome.elapsed_s is not None

    def test_fusion_down_enables_manifest_launches_detached_and_polls(
        self, monkeypatch, manifest
    ):
        events = self._setup(monkeypatch, self._status("fusion_down"), manifest)
        launch_calls = []
        original_launch = startup.launch_target
        monkeypatch.setattr(
            startup,
            "launch_target",
            lambda target, system, environ: (
                launch_calls.append(target.kind),
                original_launch(target, system, environ),
            ),
        )

        outcome = startup.ensure_running(host="127.0.0.1", port=9877, system="windows")

        assert outcome.ok is True
        assert launch_calls == ["windows_ini_launcher"]
        assert json.loads(manifest.read_text(encoding="utf-8"))["runOnStartup"] is True
        assert any("launched" in step for step in outcome.steps)
        assert events[-1][0] == "tick"

    def test_fusion_down_missing_launcher_fails_without_touching_the_manifest(
        self, monkeypatch, manifest
    ):
        self._setup(monkeypatch, self._status("fusion_down"), manifest)
        monkeypatch.setattr(startup, "discover_launcher", lambda *a: None)
        launched = []
        monkeypatch.setattr(
            startup, "launch_target", lambda *a: launched.append("launch")
        )

        outcome = startup.ensure_running(host="127.0.0.1", port=9877, system="windows")

        assert outcome.ok is False
        assert outcome.reason == "launcher_not_found"
        assert launched == []
        assert json.loads(manifest.read_text(encoding="utf-8"))["runOnStartup"] is False

    def test_unwritable_manifest_stops_before_launch(self, monkeypatch, manifest):
        self._setup(monkeypatch, self._status("fusion_down"), manifest)
        manifest.chmod(0o444)
        launched = []
        monkeypatch.setattr(
            startup, "launch_target", lambda *a: launched.append("launch")
        )
        try:
            outcome = startup.ensure_running(
                host="127.0.0.1", port=9877, system="windows"
            )
        finally:
            manifest.chmod(0o644)

        assert outcome.ok is False
        assert outcome.reason == "manifest_not_writable"
        assert launched == []

    def test_manifest_missing_is_a_structured_failure(self, monkeypatch, tmp_path):
        self._setup(
            monkeypatch,
            self._status("ready", probe="ready"),
            tmp_path / "missing.manifest",
        )
        outcome = startup.ensure_running(host="127.0.0.1", port=9877, system="windows")
        assert outcome.ok is False
        assert outcome.reason == "manifest_not_found"

    def test_manifest_without_id_is_refused_as_invalid(self, monkeypatch, tmp_path):
        manifest = tmp_path / "AutodeskFusionMCP.manifest"
        manifest.write_text(json.dumps({"runOnStartup": False}), encoding="utf-8")
        self._setup(monkeypatch, self._status("ready", probe="ready"), manifest)

        outcome = startup.ensure_running(host="127.0.0.1", port=9877, system="windows")

        assert outcome.ok is False
        assert outcome.reason == "manifest_invalid"
        assert json.loads(manifest.read_text(encoding="utf-8"))["runOnStartup"] is False

    def test_launch_failure_is_a_structured_failure(self, monkeypatch, manifest):
        self._setup(monkeypatch, self._status("fusion_down"), manifest)

        def fail(*args):
            raise OSError("cannot launch")

        monkeypatch.setattr(startup, "launch_target", fail)
        outcome = startup.ensure_running(host="127.0.0.1", port=9877, system="windows")

        assert outcome.ok is False
        assert outcome.reason == "launch_failed"
        assert "cannot launch" in outcome.message

    def test_start_timeout_reports_elapsed_and_process_evidence(
        self, monkeypatch, manifest
    ):
        self._setup(
            monkeypatch, self._status("fusion_down"), manifest, ready_after=False
        )
        monkeypatch.setattr(
            startup,
            "_poll_endpoint",
            lambda *a, **k: (
                False,
                startup.ProbeResult("timeout", "timed out"),
                240.0,
            ),
        )

        outcome = startup.ensure_running(host="127.0.0.1", port=9877, system="windows")

        assert outcome.ok is False
        assert outcome.reason == "start_timeout"
        assert outcome.elapsed_s == 240.0
        assert "timed out" in outcome.message
        assert "process evidence" in outcome.message

    def test_fusion_up_addin_down_uses_ui_automation_and_verifies_ping(
        self, monkeypatch, manifest
    ):
        self._setup(monkeypatch, self._status("fusion_up_addin_down"), manifest)
        calls = []
        monkeypatch.setattr(
            startup,
            "try_start_addin",
            lambda name, folder, system: (
                calls.append((name, folder, system)),
                startup.UiAutomationResult(True, "ui_started", "clicked Run"),
            )[1],
        )

        outcome = startup.ensure_running(host="127.0.0.1", port=9877, system="windows")

        assert outcome.ok is True
        assert calls == [("AutodeskFusionMCP", str(manifest.parent), "windows")]
        assert any("ui automation" in step for step in outcome.steps)

    def test_ui_failure_reports_manual_instructions_and_does_not_restart(
        self, monkeypatch, manifest
    ):
        renamed = manifest.parent / "OtherAddin.manifest"
        renamed.write_text(
            json.dumps({"id": "other-id", "runOnStartup": False}), encoding="utf-8"
        )
        self._setup(
            monkeypatch,
            self._status("fusion_up_addin_down"),
            renamed,
            ready_after=False,
        )
        seen_names = []

        def try_start(name, folder, system):
            seen_names.append(name)
            return startup.UiAutomationResult(
                False, "ui_dialog_not_found", "dialog did not open"
            )

        monkeypatch.setattr(startup, "try_start_addin", try_start)
        restarted = []
        monkeypatch.setattr(
            startup,
            "graceful_restart_fusion",
            lambda *a, **k: restarted.append("restart"),
        )

        outcome = startup.ensure_running(host="127.0.0.1", port=9877, system="windows")

        assert outcome.ok is False
        assert outcome.reason == "addin_start_failed"
        assert "Shift+S" in outcome.message
        assert "Add-Ins" in outcome.message
        assert "OtherAddin" in outcome.message
        assert "AutodeskFusionMCP" not in outcome.message
        assert seen_names == ["OtherAddin"]
        assert restarted == []

    def test_allow_restart_fusion_aborts_on_save_prompt(self, monkeypatch, manifest):
        self._setup(
            monkeypatch,
            self._status("fusion_up_addin_down"),
            manifest,
            ready_after=False,
        )
        monkeypatch.setattr(
            startup,
            "try_start_addin",
            lambda *a, **k: startup.UiAutomationResult(
                False, "ui_dialog_not_found", "dialog did not open"
            ),
        )
        monkeypatch.setattr(
            startup,
            "graceful_restart_fusion",
            lambda *a, **k: startup.RestartOutcome(
                False,
                "restart_aborted_save_prompt",
                "cancelled to preserve the document",
                aborted=True,
            ),
        )
        launched = []
        monkeypatch.setattr(
            startup, "launch_target", lambda *a: launched.append("launch")
        )

        outcome = startup.ensure_running(
            host="127.0.0.1",
            port=9877,
            system="windows",
            allow_restart_fusion=True,
        )

        assert outcome.ok is False
        assert outcome.reason == "restart_aborted_save_prompt"
        assert outcome.restarted is False
        assert launched == []

    def test_allow_restart_fusion_relaunches_and_ticks(self, monkeypatch, manifest):
        events = self._setup(
            monkeypatch,
            self._status("fusion_up_addin_down"),
            manifest,
            ready_after=False,
        )
        monkeypatch.setattr(
            startup,
            "try_start_addin",
            lambda *a, **k: startup.UiAutomationResult(
                False, "ui_dialog_not_found", "dialog did not open"
            ),
        )
        launched = []
        monkeypatch.setattr(
            startup, "launch_target", lambda *a: launched.append("launch")
        )
        probes = iter(
            [
                (False, startup.ProbeResult("timeout", "silent"), 1.0),
                (True, startup.ProbeResult("ready", "pong"), 2.0),
            ]
        )
        monkeypatch.setattr(startup, "_poll_endpoint", lambda *a, **k: next(probes))

        outcome = startup.ensure_running(
            host="127.0.0.1",
            port=9877,
            system="windows",
            allow_restart_fusion=True,
        )

        assert outcome.ok is True
        assert outcome.restarted is True
        assert launched == ["launch"]
        assert any(event[0] == "tick" for event in events)

    def test_macos_addin_down_reports_the_tcc_blocker_without_restart(
        self, monkeypatch, manifest
    ):
        status = startup.StatusReport(
            status="fusion_up_addin_down",
            endpoint="http://127.0.0.1:9877/mcp",
            platform="darwin",
            fusion_running=True,
            launcher_running=False,
            probe="timeout",
            detail="silent",
        )
        self._setup(monkeypatch, status, manifest, ready_after=False)
        monkeypatch.setattr(
            startup,
            "try_start_addin",
            lambda *a, **k: startup.UiAutomationResult(
                False, "ui_automation_unsupported", "Accessibility permission"
            ),
        )

        outcome = startup.ensure_running(host="127.0.0.1", port=9877, system="darwin")

        assert outcome.ok is False
        assert outcome.reason == "addin_start_failed"
        assert "Accessibility" in outcome.message

    def test_ui_failure_with_endpoint_already_up_succeeds_without_restart(
        self, monkeypatch, manifest
    ):
        events = self._setup(
            monkeypatch,
            self._status("fusion_up_addin_down"),
            manifest,
            ready_after=True,
        )
        monkeypatch.setattr(
            startup,
            "try_start_addin",
            lambda *a, **k: startup.UiAutomationResult(
                False, "ui_automation_failed", "raised after clicking Run"
            ),
        )
        restarted = []
        monkeypatch.setattr(
            startup,
            "graceful_restart_fusion",
            lambda *a, **k: restarted.append("restart"),
        )

        outcome = startup.ensure_running(
            host="127.0.0.1", port=9877, system="windows", allow_restart_fusion=True
        )

        assert outcome.ok is True
        assert restarted == []
        assert any(event[0] == "tick" for event in events)
        assert any("despite UI automation failure" in step for step in outcome.steps)

    def test_starting_or_unknown_waits_instead_of_launching_a_second_fusion(
        self, monkeypatch, manifest
    ):
        self._setup(
            monkeypatch,
            self._status("starting_or_unknown", probe="timeout", fusion=None),
            manifest,
            ready_after=False,
        )
        launched = []
        monkeypatch.setattr(
            startup, "launch_target", lambda *a: launched.append("launch")
        )

        outcome = startup.ensure_running(host="127.0.0.1", port=9877, system="windows")

        assert outcome.ok is False
        assert outcome.reason == "starting_or_unknown"
        assert launched == []
        assert json.loads(manifest.read_text(encoding="utf-8"))["runOnStartup"] is False

    def test_starting_or_unknown_that_becomes_ready_finishes_the_rest(
        self, monkeypatch, manifest
    ):
        self._setup(
            monkeypatch,
            self._status("starting_or_unknown", probe="timeout", fusion=None),
            manifest,
            ready_after=True,
        )

        outcome = startup.ensure_running(host="127.0.0.1", port=9877, system="windows")

        assert outcome.ok is True
        assert json.loads(manifest.read_text(encoding="utf-8"))["runOnStartup"] is True

    @pytest.mark.parametrize(
        ("probe", "reason"),
        [("unauthorized", "unauthorized"), ("protocol_error", "other_endpoint")],
    )
    def test_other_endpoint_is_refused_without_launching(
        self, monkeypatch, manifest, probe, reason
    ):
        self._setup(monkeypatch, self._status("other_endpoint", probe=probe), manifest)
        launched = []
        monkeypatch.setattr(
            startup, "launch_target", lambda *a: launched.append("launch")
        )

        outcome = startup.ensure_running(host="127.0.0.1", port=9877, system="windows")

        assert outcome.ok is False
        assert outcome.reason == reason
        assert launched == []

    def test_non_loopback_or_unsupported_host_refuses_before_probing(self, monkeypatch):
        monkeypatch.setattr(
            startup,
            "check_status",
            lambda **kwargs: (_ for _ in ()).throw(AssertionError("probed")),
        )
        remote = startup.ensure_running(
            host="192.168.1.20", port=9877, system="windows"
        )
        unsupported = startup.ensure_running(
            host="127.0.0.1", port=9877, system="linux"
        )

        assert remote.ok is False and remote.reason == "remote_or_unsupported"
        assert unsupported.ok is False
        assert unsupported.reason == "remote_or_unsupported"

    def test_tick_failure_returns_the_tick_reason(self, monkeypatch, manifest):
        self._setup(monkeypatch, self._status("ready", probe="ready"), manifest)
        monkeypatch.setattr(
            startup,
            "ensure_script_run_on_startup",
            lambda **kwargs: startup.ScriptTickResult(
                ok=False,
                reason="script_entry_not_found",
                message="no matching Script entry",
            ),
        )

        outcome = startup.ensure_running(host="127.0.0.1", port=9877, system="windows")

        assert outcome.ok is False
        assert outcome.reason == "script_entry_not_found"
        assert "no matching Script entry" in outcome.message

    def test_tick_uses_the_configured_host_and_port(self, monkeypatch, manifest):
        self._setup(monkeypatch, self._status("ready", probe="ready"), manifest)
        seen = {}

        def tick(**kwargs):
            seen.update(kwargs)
            return startup.ScriptTickResult(ok=True, reason="ready", message="ok")

        monkeypatch.setattr(startup, "ensure_script_run_on_startup", tick)
        outcome = startup.ensure_running(host="127.0.0.1", port=9877, system="windows")
        assert outcome.ok is True
        assert seen["connection"].host == "127.0.0.1"
        assert seen["connection"].port == 9877

    def test_ready_with_json_renders_structured_fields(self, monkeypatch, manifest):
        self._setup(monkeypatch, self._status("ready", probe="ready"), manifest)
        outcome = startup.ensure_running(host="127.0.0.1", port=9877, system="windows")

        payload = json.loads(outcome.to_json())
        assert payload["ok"] is True
        assert payload["reason"] == "ready"
        assert payload["manifest"]["value"] is True
        assert "errors" not in payload


def test_shipped_manifest_keeps_run_on_startup_false():
    manifest = json.loads(
        (ROOT / "addon" / "AutodeskFusionMCP.manifest").read_text(encoding="utf-8")
    )
    assert manifest["runOnStartup"] is False


class TestProbeClassification:
    @pytest.mark.parametrize(
        ("cause", "kind"),
        [
            (TimeoutError("t"), "timeout"),
            (ConnectionRefusedError("r"), "refused"),
            (OSError(errno.ECONNREFUSED, "refused"), "refused"),
            (socket.gaierror("dns"), "unreachable"),
            (OSError(errno.ENETUNREACH, "net"), "unreachable"),
            (OSError(errno.ECONNRESET, "reset"), "connection_lost"),
            (ValueError("bad"), "error"),
        ],
    )
    def test_connection_causes_map_to_probe_kinds(self, cause, kind):
        exc = ConnectionError("probe failed")
        exc.__cause__ = cause
        assert startup._classify_connection_error(exc).kind == kind

    def test_a_connection_error_without_a_cause_uses_its_own_text(self):
        result = startup._classify_connection_error(ConnectionError("plain"))
        assert result.kind == "error"
        assert "plain" in result.detail

    def test_bracketed_ipv6_is_stripped_for_the_loopback_check(self):
        assert startup._strip_brackets("[::1]") == "::1"
        assert startup._is_loopback("[::1]") is True

    def test_probe_maps_protocol_unauthorized_and_other_errors(self, monkeypatch):
        cases = [
            (
                HttpProtocolError("no token", error_kind="UNAUTHORIZED"),
                "unauthorized",
            ),
            (HttpProtocolError("bad reply", error_kind="UNKNOWN"), "protocol_error"),
            (FusionError("timeout", error_kind="TIMEOUT"), "error"),
            (RuntimeError("boom"), "error"),
        ]

        class FakeConnection:
            def __init__(self, exc):
                self.exc = exc

            def request(self, method, params, *, timeout=None):
                raise self.exc

        class Factory:
            def __init__(self, exc):
                self.exc = exc

            def __call__(self, **kwargs):
                return FakeConnection(self.exc)

        for exc, kind in cases:
            monkeypatch.setattr(startup, "HttpConnection", Factory(exc))
            assert startup.probe_endpoint("127.0.0.1", 9877).kind == kind

    def test_a_transient_probe_failure_is_retried_once(self, monkeypatch):
        calls = []

        class Sequenced:
            def __init__(self, fail):
                self.fail = fail

            def request(self, method, params, *, timeout=None):
                calls.append(self.fail)
                if self.fail:
                    exc = ConnectionError("timed out")
                    exc.__cause__ = TimeoutError("timed out")
                    raise exc
                return {"serverInfo": {"name": "autodesk-fusion-mcp"}}

        outcomes = iter([True, False])
        monkeypatch.setattr(
            startup, "HttpConnection", lambda **kwargs: Sequenced(next(outcomes))
        )
        result = startup.probe_endpoint("127.0.0.1", 9877)
        assert result.kind == "ready"
        assert calls.count(True) == 1
        assert calls[-2:] == [False, False]

    def test_a_foreign_mcp_server_is_other_endpoint_not_ready(self, monkeypatch):
        class Foreign:
            def request(self, method, params, *, timeout=None):
                return {"serverInfo": {"name": "some-other-mcp"}}

        monkeypatch.setattr(startup, "HttpConnection", lambda **kwargs: Foreign())
        assert startup.probe_endpoint("127.0.0.1", 9877).kind == "protocol_error"

    def test_missing_server_info_is_not_ready(self, monkeypatch):
        class Anonymous:
            def request(self, method, params, *, timeout=None):
                return {}

        monkeypatch.setattr(startup, "HttpConnection", lambda **kwargs: Anonymous())
        assert startup.probe_endpoint("127.0.0.1", 9877).kind == "protocol_error"

    def test_probe_maps_a_connection_error_through_the_classifier(self, monkeypatch):
        class FakeConnection:
            def request(self, method, params, *, timeout=None):
                exc = ConnectionError("timed out")
                exc.__cause__ = TimeoutError("timed out")
                raise exc

        monkeypatch.setattr(
            startup, "HttpConnection", lambda **kwargs: FakeConnection()
        )
        assert startup.probe_endpoint("127.0.0.1", 9877).kind == "timeout"


class TestPollEndpoint:
    def test_ready_returns_immediately_without_sleeping(self):
        sleeps = []

        result = startup._poll_endpoint(
            "h",
            1,
            timeout=10,
            interval=2,
            probe=lambda host, port: startup.ProbeResult("ready", "pong"),
            sleep=sleeps.append,
            clock=iter([0.0, 0.5]).__next__,
        )

        assert result[0] is True
        assert result[2] == 0.5
        assert sleeps == []

    def test_not_ready_retries_until_timeout(self):
        probes = iter(
            [
                startup.ProbeResult("timeout", "slow"),
                startup.ProbeResult("timeout", "slow"),
            ]
        )
        sleeps = []
        ticks = iter([0.0, 2.0, 10.0])

        result = startup._poll_endpoint(
            "h",
            1,
            timeout=10,
            interval=2,
            probe=lambda host, port: next(probes),
            sleep=sleeps.append,
            clock=ticks.__next__,
        )

        assert result[0] is False
        assert result[1].kind == "timeout"
        assert sleeps == [2]
        assert result[2] == 10.0

    def test_sleep_is_clamped_to_the_remaining_timeout(self):
        sleeps = []
        ticks = iter([0.0, 9.0, 10.0])

        startup._poll_endpoint(
            "h",
            1,
            timeout=10,
            interval=5,
            probe=lambda host, port: startup.ProbeResult("timeout", "slow"),
            sleep=sleeps.append,
            clock=ticks.__next__,
        )

        assert sleeps == [1]


class TestStartupWrappers:
    def test_discover_launcher_dispatches_by_system(self, monkeypatch):
        win = _startup_platform.LaunchTarget("windows_exe", Path("x"))
        mac = _startup_platform.LaunchTarget("macos_bundle", Path("y"))
        monkeypatch.setattr(
            _startup_platform, "discover_windows_launcher", lambda env: win
        )
        monkeypatch.setattr(
            _startup_platform, "discover_darwin_bundle", lambda env: mac
        )

        assert startup.discover_launcher("windows", {}) is win
        assert startup.discover_launcher("darwin", {}) is mac
        assert startup.discover_launcher("linux", {}) is None

    def test_launch_target_dispatches_and_refuses_unknown_kinds(self, monkeypatch):
        calls = []
        monkeypatch.setattr(
            _startup_platform,
            "launch_windows_detached",
            lambda path: calls.append(("win", path)),
        )
        monkeypatch.setattr(
            _startup_platform,
            "launch_darwin",
            lambda target, env: calls.append(("mac", target, env)),
        )
        win = _startup_platform.LaunchTarget("windows_exe", Path("a"))
        mac = _startup_platform.LaunchTarget("macos_bundle", Path("b"))
        startup.launch_target(win, "windows", {})
        startup.launch_target(mac, "darwin", {"A": "1"})
        with pytest.raises(OSError, match="unsupported"):
            startup.launch_target(
                _startup_platform.LaunchTarget("bogus", Path("c")), "windows", {}
            )

        assert calls == [("win", Path("a")), ("mac", mac, {"A": "1"})]

    def test_try_start_addin_dispatches_windows_and_reports_macos_tcc(
        self, monkeypatch
    ):
        sentinel = startup.UiAutomationResult(True, "ui_started", "ok")
        monkeypatch.setattr(
            _startup_platform,
            "windows_ui_start_addin",
            lambda name, folder: sentinel,
        )
        assert startup.try_start_addin("X", "/addin", "windows") is sentinel
        mac = startup.try_start_addin("X", "/addin", "darwin")
        assert mac.ok is False
        assert mac.reason == "ui_automation_unsupported"
        assert "TCC" in mac.message

    def test_graceful_restart_wrapper_delegates(self, monkeypatch):
        outcome = startup.RestartOutcome(True, "restart_ready", "ok")
        monkeypatch.setattr(
            _startup_platform,
            "graceful_restart_fusion",
            lambda target, *, system: outcome,
        )
        target = _startup_platform.LaunchTarget("windows_exe", Path("x"))
        assert startup.graceful_restart_fusion(target, "windows") is outcome


class TestRenderAndManifestEdges:
    def test_ensure_render_includes_steps_manifest_scripts_and_restart(self):
        result = startup.EnsureResult(
            ok=False,
            reason="restart_timeout",
            message="still running",
            endpoint="http://127.0.0.1:9877/mcp",
            steps=["status: fusion_up_addin_down"],
            manifest={
                "path": "C:/AddIns/AutodeskFusionMCP/AutodeskFusionMCP.manifest",
                "target": "C:/checkout/AutodeskFusionMCP.manifest",
            },
            scripts=[{"folder": "C:/checkout", "after": True}],
            restarted=True,
            elapsed_s=1.25,
        )

        text = result.render()

        assert "restarted: True" in text
        assert "elapsed_s: 1.2" in text
        assert "manifest: C:/AddIns" in text
        assert "manifest_target: C:/checkout" in text
        assert "script: C:/checkout runOnStartup=True" in text
        assert result.to_dict()["manifest"]["target"].endswith(
            "AutodeskFusionMCP.manifest"
        )

    def test_manifest_as_dict_includes_target_only_when_resolved_differently(self):
        plain = startup.ManifestResult(
            ok=True, reason="ready", message="m", path="p", changed=True, value=True
        )
        linked = startup.ManifestResult(
            ok=True, reason="ready", message="m", path="p", target="t"
        )
        assert "target" not in plain.as_dict()
        assert linked.as_dict()["target"] == "t"

    def test_non_object_manifest_is_invalid(self, tmp_path):
        manifest = tmp_path / "AutodeskFusionMCP.manifest"
        manifest.write_text("[]", encoding="utf-8")
        result = startup.enable_run_on_startup_manifest(manifest)
        assert result.ok is False
        assert result.reason == "manifest_invalid"

    def test_atomic_write_cleans_the_temp_file_when_replace_fails(
        self, tmp_path, monkeypatch
    ):
        target = tmp_path / "x.json"

        def broken_replace(src, dst):
            raise OSError("disk full")

        monkeypatch.setattr(startup.os, "replace", broken_replace)
        with pytest.raises(OSError, match="disk full"):
            startup._atomic_write_text(target, "{}")
        assert list(tmp_path.iterdir()) == []

    def test_manifest_write_failure_is_reported(self, tmp_path, monkeypatch):
        manifest = tmp_path / "AutodeskFusionMCP.manifest"
        manifest.write_text('{"id": "x", "runOnStartup": false}', encoding="utf-8")

        def fail(path, text):
            raise OSError("read-only disk")

        monkeypatch.setattr(startup, "_atomic_write_text", fail)
        result = startup.enable_run_on_startup_manifest(manifest)
        assert result.reason == "manifest_not_writable"
        assert "read-only disk" in result.message

    def test_manifest_read_back_invalid_json_is_unconfirmed(
        self, tmp_path, monkeypatch
    ):
        manifest = tmp_path / "AutodeskFusionMCP.manifest"
        manifest.write_text('{"id": "x", "runOnStartup": false}', encoding="utf-8")
        monkeypatch.setattr(
            startup,
            "_atomic_write_text",
            lambda path, text: path.write_text("not json", encoding="utf-8"),
        )
        result = startup.enable_run_on_startup_manifest(manifest)
        assert result.reason == "manifest_write_unconfirmed"

    def test_manifest_read_back_false_is_unconfirmed(self, tmp_path, monkeypatch):
        manifest = tmp_path / "AutodeskFusionMCP.manifest"
        manifest.write_text('{"id": "x", "runOnStartup": false}', encoding="utf-8")
        monkeypatch.setattr(
            startup,
            "_atomic_write_text",
            lambda path, text: path.write_text(
                '{"id": "x", "runOnStartup": false}', encoding="utf-8"
            ),
        )
        result = startup.enable_run_on_startup_manifest(manifest)
        assert result.reason == "manifest_write_unconfirmed"
        assert "did not stick" in result.message

    def test_manifest_resolve_oserror_is_tolerated(self, tmp_path, monkeypatch):
        manifest = tmp_path / "AutodeskFusionMCP.manifest"
        manifest.write_text('{"id": "x", "runOnStartup": false}', encoding="utf-8")

        def broken_resolve(self, strict=False):
            raise OSError("cannot resolve")

        monkeypatch.setattr(Path, "resolve", broken_resolve)
        result = startup.enable_run_on_startup_manifest(manifest)
        assert result.ok is True

    def test_manifest_access_oserror_is_not_writable(self, tmp_path, monkeypatch):
        manifest = tmp_path / "AutodeskFusionMCP.manifest"
        manifest.write_text('{"id": "x", "runOnStartup": false}', encoding="utf-8")

        def broken_access(path, mode):
            raise OSError("access failed")

        monkeypatch.setattr(startup.os, "access", broken_access)
        result = startup.enable_run_on_startup_manifest(manifest)
        assert result.reason == "manifest_not_writable"

    def test_installed_manifest_path_returns_the_first_candidate_when_missing(
        self, tmp_path
    ):
        found = startup.installed_manifest_path(
            environ={"APPDATA": str(tmp_path)}, system="windows", addin_name="X"
        )
        assert found is not None
        assert found.parts[-2:] == ("X", "X.manifest")
        assert found.is_file() is False

    def test_installed_manifest_path_without_home_on_darwin_is_none(self):
        assert (
            startup.installed_manifest_path(environ={}, system="darwin", addin_name="X")
            is None
        )

    def test_shipped_addin_name_finds_checkout_and_package_sources(
        self, monkeypatch, tmp_path
    ):
        from autodesk_fusion_mcp import addon_install

        assert startup._shipped_addin_name() == "AutodeskFusionMCP"
        fake_source = tmp_path / "addon"
        fake_source.mkdir()
        (fake_source / "FakeAddin.manifest").write_text('{"id": "x"}', encoding="utf-8")
        monkeypatch.setattr(addon_install, "add_on_source", lambda: fake_source)
        assert startup._shipped_addin_name() == "FakeAddin"
        dirs = startup._default_addins_dirs({"APPDATA": str(tmp_path)}, "windows")
        assert dirs == [tmp_path / addon_install.ADD_INS_TAIL]

    def test_installed_manifest_path_is_none_when_addin_name_cannot_resolve(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(
            startup,
            "_shipped_addin_name",
            lambda: (_ for _ in ()).throw(RuntimeError("broken install")),
        )
        assert (
            startup.installed_manifest_path(
                environ={"APPDATA": str(tmp_path)}, system="windows"
            )
            is None
        )

    def test_read_manifest_id_handles_missing_and_bad_files(self, tmp_path):
        missing = tmp_path / "missing"
        assert startup._read_manifest_id(missing) is None
        invalid = tmp_path / "invalid"
        invalid.write_text("{bad", encoding="utf-8")
        assert startup._read_manifest_id(invalid) is None
        array = tmp_path / "array"
        array.write_text("[]", encoding="utf-8")
        assert startup._read_manifest_id(array) is None
        no_id = tmp_path / "no_id"
        no_id.write_text('{"id": "  "}', encoding="utf-8")
        assert startup._read_manifest_id(no_id) is None
        valid = tmp_path / "valid"
        valid.write_text('{"id": "abc"}', encoding="utf-8")
        assert startup._read_manifest_id(valid) == "abc"


class TestApiTickEdges:
    def test_raw_dict_result_and_malformed_payloads(self):
        result = startup.ensure_script_run_on_startup(
            addin_name="X",
            addin_id="i",
            folder="/f",
            connection=_FakeConnection(
                {"executed": True, "result": {"matches": [{"after": True}]}}
            ),
        )
        assert result.ok is True

        for payload, reason in [
            ("no payload", "api_result_unreadable"),
            ({"matches": "nope"}, "api_result_unreadable"),
            ({"matches": [1]}, "api_result_unreadable"),
        ]:
            fields = (
                {"executed": True}
                if payload == "no payload"
                else {"executed": True, "result": json.dumps(payload)}
            )
            outcome = startup.ensure_script_run_on_startup(
                addin_name="X",
                addin_id="i",
                folder="/f",
                connection=_FakeConnection(fields),
            )
            assert outcome.reason == reason


class TestEnsureRunningEdges:
    @pytest.fixture(autouse=True)
    def _no_live_probe(self, monkeypatch):
        monkeypatch.setattr(
            startup,
            "_poll_endpoint",
            lambda *a, **k: (
                False,
                startup.ProbeResult("timeout", "test"),
                1.0,
            ),
        )

    @pytest.fixture
    def manifest(self, tmp_path):
        path = tmp_path / "AutodeskFusionMCP.manifest"
        path.write_text(
            json.dumps({"id": "abc", "runOnStartup": False}), encoding="utf-8"
        )
        return path

    def _status(self, value, *, probe="timeout", fusion=True):
        return startup.StatusReport(
            status=value,
            endpoint="http://127.0.0.1:9877/mcp",
            platform="windows",
            fusion_running=fusion,
            launcher_running=False,
            probe=probe,
            detail=f"{value} detail",
        )

    def test_status_remote_branch_is_refused(self, monkeypatch):
        monkeypatch.setattr(
            startup,
            "check_status",
            lambda **kwargs: self._status("remote_or_unsupported"),
        )
        outcome = startup.ensure_running(host="127.0.0.1", system="windows")
        assert outcome.reason == "remote_or_unsupported"

    def test_missing_manifest_location_is_reported(self, monkeypatch, manifest):
        monkeypatch.setattr(
            startup,
            "check_status",
            lambda **kwargs: self._status("ready", probe="ready"),
        )
        monkeypatch.setattr(startup, "installed_manifest_path", lambda **kwargs: None)
        outcome = startup.ensure_running(host="127.0.0.1", system="windows")
        assert outcome.reason == "manifest_not_found"

    def test_restart_without_a_launcher_does_not_close_fusion(
        self, monkeypatch, manifest
    ):
        monkeypatch.setattr(
            startup,
            "check_status",
            lambda **kwargs: self._status("fusion_up_addin_down"),
        )
        monkeypatch.setattr(
            startup, "installed_manifest_path", lambda **kwargs: manifest
        )
        monkeypatch.setattr(
            startup,
            "try_start_addin",
            lambda *a, **k: startup.UiAutomationResult(
                False, "ui_dialog_not_found", "no dialog"
            ),
        )
        monkeypatch.setattr(startup, "discover_launcher", lambda *a: None)
        outcome = startup.ensure_running(
            host="127.0.0.1", system="windows", allow_restart_fusion=True
        )
        assert outcome.reason == "launcher_not_found"

    def test_restart_relaunch_failure_is_reported(self, monkeypatch, manifest):
        target = _startup_platform.LaunchTarget("windows_exe", Path("x"))
        monkeypatch.setattr(
            startup,
            "check_status",
            lambda **kwargs: self._status("fusion_up_addin_down"),
        )
        monkeypatch.setattr(
            startup, "installed_manifest_path", lambda **kwargs: manifest
        )
        monkeypatch.setattr(
            startup,
            "try_start_addin",
            lambda *a, **k: startup.UiAutomationResult(False, "no", "no dialog"),
        )
        monkeypatch.setattr(startup, "discover_launcher", lambda *a: target)
        monkeypatch.setattr(
            startup,
            "graceful_restart_fusion",
            lambda *a, **k: startup.RestartOutcome(True, "restart_ready", "closed"),
        )

        def fail_launch(*a):
            raise OSError("cannot relaunch")

        monkeypatch.setattr(startup, "launch_target", fail_launch)
        outcome = startup.ensure_running(
            host="127.0.0.1", system="windows", allow_restart_fusion=True
        )
        assert outcome.reason == "launch_failed"
        assert outcome.restarted is False

    def test_restart_poll_timeout_is_reported(self, monkeypatch, manifest):
        target = _startup_platform.LaunchTarget("windows_exe", Path("x"))
        monkeypatch.setattr(
            startup,
            "check_status",
            lambda **kwargs: self._status("fusion_up_addin_down"),
        )
        monkeypatch.setattr(
            startup, "installed_manifest_path", lambda **kwargs: manifest
        )
        monkeypatch.setattr(
            startup,
            "try_start_addin",
            lambda *a, **k: startup.UiAutomationResult(False, "no", "no dialog"),
        )
        monkeypatch.setattr(startup, "discover_launcher", lambda *a: target)
        monkeypatch.setattr(
            startup,
            "graceful_restart_fusion",
            lambda *a, **k: startup.RestartOutcome(True, "restart_ready", "closed"),
        )
        monkeypatch.setattr(startup, "launch_target", lambda *a: None)
        monkeypatch.setattr(
            startup,
            "_poll_endpoint",
            lambda *a, **k: (
                False,
                startup.ProbeResult("timeout", "still silent"),
                240.0,
            ),
        )
        monkeypatch.setattr(
            startup,
            "process_snapshot",
            lambda system: startup.ProcessSnapshot(True, False, True, detail="alive"),
        )
        outcome = startup.ensure_running(
            host="127.0.0.1", system="windows", allow_restart_fusion=True
        )
        assert outcome.reason == "start_timeout"
        assert outcome.restarted is True
        assert "alive" in outcome.message

    def test_ui_success_with_ping_timeout_reports_manual_fallback(
        self, monkeypatch, manifest
    ):
        monkeypatch.setattr(
            startup,
            "check_status",
            lambda **kwargs: self._status("fusion_up_addin_down"),
        )
        monkeypatch.setattr(
            startup, "installed_manifest_path", lambda **kwargs: manifest
        )
        monkeypatch.setattr(
            startup,
            "try_start_addin",
            lambda *a, **k: startup.UiAutomationResult(True, "ui_started", "clicked"),
        )
        monkeypatch.setattr(
            startup,
            "_poll_endpoint",
            lambda *a, **k: (
                False,
                startup.ProbeResult("timeout", "silent"),
                15.0,
            ),
        )
        outcome = startup.ensure_running(host="127.0.0.1", system="windows")
        assert outcome.reason == "addin_start_failed"
        assert "did not answer after UI automation" in outcome.message
        assert "Shift+S" in outcome.message
