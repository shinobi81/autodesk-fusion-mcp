"""Platform seams of the startup helper, exercised without touching a real OS."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from autodesk_fusion_mcp import _startup_platform as sp


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _payload(root: Path, hash_name: str, *, size: int = 120_000) -> Path:
    directory = root / "Autodesk" / "webdeploy" / "production" / hash_name
    _write(directory / "Fusion360.exe", b"x" * size)
    return directory


def _launcher(
    directory: Path, *, with_ini: bool = True, cmd: str | None = None
) -> Path:
    launcher = _write(directory / "FusionLauncher.exe", b"l" * 12_000)
    if with_ini:
        target = cmd if cmd is not None else f'""{directory / "Fusion360.exe"}""'
        text = (
            "[Launcher]\n"
            "stream = production\n"
            "auid = AutodeskInc.Fusion360\n"
            f"cmd = {target}\n"
            "global = False\n"
        )
        _write(directory / "FusionLauncher.exe.ini", text.encode("utf-16"))
    return launcher


class TestProcessSnapshot:
    @pytest.mark.parametrize(
        ("names", "expected"),
        [
            (["Fusion360.exe"], (True, False)),
            (["fusion360.EXE", "FusionLauncher.exe"], (True, True)),
            (["FusionLauncher.exe"], (False, True)),
            (["notepad.exe"], (False, False)),
            ([], (False, False)),
        ],
    )
    def test_classify_windows_process_names(self, names, expected):
        assert sp._classify_processes(names) == expected

    def test_windows_snapshot_uses_the_process_names(self, monkeypatch):
        monkeypatch.setattr(
            sp, "_windows_process_names", lambda: ["FusionLauncher.exe"]
        )
        snap = sp.process_snapshot("windows")
        assert snap.enumerated is True
        assert snap.fusion_running is False
        assert snap.launcher_running is True

    def test_darwin_snapshot_recognises_the_app_binary(self, monkeypatch):
        app_binary = "/Applications/Autodesk Fusion.app/Contents/MacOS/Autodesk Fusion"
        monkeypatch.setattr(
            sp,
            "_darwin_process_names",
            lambda: [app_binary],
        )
        snap = sp.process_snapshot("darwin")
        assert snap.enumerated is True
        assert snap.fusion_running is True
        assert snap.launcher_running is False

    def test_darwin_snapshot_ignores_unrelated_processes(self, monkeypatch):
        monkeypatch.setattr(sp, "_darwin_process_names", lambda: ["/usr/bin/python3"])
        snap = sp.process_snapshot("darwin")
        assert snap.fusion_running is False
        assert snap.launcher_running is False

    def test_darwin_process_listing_reports_ps_failure(self, monkeypatch):
        class Result:
            returncode = 1
            stdout = ""
            stderr = "ps failed"

        monkeypatch.setattr(subprocess, "run", lambda *a, **k: Result())
        with pytest.raises(OSError, match="ps failed"):
            sp._darwin_process_names()

    def test_darwin_process_listing_reads_ps_lines(self, monkeypatch):
        class Result:
            returncode = 0
            stdout = "/usr/bin/a\n\n/Applications/x\n"
            stderr = ""

        monkeypatch.setattr(subprocess, "run", lambda *a, **k: Result())
        assert sp._darwin_process_names() == ["/usr/bin/a", "/Applications/x"]

    def test_an_os_error_becomes_an_uncertain_snapshot(self, monkeypatch):
        def boom(*args, **kwargs):
            raise OSError("no snapshot")

        monkeypatch.setattr(sp, "_windows_process_names", boom)
        snap = sp.process_snapshot("windows")
        assert snap.enumerated is False
        assert snap.fusion_running is None
        assert "no snapshot" in snap.detail

    def test_an_unsupported_system_is_not_enumerated(self):
        snap = sp.process_snapshot("linux")
        assert snap.enumerated is False
        assert snap.fusion_running is None


class TestLauncherIni:
    @pytest.mark.parametrize(
        "raw",
        [
            b'[Launcher]\ncmd = ""C:\\Apps\\Fusion\\Fusion360.exe""\n',
            b"\xff\xfe"
            + '[Launcher]\ncmd = ""C:\\Apps\\Fusion\\Fusion360.exe""\n'.encode(
                "utf-16-le"
            ),
            b'\xef\xbb\xbf[Launcher]\ncmd = "C:\\Apps\\Fusion\\Fusion360.exe"\n',
        ],
    )
    def test_decode_and_parse_utf16_or_utf8(self, raw):
        text = sp.decode_launcher_ini(raw)
        assert sp.parse_launcher_ini(text) == "C:\\Apps\\Fusion\\Fusion360.exe"

    def test_missing_cmd_is_none(self):
        assert sp.parse_launcher_ini("[Launcher]\nstream = production\n") is None

    def test_cmd_with_trailing_arguments_keeps_the_quoted_exe(self):
        text = '[Launcher]\ncmd = "C:\\Program Files\\Fusion\\Fusion360.exe" --flag\n'
        assert sp.parse_launcher_ini(text) == "C:\\Program Files\\Fusion\\Fusion360.exe"


class TestWindowsLauncherDiscovery:
    def test_stub_ini_launcher_beats_the_newer_bare_payload_launcher(
        self, tmp_path, monkeypatch
    ):
        root = tmp_path / "local"
        production = root / "Autodesk" / "webdeploy" / "production"
        stub = production / "stub"
        payload = _payload(root, "payload")
        _launcher(payload, with_ini=False)
        # Make the payload dir newer, as on the live install.
        now = time.time()
        os.utime(payload, (now + 10, now + 10))
        _launcher(stub, with_ini=True, cmd=f'""{payload / "Fusion360.exe"}""')
        monkeypatch.setenv("LOCALAPPDATA", str(root))
        monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
        monkeypatch.setenv("ProgramData", str(tmp_path / "programdata"))
        for name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            monkeypatch.delenv(name, raising=False)

        target = sp.discover_windows_launcher()

        assert target is not None
        assert target.kind == "windows_ini_launcher"
        assert target.path == stub / "FusionLauncher.exe"
        assert target.target == payload / "Fusion360.exe"

    def test_newest_valid_ini_candidate_wins(self, tmp_path, monkeypatch):
        root = tmp_path / "local"
        production = root / "Autodesk" / "webdeploy" / "production"
        payload = _payload(root, "payload")
        older = production / "older"
        newer = production / "newer"
        _launcher(older, cmd=f'"{payload / "Fusion360.exe"}"')
        _launcher(newer, cmd=f'"{payload / "Fusion360.exe"}"')
        old = time.time() - 100
        os.utime(older / "FusionLauncher.exe", (old, old))
        os.utime(older / "FusionLauncher.exe.ini", (old, old))
        monkeypatch.setenv("LOCALAPPDATA", str(root))
        monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
        monkeypatch.setenv("ProgramData", str(tmp_path / "programdata"))
        for name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            monkeypatch.delenv(name, raising=False)

        target = sp.discover_windows_launcher()

        assert target is not None
        assert target.path.parent == newer

    def test_ini_pointing_at_a_missing_exe_is_not_a_valid_ini_candidate(
        self, tmp_path, monkeypatch
    ):
        root = tmp_path / "local"
        production = root / "Autodesk" / "webdeploy" / "production"
        payload = _payload(root, "payload")
        _launcher(payload, with_ini=False)
        broken = production / "broken"
        _launcher(broken, with_ini=True, cmd='""C:\\missing\\Fusion360.exe""')
        monkeypatch.setenv("LOCALAPPDATA", str(root))
        monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
        monkeypatch.setenv("ProgramData", str(tmp_path / "programdata"))
        for name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            monkeypatch.delenv(name, raising=False)

        old = time.time() - 100
        for path in broken.iterdir():
            os.utime(path, (old, old))
        target = sp.discover_windows_launcher()

        assert target is not None
        assert target.kind == "windows_launcher"
        assert target.path.parent == payload

    def test_no_complete_payload_means_no_launcher(self, tmp_path, monkeypatch):
        root = tmp_path / "local"
        directory = root / "Autodesk" / "webdeploy" / "production" / "stub"
        _write(directory / "Fusion360.exe", b"tiny")
        _launcher(directory)
        monkeypatch.setenv("LOCALAPPDATA", str(root))
        for name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            monkeypatch.delenv(name, raising=False)

        assert sp.discover_windows_launcher() is None

    def test_bare_launcher_when_no_ini_or_shortcut(self, tmp_path, monkeypatch):
        root = tmp_path / "local"
        payload = _payload(root, "payload")
        _launcher(payload, with_ini=False)
        monkeypatch.setenv("LOCALAPPDATA", str(root))
        monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
        monkeypatch.setenv("ProgramData", str(tmp_path / "programdata"))
        for name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            monkeypatch.delenv(name, raising=False)

        target = sp.discover_windows_launcher()

        assert target is not None
        assert target.kind == "windows_launcher"
        assert target.path == payload / "FusionLauncher.exe"

    def test_payload_exe_when_no_launcher_exists(self, tmp_path, monkeypatch):
        root = tmp_path / "local"
        payload = _payload(root, "payload")
        monkeypatch.setenv("LOCALAPPDATA", str(root))
        monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
        monkeypatch.setenv("ProgramData", str(tmp_path / "programdata"))
        for name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            monkeypatch.delenv(name, raising=False)

        target = sp.discover_windows_launcher()

        assert target is not None
        assert target.kind == "windows_exe"
        assert target.path == payload / "Fusion360.exe"

    def test_start_menu_shortcut_fallback(self, tmp_path, monkeypatch):
        root = tmp_path / "local"
        _payload(root, "payload")
        appdata = tmp_path / "appdata"
        shortcut = _write(
            appdata
            / "Microsoft"
            / "Windows"
            / "Start Menu"
            / "Programs"
            / "Autodesk Fusion.lnk",
            b"lnk",
        )
        monkeypatch.setenv("LOCALAPPDATA", str(root))
        monkeypatch.setenv("APPDATA", str(appdata))
        monkeypatch.setenv("ProgramData", str(tmp_path / "programdata"))
        for name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            monkeypatch.delenv(name, raising=False)

        target = sp.discover_windows_launcher()

        assert target is not None
        assert target.kind == "windows_shortcut"
        assert target.path == shortcut

    def test_a_global_root_is_searched_too(self, tmp_path, monkeypatch):
        root = tmp_path / "program"
        payload = _payload(root, "global")
        _launcher(payload)
        monkeypatch.delenv("LOCALAPPDATA", raising=False)
        monkeypatch.setenv("ProgramFiles", str(root))
        monkeypatch.delenv("ProgramFiles(x86)", raising=False)
        monkeypatch.delenv("ProgramW6432", raising=False)

        target = sp.discover_windows_launcher()

        assert target is not None
        assert target.kind == "windows_ini_launcher"


class TestDetachedLaunch:
    def test_windows_launch_passes_shell_execute_a_success_code(self, tmp_path):
        calls = []

        def shell(path):
            calls.append(path)
            return 33

        sp.launch_windows_detached(tmp_path / "FusionLauncher.exe", shell_execute=shell)
        assert calls == [tmp_path / "FusionLauncher.exe"]

    def test_windows_launch_raises_on_shell_execute_failure(self, tmp_path):
        with pytest.raises(OSError, match="detached launch"):
            sp.launch_windows_detached(tmp_path / "x.exe", shell_execute=lambda path: 2)

    def test_macos_open_command_forwards_endpoint_env(self, tmp_path):
        target = sp.LaunchTarget(
            kind="macos_bundle",
            path=tmp_path / "Autodesk Fusion.app",
            bundle_id="com.autodesk.fusion360",
        )
        commands = sp.macos_open_commands(
            target,
            {
                "FUSION_MCP_HTTP_PORT": "9999",
                "FUSION_MCP_HTTP_HOST": "127.0.0.1",
                "FUSION_MCP_TOKEN": "secret",
                "FUSION_MCP_TOKEN_FILE": "/tmp/tok",
                "IGNORED": "x",
            },
        )

        expected_env = [
            "--env",
            "FUSION_MCP_HTTP_HOST=127.0.0.1",
            "--env",
            "FUSION_MCP_HTTP_PORT=9999",
            "--env",
            "FUSION_MCP_TOKEN=secret",
            "--env",
            "FUSION_MCP_TOKEN_FILE=/tmp/tok",
        ]
        assert commands[0] == ["open", *expected_env, "-b", "com.autodesk.fusion360"]
        assert commands[-1] == ["open", *expected_env, "-a", str(target.path)]

    def test_macos_launch_tries_the_fallback_when_the_first_open_fails(self, tmp_path):
        target = sp.LaunchTarget(
            kind="macos_bundle",
            path=tmp_path / "Autodesk Fusion.app",
            bundle_id="com.autodesk.fusion360",
        )
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 1 if len(calls) == 1 else 0)

        sp.launch_darwin(target, {}, run=run)

        assert len(calls) == 2

    def test_macos_launch_raises_when_every_open_fails(self, tmp_path):
        target = sp.LaunchTarget(
            kind="macos_bundle",
            path=tmp_path / "Autodesk Fusion.app",
            bundle_id="com.autodesk.fusion360",
        )
        with pytest.raises(OSError, match="open"):
            sp.launch_darwin(
                target,
                {},
                run=lambda command, **kwargs: subprocess.CompletedProcess(command, 1),
            )

    def test_darwin_bundle_discovery_prefers_an_existing_bundle(self, tmp_path):
        bundle = tmp_path / "Applications" / "Autodesk Fusion.app"
        _write(bundle / "Contents" / "MacOS" / "Autodesk Fusion", b"x")

        target = sp.discover_darwin_bundle(environ={"HOME": str(tmp_path)})

        assert target is not None
        assert target.kind == "macos_bundle"
        assert target.path == bundle
        assert target.bundle_id == "com.autodesk.fusion360"

    def test_darwin_bundle_discovery_uses_mdfind_when_paths_miss(
        self, tmp_path, monkeypatch
    ):
        def fake_run(command, **kwargs):
            if command[0] == "mdfind" and "com.autodesk.mas.fusion360" in command[-1]:
                return subprocess.CompletedProcess(
                    command, 0, f"{tmp_path}/MAS.app\n", ""
                )
            if command[0] == "mdfind":
                return subprocess.CompletedProcess(command, 0, "", "")
            return subprocess.CompletedProcess(command, 1, "", "")

        monkeypatch.setattr(subprocess, "run", fake_run)
        target = sp.discover_darwin_bundle(environ={"HOME": str(tmp_path / "home")})

        assert target is not None
        assert target.path == tmp_path / "MAS.app"
        assert target.bundle_id == "com.autodesk.mas.fusion360"


class TestUiGeometryAndRegistry:
    def test_click_points_scale_with_the_dialog_width(self):
        reference = sp.ui_click_points((0, 0, 1612, 1031), 0)
        scaled = sp.ui_click_points((0, 0, 1075, 688), 0)

        assert reference is not None and scaled is not None
        assert reference["search"] == (180, 80)
        assert reference["row"] == (450, 162)
        assert reference["run"] == (651, 162)
        assert scaled["search"] == (120, 53)
        assert scaled["run"][1] == 108
        row1 = sp.ui_click_points((0, 0, 1612, 1031), 1)
        assert row1 is not None
        assert row1["run"] == (651, 207)

    def test_click_points_refuse_a_negative_row(self):
        with pytest.raises(ValueError):
            sp.ui_click_points((0, 0, 1612, 1031), -1)

    def test_click_points_outside_the_screen_return_none(self):
        assert (
            sp.ui_click_points((0, 0, 1612, 1031), 0, screen=(0, 0, 500, 100)) is None
        )
        assert (
            sp.ui_click_points((0, 0, 1612, 1031), 0, screen=(0, 0, 2000, 1200))
            is not None
        )
        assert (
            sp.ui_click_points(
                (-900, -500, 712, 531), 0, screen=(-1000, -600, 1000, 600)
            )
            is not None
        )

    def test_registry_order_selects_the_row_matching_canonical_folder(self, tmp_path):
        target_folder = tmp_path / "AddIns" / "AutodeskFusionMCP"
        other_folder = tmp_path / "checkout" / "addon"
        entries = [
            {"name": "Other", "path": str(other_folder / "Other.py")},
            {
                "name": "AutodeskFusionMCP",
                "path": str(other_folder / "AutodeskFusionMCP.py"),
            },
            {
                "name": "AutodeskFusionMCP",
                "path": str(target_folder / "AutodeskFusionMCP.py"),
            },
        ]

        assert (
            sp.registry_row_index(
                entries,
                addin_name="AutodeskFusionMCP",
                canonical_folder=str(target_folder),
            )
            == 1
        )

    def test_registry_row_is_unknown_when_no_same_name_entry_matches(self, tmp_path):
        entries = [
            {
                "name": "AutodeskFusionMCP",
                "path": str(tmp_path / "elsewhere" / "AutodeskFusionMCP.py"),
            }
        ]

        assert (
            sp.registry_row_index(
                entries,
                addin_name="AutodeskFusionMCP",
                canonical_folder=str(tmp_path / "target"),
            )
            is None
        )

    def test_an_empty_registry_is_unknown_not_row_zero(self):
        assert (
            sp.registry_row_index(
                [], addin_name="AutodeskFusionMCP", canonical_folder="/x"
            )
            is None
        )

    def test_a_registry_with_no_same_name_entry_is_unknown(self, tmp_path):
        assert (
            sp.registry_row_index(
                [{"name": "Other", "path": str(tmp_path / "Other.py")}],
                addin_name="AutodeskFusionMCP",
                canonical_folder=str(tmp_path),
            )
            is None
        )

    def test_dialog_title_matches_only_the_scripts_dialog(self):
        assert sp.dialog_title_matches("Scripts and Add-Ins") is True
        assert sp.dialog_title_matches("Add-Ins") is True
        assert sp.dialog_title_matches("Untitled - Autodesk Fusion") is False

    def test_read_registry_entries_reads_the_newest_install_id_file(self, tmp_path):
        base = tmp_path / "Autodesk" / sp.FUSION_PRODUCT_FOLDER
        (base / "AAA").mkdir(parents=True)
        (base / "BBB").mkdir(parents=True)
        older = base / "AAA" / "JSLoadedScriptsinfo"
        newer = base / "BBB" / "JSLoadedScriptsinfo"
        older.write_text(
            json.dumps({"loadedScripts": [{"name": "Old"}]}), encoding="utf-8"
        )
        newer.write_text(
            json.dumps({"loadedScripts": [{"name": "New"}]}), encoding="utf-8"
        )
        now = time.time()
        os.utime(older, (now - 50, now - 50))
        os.utime(newer, (now, now))

        entries = sp.read_registry_entries(
            environ={"APPDATA": str(tmp_path)}, system="windows"
        )

        assert entries == [{"name": "New"}]

    def test_read_registry_entries_handles_missing_and_bad_json(self, tmp_path):
        assert sp.read_registry_entries(environ={}, system="windows") is None
        base = tmp_path / "Autodesk" / sp.FUSION_PRODUCT_FOLDER / "id"
        base.mkdir(parents=True)
        (base / "JSLoadedScriptsinfo").write_text("{bad", encoding="utf-8")
        assert (
            sp.read_registry_entries(
                environ={"APPDATA": str(tmp_path)}, system="windows"
            )
            is None
        )

    def test_read_registry_entries_reads_the_mas_container_on_darwin(self, tmp_path):
        home = tmp_path / "home"
        tail = "Library/Application Support/Autodesk/Autodesk Fusion 360"
        directory = (
            home / "Library/Containers/com.autodesk.mas.fusion360/Data" / tail / "id"
        )
        directory.mkdir(parents=True)
        (directory / "JSLoadedScriptsinfo").write_text(
            json.dumps({"loadedScripts": [{"name": "MAS"}]}), encoding="utf-8"
        )

        entries = sp.read_registry_entries(environ={"HOME": str(home)}, system="darwin")

        assert entries == [{"name": "MAS"}]


class _FakeRestartBackend:
    def __init__(self, *, alive_sequence=None, new_window=False, close_result=True):
        self.alive_sequence = list(alive_sequence or [True, False])
        self.new_window = new_window
        self.close_result = close_result
        self.closed = []
        self.cancelled = []
        self.sleeps = 0
        self._windows = {10, 11, 12}

    def main_window(self):
        return 10

    def visible_windows(self):
        return set(self._windows)

    def request_close(self, hwnd):
        self.closed.append(hwnd)
        return self.close_result

    def fusion_alive(self):
        if self.alive_sequence is None:
            return True
        if self.alive_sequence:
            return self.alive_sequence.pop(0)
        return False

    def cancel_dialog(self, hwnd):
        self.cancelled.append(hwnd)

    def sleep(self, seconds):
        self.sleeps += 1
        if self.new_window and self.sleeps == 1:
            self._windows.add(99)


class TestGracefulRestart:
    def test_clean_exit_succeeds(self):
        backend = _FakeRestartBackend(alive_sequence=[True, False])
        outcome = sp.graceful_restart_fusion(
            backend=backend, system="windows", timeout=5
        )
        assert outcome.ok is True
        assert backend.closed == [10]

    def test_a_new_dialog_cancels_the_restart_and_preserves_the_document(self):
        backend = _FakeRestartBackend(alive_sequence=[True] * 5, new_window=True)
        outcome = sp.graceful_restart_fusion(
            backend=backend, system="windows", timeout=5
        )
        assert outcome.ok is False
        assert outcome.aborted is True
        assert outcome.reason == "restart_aborted_save_prompt"
        assert backend.cancelled == [99]

    def test_fusion_that_does_not_exit_times_out_without_killing(self):
        backend = _FakeRestartBackend()
        backend.alive_sequence = None
        outcome = sp.graceful_restart_fusion(
            backend=backend, system="windows", timeout=0.01
        )
        assert outcome.ok is False
        assert outcome.reason == "restart_timeout"

    def test_missing_window_or_refused_close_is_reported(self):
        backend = _FakeRestartBackend()
        backend.main_window = lambda: None
        assert (
            sp.graceful_restart_fusion(
                backend=backend, system="windows", timeout=1
            ).reason
            == "fusion_window_not_found"
        )
        backend = _FakeRestartBackend(close_result=False)
        assert (
            sp.graceful_restart_fusion(
                backend=backend, system="windows", timeout=1
            ).reason
            == "close_failed"
        )

    def test_a_backend_exception_becomes_a_structured_reason(self):
        class Broken:
            def main_window(self):
                raise OSError("user32 exploded")

        outcome = sp.graceful_restart_fusion(
            backend=Broken(), system="windows", timeout=1
        )
        assert outcome.ok is False
        assert outcome.reason == "restart_ui_error"
        assert "user32 exploded" in outcome.message

    def test_macos_restart_is_refused_with_the_tcc_blocker(self, tmp_path):
        outcome = sp.graceful_restart_fusion(
            target=sp.LaunchTarget("macos_bundle", tmp_path / "Autodesk Fusion.app"),
            system="darwin",
            backend=None,
            timeout=1,
        )
        assert outcome.ok is False
        assert outcome.reason == "restart_requires_manual_on_macos"
        assert "Accessibility" in outcome.message


class TestPlatformEdges:
    def test_decode_falls_back_to_utf16_without_a_bom(self):
        assert sp.decode_launcher_ini(b"\x80\x00")

    def test_parse_ignores_lines_without_equals(self):
        assert (
            sp.parse_launcher_ini("[Launcher]\ngarbage\ncmd = C:\\a\\Fusion360.exe\n")
            == "C:\\a\\Fusion360.exe"
        )

    def test_production_dirs_skip_files_and_deduplicate_roots(self, tmp_path):
        root = tmp_path / "root"
        production = root / "Autodesk" / "webdeploy" / "production"
        production.mkdir(parents=True)
        (production / "not-a-dir.txt").write_text("x", encoding="utf-8")
        (production / "hash").mkdir()
        other = tmp_path / "other"
        missing = other / "Autodesk" / "webdeploy" / "production"
        missing.parent.mkdir(parents=True)
        (missing.parent / "production").write_text("not dir", encoding="utf-8")

        found = sp._windows_production_dirs(
            {
                "LOCALAPPDATA": str(root),
                "ProgramFiles": str(root),
                "ProgramW6432": str(other),
            }
        )

        assert found == [production / "hash"]

    def test_shortcut_scan_survives_rglob_and_stat_errors(self, tmp_path, monkeypatch):
        root = (
            tmp_path / "appdata" / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        )
        root.mkdir(parents=True)
        (root / "Fusion.lnk").write_bytes(b"lnk")
        real_rglob = Path.rglob
        real_is_file = Path.is_file

        def broken_rglob(self, pattern):
            if self == root:
                raise OSError("denied")
            return real_rglob(self, pattern)

        monkeypatch.setattr(Path, "rglob", broken_rglob)
        assert sp._windows_shortcuts({"APPDATA": str(tmp_path / "appdata")}) == []

        monkeypatch.setattr(Path, "rglob", real_rglob)

        def broken_is_file(self):
            if self.suffix == ".lnk":
                raise OSError("stat failed")
            return real_is_file(self)

        monkeypatch.setattr(Path, "is_file", broken_is_file)
        assert sp._windows_shortcuts({"APPDATA": str(tmp_path / "appdata")}) == []

    def test_unreadable_ini_and_ini_without_cmd_fall_back_to_bare_launcher(
        self, tmp_path, monkeypatch
    ):
        root = tmp_path / "local"
        production = root / "Autodesk" / "webdeploy" / "production"
        payload = _payload(root, "payload")
        _launcher(payload, with_ini=False)
        no_cmd = production / "no_cmd"
        _launcher(no_cmd, with_ini=True, cmd="")
        monkeypatch.setenv("LOCALAPPDATA", str(root))
        monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
        monkeypatch.setenv("ProgramData", str(tmp_path / "programdata"))
        for name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            monkeypatch.delenv(name, raising=False)

        target = sp.discover_windows_launcher()
        assert target is not None
        assert target.kind == "windows_launcher"

        real_read_bytes = Path.read_bytes

        def broken_read_bytes(self):
            if self.name.endswith(".ini"):
                raise OSError("unreadable")
            return real_read_bytes(self)

        monkeypatch.setattr(Path, "read_bytes", broken_read_bytes)
        target = sp.discover_windows_launcher()
        assert target is not None
        assert target.kind == "windows_launcher"

        monkeypatch.setattr(Path, "read_bytes", lambda self: b"\xff")
        target = sp.discover_windows_launcher()
        assert target is not None
        assert target.kind == "windows_launcher"

    def test_production_dir_permission_error_is_skipped(self, tmp_path, monkeypatch):
        root = tmp_path / "root"
        production = root / "Autodesk" / "webdeploy" / "production"
        production.mkdir(parents=True)
        real_iterdir = Path.iterdir

        def broken_iterdir(self):
            if self == production:
                raise PermissionError("denied")
            return real_iterdir(self)

        monkeypatch.setattr(Path, "iterdir", broken_iterdir)
        assert sp._windows_production_dirs({"LOCALAPPDATA": str(root)}) == []

    def test_mdfind_errors_return_none(self, monkeypatch):
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda *a, **k: (_ for _ in ()).throw(OSError("no mdfind")),
        )
        assert sp._mdfind_bundle("com.autodesk.fusion360") is None
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda *a, **k: subprocess.CompletedProcess(["mdfind"], 1, "", ""),
        )
        assert sp._mdfind_bundle("com.autodesk.fusion360") is None
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda *a, **k: (_ for _ in ()).throw(
                subprocess.TimeoutExpired(["mdfind"], 5)
            ),
        )
        assert sp._mdfind_bundle("com.autodesk.fusion360") is None

    def test_darwin_discovery_returns_none_when_nothing_is_found(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(sp, "_mdfind_bundle", lambda bundle_id: None)
        assert sp.discover_darwin_bundle(environ={"HOME": str(tmp_path)}) is None

    def test_launch_windows_reports_oserror_and_unexpected_errors(self, tmp_path):
        def raise_oserror(path):
            raise OSError("boom")

        def raise_value(path):
            raise ValueError("bad")

        with pytest.raises(OSError, match="boom"):
            sp.launch_windows_detached(tmp_path / "x.exe", shell_execute=raise_oserror)
        with pytest.raises(OSError, match="detached launch"):
            sp.launch_windows_detached(tmp_path / "x.exe", shell_execute=raise_value)

    def test_macos_launch_continues_after_an_oserror(self, tmp_path):
        target = sp.LaunchTarget(
            "macos_bundle",
            tmp_path / "Autodesk Fusion.app",
            bundle_id="com.autodesk.fusion360",
        )
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            if len(calls) == 1:
                raise OSError("open -b unsupported")
            return subprocess.CompletedProcess(command, 0, "", "")

        sp.launch_darwin(target, {}, run=run)
        assert len(calls) == 2

    def test_registry_row_skips_entries_without_a_path(self, tmp_path):
        entries = [
            {"name": "AutodeskFusionMCP", "path": ""},
            {"name": "AutodeskFusionMCP", "path": 123},
            {
                "name": "AutodeskFusionMCP",
                "path": str(tmp_path / "AutodeskFusionMCP.py"),
            },
        ]
        assert (
            sp.registry_row_index(
                entries,
                addin_name="AutodeskFusionMCP",
                canonical_folder=str(tmp_path),
            )
            == 2
        )

    def test_read_registry_handles_stat_errors_and_non_dict_documents(
        self, tmp_path, monkeypatch
    ):
        base = tmp_path / "Autodesk" / sp.FUSION_PRODUCT_FOLDER / "id"
        base.mkdir(parents=True)
        (base / "JSLoadedScriptsinfo").write_text("[]", encoding="utf-8")
        assert (
            sp.read_registry_entries(
                environ={"APPDATA": str(tmp_path)}, system="windows"
            )
            is None
        )

        def broken_stat(self):
            raise OSError("gone")

        monkeypatch.setattr(Path, "stat", broken_stat)
        assert (
            sp.read_registry_entries(
                environ={"APPDATA": str(tmp_path)}, system="windows"
            )
            is None
        )

    def test_graceful_restart_refuses_unsupported_systems(self):
        outcome = sp.graceful_restart_fusion(system="linux", timeout=1)
        assert outcome.ok is False
        assert outcome.reason == "restart_unsupported"

    def test_windows_ui_wrapper_branches(self, monkeypatch):
        monkeypatch.setattr(sp.os, "name", "posix")
        assert sp.windows_ui_start_addin("X", 0).reason == "ui_automation_unavailable"

        monkeypatch.setattr(sp.os, "name", "nt")
        called = []
        monkeypatch.setattr(
            sp,
            "_windows_ui_start_addin",
            lambda name, row, timeout: (
                called.append((name, row, timeout))
                or sp.UiAutomationResult(True, "ui_started", "ok")
            ),
        )
        result = sp.windows_ui_start_addin("X", 1, timeout=3)
        assert result.ok is True
        assert called == [("X", 1, 3)]


def test_file_size_and_newest_empty_edge_cases(tmp_path, monkeypatch):
    assert sp._newest([]) is None

    def broken_is_file(self):
        raise OSError("stat failed")

    monkeypatch.setattr(Path, "is_file", broken_is_file)
    assert sp._file_size(tmp_path / "x") == 0
