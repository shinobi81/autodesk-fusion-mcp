# Architecture

For contributors who need the shape of the system before touching it. Tool-level
conventions live in [AGENTS.md](../AGENTS.md); the catalogue is [TOOLS.md](TOOLS.md).

## Embedded Streamable HTTP, one thread boundary

The transport is the stdlib-only stateless MCP Streamable HTTP endpoint inside the
add-in, on `http://127.0.0.1:9877/mcp` (`FUSION_MCP_HTTP_HOST` /
`FUSION_MCP_HTTP_PORT`). There is no sidecar process: the MCP client talks HTTP
directly to Fusion's add-in.

```text
MCP client            Fusion
──────────            ────────────────────────────────────────────────
Streamable HTTP ──▶  addon/server/http_server.py
http://127.0.0.1:9877/mcp
                         │  handler thread per request
                         │  submit(command) → blocks on threading.Event
                         ▼
                     addon/server/event_bridge.py   ──CustomEvent──▶  Fusion main thread
                                                      command_handler.py = base + mixins
```

Fusion's API is not thread-safe. Everything that touches it therefore runs on the main
thread, dispatched by a CustomEvent that Fusion fires on its own event loop. A listener
thread hand-builds a work item, raises the event, and waits on a per-item
`threading.Event` until the main thread has filled in the result. That single constraint
explains most of the system's design:

- **one operation per tool call** — each tool call that reaches Fusion is one
  work item, and each CustomEvent drains queued items on the main thread in bounded
  passes (see below; an item cancelled while PENDING is skipped). The Fusion API is
  not thread-safe and a long script blocks the queue behind it, so batch scripts
  risk timeouts or crashes and are not allowed.
- **a drain pass is guarded and bounded** — a handler may call `adsk.doEvents()` on
  the main thread, which pumps Fusion's event queue back into the bridge's custom
  event handler and `drain_queue`. A non-blocking drain lock makes that re-entrant
  call return immediately, so a second queued command never runs nested inside the
  first: FIFO order holds and a command's before/after snapshot window (and its
  `deltas`) cannot include another command's work. One outer pass also stops after
  `DRAIN_BUDGET_S` (1 s, checked between items, so a single long command always
  finishes) or `DRAIN_MAX_ITEMS` (64) items and leaves the rest queued for the
  200 ms backup timer's next `notify`, so a command flood cannot starve Fusion's
  message pump.
- **split timeout budgets** — a queued command waits at most 10 s
  (`QUEUE_WAIT_TIMEOUT_S`, capped by its own timeout) for the main thread to start
  it, then has 30 s of execution measured from start; worst case 40 s fits the
  package client's 45 s timeout. A still-PENDING item is cancelled and skipped: the
  bridge envelope is `TIMEOUT` with `may_have_applied: false`, `queued_s` and
  `elapsed_s: 0.0`. A CLAIMED/RUNNING item cannot be cancelled: it runs to
  completion, its result is discarded, and the bridge envelope is `TIMEOUT_RUNNING`
  with `may_have_applied: true`, the state observed, `queued_s` and `elapsed_s`;
  both messages also state both timings. While a command is actually executing,
  `health` is answered by a bridge watchdog without queueing (`busy: true`,
  `main_thread_answered: false`, `current_command`, `elapsed_s`, `queue_depth`, and
  cached `app_version`/`active_document`).  The watchdog only covers an executing
  command, not one merely queued, and `busy: true` says a command is running, not
  that it progresses - a hung command keeps it set.  Idle `health` still queues as
  the main-thread proof; its execution budget is 5 s after up to 5 s queue wait, so
  the package client's 5 s health timeout can expire while it waits behind pending
  work.
- **mutations are never retried automatically** — the client observes `error_kind`
  `TIMEOUT` or `TIMEOUT_RUNNING` plus the rendered message and hints; dispatch
  forwards only kind, message, hints and traceback, so `may_have_applied` and `state`
  stay on the bridge envelope. The message and hints say whether the command never
  ran or may have applied; verify with `get_scene_info` before deciding.
- **a non-loopback bind requires a token** — the endpoint exposes those tools, so a
  machine that binds past loopback has to prove it holds a secret. Every request must
  present `Authorization: Bearer <token>` and a missing or wrong one gets a typed
  `401` before dispatch. A loopback address or `localhost` requires none, which keeps
  a single-machine install unchanged; a token that exists is required there too.

## Streamable HTTP endpoint in the add-in

The endpoint is the only live transport and carries the canonical MCP surface. Every
non-`ping` tool command except `report_issue` (served in-process) is dispatched through
the same `EventBridge` queue; `ping` keeps the bridge's fast path, and
list/discover/prompt metadata is answered on the HTTP handler thread. The endpoint
uses the shared token (#303): when a token exists every request requires
`Authorization: Bearer <token>`, loopback included, and a missing or wrong token gets
`401` with a typed `UNAUTHORIZED` refusal before dispatch. A non-loopback
`FUSION_MCP_HTTP_HOST` without a token logs a refusal naming `--init-token`, shows it
in a message box, and disables the HTTP listener without failing startup. Loopback
with no token needs no header, unchanged.

The package CLI serves MCP over stdio in two modes. `--mode mock` is the opt-in
development fixture. `--mode proxy` is the recommended client entry: a lazy stdio
bridge to this endpoint, so a client configured with it starts with Fusion closed and
lists the tools anyway. It
answers the handshake, `tools/list`, resource lists and templates, prompts and the
unknown-tool/unknown-resource refusals from the canonical tables, and dials
`FUSION_MCP_HTTP_HOST:FUSION_MCP_HTTP_PORT` only inside `tools/call` and
`resources/read`. The add-in's dispatch owns filtering, schema refusal,
`report_issue` and journalling for relayed calls, and its rendered wire result is
passed through unchanged; for a tool call an unreachable endpoint becomes
`NOT_CONNECTED` (a connection dropped after sending warns to check the scene first)
and a client-side request timeout becomes `TIMEOUT` with hints that the call may have
arrived; a known resource read (unreachable or malformed) degrades to a JSON error
document. `--install-addon`, `--init-token`, `--fusion-status` and
`--ensure-running` are one-shot commands, and a bare invocation exits with a usage
message naming the endpoint. `--fusion-status` classifies the configured endpoint and
local processes without changing anything; `--ensure-running` (consent-gated) enables
Run on Startup in the installed manifest, then ticks matching `adsk.core.Script`
entries through `execute_code`, starts Fusion detached or the add-in via guarded UI
automation, and permits a graceful close/relaunch only with `--allow-restart-fusion`
(aborting on a save prompt). The add-in's `run()` has a process-wide owner guard so
duplicate registered copies cannot start two HTTP servers. Full flow and macOS
caveats: [STARTUP.md](STARTUP.md). 0.24.0 removed the stdio sidecar and TCP
compatibility path; [DEPRECATIONS.md](DEPRECATIONS.md) keeps the migration history.

The endpoint serves modern `2026-07-28` requests and legacy handshake clients on the
same path:

| Version | Handshake / discovery | Request headers | Response shape | Notes |
| --- | --- | --- | --- | --- |
| `2026-07-28` | No `initialize`; `server/discover` returns `supportedVersions` + capabilities; every request carries `params._meta` with `io.modelcontextprotocol/protocolVersion` and `.../clientCapabilities` (clientInfo optional) | `MCP-Protocol-Version` must equal body `_meta` version; `Mcp-Method` equals `method`; `Mcp-Name` on `tools/call`, `resources/read`, `prompts/get`; `Mcp-Param-*` only for scalar (string/integer/boolean) schema properties annotated `x-mcp-header` (required when that annotated argument is present, undeclared headers refused) | Result carries `resultType: "complete"`; list/discover and `resources/read` results carry `ttlMs` and `cacheScope`; server `_meta.serverInfo` optional | Unknown method -> 404 + `-32601`; header mismatch -> 400 + `-32020`; unsupported version -> 400 + `-32022` listing supported versions |
| `2025-11-25` | `initialize` negotiates highest mutual version; `notifications/initialized` -> 202 | `MCP-Protocol-Version` (introduced 2025-06-18); absent treated as `2025-03-26` | Classic `InitializeResult`; no session ID required; `ping` available | Tasks/execution fields are optional and not advertised |
| `2025-06-18` | Same handshake | `MCP-Protocol-Version` | Same classic shape | Structured output/resource fields accepted |
| `2025-03-26` | Same handshake | Header may be absent | Same classic shape | Must keep working with header-less follow-up requests |

Rules applied to every version:

- One **JSON-RPC request per HTTP POST**. Requests require `Content-Type:
  application/json` (`415` otherwise) and a `Content-Length` body of at most 16 MiB
  (`413` over the cap; chunked request framing is not supported). Responses use
  `application/json`. A client's `Accept` header must list both `application/json` and
  `text/event-stream` per spec; the server requires an `Accept` that admits
  `application/json` (including `application/*` or `*/*`; `406` otherwise) and ignores
  `text/event-stream` because it always answers JSON. JSON-RPC batches (array bodies)
  are refused on every version.
- **No sessions.** The server never mints or requires `Mcp-Session-Id`, ignores
  `Last-Event-ID`, and answers `GET` and `DELETE` with `405` (`Allow: POST`). Lists are
  identical for every caller on a given version.
- Notifications (including legacy `notifications/initialized`) return `202` with no
  body. JSON-RPC responses posted by a client are refused as invalid body.
- **Authentication**: when a token is configured, `Authorization: Bearer <token>` is
  required on every request (POST, the non-POST methods, and unsupported methods, which
  would otherwise reach `BaseHTTPRequestHandler`'s 501) before any path, Origin, body or
  dispatch check, including on loopback. The token is compared in constant time through
  `token.py`; a missing, wrong, malformed or duplicated header gets `401` with
  `WWW-Authenticate: Bearer` and a typed `UNAUTHORIZED` JSON body (`ok`, `error_kind`,
  `error_message`, `hints`) built from `http_token_refusal()`. No token value is ever
  logged or echoed, and the 401 hints do not expose the local home path.
- **Origin validation**: checked after authentication (so an unauthenticated request on
  a token-armed listener gets `401` first). A request with an `Origin` header is allowed
  only for this listener's endpoint (`http://127.0.0.1:<port>`,
  `http://localhost:<port>` or the configured host); any other `Origin` gets `403`. A
  missing `Origin` (the normal CLI case) is allowed. A browser client on a LAN bind
  needs `FUSION_MCP_HTTP_HOST` named to that LAN IP rather than `0.0.0.0` so the
  `Origin` matches; the configured host plus `127.0.0.1` and `localhost` are allowed.
- **Version routing**: `MCP-Protocol-Version: 2026-07-28` selects the modern path; a
  handshake version or an absent header selects the legacy path. Any other value gets
  `400` with `UnsupportedProtocolVersionError` listing `["2026-07-28", "2025-11-25",
  "2025-06-18", "2025-03-26"]`. Legacy unknown methods stay HTTP `200` with JSON-RPC
  `-32601`; only the modern path maps `-32601` to HTTP `404`.
- **Timeouts and disconnects**: the split budgets (10 s queue wait, 30 s execution
  from start; 5 s for idle `health`, watchdog answer while busy) and the `TIMEOUT` /
  `TIMEOUT_RUNNING` error kinds stay; the bridge envelope carries `may_have_applied`,
  `state`, `queued_s` and `elapsed_s`, while clients observe the kind plus the
  rendered message and hints (dispatch forwards only kind, message, hints and
  traceback). Mutations are never retried automatically. With JSON responses there
  is no stream to observe a disconnect while a handler waits: a disconnect is
  noticed only on a failed response write.

## Where the pieces live

| Path | Role |
| --- | --- |
| `src/autodesk_fusion_mcp/server.py` | CLI plus the stdio servers: `--mode mock` fixture and `--mode proxy` wiring; no listening socket, and the proxy dials the HTTP endpoint only on a call |
| `src/autodesk_fusion_mcp/proxy.py` | `--mode proxy` transport: lazy dial, wire relay and per-failure error rendering |
| `src/autodesk_fusion_mcp/http_client.py` | client for the embedded HTTP endpoint used by the proxy, health/reload/audit scripts; bearer token and typed errors |
| `src/autodesk_fusion_mcp/startup.py` | read-only `--fusion-status` classification, consent-gated `--ensure-running` orchestration, installed-manifest rewrite, Script tick and structured ensure results |
| `src/autodesk_fusion_mcp/_startup_platform.py` | platform mechanics for the startup helper: process snapshot, Windows launcher INI discovery, macOS bundle/open commands, detached launch, guarded UI automation and graceful restart policy |
| `src/autodesk_fusion_mcp/errors.py` | shared structured `FusionError` used by the package's HTTP client and MCP server layer |
| `src/autodesk_fusion_mcp/tools.py` | package name for the add-in's canonical registry, plus its `mcp.types.Tool` conversion |
| `src/autodesk_fusion_mcp/reporting.py` | package name for the add-in's canonical `report_issue` facade |
| `src/autodesk_fusion_mcp/_reporting_*.py` | package names for the add-in's split reporting modules (journal, scrub, draft, filing, surface), imported the same way |
| `src/autodesk_fusion_mcp/_schema_gate.py` | package name for the add-in's stdlib JSON-Schema gate |
| `src/autodesk_fusion_mcp/_mcp_surface.py` | package name for the add-in's result formatting, resources and prompts |
| `src/autodesk_fusion_mcp/_dispatch.py` | package name for the add-in's shared transport dispatch layer |
| `src/autodesk_fusion_mcp/hints.py` | error-kind table, imported from the add-in's file by `_canonical.py` |
| `src/autodesk_fusion_mcp/_mutation_commands.py` | mutation set, the no-op exemptions and their judgement (imported the same way) |
| `src/autodesk_fusion_mcp/_rules.py` | validation the add-in and mock mode share: refusals, and the sketch-plane `z` note (imported the same way) |
| `src/autodesk_fusion_mcp/_token.py` | the shared token: filename, environment variables, comparison and refusals (imported the same way) |
| `src/autodesk_fusion_mcp/mock.py` | `--mode mock` responses, so the envelope is testable without Fusion |
| `src/autodesk_fusion_mcp/_canonical.py` | finds the add-in's `server/` directory and imports the canonical modules above through a private namespace package |
| `addon/server/http_server.py` | the transport: stateless Streamable HTTP MCP endpoint (dual-era JSON-RPC, bearer auth, Origin/Accept/header rules, bridge dispatch) |
| `addon/server/token.py` | the shared token: filename, env names, constant-time comparison and the refusal factories (imported the same way) |
| `addon/server/event_bridge.py` | CustomEvent bridge and the work queue |
| `addon/server/command_handler.py` | the composed `CommandHandler`: `HandlerBase` plus one class per domain, declaring no command itself |
| `addon/server/handler_base.py` | dispatch (`__init__`, `execute_command`), the attribute tables, and every helper two domains call |
| `addon/server/handler_*.py` | one module per domain — the list is `COMMAND_MODULES` in `event_bridge.py` — holding its commands and the helpers only they call |
| `addon/server/{hints,rules,mutation_commands,token}.py` | the canonical error table, validation rules, mutation set and shared token |
| `addon/server/tools.py` | the canonical 107-tool registry, as plain MCP wire dicts |
| `addon/server/schema_gate.py` | canonical stdlib schema validator and `INVALID_INPUT` refusal |
| `addon/server/mcp_surface.py` | canonical MCP result formatting, resource/template definitions and prompts |
| `addon/server/reporting.py` | canonical `report_issue` facade, re-exporting the split reporting modules below |
| `addon/server/reporting_journal.py` | memory-only report journal and its lock |
| `addon/server/reporting_scrub.py` | the one scrubber for personal data in report text |
| `addon/server/reporting_draft.py` | draft title, body, steps, fingerprint, form link and manifest version |
| `addon/server/reporting_filing.py` | best-effort `gh`/token filing, the only reporting module with network I/O; injectable `run`/`post` seams |
| `addon/server/reporting_surface.py` | two-phase `handle`, pending/filed state and its own lock |
| `addon/server/dispatch.py` | canonical transport dispatch: argument filter, schema gate, `report_issue` interception, journaling and envelopes |

`addon/` and `src/` are separate installables: the add-in is copied into Fusion's AddIns
directory and cannot import from the package, so `src/autodesk_fusion_mcp/_canonical.py`
finds the add-in's `server/` directory and imports the canonical modules through it —
beside the package inside a wheel, beside `src/` in a checkout. They are one object,
not a copy, and `tests/test_shared_tables.py` fails if the two ever become two objects.
`token.py`, `tools.py`, `schema_gate.py`, `mcp_surface.py`, the `reporting*.py` modules
and `dispatch.py` are imported that way for the same reason: the HTTP endpoint and mock
mode must agree on the tool contract, the refusal wording, the payload shape, the
report journal and the dispatch stages, and only one copy can guarantee that.

## The error envelope

Failures are data, not exceptions:

```json
{ "ok": false, "error_kind": "NOT_ENTITLED", "error_message": "...", "hints": ["..."], "traceback": "..." }
```

`error_kind` comes from `hints.py`: a raised `Refusal` carries its own kind and only
asks the table for hints, while any other exception is matched by regex against its text,
in order — first match wins. `TIMEOUT_RUNNING`, like `UNAUTHORIZED`, never comes from
`_RULES`: it is typed at the point that emits it (the bridge timeout path / the bearer
gate), so `classify` never produces it. Adding a failure mode means adding a rule to
`addon/server/hints.py`, plus a test; several kinds exist purely so an agent can branch
instead of parsing prose (`TIMEOUT`, `TIMEOUT_RUNNING`, `NOT_ENTITLED`,
`DESIGN_TYPE_MISMATCH`).

Mutations additionally carry `deltas` (body count, mass, bbox before/after) so a no-op
is visible without a render, and a mutation that left all three identical carries a
`warning` saying so — the deltas are the evidence, the warning is the verdict. Thirteen
commands are exempt (`NO_OP_EXEMPT` in `addon/server/mutation_commands.py`), each for a
reason: a cosmetic thread or a split face changes nothing those three numbers can see.
`execute_code` is the one that can carry neither: a script `rules.script_may_write`
proves cannot write answers `read_only: true`, and the dispatcher then takes no snapshot
at all — a read wearing a mutation's warning is what teaches an agent to skip it.

## Sketch, timeline and undo semantics

Three Fusion behaviours that are easy to get wrong, each learned by measurement:

- **Sketch curves live in the sketch's own frame.** A `z` passed to a draw tool
  composes with the plane transform, so a caller repeating `z_offset` doubles it. The
  handler drops the normal component and reports `ignored_z`. - **The timeline marker
  is synchronous; `UndoCommand` is not.** `undo` steps the marker back, which is
  verifiable in the same call. On direct-mode designs `design.timeline` raises rather
  than returning `None`, and the fallback issues Fusion's async command and reports
  `verified: false`. - **`design.computeAll()` wipes joint values.** Never recompute
  after `set_joint_value`.

## Testing strategy

The add-in is imported under pytest through the lazy `adsk` adapter in
`addon/server/fusion_api.py`, with the fake runtime in `tests/fakes/` injected into it.
Tests load `command_handler.py` that way and assert on the arguments the Fusion API
receives — the points handed to `sketchCircles`, the marker
written to `timeline`, the command definition executed. That is why the fakes model
Fusion's awkwardness on purpose: `design.timeline` raises in direct mode, and a queued
undo does not land until the next event pump.

`src/` is tested directly, including `--mode mock`. The suite runs on Python 3.14–3.15
on Ubuntu, Windows and macOS; Windows is where several behaviours (loopback resolution,
the `.exe` handle) differ.
