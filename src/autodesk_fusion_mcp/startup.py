"""Consent-gated start of Fusion and the add-in.

``--fusion-status`` is read-only: it classifies what is running and never starts,
writes or toggles anything.  ``--ensure-running`` is run by an agent only after the
human has agreed; it enables Run on Startup (installed manifest first, live Script
property second), starts Fusion detached when it is down, starts the add-in through
guarded UI automation when Fusion is up but the add-in is down, and returns a
structured reason on every failure.  It never closes a running Fusion without the
explicit ``--allow-restart-fusion`` flag.

The platform mechanics live in :mod:`._startup_platform`; this module owns the
classification, the manifest rewrite, the API tick and the orchestration.
"""

from __future__ import annotations

import errno
import json
import os
import socket
import tempfile
import time
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from . import _startup_platform, _token
from ._startup_platform import (
    LaunchTarget,
    ProcessSnapshot,
    RestartOutcome,
    UiAutomationResult,
    current_system,
    process_snapshot,
)
from .errors import FusionError
from .http_client import (
    HttpConnection,
    HttpProtocolError,
    default_host,
    default_port,
    format_endpoint,
)

#: Status values ``--fusion-status`` prints.  One of these, always.
STATUS_READY = "ready"
STATUS_FUSION_DOWN = "fusion_down"
STATUS_FUSION_UP_ADDIN_DOWN = "fusion_up_addin_down"
STATUS_STARTING_OR_UNKNOWN = "starting_or_unknown"
STATUS_OTHER_ENDPOINT = "other_endpoint"
STATUS_REMOTE_OR_UNSUPPORTED = "remote_or_unsupported"
STATUSES = frozenset(
    {
        STATUS_READY,
        STATUS_FUSION_DOWN,
        STATUS_FUSION_UP_ADDIN_DOWN,
        STATUS_STARTING_OR_UNKNOWN,
        STATUS_OTHER_ENDPOINT,
        STATUS_REMOTE_OR_UNSUPPORTED,
    }
)

#: Short probe bound: a closed loopback port can time out instead of refusing on
#: Windows, so the status check must not wait 5 s for each attempt.  A bounded retry
#: keeps one slow probe from being read as "not running".
PROBE_TIMEOUT_S = 1.0
PROBE_ATTEMPTS = 2
PROBE_RETRY_DELAY_S = 0.1
#: The launch poll in :func:`ensure_running`: Fusion took 9-35 s in measured runs.
POLL_INTERVAL_S = 2.0
WAIT_TIMEOUT_S = 240.0
ADDIN_START_TIMEOUT_S = 15.0
MANIFEST_RUN_ON_STARTUP = "runOnStartup"


@dataclass(frozen=True)
class ProbeResult:
    """One endpoint probe, classified for the status helper."""

    kind: str
    detail: str = ""


@dataclass(frozen=True)
class StatusReport:
    status: str
    endpoint: str
    platform: str
    fusion_running: bool | None
    launcher_running: bool | None
    probe: str
    detail: str = ""

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "endpoint": self.endpoint,
            "platform": self.platform,
            "fusion_running": self.fusion_running,
            "launcher_running": self.launcher_running,
            "probe": self.probe,
            "detail": self.detail,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    def render(self) -> str:
        lines = [
            self.status,
            f"  endpoint: {self.endpoint}",
            f"  platform: {self.platform}",
            f"  fusion_running: {_render_optional(self.fusion_running)}",
            f"  launcher_running: {_render_optional(self.launcher_running)}",
            f"  probe: {self.probe}",
        ]
        if self.detail:
            lines.append(f"  detail: {self.detail}")
        return "\n".join(lines)


@dataclass
class EnsureResult:
    """The outcome of ``--ensure-running``: ok plus a structured reason."""

    ok: bool
    reason: str
    message: str
    endpoint: str
    steps: list[str] = field(default_factory=list)
    manifest: dict[str, object] = field(default_factory=dict)
    scripts: list[dict[str, object]] = field(default_factory=list)
    restarted: bool = False
    elapsed_s: float | None = None

    def to_dict(self) -> dict:
        payload: dict[str, object] = {
            "ok": self.ok,
            "reason": self.reason,
            "message": self.message,
            "endpoint": self.endpoint,
            "steps": list(self.steps),
            "restarted": self.restarted,
        }
        if self.manifest:
            payload["manifest"] = dict(self.manifest)
        if self.scripts:
            payload["scripts"] = list(self.scripts)
        if self.elapsed_s is not None:
            payload["elapsed_s"] = self.elapsed_s
        return payload

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    def render(self) -> str:
        lines = [
            "ok" if self.ok else f"error: {self.reason}",
            f"  reason: {self.reason}",
            f"  message: {self.message}",
            f"  endpoint: {self.endpoint}",
        ]
        if self.elapsed_s is not None:
            lines.append(f"  elapsed_s: {self.elapsed_s:.1f}")
        if self.restarted:
            lines.append("  restarted: True")
        for step in self.steps:
            lines.append(f"  step: {step}")
        if self.manifest:
            path = self.manifest.get("path")
            if path:
                lines.append(f"  manifest: {path}")
            target = self.manifest.get("target")
            if target:
                lines.append(f"  manifest_target: {target}")
        for script in self.scripts:
            folder = script.get("folder")
            state = script.get("after")
            lines.append(f"  script: {folder} runOnStartup={state}")
        return "\n".join(lines)


def _render_optional(value: bool | None) -> str:
    return "unknown" if value is None else str(value)


def _strip_brackets(host: str) -> str:
    stripped = (host or "").strip()
    if stripped.startswith("[") and stripped.endswith("]"):
        return stripped[1:-1]
    return stripped


def _is_loopback(host: str) -> bool:
    return _token.is_loopback(_strip_brackets(host))


def _classify_connection_error(exc: BaseException) -> ProbeResult:
    """Map a failed HTTP probe's cause to a probe kind and one-line detail."""
    cause = exc.__cause__ or exc
    text = str(exc)
    if isinstance(cause, (TimeoutError, socket.timeout)):
        return ProbeResult("timeout", text or "connection timed out")
    if isinstance(cause, ConnectionRefusedError) or (
        isinstance(cause, OSError) and cause.errno == errno.ECONNREFUSED
    ):
        return ProbeResult("refused", text or "connection refused")
    if isinstance(cause, socket.gaierror) or (
        isinstance(cause, OSError)
        and cause.errno in (errno.EHOSTUNREACH, errno.ENETUNREACH)
    ):
        return ProbeResult("unreachable", text or "unreachable")
    if isinstance(cause, OSError) and cause.errno in (
        errno.ECONNRESET,
        errno.EPIPE,
        errno.ECONNABORTED,
    ):
        return ProbeResult("connection_lost", text or "connection lost")
    return ProbeResult("error", text or type(exc).__name__)


def probe_endpoint(
    host: str, port: int, *, timeout: float = PROBE_TIMEOUT_S
) -> ProbeResult:
    """Probe with a bounded retry; a slow first probe is not "not running"."""
    result = ProbeResult("error", "no probe ran")
    for attempt in range(PROBE_ATTEMPTS):
        connection = HttpConnection(host=host, port=port, timeout=timeout)
        try:
            connection.request("ping", {}, timeout=timeout)
            identity = connection.request(
                "initialize",
                {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {
                        "name": "autodesk-fusion-mcp-startup",
                        "version": "1",
                    },
                },
                timeout=timeout,
            )
        except HttpProtocolError as exc:
            kind = (
                "unauthorized" if exc.error_kind == "UNAUTHORIZED" else "protocol_error"
            )
            return ProbeResult(kind, f"{exc.error_kind}: {exc}")
        except ConnectionError as exc:
            result = _classify_connection_error(exc)
        except FusionError as exc:
            result = ProbeResult("error", f"{exc.error_kind}: {exc}")
        except Exception as exc:
            result = ProbeResult("error", f"{type(exc).__name__}: {exc}")
        else:
            server_info = (
                identity.get("serverInfo") if isinstance(identity, dict) else None
            )
            name = server_info.get("name") if isinstance(server_info, dict) else None
            if name != "autodesk-fusion-mcp":
                return ProbeResult(
                    "protocol_error",
                    f"foreign MCP server answered ping (serverInfo.name={name!r})",
                )
            return ProbeResult("ready", "endpoint answered ping")
        if attempt + 1 < PROBE_ATTEMPTS:
            time.sleep(PROBE_RETRY_DELAY_S)
    return result


def check_status(
    host: str | None = None,
    port: int | None = None,
    *,
    system: str | None = None,
    probe: ProbeResult | None = None,
    snapshot: ProcessSnapshot | None = None,
) -> StatusReport:
    """Classify Fusion/add-in state without starting or writing anything."""
    chosen_host = default_host() if host is None else _strip_brackets(host)
    chosen_port = default_port() if port is None else port
    endpoint = format_endpoint(chosen_host, chosen_port)
    chosen_system = current_system() if system is None else system
    if chosen_system not in ("windows", "darwin"):
        return StatusReport(
            status=STATUS_REMOTE_OR_UNSUPPORTED,
            endpoint=endpoint,
            platform=chosen_system,
            fusion_running=None,
            launcher_running=None,
            probe="skipped",
            detail=f"Fusion runs on Windows and macOS only; this is {chosen_system}",
        )
    if not _is_loopback(chosen_host):
        return StatusReport(
            status=STATUS_REMOTE_OR_UNSUPPORTED,
            endpoint=endpoint,
            platform=chosen_system,
            fusion_running=None,
            launcher_running=None,
            probe="skipped",
            detail=(
                f"{chosen_host} is not loopback; this helper only manages a local "
                "Fusion and the add-in"
            ),
        )
    probe_result = probe_endpoint(chosen_host, chosen_port) if probe is None else probe
    if probe_result.kind == "ready":
        return StatusReport(
            status=STATUS_READY,
            endpoint=endpoint,
            platform=chosen_system,
            fusion_running=None,
            launcher_running=None,
            probe="ready",
            detail=probe_result.detail,
        )
    if probe_result.kind in ("unauthorized", "protocol_error"):
        return StatusReport(
            status=STATUS_OTHER_ENDPOINT,
            endpoint=endpoint,
            platform=chosen_system,
            fusion_running=None,
            launcher_running=None,
            probe=probe_result.kind,
            detail=probe_result.detail,
        )
    snap = process_snapshot(chosen_system) if snapshot is None else snapshot
    if not snap.enumerated or snap.fusion_running is None:
        return StatusReport(
            status=STATUS_STARTING_OR_UNKNOWN,
            endpoint=endpoint,
            platform=chosen_system,
            fusion_running=None,
            launcher_running=snap.launcher_running,
            probe=probe_result.kind,
            detail=snap.detail or "process state could not be determined",
        )
    if snap.fusion_running:
        return StatusReport(
            status=STATUS_FUSION_UP_ADDIN_DOWN,
            endpoint=endpoint,
            platform=chosen_system,
            fusion_running=True,
            launcher_running=snap.launcher_running,
            probe=probe_result.kind,
            detail=(
                "Fusion is running but the endpoint did not answer: "
                f"{probe_result.detail}"
            ),
        )
    if snap.launcher_running:
        return StatusReport(
            status=STATUS_STARTING_OR_UNKNOWN,
            endpoint=endpoint,
            platform=chosen_system,
            fusion_running=False,
            launcher_running=True,
            probe=probe_result.kind,
            detail="the Fusion launcher is running but Fusion has not appeared",
        )
    return StatusReport(
        status=STATUS_FUSION_DOWN,
        endpoint=endpoint,
        platform=chosen_system,
        fusion_running=False,
        launcher_running=False,
        probe=probe_result.kind,
        detail=f"the Fusion executable is not running ({probe_result.detail})",
    )


def _manual_addin_instructions(system: str, addin_name: str) -> str:
    base = (
        "Open Fusion, press Shift+S, open Scripts and Add-Ins, select "
        f"{addin_name} (Run on Startup is already enabled in the manifest) "
        "and click Run."
    )
    if system == "darwin":
        return (
            base + " On macOS UI automation needs Accessibility/Automation permission; "
            "no TCC prompt was triggered."
        )
    return base + (
        " Or retry with --ensure-running --allow-restart-fusion to close and "
        "relaunch Fusion."
    )


def _poll_endpoint(
    host: str,
    port: int,
    *,
    timeout: float,
    interval: float,
    probe=None,
    sleep=None,
    clock=None,
) -> tuple[bool, ProbeResult, float]:
    """Poll the real MCP ping until ready or *timeout* elapses."""
    probe_fn = probe_endpoint if probe is None else probe
    sleep_fn = time.sleep if sleep is None else sleep
    clock_fn = time.monotonic if clock is None else clock
    started = clock_fn()
    last = ProbeResult("timeout", "no probe ran")
    while True:
        last = probe_fn(host, port)
        elapsed = clock_fn() - started
        if last.kind == "ready":
            return True, last, elapsed
        if elapsed >= timeout:
            return False, last, elapsed
        sleep_fn(min(interval, max(0.0, timeout - elapsed)))


def discover_launcher(
    system: str, environ: Mapping[str, str] | os._Environ[str]
) -> LaunchTarget | None:
    if system == "windows":
        return _startup_platform.discover_windows_launcher(environ)
    if system == "darwin":
        return _startup_platform.discover_darwin_bundle(environ)
    return None


def launch_target(
    target: LaunchTarget,
    system: str,
    environ: Mapping[str, str] | os._Environ[str],
) -> None:
    if target.kind.startswith("windows"):
        _startup_platform.launch_windows_detached(target.path)
    elif target.kind == "macos_bundle":
        _startup_platform.launch_darwin(target, environ)
    else:
        raise OSError(f"unsupported launch target kind {target.kind!r}")


def try_start_addin(
    addin_name: str, canonical_folder: str, system: str
) -> UiAutomationResult:
    if system == "windows":
        return _startup_platform.windows_ui_start_addin(addin_name, canonical_folder)
    return UiAutomationResult(
        False,
        "ui_automation_unsupported",
        "macOS UI automation requires Accessibility/Automation (TCC) permission "
        "and is not triggered silently; use Shift+S in Fusion to run the add-in",
    )


def graceful_restart_fusion(target: LaunchTarget, system: str) -> RestartOutcome:
    return _startup_platform.graceful_restart_fusion(target, system=system)


def _read_manifest_id(manifest_path: Path) -> str | None:
    try:
        document = json.loads(manifest_path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    if not isinstance(document, dict):
        return None
    identifier = document.get("id")
    return identifier if isinstance(identifier, str) and identifier.strip() else None


def ensure_running(
    *,
    host: str | None = None,
    port: int | None = None,
    allow_restart_fusion: bool = False,
    system: str | None = None,
    wait_timeout: float = WAIT_TIMEOUT_S,
    poll_interval: float = POLL_INTERVAL_S,
    addin_start_timeout: float = ADDIN_START_TIMEOUT_S,
    environ: Mapping[str, str] | None = None,
) -> EnsureResult:
    """Run only after the human agrees: enable persistence and start what is down."""
    started = time.monotonic()
    chosen_host = default_host() if host is None else _strip_brackets(host)
    chosen_port = default_port() if port is None else port
    endpoint = format_endpoint(chosen_host, chosen_port)
    chosen_system = current_system() if system is None else system
    env = os.environ if environ is None else environ
    steps: list[str] = []

    def elapsed() -> float:
        return round(time.monotonic() - started, 3)

    if chosen_system not in ("windows", "darwin") or not _is_loopback(chosen_host):
        detail = (
            f"{chosen_host} is not loopback; this helper only manages a local Fusion"
            if chosen_system in ("windows", "darwin")
            else f"Fusion runs on Windows and macOS only; this is {chosen_system}"
        )
        return EnsureResult(
            ok=False,
            reason="remote_or_unsupported",
            message=detail,
            endpoint=endpoint,
            elapsed_s=0.0,
        )

    status = check_status(host=chosen_host, port=chosen_port, system=chosen_system)
    steps.append(f"status: {status.status}")
    if status.status == STATUS_REMOTE_OR_UNSUPPORTED:
        return EnsureResult(
            ok=False,
            reason="remote_or_unsupported",
            message=status.detail,
            endpoint=endpoint,
            steps=steps,
            elapsed_s=elapsed(),
        )
    if status.status == STATUS_OTHER_ENDPOINT:
        reason = "unauthorized" if status.probe == "unauthorized" else "other_endpoint"
        return EnsureResult(
            ok=False,
            reason=reason,
            message=status.detail,
            endpoint=endpoint,
            steps=steps,
            elapsed_s=elapsed(),
        )

    status_ready = status.status == STATUS_READY
    if status.status == STATUS_STARTING_OR_UNKNOWN:
        ready, probe, waited = _poll_endpoint(
            chosen_host, chosen_port, timeout=wait_timeout, interval=poll_interval
        )
        steps.append(f"waited {waited:.1f}s for endpoint: {probe.kind}")
        if not ready:
            return EnsureResult(
                ok=False,
                reason="starting_or_unknown",
                message=(
                    f"Fusion may be starting or its state is unknown "
                    f"({status.detail}); endpoint probe {probe.kind}: {probe.detail}"
                ),
                endpoint=endpoint,
                steps=steps,
                elapsed_s=round(waited, 3),
            )
        status_ready = True

    target: LaunchTarget | None = None
    if not status_ready and status.status == STATUS_FUSION_DOWN:
        target = discover_launcher(chosen_system, env)
        if target is None:
            return EnsureResult(
                ok=False,
                reason="launcher_not_found",
                message=(
                    "no complete Fusion installation was found under the webdeploy "
                    "production folders"
                ),
                endpoint=endpoint,
                steps=steps,
                elapsed_s=elapsed(),
            )

    manifest_location = installed_manifest_path(environ=env, system=chosen_system)
    if manifest_location is None:
        return EnsureResult(
            ok=False,
            reason="manifest_not_found",
            message=(
                "cannot locate Fusion's AddIns folder; set APPDATA (Windows) or "
                "HOME (macOS)"
            ),
            endpoint=endpoint,
            steps=steps,
            elapsed_s=elapsed(),
        )
    if not manifest_location.is_file():
        return EnsureResult(
            ok=False,
            reason="manifest_not_found",
            message=f"the installed manifest is missing: {manifest_location}",
            endpoint=endpoint,
            steps=steps,
            elapsed_s=elapsed(),
        )
    addin_id = _read_manifest_id(manifest_location)
    if addin_id is None:
        return EnsureResult(
            ok=False,
            reason="manifest_invalid",
            message=f"{manifest_location} has no usable id",
            endpoint=endpoint,
            steps=steps,
            elapsed_s=elapsed(),
        )
    manifest_result = enable_run_on_startup_manifest(manifest_location)
    steps.append(f"manifest: {manifest_result.reason} ({manifest_result.message})")
    manifest_payload = manifest_result.as_dict()
    if not manifest_result.ok:
        return EnsureResult(
            ok=False,
            reason=manifest_result.reason,
            message=manifest_result.message,
            endpoint=endpoint,
            steps=steps,
            manifest=manifest_payload,
            elapsed_s=elapsed(),
        )
    addin_name = manifest_location.stem
    canonical_folder = str(manifest_location.parent)

    ready = status_ready
    restarted = False
    if status.status == STATUS_FUSION_DOWN:
        assert target is not None
        try:
            launch_target(target, chosen_system, env)
        except OSError as exc:
            return EnsureResult(
                ok=False,
                reason="launch_failed",
                message=f"could not launch {target.path}: {exc}",
                endpoint=endpoint,
                steps=steps,
                manifest=manifest_payload,
                elapsed_s=elapsed(),
            )
        steps.append(f"launched: {target.kind} {target.path}")
        ready, probe, waited = _poll_endpoint(
            chosen_host, chosen_port, timeout=wait_timeout, interval=poll_interval
        )
        if not ready:
            snapshot = process_snapshot(chosen_system)
            return EnsureResult(
                ok=False,
                reason="start_timeout",
                message=(
                    f"the endpoint did not answer within {wait_timeout:.0f}s after "
                    f"launch ({probe.kind}: {probe.detail}); {snapshot.detail}; "
                    "see ~/autodeskfusionmcp.log"
                ),
                endpoint=endpoint,
                steps=steps,
                manifest=manifest_payload,
                elapsed_s=round(waited, 3),
            )
        steps.append(f"endpoint answered after {waited:.1f}s")

    elif status.status == STATUS_FUSION_UP_ADDIN_DOWN:
        ui_result = try_start_addin(addin_name, canonical_folder, chosen_system)
        steps.append(f"ui automation: {ui_result.reason} ({ui_result.message})")
        # Even a failed UI result may have clicked Run before raising, or the user
        # may have started the add-in; probe before deciding to fail or restart.
        probe_timeout = (
            addin_start_timeout if ui_result.ok else min(addin_start_timeout, 2.0)
        )
        ready, probe, waited = _poll_endpoint(
            chosen_host,
            chosen_port,
            timeout=probe_timeout,
            interval=poll_interval,
        )
        if ready:
            suffix = "" if ui_result.ok else " despite UI automation failure"
            steps.append(f"endpoint answered after {waited:.1f}s{suffix}")
        if not ready:
            if allow_restart_fusion:
                target = discover_launcher(chosen_system, env)
                if target is None:
                    return EnsureResult(
                        ok=False,
                        reason="launcher_not_found",
                        message=(
                            "cannot restart Fusion: no complete Fusion installation "
                            "was found"
                        ),
                        endpoint=endpoint,
                        steps=steps,
                        manifest=manifest_payload,
                        elapsed_s=elapsed(),
                    )
                outcome = graceful_restart_fusion(target, chosen_system)
                steps.append(f"restart: {outcome.reason} ({outcome.message})")
                if not outcome.ok:
                    return EnsureResult(
                        ok=False,
                        reason=outcome.reason,
                        message=outcome.message,
                        endpoint=endpoint,
                        steps=steps,
                        manifest=manifest_payload,
                        elapsed_s=elapsed(),
                    )
                try:
                    launch_target(target, chosen_system, env)
                except OSError as exc:
                    return EnsureResult(
                        ok=False,
                        reason="launch_failed",
                        message=f"Fusion closed but could not relaunch: {exc}",
                        endpoint=endpoint,
                        steps=steps,
                        manifest=manifest_payload,
                        elapsed_s=elapsed(),
                    )
                restarted = True
                steps.append(f"relaunched: {target.kind} {target.path}")
                ready, probe, waited = _poll_endpoint(
                    chosen_host,
                    chosen_port,
                    timeout=wait_timeout,
                    interval=poll_interval,
                )
                if not ready:
                    snapshot = process_snapshot(chosen_system)
                    return EnsureResult(
                        ok=False,
                        reason="start_timeout",
                        message=(
                            f"the endpoint did not answer within {wait_timeout:.0f}s "
                            f"after restart ({probe.kind}: {probe.detail}); "
                            f"{snapshot.detail}; see ~/autodeskfusionmcp.log"
                        ),
                        endpoint=endpoint,
                        steps=steps,
                        manifest=manifest_payload,
                        restarted=True,
                        elapsed_s=round(waited, 3),
                    )
                steps.append(f"endpoint answered after {waited:.1f}s")
            else:
                detail = (
                    ui_result.message
                    if not ui_result.ok
                    else (
                        "the endpoint did not answer after UI automation "
                        f"({probe.kind}: {probe.detail})"
                    )
                )
                return EnsureResult(
                    ok=False,
                    reason="addin_start_failed",
                    message=(
                        f"{detail}. "
                        f"{_manual_addin_instructions(chosen_system, addin_name)}"
                    ),
                    endpoint=endpoint,
                    steps=steps,
                    manifest=manifest_payload,
                    elapsed_s=elapsed(),
                )

    tick = ensure_script_run_on_startup(
        addin_name=addin_name,
        addin_id=addin_id,
        folder=canonical_folder,
        connection=HttpConnection(host=chosen_host, port=chosen_port),
    )
    steps.append(f"script: {tick.reason} ({tick.message})")
    if not tick.ok:
        return EnsureResult(
            ok=False,
            reason=tick.reason,
            message=tick.message,
            endpoint=endpoint,
            steps=steps,
            manifest=manifest_payload,
            scripts=tick.matches,
            restarted=restarted,
            elapsed_s=elapsed(),
        )
    return EnsureResult(
        ok=True,
        reason="ready",
        message="endpoint answered and Run on Startup is enabled",
        endpoint=endpoint,
        steps=steps,
        manifest=manifest_payload,
        scripts=tick.matches,
        restarted=restarted,
        elapsed_s=elapsed(),
    )


# ---------------------------------------------------------------------------
# Installed manifest: the durable Run on Startup switch
# ---------------------------------------------------------------------------


@dataclass
class ManifestResult:
    ok: bool
    reason: str
    message: str
    path: str
    target: str | None = None
    changed: bool = False
    value: bool | None = None

    def as_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "path": self.path,
            "changed": self.changed,
            "value": self.value,
        }
        if self.target is not None:
            payload["target"] = self.target
        return payload


def _shipped_addin_name() -> str:
    """The add-in folder/manifest stem this package ships."""
    from . import addon_install

    source = addon_install.add_on_source()
    if not source.is_dir():
        source = Path(__file__).resolve().parents[2] / "addon"
    return addon_install.manifest_for(source).stem


def _default_addins_dirs(
    environ: Mapping[str, str] | None = None, system: str | None = None
) -> list[Path]:
    from . import addon_install

    env = os.environ if environ is None else environ
    chosen = current_system() if system is None else system
    if chosen == "windows":
        raw = env.get("APPDATA")
        return [Path(raw) / addon_install.ADD_INS_TAIL] if raw else []
    if chosen == "darwin":
        raw = env.get("HOME")
        if not raw:
            return []
        home = Path(raw)
        return [
            home / addon_install.DARWIN_TAIL,
            home
            / "Library/Containers/com.autodesk.mas.fusion360/Data"
            / addon_install.DARWIN_TAIL,
        ]
    return []


def installed_manifest_path(
    *,
    environ: Mapping[str, str] | None = None,
    system: str | None = None,
    addin_name: str | None = None,
) -> Path | None:
    """The installed manifest, preferring one that exists (standard then MAS)."""
    if addin_name is None:
        try:
            name = _shipped_addin_name()
        except Exception:
            return None
    else:
        name = addin_name
    candidates = [
        directory / name / f"{name}.manifest"
        for directory in _default_addins_dirs(environ, system)
    ]
    if not candidates:
        return None
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


def _atomic_write_text(path: Path, text: str) -> None:
    """Write *text* beside *path* then replace it, so a crash leaves no half file."""
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(temporary)
        raise


def enable_run_on_startup_manifest(manifest_path: Path) -> ManifestResult:
    """Set ``runOnStartup: true`` in the installed manifest, atomically."""
    try:
        resolved = manifest_path.resolve(strict=False)
    except OSError:
        resolved = manifest_path
    absolute = Path(os.path.abspath(manifest_path))
    target = (
        str(resolved)
        if os.path.normcase(str(resolved)) != os.path.normcase(str(absolute))
        else None
    )
    display = str(manifest_path)
    if not manifest_path.is_file():
        return ManifestResult(
            ok=False,
            reason="manifest_not_found",
            message=f"the installed manifest is missing: {display}",
            path=display,
            target=target,
        )
    try:
        document = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return ManifestResult(
            ok=False,
            reason="manifest_invalid",
            message=f"cannot read {display} as JSON: {exc}",
            path=display,
            target=target,
        )
    if not isinstance(document, dict):
        return ManifestResult(
            ok=False,
            reason="manifest_invalid",
            message=f"{display} is not a JSON object",
            path=display,
            target=target,
        )
    if document.get(MANIFEST_RUN_ON_STARTUP) is True:
        return ManifestResult(
            ok=True,
            reason="ready",
            message="Run on Startup is already enabled in the installed manifest",
            path=display,
            target=target,
            changed=False,
            value=True,
        )
    updated = dict(document)
    updated[MANIFEST_RUN_ON_STARTUP] = True
    text = json.dumps(updated, indent=2) + "\n"
    try:
        writable = os.access(manifest_path, os.W_OK)
    except OSError:
        writable = False
    if not writable:
        return ManifestResult(
            ok=False,
            reason="manifest_not_writable",
            message=f"the installed manifest is read-only: {display}",
            path=display,
            target=target,
        )
    try:
        _atomic_write_text(manifest_path, text)
    except OSError as exc:
        return ManifestResult(
            ok=False,
            reason="manifest_not_writable",
            message=f"cannot write {display}: {exc}",
            path=display,
            target=target,
        )
    try:
        written = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return ManifestResult(
            ok=False,
            reason="manifest_write_unconfirmed",
            message=f"cannot read back {display}: {exc}",
            path=display,
            target=target,
        )
    value = (
        written.get(MANIFEST_RUN_ON_STARTUP) is True
        if isinstance(written, dict)
        else False
    )
    if not value:
        return ManifestResult(
            ok=False,
            reason="manifest_write_unconfirmed",
            message=f"Run on Startup did not stick in {display}",
            path=display,
            target=target,
        )
    return ManifestResult(
        ok=True,
        reason="ready",
        message="enabled Run on Startup in the installed manifest",
        path=display,
        target=target,
        changed=True,
        value=True,
    )


# ---------------------------------------------------------------------------
# Live Script.isRunOnStartup tick
# ---------------------------------------------------------------------------


@dataclass
class ScriptTickResult:
    ok: bool
    reason: str
    message: str
    matches: list[dict[str, object]] = field(default_factory=list)


def build_api_tick_script(*, addin_name: str, addin_id: str, folder: str) -> str:
    """The ``execute_code`` script that ticks matching Script entries only."""
    name_lit = json.dumps(addin_name)
    id_lit = json.dumps(addin_id)
    folder_lit = json.dumps(folder)
    lines = [
        "import json, os",
        f"target = os.path.normcase(os.path.realpath({folder_lit}))",
        "out, err = [], None",
        "try:",
        "    for s in app.scripts:",
        "        matched = False",
        "        try:",
        "            name = s.name",
        "            sid = s.id",
        "            folder = s.folder",
        f"            if name == {name_lit} and bool(s.isAddIn) and sid == {id_lit} "
        "and os.path.normcase(os.path.realpath(folder)) == target:",
        "                matched = True",
        "                before = bool(s.isRunOnStartup)",
        "                try:",
        "                    location = int(s.location)",
        "                except Exception:",
        "                    location = None",
        "                running = bool(s.isRunning)",
        "                if not before:",
        "                    s.isRunOnStartup = True",
        "                try:",
        "                    after = bool(s.isRunOnStartup)",
        "                except Exception as exc:",
        "                    err = str(exc)",
        "                    after = False",
        '                out.append({"name": name, "id": sid, "folder": folder,',
        '                    "isRunning": running, "before": before, "after": after,',
        '                    "changed": not before, "location": location})',
        "        except Exception as exc:",
        "            err = str(exc)",
        "            if matched:",
        "                out.append({",
        '                    "name": locals().get("name"),',
        '                    "id": locals().get("sid"),',
        '                    "folder": locals().get("folder"),',
        '                    "after": False,',
        '                    "error": str(exc),',
        "                })",
        "except Exception as exc:",
        "    err = str(exc)",
        'json.dumps({"matches": out, "error": err})',
        "",
    ]
    return "\n".join(lines)


def ensure_script_run_on_startup(
    *,
    addin_name: str,
    addin_id: str,
    folder: str,
    connection: HttpConnection | None = None,
) -> ScriptTickResult:
    """Call ``execute_code`` to tick the canonical matching Script entries."""
    client = connection if connection is not None else HttpConnection()
    code = build_api_tick_script(
        addin_name=addin_name, addin_id=addin_id, folder=folder
    )
    try:
        fields = client.call_tool_fields("execute_code", {"code": code})
    except Exception as exc:
        return ScriptTickResult(
            ok=False,
            reason="api_tick_failed",
            message=f"execute_code failed: {type(exc).__name__}: {exc}",
        )
    if fields.get("executed") is not True:
        return ScriptTickResult(
            ok=False,
            reason="api_tick_failed",
            message="execute_code did not execute the Run on Startup script",
        )
    raw = fields.get("result")
    if isinstance(raw, dict):
        payload: object = raw
    elif isinstance(raw, str):
        try:
            payload = json.loads(raw)
        except ValueError as exc:
            return ScriptTickResult(
                ok=False,
                reason="api_result_unreadable",
                message=f"execute_code returned unreadable JSON: {exc}",
            )
    else:
        return ScriptTickResult(
            ok=False,
            reason="api_result_unreadable",
            message="execute_code returned no JSON payload",
        )
    if not isinstance(payload, dict):
        return ScriptTickResult(
            ok=False,
            reason="api_result_unreadable",
            message="execute_code returned a JSON value that is not an object",
        )
    matches = payload.get("matches")
    if not isinstance(matches, list):
        return ScriptTickResult(
            ok=False,
            reason="api_result_unreadable",
            message="execute_code JSON carried no matches list",
        )
    if not matches:
        detail = payload.get("error")
        suffix = f": {detail}" if detail else ""
        return ScriptTickResult(
            ok=False,
            reason="script_entry_not_found",
            message=(
                "no registered Script entry matched the add-in id, name and canonical "
                f"folder {folder}{suffix}"
            ),
        )
    cleaned = [item for item in matches if isinstance(item, dict)]
    if len(cleaned) != len(matches):
        return ScriptTickResult(
            ok=False,
            reason="api_result_unreadable",
            message="execute_code returned a malformed matches entry",
        )
    if any(item.get("after") is not True for item in cleaned):
        return ScriptTickResult(
            ok=False,
            reason="run_on_startup_not_confirmed",
            message="the Script entry still reports isRunOnStartup false",
            matches=cleaned,
        )
    return ScriptTickResult(
        ok=True,
        reason="ready",
        message=(
            f"confirmed isRunOnStartup on {len(cleaned)} matching Script "
            f"entr{'y' if len(cleaned) == 1 else 'ies'}"
        ),
        matches=cleaned,
    )
