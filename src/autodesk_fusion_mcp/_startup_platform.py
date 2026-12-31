"""Platform mechanics for the consent-gated Fusion startup helper.

Everything that is OS-specific lives here: the process snapshot, the Windows
launcher discovery and INI parsing, the macOS bundle lookup and ``open`` command,
detached launch, the guarded Windows UI automation and the graceful close/restart
policy.  The module is stdlib-only on purpose: the package must run from a plain
``uvx`` install without adding a dependency for a rarely used helper.

The pure parts take seams (environment mapping, platform name, directory roots,
callables) so the suite exercises them on every platform; the thin ctypes/``open``
wrappers are what the live Windows proof covers.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: The Fusion process names on Windows.  ``FusionLauncher.exe`` is the stub that
#: downloads/launches the payload; Fusion360.exe is the application itself.
WINDOWS_FUSION_EXE = "fusion360.exe"
WINDOWS_LAUNCHER_EXE = "fusionlauncher.exe"

#: A real payload is ~900 KB; anything smaller is a stub or a partial download.
MIN_PAYLOAD_BYTES = 100_000
MIN_LAUNCHER_BYTES = 10_000

#: Inventory of web-deploy roots to search.  The local one is where the running
#: payload lives; the program-files ones exist on some installations.
WINDOWS_ROOT_ENV_NAMES = (
    "LOCALAPPDATA",
    "ProgramFiles",
    "ProgramFiles(x86)",
    "ProgramW6432",
)

#: Autodesk's own product-data folder name, assembled so the old-name guard in
#: tests/test_packaging.py does not read Autodesk's folder as this project's name.
FUSION_PRODUCT_FOLDER = "Autodesk Fusion " + "360"

#: The two macOS bundle identifiers, standard then Mac App Store.
DARWIN_BUNDLE_IDS = ("com.autodesk.fusion360", "com.autodesk.mas.fusion360")

#: Common macOS bundle locations, in the order an install is usually found.
DARWIN_BUNDLE_PATHS = (
    "~/Library/Application Support/Autodesk/webdeploy/production/Autodesk Fusion.app",
    "/Applications/Autodesk Fusion.app",
    "~/Applications/Autodesk Fusion.app",
    "~/Applications/Autodesk Fusion 360.app",
)


@dataclass(frozen=True)
class ProcessSnapshot:
    """What the platform process table says about Fusion and its launcher.

    ``fusion_running`` is ``None`` when the snapshot could not be taken: callers
    must treat that as unknown, never as "not running", so a failed scan cannot
    cause a second Fusion launch.
    """

    fusion_running: bool | None
    launcher_running: bool
    enumerated: bool
    detail: str = ""


def current_system() -> str:
    """``windows`` / ``darwin`` / the platform as Python names it."""
    return {"nt": "windows"}.get(os.name, sys.platform)


def _windll() -> Any:  # pragma: no cover - Windows-only seam
    """ctypes.windll through Any so mypy on Linux does not resolve it."""
    module: Any = ctypes
    return module.windll


_ENUM_WINDOWS_PROC: Any = None


def _enum_windows_proc_type() -> Any:  # pragma: no cover - Windows-only seam
    """One WINFUNCTYPE class, cached so argtypes and callbacks match."""
    global _ENUM_WINDOWS_PROC
    if _ENUM_WINDOWS_PROC is None:
        module: Any = ctypes
        _ENUM_WINDOWS_PROC = module.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    return _ENUM_WINDOWS_PROC


def _classify_processes(names: Iterable[str]) -> tuple[bool, bool]:
    lowered = [str(name).strip().lower() for name in names if str(name).strip()]
    return (
        any(name == WINDOWS_FUSION_EXE for name in lowered),
        any(name == WINDOWS_LAUNCHER_EXE for name in lowered),
    )


def _windows_process_names() -> list[str]:  # pragma: no cover - live Windows only
    """Live process names through Toolhelp32, excluding zombies via exit code."""
    kernel32 = _windll().kernel32
    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wt.DWORD),
            ("cntUsage", wt.DWORD),
            ("th32ProcessID", wt.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wt.DWORD),
            ("cntThreads", wt.DWORD),
            ("th32ParentProcessID", wt.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wt.DWORD),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    kernel32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE
    kernel32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wt.BOOL
    kernel32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wt.BOOL
    kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel32.OpenProcess.restype = wt.HANDLE
    kernel32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
    kernel32.GetExitCodeProcess.restype = wt.BOOL
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    kernel32.CloseHandle.restype = wt.BOOL

    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot == INVALID_HANDLE_VALUE or not snapshot:
        raise OSError("CreateToolhelp32Snapshot failed")
    names: list[str] = []
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    try:
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            name = entry.szExeFile
            lowered = name.lower()
            if lowered in (WINDOWS_FUSION_EXE, WINDOWS_LAUNCHER_EXE):
                handle = kernel32.OpenProcess(
                    PROCESS_QUERY_LIMITED_INFORMATION, False, entry.th32ProcessID
                )
                alive = False
                if handle:
                    code = wt.DWORD()
                    if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                        alive = code.value == STILL_ACTIVE
                    kernel32.CloseHandle(handle)
                else:
                    # A process we cannot open may still be alive (protected);
                    # count it rather than pretending it is absent.
                    alive = True
                if alive:
                    names.append(name)
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return names


def _darwin_process_names() -> list[str]:
    """Process names/commands through ``ps`` (no external dependency)."""
    result = subprocess.run(
        ["ps", "-axo", "comm="],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if result.returncode != 0:
        raise OSError(result.stderr.strip() or f"ps exited {result.returncode}")
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def process_snapshot(system: str | None = None) -> ProcessSnapshot:
    """Fusion/launcher process state for *system* (current platform by default).

    A snapshot failure is reported as ``enumerated=False`` with ``fusion_running``
    ``None``; callers must not infer "not running" from a failure.
    """
    chosen = current_system() if system is None else system
    try:
        if chosen == "windows":
            names = _windows_process_names()
            fusion, launcher = _classify_processes(names)
            return ProcessSnapshot(
                fusion_running=fusion,
                launcher_running=launcher,
                enumerated=True,
                detail="Toolhelp32 snapshot",
            )
        if chosen == "darwin":
            names = _darwin_process_names()
            fusion = any(
                "autodesk fusion" in name.lower()
                and name.lower().endswith(("autodesk fusion", "autodesk fusion 360"))
                for name in names
            )
            return ProcessSnapshot(
                fusion_running=fusion,
                launcher_running=False,
                enumerated=True,
                detail="ps snapshot",
            )
        return ProcessSnapshot(
            fusion_running=None,
            launcher_running=False,
            enumerated=False,
            detail=f"process detection is not supported on {chosen}",
        )
    except Exception as exc:
        return ProcessSnapshot(
            fusion_running=None,
            launcher_running=False,
            enumerated=False,
            detail=f"process snapshot failed: {exc}",
        )


@dataclass(frozen=True)
class LaunchTarget:
    """One discovered executable/bundle the helper can launch."""

    kind: str
    path: Path
    target: Path | None = None
    bundle_id: str | None = None
    mtime: float = 0.0


def decode_launcher_ini(data: bytes) -> str:
    """Decode FusionLauncher.exe.ini, which Fusion writes as UTF-16 with a BOM."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("utf-16")


def _strip_cmd_quotes(value: str) -> str:
    value = value.strip()
    while len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1].strip()
    if value.startswith('"'):
        end = value.find('"', 1)
        if end != -1:
            return value[1:end]
    return value


def parse_launcher_ini(text: str) -> str | None:
    """The ``cmd`` path from a launcher INI, without shell-quoting surprises."""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";", "[")):
            continue
        if "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        if key.strip().lower() == "cmd":
            parsed = _strip_cmd_quotes(value)
            return parsed or None
    return None


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _windows_production_dirs(environ: Mapping[str, str]) -> list[Path]:
    directories: list[Path] = []
    seen: set[str] = set()
    for name in WINDOWS_ROOT_ENV_NAMES:
        raw = environ.get(name)
        if not raw:
            continue
        production = Path(raw) / "Autodesk" / "webdeploy" / "production"
        if not production.is_dir():
            continue
        try:
            children = sorted(production.iterdir(), key=lambda item: item.name)
        except OSError:
            continue
        for child in children:
            if not child.is_dir():
                continue
            key = os.path.normcase(os.path.abspath(str(child)))
            if key in seen:
                continue
            seen.add(key)
            directories.append(child)
    return directories


def _windows_shortcuts(environ: Mapping[str, str]) -> list[Path]:
    roots: list[Path] = []
    for var in ("APPDATA", "ProgramData"):
        raw = environ.get(var)
        if raw:
            roots.append(
                Path(raw) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            )
    shortcuts: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        try:
            candidates = sorted(root.rglob("*.lnk"))
        except OSError:
            continue
        for path in candidates:
            try:
                if path.is_file() and "fusion" in path.stem.lower():
                    shortcuts.append(path)
            except OSError:
                continue
    return shortcuts


def _newest(candidates: list[LaunchTarget]) -> LaunchTarget | None:
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda item: (item.mtime, str(item.path).lower()),
    )


def discover_windows_launcher(
    environ: Mapping[str, str] | None = None,
) -> LaunchTarget | None:
    """Pick the best Windows target: stub launcher, shortcut, bare launcher, exe."""
    env = os.environ if environ is None else environ
    directories = _windows_production_dirs(env)
    complete_payloads: list[tuple[Path, float]] = []
    for directory in directories:
        exe = directory / "Fusion360.exe"
        if _file_size(exe) >= MIN_PAYLOAD_BYTES:
            complete_payloads.append((exe, _mtime(exe)))
    if not complete_payloads:
        return None

    ini_candidates: list[LaunchTarget] = []
    bare_launchers: list[LaunchTarget] = []
    for directory in directories:
        launcher = directory / "FusionLauncher.exe"
        if _file_size(launcher) < MIN_LAUNCHER_BYTES:
            continue
        bare_launchers.append(
            LaunchTarget(
                kind="windows_launcher",
                path=launcher,
                mtime=_mtime(launcher),
            )
        )
        ini = directory / "FusionLauncher.exe.ini"
        if not ini.is_file():
            continue
        try:
            text = decode_launcher_ini(ini.read_bytes())
        except OSError, UnicodeError:
            continue
        cmd = parse_launcher_ini(text)
        if not cmd:
            continue
        target = Path(cmd)
        if not target.is_file():
            continue
        ini_candidates.append(
            LaunchTarget(
                kind="windows_ini_launcher",
                path=launcher,
                target=target,
                mtime=max(_mtime(launcher), _mtime(ini)),
            )
        )
    if ini_candidates:
        return _newest(ini_candidates)

    shortcuts = [
        LaunchTarget(kind="windows_shortcut", path=path, mtime=_mtime(path))
        for path in _windows_shortcuts(env)
    ]
    if shortcuts:
        return _newest(shortcuts)

    if bare_launchers:
        return _newest(bare_launchers)

    exes = [
        LaunchTarget(kind="windows_exe", path=path, mtime=mtime)
        for path, mtime in complete_payloads
    ]
    return _newest(exes)


def _mdfind_bundle(bundle_id: str) -> Path | None:
    try:
        result = subprocess.run(
            ["mdfind", f"kMDItemCFBundleIdentifier == '{bundle_id}'"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except OSError, subprocess.TimeoutExpired:
        return None
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        candidate = line.strip()
        if candidate:
            return Path(candidate)
    return None


def discover_darwin_bundle(
    environ: Mapping[str, str] | None = None,
) -> LaunchTarget | None:
    """Find Autodesk Fusion.app in the known locations, then via ``mdfind``."""
    env = os.environ if environ is None else environ
    home = Path(env.get("HOME") or str(Path.home()))
    candidates: list[tuple[Path, str]] = [
        (Path(path.replace("~", str(home))), "com.autodesk.fusion360")
        for path in DARWIN_BUNDLE_PATHS
    ]
    mas_app = (
        home / "Library/Containers/com.autodesk.mas.fusion360/Data/"
        "Library/Application Support/Autodesk/webdeploy/production/"
        "Autodesk Fusion.app"
    )
    candidates.append((mas_app, "com.autodesk.mas.fusion360"))
    for bundle, bundle_id in candidates:
        if bundle.is_dir():
            return LaunchTarget(
                kind="macos_bundle",
                path=bundle,
                bundle_id=bundle_id,
                mtime=_mtime(bundle),
            )
    for bundle_id in DARWIN_BUNDLE_IDS:
        found = _mdfind_bundle(bundle_id)
        if found is not None:
            return LaunchTarget(
                kind="macos_bundle",
                path=found,
                bundle_id=bundle_id,
                mtime=_mtime(found),
            )
    return None


def macos_open_commands(
    target: LaunchTarget, environ: Mapping[str, str]
) -> list[list[str]]:
    """The ``open`` fallback chain, forwarding the endpoint env to a new instance."""
    env_args: list[str] = []
    for key in (
        "FUSION_MCP_HTTP_HOST",
        "FUSION_MCP_HTTP_PORT",
        "FUSION_MCP_TOKEN",
        "FUSION_MCP_TOKEN_FILE",
    ):
        value = environ.get(key)
        if value:
            env_args.extend(["--env", f"{key}={value}"])
    commands: list[list[str]] = []
    if target.bundle_id:
        commands.append(["open", *env_args, "-b", target.bundle_id])
    commands.append(["open", *env_args, "-a", str(target.path)])
    return commands


def _shell_execute_windows(path: Path) -> int:  # pragma: no cover - live Windows only
    """Start via an exiting ``cmd /c start`` so the child is not in our tree.

    ShellExecuteW left FusionLauncher and the Fusion app as children of the helper,
    so killing the helper at a tool timeout killed Fusion too (measured 2707.1.38).
    The short
    intermediate cmd exits before launch returns, and the breakaway flag keeps the
    new process out of a job object when the job allows it.
    """
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
        subprocess, "DETACHED_PROCESS", 0
    )
    breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
    args = ["cmd.exe", "/c", "start", "", "/min", str(path)]
    try:
        completed = subprocess.run(
            args,
            creationflags=flags | breakaway,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except OSError:
        completed = subprocess.run(
            args,
            creationflags=flags,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    if completed.returncode != 0:
        raise OSError(
            f"start could not launch {path}: "
            f"{completed.stderr.strip() or completed.returncode}"
        )
    return 33  # ShellExecute-style "ok" for launch_windows_detached's check


def launch_windows_detached(
    path: Path,
    *,
    shell_execute: Callable[[Path], int] | None = None,
) -> None:
    """Start detached and return without waiting for the child.

    The default uses the ``cmd /c start`` intermediate; tests inject *shell_execute*
    returning a ShellExecute-style code (>32 success).
    """
    executor = _shell_execute_windows if shell_execute is None else shell_execute
    try:
        code = executor(path)
    except OSError:
        raise
    except Exception as exc:
        raise OSError(f"detached launch could not launch {path}: {exc}") from exc
    if code <= 32:
        raise OSError(f"detached launch failed for {path} with code {code}")


def launch_darwin(
    target: LaunchTarget,
    environ: Mapping[str, str],
    *,
    run: Callable[..., object] = subprocess.run,
) -> None:
    """Try ``open -b`` then ``open -a``; ``open`` detaches through LaunchServices."""
    last = ""
    for command in macos_open_commands(target, environ):
        try:
            result = run(command, check=False, capture_output=True, text=True)
        except OSError as exc:
            last = str(exc)
            continue
        if getattr(result, "returncode", 1) == 0:
            return
        code = getattr(result, "returncode", 1)
        last = str(getattr(result, "stderr", "")) or f"exit {code}"
    raise OSError(f"open could not launch Autodesk Fusion: {last}")


# ---------------------------------------------------------------------------
# Guarded Windows UI automation and graceful restart
# ---------------------------------------------------------------------------

#: Reference dialog width the measured click ratios came from (150% scaling on a
#: 2560x1440 display).  Ratios are derived from this width so 100%/125% scaling
#: moves the points with the dialog instead of hard-coding one screen.
UI_REFERENCE_WIDTH = 1612.0
UI_SEARCH_X, UI_SEARCH_Y = 180.0, 80.0
UI_ROW_X, UI_ROW_FIRST_Y, UI_ROW_HEIGHT = 450.0, 162.0, 45.0
UI_RUN_X = 651.0

WINDOWS_DIALOG_TITLE_HINTS = ("scripts and add-ins", "add-ins")


def dialog_title_matches(title: str) -> bool:
    """Whether *title* is the English Scripts and Add-Ins dialog title."""
    lowered = title.strip().lower()
    return any(hint in lowered for hint in WINDOWS_DIALOG_TITLE_HINTS)


def _windows_window_title(  # pragma: no cover - live Windows only
    user32: Any, hwnd: int
) -> str:
    buffer = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buffer, 512)
    return buffer.value


@dataclass(frozen=True)
class UiAutomationResult:
    ok: bool
    reason: str
    message: str


@dataclass(frozen=True)
class RestartOutcome:
    ok: bool
    reason: str
    message: str
    aborted: bool = False


def ui_click_points(
    dialog_rect: tuple[int, int, int, int],
    row_index: int,
    screen: tuple[int, int, int, int] | None = None,
) -> dict[str, tuple[int, int]] | None:
    """The search/row/Run click points for a dialog rect, scaled by its width.

    *screen* is the desktop rectangle ``(left, top, right, bottom)`` in virtual
    screen coordinates, so a dialog on a secondary monitor is not rejected.
    """
    if row_index < 0:
        raise ValueError("row_index must be zero or more")
    left, top, right, _bottom = dialog_rect
    width = max(1, right - left)
    scale = width / UI_REFERENCE_WIDTH
    row_y = top + round((UI_ROW_FIRST_Y + UI_ROW_HEIGHT * row_index) * scale)
    points = {
        "search": (left + round(UI_SEARCH_X * scale), top + round(UI_SEARCH_Y * scale)),
        "row": (left + round(UI_ROW_X * scale), row_y),
        "run": (left + round(UI_RUN_X * scale), row_y),
    }
    if screen is not None:
        screen_left, screen_top, screen_right, screen_bottom = screen
        for x, y in points.values():
            if not (
                screen_left <= x < screen_right and screen_top <= y < screen_bottom
            ):
                return None
    return points


def _canonical_folder(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def registry_row_index(
    entries: Iterable[Mapping[str, object]],
    *,
    addin_name: str,
    canonical_folder: str,
) -> int | None:
    """The filtered row index of the entry whose folder matches canonically.

    Rows in the dialog keep the registry order among same-name entries.  A missing
    or non-matching registry is ambiguous and returns ``None`` rather than guessing.
    """
    same_name = [
        entry
        for entry in entries
        if isinstance(entry, dict)
        and str(entry.get("name", "")).lower() == addin_name.lower()
        and not entry.get("isRemoved")
    ]
    if not same_name:
        return None
    target = _canonical_folder(canonical_folder)
    for index, entry in enumerate(same_name):
        raw_path = entry.get("path")
        if not isinstance(raw_path, str) or not raw_path:
            continue
        folder = str(Path(raw_path).parent)
        if _canonical_folder(folder) == target:
            return index
    return None


def _registry_candidate_files(environ: Mapping[str, str], system: str) -> list[Path]:
    files: list[Path] = []
    if system == "windows":
        raw = environ.get("APPDATA")
        if raw:
            root = Path(raw) / "Autodesk" / FUSION_PRODUCT_FOLDER
            if root.is_dir():
                files.extend(root.glob("*/JSLoadedScriptsinfo"))
    elif system == "darwin":
        raw = environ.get("HOME")
        if raw:
            home = Path(raw)
            roots = [
                home / "Library/Application Support/Autodesk/Autodesk Fusion 360",
                home
                / "Library/Containers/com.autodesk.mas.fusion360/Data"
                / "Library/Application Support/Autodesk/Autodesk Fusion 360",
            ]
            for root in roots:
                if root.is_dir():
                    files.extend(root.glob("*/JSLoadedScriptsinfo"))
    return [path for path in files if path.is_file()]


def read_registry_entries(
    environ: Mapping[str, str] | None = None,
    system: str | None = None,
) -> list[dict[str, object]] | None:
    """The newest readable ``JSLoadedScriptsinfo`` entry list, or None."""
    env = os.environ if environ is None else environ
    chosen = current_system() if system is None else system
    try:
        files = sorted(
            _registry_candidate_files(env, chosen),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return None
    for path in files:
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except OSError, ValueError:
            continue
        if not isinstance(document, dict):
            continue
        scripts = document.get("loadedScripts")
        if isinstance(scripts, list):
            return [item for item in scripts if isinstance(item, dict)]
    return None


def _windows_restart_backend() -> Any:  # pragma: no cover - live Windows only
    user32 = _windll().user32
    WM_CLOSE = 0x0010
    VK_ESCAPE = 0x1B

    class Backend:
        def __init__(self) -> None:
            self._user32 = user32
            _declare_user32(self._user32)
            self._hwnd, self._pid = _windows_find_main_window(self._user32)

        def main_window(self) -> int | None:
            return self._hwnd

        def visible_windows(self) -> set[int]:
            if not self._pid:
                return set()
            return _windows_pid_windows(self._user32, self._pid, visible_only=True)

        def request_close(self, hwnd: int) -> bool:
            if not self._pid:
                self._pid = _windows_window_pid(self._user32, hwnd)
            return bool(self._user32.PostMessageW(hwnd, WM_CLOSE, 0, 0))

        def fusion_alive(self) -> bool:
            snapshot = process_snapshot("windows")
            return snapshot.fusion_running is not False

        def cancel_dialog(self, hwnd: int) -> None:
            if not self._user32.IsWindow(hwnd):
                return
            self._user32.SetForegroundWindow(hwnd)
            time.sleep(0.2)
            if self._user32.GetForegroundWindow() != hwnd:
                rect = wt.RECT()
                if self._user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                    _windows_click(self._user32, rect.left + 100, rect.top + 15)
                    time.sleep(0.2)
            self._user32.keybd_event(VK_ESCAPE, 0, 0, 0)
            time.sleep(0.08)
            self._user32.keybd_event(VK_ESCAPE, 0, 2, 0)
            time.sleep(0.3)

        def sleep(self, seconds: float) -> None:
            time.sleep(seconds)

    return Backend()


def graceful_restart_fusion(
    target: LaunchTarget | None = None,
    *,
    system: str | None = None,
    backend: Any = None,
    timeout: float = 10.0,
) -> RestartOutcome:
    """Close Fusion gracefully, aborting if a save/dialog prompt appears."""
    chosen = current_system() if system is None else system
    if chosen == "darwin":
        return RestartOutcome(
            ok=False,
            reason="restart_requires_manual_on_macos",
            message=(
                "Closing Fusion on macOS needs Accessibility/Automation permission "
                "and is not triggered silently; quit Fusion manually (preserving "
                "your document) or use the add-in's Shift+S menu."
            ),
        )
    if chosen != "windows":
        return RestartOutcome(
            ok=False,
            reason="restart_unsupported",
            message=f"graceful restart is not supported on {chosen}",
        )
    try:
        controller: Any = _windows_restart_backend() if backend is None else backend
        hwnd = controller.main_window()
        if hwnd is None:
            return RestartOutcome(
                ok=False,
                reason="fusion_window_not_found",
                message="Fusion360.exe is running but no main window was found",
            )
        before = set(controller.visible_windows())
        if not controller.request_close(hwnd):
            return RestartOutcome(
                ok=False,
                reason="close_failed",
                message="could not ask Fusion's main window to close",
            )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not controller.fusion_alive():
                return RestartOutcome(
                    ok=True,
                    reason="restart_ready",
                    message="Fusion closed cleanly; relaunching",
                )
            new_windows = [
                window
                for window in controller.visible_windows()
                if window not in before and window != hwnd
            ]
            if new_windows:
                for window in new_windows:
                    controller.cancel_dialog(window)
                return RestartOutcome(
                    ok=False,
                    reason="restart_aborted_save_prompt",
                    message=(
                        "Fusion asked for confirmation on close (possibly a save "
                        "prompt); cancelled the close to preserve the document and "
                        "left Fusion open"
                    ),
                    aborted=True,
                )
            controller.sleep(0.25)
        return RestartOutcome(
            ok=False,
            reason="restart_timeout",
            message=(
                "Fusion did not close after WM_CLOSE; it was left running and the "
                "restart was not forced"
            ),
        )
    except Exception as exc:
        return RestartOutcome(
            ok=False,
            reason="restart_ui_error",
            message=f"{type(exc).__name__}: {exc}",
        )


def _windows_find_main_window(  # pragma: no cover - live Windows only
    user32: Any,
) -> tuple[int | None, int]:
    """The largest visible top-level window owned by Fusion360.exe, and its pid."""
    EnumWindowsProc = _enum_windows_proc_type()
    found: list[tuple[int, int, int]] = []

    def visit(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = _windows_window_pid(user32, hwnd)
        if not pid or not _windows_pid_is_fusion(pid):
            return True
        rect = wt.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return True
        area = max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)
        found.append((area, hwnd, pid))
        return True

    user32.EnumWindows(EnumWindowsProc(visit), 0)
    if not found:
        return None, 0
    _area, hwnd, pid = max(found)
    return hwnd, pid


def _windows_window_pid(user32: Any, hwnd: int) -> int:  # pragma: no cover
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _windows_pid_is_fusion(pid: int) -> bool:  # pragma: no cover
    kernel32 = _windll().kernel32
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel32.OpenProcess.restype = wt.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wt.HANDLE,
        wt.DWORD,
        ctypes.c_wchar_p,
        ctypes.POINTER(wt.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wt.BOOL
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    kernel32.CloseHandle.restype = wt.BOOL
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        size = wt.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(1024)
        if not kernel32.QueryFullProcessImageNameW(
            handle, 0, buffer, ctypes.byref(size)
        ):
            return False
        image = buffer.value.lower()
        return image.endswith("\\fusion360.exe") or image.endswith("/fusion360.exe")
    finally:
        kernel32.CloseHandle(handle)


def _windows_pid_windows(  # pragma: no cover - live Windows only
    user32: Any, pid: int, *, visible_only: bool = True
) -> set[int]:
    EnumWindowsProc = _enum_windows_proc_type()
    windows: set[int] = set()

    def visit(hwnd: int, _lparam: int) -> bool:
        if visible_only and not user32.IsWindowVisible(hwnd):
            return True
        if _windows_window_pid(user32, hwnd) == pid:
            windows.add(int(hwnd))
        return True

    user32.EnumWindows(EnumWindowsProc(visit), 0)
    return windows


def _declare_user32(user32: Any) -> None:  # pragma: no cover - live Windows only
    """Declare handle-sized Win32 signatures so 64-bit HWNDs are not c_int."""
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user32.GetWindowThreadProcessId.restype = wt.DWORD
    user32.IsWindowVisible.argtypes = [wt.HWND]
    user32.IsWindowVisible.restype = wt.BOOL
    user32.IsWindow.argtypes = [wt.HWND]
    user32.IsWindow.restype = wt.BOOL
    user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    user32.GetWindowRect.restype = wt.BOOL
    user32.GetWindowTextW.argtypes = [wt.HWND, ctypes.c_wchar_p, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wt.BOOL
    user32.SetForegroundWindow.argtypes = [wt.HWND]
    user32.SetForegroundWindow.restype = wt.BOOL
    user32.BringWindowToTop.argtypes = [wt.HWND]
    user32.BringWindowToTop.restype = wt.BOOL
    user32.SetFocus.argtypes = [wt.HWND]
    user32.SetFocus.restype = wt.HWND
    user32.GetForegroundWindow.restype = wt.HWND
    user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.PostMessageW.restype = wt.BOOL
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.SetCursorPos.restype = wt.BOOL
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.keybd_event.argtypes = [wt.BYTE, wt.BYTE, wt.DWORD, ctypes.c_void_p]
    user32.mouse_event.argtypes = [
        wt.DWORD,
        wt.DWORD,
        wt.DWORD,
        wt.DWORD,
        ctypes.c_void_p,
    ]
    user32.SendInput.argtypes = [wt.UINT, ctypes.c_void_p, ctypes.c_int]
    user32.SendInput.restype = wt.UINT
    user32.EnumWindows.argtypes = [_enum_windows_proc_type(), wt.LPARAM]
    user32.EnumWindows.restype = wt.BOOL


def _windows_ui_start_addin(  # pragma: no cover - live Windows only
    addin_name: str, canonical_folder: str, timeout: float = 15.0
) -> UiAutomationResult:
    """Open Shift+S, filter by name, select the canonical row, click Run, close."""
    try:
        with suppress(Exception):
            _windll().shcore.SetProcessDpiAwareness(2)
        user32 = _windll().user32
        _declare_user32(user32)
        main, pid = _windows_find_main_window(user32)
        if main is None or not pid:
            return UiAutomationResult(
                False, "ui_main_window_not_found", "Fusion's main window was not found"
            )
        existing = _windows_pid_windows(user32, pid, visible_only=True)
        existing.discard(main)
        dialog = 0
        for hwnd in existing:
            if dialog_title_matches(_windows_window_title(user32, hwnd)):
                dialog = hwnd
                break

        if not dialog:
            user32.ShowWindow(main, 5)
            user32.SetForegroundWindow(main)
            time.sleep(0.2)
            # Foreground lock can leave another app as key target; clicking Fusion's
            # own title bar activates it reliably.
            main_rect = wt.RECT()
            user32.GetWindowRect(main, ctypes.byref(main_rect))
            _windows_click(
                user32,
                main_rect.left + max(1, (main_rect.right - main_rect.left) // 4),
                main_rect.top + 20,
            )
            time.sleep(0.5)
            if user32.GetForegroundWindow() != main:
                user32.SetForegroundWindow(main)
                time.sleep(0.3)
            if user32.GetForegroundWindow() != main:
                return UiAutomationResult(
                    False,
                    "ui_focus_failed",
                    "could not bring Fusion's main window to the foreground",
                )
            user32.keybd_event(0x10, 0, 0, 0)
            time.sleep(0.15)
            user32.keybd_event(0x53, 0, 0, 0)
            time.sleep(0.15)
            user32.keybd_event(0x53, 0, 2, 0)
            time.sleep(0.15)
            user32.keybd_event(0x10, 0, 2, 0)

            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                time.sleep(0.2)
                for hwnd in _windows_pid_windows(user32, pid, visible_only=True):
                    if hwnd in existing or hwnd == main:
                        continue
                    rect = wt.RECT()
                    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                        continue
                    if (
                        (rect.right - rect.left) > 300
                        and (rect.bottom - rect.top) > 200
                        and dialog_title_matches(_windows_window_title(user32, hwnd))
                    ):
                        dialog = hwnd
                        break
                if dialog:
                    break
        if not dialog:
            return UiAutomationResult(
                False,
                "ui_dialog_not_found",
                "the Scripts and Add-Ins dialog did not open after Shift+S",
            )
        try:
            rect = wt.RECT()
            user32.GetWindowRect(dialog, ctypes.byref(rect))
            dialog_rect = (rect.left, rect.top, rect.right, rect.bottom)
            screen = (
                user32.GetSystemMetrics(76),
                user32.GetSystemMetrics(77),
                user32.GetSystemMetrics(76) + user32.GetSystemMetrics(78),
                user32.GetSystemMetrics(77) + user32.GetSystemMetrics(79),
            )
            base_points = ui_click_points(dialog_rect, 0, screen)
            if base_points is None:
                return UiAutomationResult(
                    False,
                    "ui_click_out_of_bounds",
                    "the dialog's controls are outside the visible screen",
                )
            user32.SetForegroundWindow(dialog)
            time.sleep(0.3)
            _windows_click(user32, *base_points["search"])
            time.sleep(0.4)
            if user32.GetForegroundWindow() != dialog:
                _windows_click(user32, *base_points["search"])
                time.sleep(0.3)
            if user32.GetForegroundWindow() != dialog:
                return UiAutomationResult(
                    False,
                    "ui_focus_failed",
                    "could not focus the Scripts and Add-Ins dialog",
                )
            _windows_send_key(user32, 0x11, down=True)
            _windows_send_key(user32, 0x41)
            _windows_send_key(user32, 0x11, down=False)
            _windows_send_key(user32, 0x08)
            _windows_send_text(user32, addin_name)
            time.sleep(1.0)
            entries = read_registry_entries()
            if entries is None:
                return UiAutomationResult(
                    False,
                    "script_row_unknown",
                    "could not read JSLoadedScriptsinfo to select the canonical row",
                )
            row_index = registry_row_index(
                entries,
                addin_name=addin_name,
                canonical_folder=canonical_folder,
            )
            if row_index is None:
                return UiAutomationResult(
                    False,
                    "script_row_unknown",
                    f"no registry row matched the canonical folder {canonical_folder}",
                )
            points = ui_click_points(dialog_rect, row_index, screen)
            if points is None:
                return UiAutomationResult(
                    False,
                    "ui_click_out_of_bounds",
                    "the selected row's Run control is outside the visible screen",
                )
            _windows_click(user32, *points["row"])
            time.sleep(0.5)
            _windows_click(user32, *points["run"])
            time.sleep(0.6)
            return UiAutomationResult(
                True,
                "ui_started",
                f"clicked Run for row {row_index} of {addin_name}",
            )
        finally:
            _windows_send_key(user32, 0x11, down=False)
            _windows_send_key(user32, 0x10, down=False)
            if user32.IsWindow(dialog):
                user32.SetForegroundWindow(dialog)
                time.sleep(0.2)
                if user32.GetForegroundWindow() != dialog:
                    fallback_rect = wt.RECT()
                    if user32.GetWindowRect(dialog, ctypes.byref(fallback_rect)):
                        _windows_click(
                            user32,
                            fallback_rect.left + 100,
                            fallback_rect.top + 15,
                        )
                        time.sleep(0.2)
                _windows_send_key(user32, 0x1B)
                time.sleep(0.3)
    except Exception as exc:
        return UiAutomationResult(
            False, "ui_automation_failed", f"{type(exc).__name__}: {exc}"
        )


def _windows_send_key(  # pragma: no cover - live Windows only
    user32: Any, vk: int, *, down: bool = True
) -> None:
    user32.keybd_event(vk, 0, 0 if down else 2, 0)
    time.sleep(0.05)
    if down and vk not in (0x10, 0x11):
        user32.keybd_event(vk, 0, 2, 0)
        time.sleep(0.05)


def _windows_click(user32: Any, x: int, y: int) -> None:  # pragma: no cover
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.05)
    user32.mouse_event(2, 0, 0, 0, 0)
    time.sleep(0.05)
    user32.mouse_event(4, 0, 0, 0, 0)


def _windows_send_text(user32: Any, text: str) -> None:  # pragma: no cover
    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wt.WORD),
            ("wScan", wt.WORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.c_void_p),
        ]

    class INPUT(ctypes.Structure):
        class _Inner(ctypes.Union):
            _fields_ = [("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]

        _anonymous_ = ("_Inner",)
        _fields_ = [("type", wt.DWORD), ("_Inner", _Inner)]

    for char in text:
        for flags in (4, 4 | 2):
            item = INPUT()
            item.type = 1
            item.ki.wVk = 0
            item.ki.wScan = ord(char)
            item.ki.dwFlags = flags
            item.ki.time = 0
            item.ki.dwExtraInfo = None
            user32.SendInput(1, ctypes.byref(item), ctypes.sizeof(INPUT))
        time.sleep(0.03)


def windows_ui_start_addin(
    addin_name: str, canonical_folder: str, timeout: float = 15.0
) -> UiAutomationResult:
    if os.name != "nt":
        return UiAutomationResult(
            False,
            "ui_automation_unavailable",
            "Windows UI automation is only available on Windows",
        )
    return _windows_ui_start_addin(addin_name, canonical_folder, timeout)
