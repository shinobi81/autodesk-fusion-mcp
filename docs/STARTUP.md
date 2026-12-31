# Consent-gated Fusion and add-in start

`--fusion-status` and `--ensure-running` let an agent find out why the MCP endpoint
is unreachable and, **after the human agrees**, start Fusion and the add-in and
enable Run on Startup.  They are one-shot CLI commands; `--mode proxy` keeps its
advertised tool surface unchanged and dials the endpoint only when a tool is called.

## The consent contract

The add-in serves an unauthenticated loopback endpoint on `127.0.0.1:9877/mcp` that
includes `execute_code`.  Enabling Run on Startup exposes that endpoint every time
Fusion starts until it is turned off.  So:

1. Call the read-only `--fusion-status` first.  It probes the configured endpoint
   with the canonical HTTP client and token (short timeout, one bounded retry),
   inspects the process table and prints one of:
   - `ready` — the endpoint answered `ping`;
   - `fusion_down` — no Fusion process and the endpoint did not answer;
   - `fusion_up_addin_down` — Fusion is running but the endpoint did not answer;
   - `starting_or_unknown` — the process state could not be determined, or the
     launcher is running before Fusion appears;
   - `other_endpoint` — something on the configured port answered, but not as the
     Fusion MCP endpoint (including a `401` bearer-token refusal);
   - `remote_or_unsupported` — the configured host is not loopback, or the platform
     is not Windows or macOS.
   `--json` prints the same report as one JSON object.
2. **Ask the human** whether it may start Fusion and/or the add-in and enable Run
   on Startup.  Do not call `--ensure-running` without that answer.
3. On an affirmative answer run `--ensure-running` and retry the original tool call.
   With `--mode proxy` the retry needs no client restart: the proxy dials on demand.

`--ensure-running` never prompts on stdin and never starts or closes Fusion without
the consent it was invoked with.  It exits 0 only when the endpoint answers **and**
Run on Startup is enabled (installed manifest plus the live Script property);
otherwise it exits non-zero and prints a structured reason (`manifest_not_writable`,
`launcher_not_found`, `start_timeout`, `addin_start_failed`, ...).  Add `--json` for
the same result as one object.

## What it changes for persistence

The shipped manifest keeps `"runOnStartup": false`.  On consent, `--ensure-running`
only proceeds locally once the endpoint is ready, Fusion is down, or Fusion is up
with the add-in down (remote/unsupported hosts, `other_endpoint`, a timed-out
`starting_or_unknown` wait, and a missing launcher while Fusion is down return
before writing anything; a missing launcher inside the restart branch is reported
after the manifest step):

1. Validates the installed manifest
   (`<AddIns>/AutodeskFusionMCP/AutodeskFusionMCP.manifest`) and rewrites it to
   `"runOnStartup": true` atomically, preserving every other field and version.  A
   symlinked/junctioned installed add-in folder reports its actual target path; a
   missing, invalid or read-only manifest is a structured failure, never a silent
   pretence of persistence.
2. Once the endpoint answers, calls `execute_code` to find the `adsk.core.Script`
   entries whose **id, name and canonical folder** match the installed add-in (a
   symlinked dev install and a direct registration can both appear) and sets
   `isRunOnStartup = True` if false, then verifies the getter and reports every
   matching entry.  Name-only matching is never used.

The manifest is the durable switch Fusion reconciles from at startup; the Script
property is the live confirmation.  The manifest is written on disk even while
Fusion is running (Fusion reconciles it at the next startup), and setting the Script
property updates the live checkbox and `JSLoadedScriptsinfo` immediately.

A development install (`scripts/install-addon.sh`) symlinks the installed add-in
folder (`<AddIns>/AutodeskFusionMCP`) to `addon/` on POSIX; on Windows that script's
`ln -s` copies instead, and a junction to `addon/` may be created by hand.  Either
link makes the manifest rewrite land on the checkout's
`addon/AutodeskFusionMCP.manifest`.  The
text output reports that target as `manifest_target`; `--json` reports it as
`manifest.target`.  Restore the shipped default with
`git checkout -- addon/AutodeskFusionMCP.manifest` after live testing.

The add-in's `run()` now has a process-wide `sys` owner guard: a second registered
copy in the same Fusion process is a no-op, and `stop()` clears the marker only for
the owner.  This is what makes it safe to tick both duplicate rows in an existing
development install.

## Launching Fusion

`--ensure-running` refuses a non-loopback host and unsupported platforms before
probing.  It uses the same token resolution as `HttpConnection` and presents
`Authorization: Bearer <token>` when one is configured.

- **Windows:** scans the production roots (`LOCALAPPDATA`, `ProgramFiles`,
  `ProgramFiles(x86)`, `ProgramW6432`) under `Autodesk/webdeploy/production`,
  requires at least one complete `Fusion360.exe` (100 KB payload floor), then picks:
  a `FusionLauncher.exe` whose sibling `.ini` parses to an existing `cmd` target
  (UTF-16 or UTF-8), else a Start Menu shortcut, else a bare launcher, else the
  payload executable.  It launches through a short-lived
  `cmd /c start "" /min` intermediate (with `CREATE_BREAKAWAY_FROM_JOB` when the job
  allows it) and returns after that intermediate exits, so killing the helper at a
  tool timeout leaves Fusion alive.  It polls the real MCP `ping` every 2 s for up to
  240 s and reports elapsed time plus process-snapshot/log evidence on timeout.  The
  measured cold start took 9-35 s.
- **macOS (not live-verified here):** finds `Autodesk Fusion.app` in the known
  Application Support/Applications paths (including the MAS container), falling
  back to `mdfind` for `com.autodesk.fusion360` then `com.autodesk.mas.fusion360`,
  and launches with `open -b` (falling back to `open -a`), forwarding configured
  `FUSION_MCP_HTTP_HOST`, `FUSION_MCP_HTTP_PORT`, `FUSION_MCP_TOKEN` and
  `FUSION_MCP_TOKEN_FILE` through `open --env`.  A token value passed that way is
  briefly visible in `open`'s argv to the same user; prefer `FUSION_MCP_TOKEN_FILE`
  on a shared machine.

## Fusion open but the add-in is down

There is no external API path to start a Fusion add-in when none is running.  On
Windows, `--ensure-running` tries a **guarded UI automation** path: focus Fusion's
main window, send Shift+S, wait for the Scripts and Add-Ins dialog, click the search
field at a width-relative position (calibrated at 150% scaling and scaled with the
dialog), filter by the add-in name, select the row whose canonical registry entry
matches the installed folder, click Run, close the dialog, then wait for `ping`.  If
any guard fails — dialog not found, out-of-bounds click, unknown row, ping timeout —
it exits non-zero with the exact manual instructions (`Shift+S → Add-Ins → Run`) and
does not restart Fusion.

`--allow-restart-fusion` is a separate, explicit consent for the deterministic
alternative.  With it, if UI automation does not get the endpoint answering, the
helper asks Fusion's main window to close (`WM_CLOSE`), watches for any new dialog
(a save/confirmation prompt) and **cancels the close** (Escape) to preserve the
document if one appears, never force-kills, and relaunches only after a clean exit.
The outcome says whether a restart happened and why it stopped.

## macOS caveats and verification checklist

The macOS launch and manifest paths are implemented and unit-tested through seams,
but **not live-verified on a Mac**.  Known production TCC behaviour means UI
automation or `osascript` control triggers Accessibility/Automation permission
prompts and cannot be guaranteed hands-free on a fresh Mac.  `--ensure-running`
therefore reports the TCC blocker instead of triggering unexpected prompts for the
Fusion-open/add-in-down case, and refuses the restart path with
`restart_requires_manual_on_macos` (quit Fusion manually, preserving your document).

Items to verify on a real Mac before claiming parity:

- startup time from `open` to the endpoint answering, and whether the add-in loads
  before or behind the Autodesk sign-in prompt;
- the standard AddIns folder versus the MAS container path and which one Fusion
  reconciles `JSLoadedScriptsinfo` from;
- whether `open --env` reaches a newly created Fusion instance for a non-default
  port;
- TCC behaviour for any future UI automation or restart implementation, and whether
  a manual `Shift+S` fallback is acceptable on a fresh Mac;
- Run on Startup persistence across one real restart with the manifest true.

## Security note

Enabling Run on Startup starts the local endpoint on every Fusion launch, before
any further consent.  The endpoint is loopback-only by default and needs no token
there unless one is configured (a token that exists is required on loopback too);
a non-loopback bind requires the shared token (`--init-token`).  Turn Run on
Startup off in the installed manifest (or the Scripts and Add-Ins dialog) to stop
auto-starting the endpoint.
