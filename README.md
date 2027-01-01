# Autodesk Fusion MCP Server

[![CI](https://github.com/shinobi81/autodesk-fusion-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/shinobi81/autodesk-fusion-mcp/actions/workflows/ci.yml)
[![Licence: AGPL-3.0-or-later](https://img.shields.io/badge/licence-AGPL--3.0--or--later-blue.svg)](LICENSE)
[![Python 3.14+](https://img.shields.io/badge/python-3.14%2B-blue.svg)](pyproject.toml)
[![MCP](https://img.shields.io/badge/protocol-MCP-8A2BE2.svg)](https://modelcontextprotocol.io)

An MCP server that lets AI coding agents drive **Autodesk Fusion** (formerly Fusion 360):
create sketches and features, assemble components, run CAM setups, measure, export, and
look at the result. 107 tools over the [Model Context Protocol](https://modelcontextprotocol.io),
with failures returned as structured data instead of exceptions.

![render_view frames of a part built through the server](docs/images/demo.gif)

Real `render_view` frames from Fusion 2707.1.38 showing a part built through the
server's tools (not a screen recording of a prompt): a 10×6 cm plate extruded 1.5 cm,
its four vertical edges filleted at 1 cm, then a 3 cm-diameter boss extruded 2 cm and
joined on top.

## What's new

### 0.25.0 — 2026-12-30

- **Bridge timeouts are explicit and timing-aware.** `TIMEOUT` now means a still-queued
  command was cancelled (`may_have_applied: false`); a command that had started shows
  `TIMEOUT_RUNNING` with `may_have_applied: true` and a verify-first hint. The bridge
  waits up to 10 s in the queue, gives a started command its own 30 s execution budget,
  reports `queued_s`/`elapsed_s`, and scales CAM waits to leave room for snapshots.
- **`health` answers while a command is executing.** The bridge watchdog returns
  `busy: true`, `current_command`, `elapsed_s`, `queue_depth` and
  `main_thread_answered: false` instead of timing out behind a long command; idle
  health still proves the main thread, and `scripts/health_check.py` reports the new
  fields.
- **Re-entrancy and fail-closed guards.** A handler pumping `adsk.doEvents()` can no
  longer run a second command nested inside the first, each drain pass is bounded (1 s /
  64 items), `execute_code`'s `read_only` gate fails closed on imports, decorators,
  class definitions, keyword arguments and shadowed names, and a script's `SystemExit`
  is a typed `SCRIPT_ERROR` instead of unwinding Fusion's event callback.

Older releases are in [CHANGELOG.md](CHANGELOG.md).

## Install

The add-in is the only half at runtime: install it once, then point your MCP client at
the package's lazy stdio proxy (`uvx autodesk-fusion-mcp --mode proxy`), which lists
every tool with Fusion closed and dials the add-in's endpoint
`http://127.0.0.1:9877/mcp` only when a tool is called. Community Store installs and
updates it inside Fusion without a shell; Option B installs the add-in from the pinned
tag with `uvx`.

### Option A: Community Store (installs and updates inside Fusion)

1. Install [Community Store](https://4fusionlab.github.io/CommunityStore/) and open it
   from Fusion's Add-Ins panel.
2. Open **Sources** and add `shinobi81` — or the repository URL,
   `https://github.com/shinobi81/autodesk-fusion-mcp`.
3. Open **AutodeskFusionMCP** and choose **Install**, then **Run** (enable **Run on
   Startup**). The release's `AutodeskFusionMCP-vX.Y.Z.zip` holds one top-level folder
   named `AutodeskFusionMCP`; that is the folder Fusion loads, so let the Store install
   it rather than renaming an unpacked archive. Community Store checks for updates
   periodically and installs a new release's zip.
4. Configure your MCP client as in [Your MCP client](#your-mcp-client) — the lazy
   stdio proxy by default.

### Option B: uvx (a pinned tag)

```bash
# 1. Copy the add-in into Fusion's AddIns folder — from the pinned tag, no clone
uvx --from 'git+https://github.com/shinobi81/autodesk-fusion-mcp@v0.25.0' autodesk-fusion-mcp --install-addon

# 2. In Fusion: Shift+S → Add-Ins → AutodeskFusionMCP → Run
#    The TEXT COMMANDS window should show:
#    [MCP] Streamable HTTP MCP endpoint on http://127.0.0.1:9877/mcp

# 3. Configure your MCP client with the lazy stdio proxy (works with Fusion closed)
#    uvx autodesk-fusion-mcp --mode proxy
```

`uvx` installs the add-in from the source at the tag you pin and does not update
by itself: re-run step 1 from a newer tag to upgrade. Option A updates from Community
Store instead. Pass `--addin-dir PATH` to install the add-in somewhere else; the add-in
serves the endpoint on `FUSION_MCP_HTTP_HOST` / `FUSION_MCP_HTTP_PORT` (default
`127.0.0.1` / `9877`).

Each release publishes the wheel, the sdist, the Community Store zip
(`AutodeskFusionMCP-vX.Y.Z.zip`), an
[SBOM](https://github.com/shinobi81/autodesk-fusion-mcp/releases) and a sigstore
build-provenance attestation.

Then call `health` — `{"ok": true, "app_version": "2706.1.17", …}` means the add-in is
running, and it names the document and how many commands are queued; `busy: true`
with `main_thread_answered: false` means a command is executing on the main thread
and the bridge watchdog answered instead of the main thread — it says the command is
running, not that it is progressing. `ping` is the cheaper liveness check; `health`
is the one to paste into a bug report.

Requirements: Autodesk Fusion and any MCP client (Claude Code, Codex, Cursor, VS Code,
…). Python 3.14+ and [uv](https://docs.astral.sh/uv/) are needed only for the one-time
Option B add-in install from the pinned tag (or for development); Community Store and
the runtime endpoint need neither.

> **Beta.** Pre-1.0: tool behaviour can change between tags. From 0.16.0 this project
> publishes to PyPI as `autodesk-fusion-mcp`, so the newest release can be installed
> with `uvx`; pin a tag as in Option B when a run has to be reproducible. The package
> that used to carry this project's name there is the *upstream* project's 0.1.0,
> which pins `mcp>=1.0` with no upper bound and breaks under mcp 2.x.
>
> **Upgrading from a release before 0.16.0?** The add-in's folder **and** its id
> changed with this rename, so Fusion loads the new one as a separate add-in. Delete
> the old add-in's folder (`Fusion360MCP`) <!-- keep: former name --> from Fusion's
> AddIns directory and its entry in the Add-Ins list, then re-run Option A or B above.

### Your MCP client

The recommended client entry is the package's lazy stdio proxy:

```bash
uvx autodesk-fusion-mcp --mode proxy
```

The proxy starts without Fusion. It answers the MCP handshake, `tools/list`,
`resources/list`, `resources/templates/list`, the prompts and the unknown-name
refusals from the canonical tables shipped in the package, and dials
`http://127.0.0.1:9877/mcp` only when a tool is called or a resource is read. With
Fusion closed a tool call answers `isError` with the header
`**<tool>** ERROR (NOT_CONNECTED)` and hints; a known resource read degrades to the
same JSON error document mock mode returns. Once Fusion and the add-in are running
the next call succeeds with no restart or reconnect. A call that outlives the
package's 45 s HTTP timeout answers `TIMEOUT`, with hints that the call may have
reached the add-in: check `get_scene_info` before retrying a mutation. The shared
token and `FUSION_MCP_HTTP_HOST` / `FUSION_MCP_HTTP_PORT` work as for the HTTP
clients.

The tool, resource and prompt catalogue comes from the installed package, so a
package newer than the running add-in can list a tool the add-in does not have and
the add-in refuses it with its usual error; a package older than the add-in hides
the add-in's newer tools and refuses their names locally.

<details>
<summary><strong>Claude Code</strong></summary>

```bash
claude mcp add autodesk-fusion-mcp -- uvx autodesk-fusion-mcp --mode proxy
```

</details>

<details>
<summary><strong>Cursor</strong> (<code>~/.cursor/mcp.json</code>)</summary>

```json
{
  "mcpServers": {
    "autodesk-fusion-mcp": {
      "command": "uvx",
      "args": ["autodesk-fusion-mcp", "--mode", "proxy"]
    }
  }
}
```

</details>

<details>
<summary><strong>VS Code</strong> (<code>.vscode/mcp.json</code>)</summary>

```json
{
  "servers": {
    "autodesk-fusion-mcp": {
      "type": "stdio",
      "command": "uvx",
      "args": ["autodesk-fusion-mcp", "--mode", "proxy"]
    }
  }
}
```

</details>

<details>
<summary><strong>Codex</strong> (<code>~/.codex/config.toml</code>)</summary>

```toml
[mcp_servers.autodesk-fusion-mcp]
command = "uvx"
args = ["autodesk-fusion-mcp", "--mode", "proxy"]
```

</details>

<details>
<summary><strong>pi</strong> (<code>~/.pi/agent/mcp.json</code>)</summary>

```json
{
  "mcpServers": {
    "fusion": {
      "command": "uvx",
      "args": ["autodesk-fusion-mcp", "--mode", "proxy"],
      "exposure": "deferred",
      "description": "Autodesk Fusion CAD automation"
    }
  }
}
```

</details>

**Zero-process alternative: the raw HTTP URL.** The add-in hosts the Streamable HTTP
endpoint itself at `http://127.0.0.1:9877/mcp` (`FUSION_MCP_HTTP_HOST` /
`FUSION_MCP_HTTP_PORT` move it; when a shared token is configured, send
`Authorization: Bearer <token>`). A client pointed at the URL reports the server as
failed whenever Fusion is closed — pi connects every enabled server at startup and,
when that fails, lists none of its tools and shows the failure again each session —
so use it when Fusion is always running when the client starts, or on a LAN. Clients
configured this way:

<details>
<summary><strong>Claude Code</strong></summary>

```bash
claude mcp add --transport http autodesk-fusion-mcp http://127.0.0.1:9877/mcp
```

</details>

<details>
<summary><strong>Cursor</strong> (<code>~/.cursor/mcp.json</code>)</summary>

```json
{
  "mcpServers": {
    "autodesk-fusion-mcp": {
      "url": "http://127.0.0.1:9877/mcp"
    }
  }
}
```

</details>

<details>
<summary><strong>VS Code</strong> (<code>.vscode/mcp.json</code>)</summary>

```json
{
  "servers": {
    "autodesk-fusion-mcp": {
      "type": "http",
      "url": "http://127.0.0.1:9877/mcp"
    }
  }
}
```

</details>

A client still configured for the pre-0.23 stdio sidecar must use the HTTP URL or
the lazy stdio proxy (`--mode proxy`); that sidecar was removed in 0.24.0
([docs/DEPRECATIONS.md](docs/DEPRECATIONS.md)).

### Across machines (LAN)

The default listener is the embedded Streamable HTTP endpoint
(`FUSION_MCP_HTTP_HOST` / `FUSION_MCP_HTTP_PORT`, default `127.0.0.1:9877/mcp`). If
Fusion and the MCP client are on different hosts, bind it on the **Fusion host**
before Fusion starts — for example `FUSION_MCP_HTTP_HOST=0.0.0.0` or the LAN IP — and
point the client at `http://192.168.1.42:9877/mcp` with the shared token below. The
token gates non-loopback HTTP since #303, so the LAN setup uses the HTTP endpoint and
that shared token.

**Any bind other than loopback requires the shared token.** The endpoint uses one file
and one pair of environment variables. Create it once, on either host, then copy the
file (or the value) to the other one:

```bash
autodesk-fusion-mcp --init-token        # ~/.autodesk-fusion-mcp-token, mode 0600
```

The mode is POSIX's: Windows has no mode bits, so there the file inherits its folder's
ACL.

The add-in and this package's HTTP client read the same file, so a packaged setup has
nothing to configure per command. An arbitrary HTTP client does not read the file:
configure it with the URL and `Authorization: Bearer <token>`, taking the value from
the file (or `FUSION_MCP_TOKEN` on the add-in). A non-loopback `FUSION_MCP_HTTP_HOST`
without a token disables the HTTP listener (logged and shown in a message box, naming
`--init-token`) while add-in startup continues. When a token exists, the endpoint
requires `Authorization: Bearer <token>` on every request before any dispatch (loopback
included); a missing or wrong token gets HTTP `401` and a typed `UNAUTHORIZED` refusal.
HTTP also keeps `Origin` validation: a request bearing a foreign `Origin` gets `403` once
authenticated, and a missing `Origin` (the normal CLI case) is allowed. Allowed origins
are the configured host plus `127.0.0.1` and `localhost` at the listener port, so a
browser client on a LAN bind needs `FUSION_MCP_HTTP_HOST` named to that LAN IP rather
than `0.0.0.0` for an `Origin` to match. Two environment variables override the file:
`FUSION_MCP_TOKEN_FILE` points somewhere else, and `FUSION_MCP_TOKEN` supplies the
value itself (containers). `--init-token` refuses to replace an existing token without
`--force`, and the add-in reads the token once at start-up, so **restart it** after
rotating. Reloading the add-in is not enough: the bridge, HTTP server and token module
are not in the reload set, and a rotated value would leave clients presenting a token
the running server does not hold.

Loopback **requires** no token: any loopback address (`127.0.0.0/8`, `::1`) and the name
`localhost`. A token that exists is required even there, so deleting the file,
unsetting `FUSION_MCP_TOKEN` (and `FUSION_MCP_TOKEN_FILE`) and restarting is how you
switch back — the endpoint speaks the address family a literal host names, so `::1`
binds IPv6 and `127.0.0.1` IPv4. The endpoint never logs or echoes the token value.
Still a trusted-LAN design — one shared secret, no TLS — so never bind `0.0.0.0` on a
host reachable from the internet.

### Starting Fusion and the add-in with consent

When Fusion or the add-in is down, `--fusion-status` is the read-only first step:

```bash
uvx autodesk-fusion-mcp --fusion-status          # ready | fusion_down | ...
uvx autodesk-fusion-mcp --fusion-status --json   # one JSON object
```

It reports one of `ready`, `fusion_down`, `fusion_up_addin_down`,
`starting_or_unknown`, `other_endpoint` or `remote_or_unsupported`.  It never starts
or changes anything.  **Ask the human before starting anything**: enabling Run on
Startup exposes the loopback endpoint (including `execute_code`) at every Fusion
launch.  On an affirmative answer, run `--ensure-running`; it enables Run on Startup
in the installed manifest, starts Fusion detached and/or the add-in, verifies the
live `Script.isRunOnStartup`, and exits non-zero with a structured reason on any
failure.  Add `--allow-restart-fusion` only with separate explicit consent: it allows
a graceful close (aborting and preserving the document on a save prompt) and
relaunch, and never force-kills.  `--mode proxy` dials on demand, so the next tool
call works with no client restart.  Full flow, Windows launch/UI-automation details,
the duplicate-registration guard and the macOS TCC caveats and verification checklist
are in [docs/STARTUP.md](docs/STARTUP.md).

### Uninstall

Remove the client entry, stop the add-in (Shift+S → Add-Ins → Stop), and delete the
`AutodeskFusionMCP` folder from Fusion's AddIns directory.

## `execute_code`

`execute_code` runs arbitrary Python inside Fusion through the MCP bridge — the escape
hatch for what the dedicated tools do not cover. It is the most powerful tool here, so
its edges are worth stating up front.

**What it is.** A Python snippet executed inside the add-in, in Fusion's own process,
REPL-style: the last expression's value is returned, and the script starts with `app`,
`ui`, `design`, `component`, `adsk` and `math` predefined. A script error comes back as
data — a `NameError` is `SCRIPT_ERROR` naming the line — like any other tool failure.

**Read-only, judged from the text.** A script the gate proves cannot write — no store
or delete through an attribute or subscript, no import, decorator or class definition,
every call a collection accessor or an unshadowed read-only builtin with no keyword or
star argument — answers `read_only: true` with no `deltas` and no no-op `warning`;
measured on Fusion 2707.1.23 (#213, issue #209). The judgement is syntactic and
fails closed: anything it cannot classify (an unusual call, an assignment through an
attribute, a callback or a call through an alias) counts as "may write" and keeps the
snapshot and warning. Fusion offers no better signal — `Document.isModified` is
already true in a working session and there is no transaction counter (both measured
on 2707.1.23).

**Bounded on purpose.**

- **One operation per tool call.** Fusion's API is not thread-safe, and each tool call
  that reaches Fusion is one work item on the CustomEvent queue that executes on the
  main thread. A script runs synchronously on that thread, blocking everything queued
  behind it, so batching several operations into one script risks a crash and a
  bridge timeout (10 s queue wait plus 30 s execution); three similar features are
  three calls to the dedicated tools.
- **Keep it under ~15 lines.** Prefer the dedicated tools; `execute_code` is for what
  they do not cover.
- **`checkpoint=True`** saves the document first where it can and reports
  `saved_before` (`checkpoint_skipped` says why not).

**What it is not.** It is not a way to loop 50 features through one call: the script
runs synchronously on the main thread, and a long script can time out or crash the
add-in. It is not a transaction either — a script that fails partway leaves what
already ran in place; a script error raised by the script's own code says so when the
gate could not prove the script read-only (measured on 2707.1.23, #244). And it is not
a separate sandbox: the script runs inside Fusion, with the same access as the add-in
itself.

## Trust

- **[docs/TOOLS.md](docs/TOOLS.md)** — all 107 tools, grouped, with what was tried on
  which Fusion build and the record of what it answered.
- **[docs/VERIFYING.md](docs/VERIFYING.md)** — how to check a mutation did the right
  thing: which call to run after each family and which reply field settles it.
- **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** — the main-thread boundary, the
  error envelope, and the semantics that are easy to get wrong.
- **[docs/DEPRECATIONS.md](docs/DEPRECATIONS.md)** — the 0.23.x HTTP default and the
  0.24.0 removal of the stdio sidecar.
- **[CHANGELOG.md](CHANGELOG.md)** — what changed between tags.

CI runs these gates on every pull request, and a local change should run them too:

```bash
uv sync --locked
uv run pytest -q
uv run ruff check src/ tests/ fuzz/ addon/ scripts/
uv run ruff format --check src/ tests/ fuzz/ scripts/
uv run mypy src
npx --yes markdownlint-cli2 "**/*.md" "#.venv" "#node_modules"
```

`tests/test_packaging.py` also guards the claims the repo makes about itself: install
pins, the tool count, the add-in manifest, the release artifacts, and this page's
What's new block and capture.

## What it can do

107 tools in 19 groups — the full catalogue with descriptions is in
**[docs/TOOLS.md](docs/TOOLS.md)**. The rows below are a sample.

| Group | Examples |
| --- | --- |
| Document & scene | `new_document`, `get_scene_info`, `get_bounding_box`, `get_design_type` |
| Sketching | `create_sketch`, `draw_rectangle`, `draw_circles`, `add_constraint`, `offset_curve` |
| Features | `extrude`, `revolve`, `loft`, `sweep`, `fillet`, `shell`, `create_thread` |
| Body operations | `boolean_operation`, `split_body`, `offset_faces`, `scale_body`, `undo` |
| Primitives | `create_box`, `create_cylinder`, `create_sphere`, `create_torus` |
| Surfaces, sheet metal | `patch_surface`, `thicken_surface`, `create_base_flange`, `create_flange`, `flat_pattern` |
| Construction | `create_construction_plane`, `create_construction_axis`, `create_ucs` |
| Assembly | `create_component`, `move_component`, `add_joint`, `set_joint_value`, `create_rigid_group` |
| Inspection | `measure_distance`, `measure_angle`, `check_interference`, `get_physical_properties` |
| CAM | `cam_create_setup`, `cam_create_operation`, `cam_generate_toolpath`, `cam_post_process` |
| Import / export | `import_mesh`, `import_step`, `export_stl`, `export_step`, `export_f3d`, `export_view_sheet` |
| Perception & code | `render_view` (PNG of the viewport), `execute_code` |
| Health & diagnostics | `health` (app version, document, queue depth), `report_issue` |

### Reporting a failure without leaving the chat

`report_issue` turns a failure the session recorded into a GitHub issue, under your own
credentials and only with your consent. The first call is a draft: it returns the exact
title and body that would be filed — the session's calls in order, the failing one marked,
the envelope and the environment — plus a `draft_id`. Only a second call carrying that id
and `confirmed=true` files it. Personal paths, the machine name and the user name are
scrubbed first, and everything removed is counted under **Redacted:**. It files through
`gh` if that is authenticated, else through `GH_TOKEN`/`GITHUB_TOKEN`, and otherwise hands
back a prefilled GitHub form link, so a machine with no credential ends with an artefact
rather than an error.

## How it works

```text
MCP client ←(Streamable HTTP http://127.0.0.1:9877/mcp)→ Fusion add-in ←(CustomEvent)→ Fusion main thread
```

The add-in hosts the MCP endpoint itself; the recommended client path is the package's
lazy stdio proxy, which dials that endpoint on demand and holds no state of its own. A
client configured with the raw URL talks to the endpoint directly with no proxy or
external process. Fusion's API is not thread-safe, so the add-in marshals every call
onto the main thread through a CustomEvent work queue; listener threads block on a
per-call event until the main thread finishes. That is why one operation per tool call
is a rule, not a preference.

0.24.0 removed the deprecated stdio sidecar and its TCP transport, so the HTTP
endpoint above is the only live transport. `--mode proxy` is a stdio client of that
same endpoint, not another transport: it dials nothing until a tool or resource is
read. The migration history and the tooling fate are in
[docs/DEPRECATIONS.md](docs/DEPRECATIONS.md); the design is in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Behaviour you should know

- **Units are centimetres** — Fusion's internal unit. A "10 mm" wall is `1.0`.
- **One operation per tool call.** Batching crashes the add-in: it is one main-thread work
  item at a time.
- **Timeouts.** A call has two budgets: it waits at most 10 s in the queue behind
  other commands (`min(timeout, 10 s)` — a short-bound call like `health` waits at
  most its own timeout), then up to 30 s of execution measured from when the main
  thread starts it. Worst case is 40 s, inside the package's 45 s client timeout.
  A command still queued at the deadline is cancelled: the bridge envelope is
  `TIMEOUT` with `may_have_applied: false`, `queued_s` and `elapsed_s: 0.0`; one
  already claimed or running cannot be stopped, its result is discarded, and the
  bridge envelope is `TIMEOUT_RUNNING` with `may_have_applied: true`, `queued_s`
  and `elapsed_s`. Clients observe the `error_kind` (`TIMEOUT` or `TIMEOUT_RUNNING`)
  plus the rendered message and hints; the `may_have_applied`, `state`, `queued_s`
  and `elapsed_s` fields stay on the bridge envelope, with both timings also in the
  message. `health` has a 5 s execution bound when idle (plus up to 5 s queue wait,
  so it can outlast the client's own 5 s health timeout while queued behind pending
  work); while a command is actually executing the bridge's busy watchdog answers
  immediately with `busy: true` — which says a command is running, not that it
  progresses. **Mutations are never auto-retried** — call `get_scene_info` to see
  whether anything applied before retrying.
- **`undo` steps the timeline marker back** one feature (synchronous, so it reports
  `verified: true`). The feature stays in the timeline, rolled back rather than
  suppressed (`applied: false`, `is_suppressed: false`), so rolling the marker forward
  restores it — and a feature created while rolled back is inserted at the marker, with
  the later features kept rather than discarded. Direct-mode designs have no timeline,
  so `undo` issues Fusion's async command and reports
  `undone: "issued", verified: false` — confirm with `get_scene_info`.
- **Sketch draw tools ignore `z`.** Sketch curves live in the sketch plane; a `z` you pass
  is dropped and reported as `ignored_z`. Move the plane instead:
  `create_sketch(z_offset=...)`.
- **Logs** go to `~/autodeskfusionmcp.log`.

## MCP features

- **Tools** with annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`). Per
  the [MCP Tools spec](https://modelcontextprotocol.io/specification/2026-07-28/server/tools)
  these are untrusted hints unless you trust the server — a read-only hint is not proof
  a call is safe.
- **Resources:** `autodesk-fusion-mcp://status`, `autodesk-fusion-mcp://design`,
  `autodesk-fusion-mcp://parameters`, plus templates `autodesk-fusion-mcp://body/{name}`
  and `autodesk-fusion-mcp://component/{name}`.
- **Prompts:** `create-box`, `model-threaded-bolt`, `sheet-metal-enclosure`.
- **Structured errors:** `ok: false` with a stable `error_kind` (e.g. `BODY_NOT_FOUND`,
  `PROFILE_NOT_CLOSED`, `NOT_ENTITLED`, `TIMEOUT`, `TIMEOUT_RUNNING`), `hints`, and a
  traceback.
- **Mock mode:** `--mode mock` returns plausible data with no Fusion running as an
  opt-in stdio development/rehearsal fixture. Running the CLI with no mode starts no
  server and exits with a usage message naming the HTTP endpoint.
- **Lazy stdio proxy:** `--mode proxy` serves the canonical tools, resources and
  prompts over stdio with Fusion closed and dials the HTTP endpoint only when a tool
  or resource is read; an unreachable add-in makes a tool call answer `NOT_CONNECTED`
  with hints and a known resource read degrade to a JSON error document.
- **Consent-gated startup helper:** read-only `--fusion-status` classifies why the
  endpoint is unreachable; `--ensure-running` (only after the human agrees) enables
  Run on Startup in the installed manifest, starts Fusion/add-in detached, verifies
  the live Script property and reports structured failures.  `--allow-restart-fusion`
  permits a graceful close/relaunch, aborting on save prompts.

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| Client cannot reach `http://127.0.0.1:9877/mcp` / `Connection refused` | The add-in isn't running, or its HTTP listener is disabled (for example a non-loopback `FUSION_MCP_HTTP_HOST` without a token). Shift+S → Add-Ins → Run and check `~/autodeskfusionmcp.log`. |
| `NOT_CONNECTED` from `--mode proxy` | Fusion or the add-in is not running, or the endpoint moved. Call `autodesk-fusion-mcp --fusion-status`, ask the human whether it may start Fusion and the add-in, then run `--ensure-running` and retry (`--allow-restart-fusion` is separate explicit consent for a graceful restart). The proxy dials on demand, so no client restart is needed. If the connection dropped after the request was sent, the hints say to run `get_scene_info` before retrying a mutation. A known resource read degrades to a JSON error document instead of this error. |
| HTTP `401` / `UNAUTHORIZED` | A shared token exists, so every HTTP request needs `Authorization: Bearer <token>` on the `http://127.0.0.1:9877/mcp` endpoint (loopback included). Create it with `autodesk-fusion-mcp --init-token` or remove the token file and restart the add-in. |
| Every call times out | Fusion's main thread is blocked — a modal dialog, or a long computation. |
| `create_sketch` geometry is offset | You passed `z` to a draw tool; it is ignored. Use `create_sketch(z_offset=…)`. |
| `NOT_ENTITLED` on `auto_constrain` | Fusion refuses that API for your account. Retrying will not help. |
| `save_document` answers `saved: true` with `folder: null`, or Fusion raises `3 : Failed to get temporary file` | Fusion's editable-document limit (10 at once on a free/personal plan, per Autodesk's support article *Changes to Autodesk Fusion for personal use*; save failure measured on 2707.1.38): `saveAs` returns true and renames the document, then reading `dataFile` raises, `isSaved` reads false, `isModified` true, and the copy is not persisted. Close or delete documents in Fusion's Data Panel; deleting the project that holds them and restarting Fusion clears a stuck state. Under the guard added in #314, `save_document` answers `saved: true` with `folder: null` instead of raising on the folder lookup. Saving a copy of an already-saved document with `as_name` in that state is refused `WORKSPACE_UNAVAILABLE` before saving. |
| `os error 32` during `uv sync` | A running stdio mode (`--mode mock` or `--mode proxy`) holds `.venv/Scripts/autodesk-fusion-mcp.exe`. Stop it first. |
| A client shows none of the tools at all | Configure the client with the lazy stdio proxy (`autodesk-fusion-mcp --mode proxy`), which lists the tools with Fusion closed and reaches the add-in on demand; a client pointed at the raw HTTP URL `http://127.0.0.1:9877/mcp` shows none of them while Fusion is closed. A stdio command other than `--mode proxy` or `--mode mock` does not reach the add-in; since 0.16.0 the console script is `autodesk-fusion-mcp`, and an `mcp.json` still naming `fusion360-mcp-server` fails silently. <!-- keep: former name --> |
| Direct push to `main` refused | Working as intended — this repo requires a reviewed PR. |

## Development

```bash
uv sync --locked                # deps; refuses a stale lock
uv run pytest -q                 # full suite, no Fusion needed
```

The gates CI runs are listed under [Trust](#trust). The add-in is imported under pytest
as an ordinary module: it resolves Fusion's `adsk` through the lazy adapter in
`addon/server/fusion_api.py`, and the `handler_module` fixture in `tests/conftest.py`
injects the fake runtime from `tests/fakes/` into it.

Working on the add-in: from a clone, `./scripts/install-addon.sh` symlinks `addon/` into
Fusion's AddIns directory, so edits are picked up on the next add-in restart. A symlinked
install must be removed before the release's `--install-addon` will replace it — it
refuses rather than copy through the link; re-run `./scripts/install-addon.sh` only to
put the development link back. To copy by hand instead of linking:

```bash
# macOS
cp -r addon ~/Library/Application\ Support/Autodesk/Autodesk\ Fusion\ 360/API/AddIns/AutodeskFusionMCP

# Windows (PowerShell)
Copy-Item -Recurse addon "$env:APPDATA/Autodesk/Autodesk Fusion 360/API/AddIns/AutodeskFusionMCP"
```

Start with **[CONTRIBUTING.md](CONTRIBUTING.md)**; architecture and tool conventions are
in **[AGENTS.md](AGENTS.md)**. Deeper notes: **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**
and **[docs/TESTING.md](docs/TESTING.md)** (how the suite and the fuzz targets run, what
they deliberately cannot run). Starting Fusion and the add-in on consent, including
the macOS caveats, is in **[docs/STARTUP.md](docs/STARTUP.md)**.

## This repo

A maintained continuation of
[faust-machines/fusion360-mcp-server](https://github.com/faust-machines/fusion360-mcp-server).
Upstream has had no merges since 2026-10-06 and the joint fixes are still waiting there
as [PR #35](https://github.com/faust-machines/fusion360-mcp-server/pull/35). Bugs and
questions belong in this repo's
[issue tracker](https://github.com/shinobi81/autodesk-fusion-mcp/issues); security
reports go through [SECURITY.md](SECURITY.md).

If you are an AI coding agent, read [AGENTS.md](AGENTS.md) — commands, conventions and
boundaries in one place. [llms.txt](llms.txt) is the index for crawlers, and
[CHANGELOG.md](CHANGELOG.md) is what changed between tags — read it before upgrading a
pin.

## Acknowledgements

Inspired by [BlenderMCP](https://github.com/ahujasid/blender-mcp) — the socket bridge
architecture originated there — and by the wider Fusion MCP ecosystem:
[ArchimedesCrypto](https://github.com/ArchimedesCrypto/autodesk-fusion-mcp),
[Joe-Spencer](https://github.com/Joe-Spencer/fusion-mcp-server),
[JustusBraitinger](https://github.com/JustusBraitinger/FusionMCP),
[zkbkb](https://github.com/zkbkb/fusion-mcp),
[mycelia1](https://github.com/mycelia1/autodesk-fusion-mcp),
[sockcymbal](https://github.com/sockcymbal/autodesk-fusion-mcp-python).

## Licence

**AGPL-3.0-or-later** — see [LICENSE](LICENSE). Running a modified version as a network
service requires offering its source to that service's users (section 13). The attribution
the inherited upstream code requires is in
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md); it is not an alternative licence for this
project.
