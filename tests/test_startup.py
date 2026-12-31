"""The consent-gated startup helper: status classification, manifest, launch, UI.

Every test here runs without Fusion.  Real HTTP endpoints on ephemeral loopback
ports cover the wire cases; platform behaviour is exercised through the seams in
``_startup_platform`` so the same suite runs on Linux, Windows and macOS.
"""

from __future__ import annotations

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

from autodesk_fusion_mcp import _token, startup
from autodesk_fusion_mcp.errors import FusionError
from autodesk_fusion_mcp import server as server_module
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
            ready = startup.check_status(
                host="127.0.0.1", port=port, system="windows"
            )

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
                fusion_running=None, launcher_running=False, enumerated=False,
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
    def test_the_options_match_the_cli_surface(self):
        flags = [opt for param in server_module.main.params for opt in param.opts]
        assert flags == [
            "--version",
            "--mode",
            "--install-addon",
            "--addin-dir",
            "--init-token",
            "--force",
            "--fusion-status",
            "--json",
            "--ensure-running",
            "--allow-restart-fusion",
        ]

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
                detail="Fusion360.exe is not running",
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
        assert (manifest.parent / f".{manifest.name}.").exists() is False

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
        target = (
            tmp_path
            / tail
            / "AutodeskFusionMCP"
            / "AutodeskFusionMCP.manifest"
        )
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
            tail = (
                "Library/Application Support/Autodesk/"
                "Autodesk Fusion 360/API/AddIns"
            )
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

    def test_the_generated_script_matches_canonically_and_only_ticks_matches(
        self, tmp_path
    ):
        import os as _os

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
        assert _os.path.realpath(target) == str(target.resolve())
