# Run the MCP server inside the add-in over Streamable HTTP

Date: 2026-12-28. Closes issue #255.

## Verdict

**Viable on Fusion 2707.1.38.** The add-in can host a stdlib-only MCP Streamable HTTP
endpoint inside the Python its Fusion build embeds (`3.14.7` measured on 2707.1.38) and
answer a real `initialize` + `tools/list` exchange without a sidecar. The endpoint is
adopted for the next minor release; the **socket-backed** stdio sidecar and TCP socket
stay for one minor as a deprecated compatibility path, then are removed. `--mode mock`
stays as an opt-in development fixture (see below).

Two labels in the issue are stale against this tree and are corrected here rather than
copied forward:

- The registry is **106 tools**, not 104 (`README.md`,
  `src/autodesk_fusion_mcp/tools.py`, `AGENTS.md`).
- The issue was written for the `0.16.x -> 0.17.0` window. The package is now `0.22.0`,
  so the migration below lands in **0.23.0** and the removal in **0.24.0**. Every
  statement keeps the issue's 0.16.x/0.17.0 mapping as well.

## The problem

Today a user needs Python 3.14+, `uvx`, a terminal, and a second process before an MCP
client can talk to Fusion:

```text
MCP client --stdio--> autodesk-fusion-mcp (Python) --TCP :9876--> Fusion add-in
                                                                    --CustomEvent--> main thread
```

The competitor named in #255 runs the MCP server inside Fusion over Streamable HTTP:
no sidecar, no proxy, no external dependencies. That removes the two heaviest install
steps and the TCP hop for every default installation.

Fusion embeds its own Python (measured `3.14.7` inside Fusion's process on 2707.1.38
via `execute_code`) and the add-in already executes there with only the standard
library and `adsk.*`. That measurement does not relax this repo's add-in compatibility
guard: `addon/` must still parse on older Fusion interpreters
(`tests/test_addon_sources.py`, the ruff-format exclusion for `addon/`), so the endpoint
uses only long-standing stdlib modules (`http.server`, `json`, `threading`, `hmac`) and
no 3.14-only syntax. The add-in cannot `import mcp` or `jsonschema`: those wheels are in
the package venv, not Fusion's interpreter, and cannot be assumed by an add-in copied
into AddIns.

## Decision

**Run a stdlib-only Streamable HTTP server inside the add-in, bound to loopback, and
make it the default transport.** Keep the existing stdio sidecar plus TCP socket for one
minor as a deprecated compatibility path.

### Transport: why Streamable HTTP in the add-in

| Option | What it is | Trade-off | Verdict |
| --- | --- | --- | --- |
| A. Status quo: stdio sidecar + TCP | Current two-process design | Works, uses the official `mcp` SDK, and `--mode mock` is easy; still needs Python/uvx/terminal and a second process | Rejected as the default; kept one minor |
| B. Vendor the `mcp` SDK into the add-in | Copy `mcp`/starlette/uvicorn/pydantic into AddIns | Large dependency closure in Fusion's interpreter; cannot rely on `mcp` being installed; no capability the protocol subset needs | Rejected |
| C. Stdlib Streamable HTTP in the add-in | `http.server` + `json` + `threading` inside Fusion's Python; JSON-RPC over HTTP POST on loopback | We implement the protocol subset and its tests ourselves; tool registry and formatting move into the add-in | **Chosen** |
| D. Sidecar speaks Streamable HTTP | Move only the transport off stdio | Still needs Python, uvx and a terminal; removes none of the install friction | Rejected |
| E. HTTP+SSE transport (2024-11-05) | Old transport with GET stream | Deprecated since 2025-03-26 | Rejected |

C is the only option that removes both the sidecar process and the TCP hop without
adding dependencies Fusion cannot import. The stub measured below answers on the running
build with only stdlib modules. The cost is honest: we own the JSON-RPC/HTTP subset and
its conformance tests, and the 106-tool registry must become canonical inside the add-in
so the embedded server can answer `tools/list` and validate calls without the package.

### Protocol versions: implement all four on one endpoint

The endpoint serves modern **2026-07-28** stateless requests and retains **2025-11-25**,
**2025-06-18** and **2025-03-26** handshake clients on the same path. `2024-11-05`
(HTTP+SSE) is not supported; its transport is deprecated and the issue does not ask for
it.

| Version | Handshake / discovery | Request headers | Response shape | Notes |
| --- | --- | --- | --- | --- |
| `2026-07-28` | No `initialize`; `server/discover` returns `supportedVersions` + capabilities; every request carries `params._meta` with `io.modelcontextprotocol/protocolVersion` and `.../clientCapabilities` (clientInfo optional) | `MCP-Protocol-Version` must equal body `_meta` version; `Mcp-Method` equals `method`; `Mcp-Name` on `tools/call`, `resources/read`, `prompts/get`; `Mcp-Param-*` only for schema properties annotated `x-mcp-header` | Result carries `resultType: "complete"`; list/discover results carry `ttlMs` and `cacheScope`; server `_meta.serverInfo` optional | Unknown method -> 404 + `-32601`; header mismatch -> 400 + `-32020`; unsupported version -> 400 + `-32022` listing supported versions |
| `2025-11-25` | `initialize` negotiates highest mutual version; `notifications/initialized` -> 202 | `MCP-Protocol-Version` (introduced 2025-06-18); absent treated as `2025-03-26` | Classic `InitializeResult`; no session ID required; `ping` available | Tasks/execution fields are optional and not advertised |
| `2025-06-18` | Same handshake | `MCP-Protocol-Version` | Same classic shape | Structured output/resource fields accepted |
| `2025-03-26` | Same handshake | Header may be absent | Same classic shape | Must keep working with header-less follow-up requests |

Rules applied to every version:

- One **JSON-RPC request per HTTP POST**. Responses use content type
  `application/json`. Per the spec, a client's `Accept` header must list both
  `application/json` and `text/event-stream`; the server requires `application/json`
  (`406` when absent) and ignores `text/event-stream` because it always answers JSON.
  JSON response mode is compliant and avoids server-initiated notifications; the
  endpoint does not need SSE today. JSON-RPC batches (array bodies) are refused on
  every version, including `2025-03-26` where the spec still allowed them; no client
  here sends batches, and the limitation is stated rather than implied.
- **No sessions.** The server never mints or requires `Mcp-Session-Id`, ignores
  `Last-Event-ID`, and answers `GET` and `DELETE` with `405` (`Allow: POST`). Lists are
  identical for every caller on a given version.
- Notifications (including legacy `notifications/initialized`) return `202` with no
  body. JSON-RPC responses posted by a client are refused (invalid body).
- **Origin validation**: a request with an `Origin` header is allowed only for this
  loopback endpoint (`http://127.0.0.1:<port>` / `http://localhost:<port>`); any other
  `Origin` gets `403` per the specification's DNS-rebinding rule. No `Origin` header is
  the normal CLI-client case and is allowed.
- **Loopback only in phase 1, on its own env vars.** The HTTP listener reads
  `FUSION_MCP_HTTP_HOST` (default `127.0.0.1`) and `FUSION_MCP_HTTP_PORT` (default
  `9877`), separate from the legacy TCP socket's `FUSION_MCP_HOST`/`FUSION_MCP_PORT`.
  A non-loopback `FUSION_MCP_HTTP_HOST` disables the HTTP listener and logs a refusal
  naming the auth follow-up without failing add-in startup or the legacy TCP socket.
  Existing `FUSION_MCP_HOST=0.0.0.0` LAN users therefore keep working over the
  token-gated TCP socket through 0.23.x. The legacy TCP socket keeps its #253 token
  behavior; HTTP bearer auth is #303.
- **Version routing**: `MCP-Protocol-Version: 2026-07-28` selects the modern path; a
  handshake version or an absent header selects the legacy path. Any other value gets
  `400` with `UnsupportedProtocolVersionError` listing `["2026-07-28", "2025-11-25",
  "2025-06-18", "2025-03-26"]`. A `2026-07-28` request missing `_meta` or a required
  per-request field is rejected before dispatch with the spec's JSON-RPC error and HTTP
  status. On legacy versions an unknown method stays HTTP `200` with JSON-RPC `-32601`;
  only the modern path maps `-32601` to HTTP `404`.

The decision is recorded in this design note at the RFC stage. The implementation PR
adds the same table to `docs/ARCHITECTURE.md` and a conformance matrix in the suite: one
test per version exercising the handshake/discover, `tools/list` and `tools/call`,
plus raw-POST header/status cases (`Accept`, `Origin`, `MCP-Protocol-Version`,
`Mcp-Method`/`Mcp-Name`, unknown method, unsupported version, `202` notification, `405`
GET/DELETE).

### Session model and the main-thread bridge

**Stateless HTTP fits the existing bridge naturally.** The add-in's EventBridge is
already process-global: every non-`ping` command is one `WorkItem` queued to Fusion's
main thread and every client blocks on its own `threading.Event`. The embedded HTTP
handler thread can call `bridge.submit(...)` exactly as socket threads do today.
Nothing needs a per-client session or a per-connection handshake.

- **No session state.** `2026-07-28` has no sessions at all; legacy clients get a
  stateless `initialize` result with no `Mcp-Session-Id`. Each later legacy request is
  parsed from its own `MCP-Protocol-Version` header (or treated as `2025-03-26` when
  absent). `health` reports the same document and queue depth, and `get_scene_info`
  the same document, for all callers because those are Fusion process facts, not
  session facts.
- **Queue depth and the `ping` fast path.** `health`'s `queue_depth` remains the
  bridge's single queue depth across HTTP and legacy socket clients. Every non-`ping`
  HTTP request is one `WorkItem` enqueue; `ping` keeps `EventBridge.submit`'s existing
  fast path and is answered on the HTTP handler thread without touching the queue or
  Fusion. A client that opens two HTTP connections does not get a second queue.
- **`execute_code` background work.** `execute_code` runs synchronously on the main
  thread. A script that starts its own daemon thread/background work returns while that
  work continues in the Fusion process, exactly as it does over the socket today; the
  bridge never tracked it and stateless HTTP does not change that. MCP session teardown
  must not be promised to kill such work.
- **Timeouts and disconnects.** The bridge's default 30 s wait bound, the shorter
  `health` bound (5 s, matching `FusionConnection.health`) and the structured `TIMEOUT`
  envelope stay. HTTP request threads wait on the same `WorkItem`; a mutation is never
  retried by the server. Cancellation stays wait-driven: the `WorkItem` is marked
  cancelled when its wait expires or when the bridge stops, and `drain_queue` skips a
  cancelled item that has not started. With JSON responses there is no response
  stream to observe a client disconnect while the handler is blocked in `submit`; a
  disconnect is noticed only when the response write fails, after the command may have
  run (or may still be queued). Once Fusion's main thread has started an operation it
  cannot be interrupted safely, so it may complete; callers call `get_scene_info`
  before retrying. This is the same "never retry mutations" contract as the socket;
  progress notifications are not part of this endpoint.
- **Missing document / errors.** The existing error envelope (`ok: false`,
  `error_kind`, `hints`, `traceback`) becomes the tool result's `isError` content;
  protocol-level faults (bad JSON, header mismatch, unsupported version, unknown
  method) are JSON-RPC errors with the status codes in the table above.

### What happens to what exists

- **`tools.py` / 106-tool registry.** Becomes canonical in the add-in (e.g.
  `addon/server/tools.py`), imported by path from the package through `_canonical.py`
  like `hints.py`, `rules.py`, `mutation_commands.py` and `token.py`, so there is one
  registry object for both transports. The move must drop two package-only imports the
  add-in cannot satisfy: `tools.py` imports `mcp.types` to wrap dicts in `types.Tool`,
  and `server._schema_refusal` validates with `jsonschema`. The canonical registry
  stays plain dicts (`inputSchema` JSON Schema), and the add-in carries a stdlib
  validator for the keywords these schemas actually use (`type`, `properties`,
  `required`, `enum`, `minimum`, `maximum`, `minItems`, `maxItems`, `items`,
  `additionalProperties`, `oneOf`), with parity tests against the old gate's refusals.
  Result formatting and resources/prompts move beside it (or into canonical modules)
  so HTTP and the temporary stdio sidecar answer identically. The
  registration/command-name parity tests keep guarding the two lists.
- **TCP socket.** Survives through 0.23.x on `127.0.0.1:9876` (`FUSION_MCP_HOST` /
  `FUSION_MCP_PORT` unchanged; the issue's 0.17.0 compatibility window) so a 0.22.x
  sidecar works unchanged against a 0.23.0 add-in; its #253 token rules stay.
  Deprecated in 0.23.0; removed in 0.24.0 only once #303's HTTP bearer auth has
  landed. If #303 has not landed, non-loopback TCP stays for the documented LAN setup
  and the removal waits rather than breaking it.
- **`--mode socket`.** Survives through 0.23.x with a deprecation warning on **stderr**
  (stdout is the MCP JSON-RPC channel for a stdio server and must stay protocol-only)
  and a README deprecation note. Removed together with the TCP socket in 0.24.0.
- **`--install-addon`.** Survives: it is still the one-step installer that copies the
  add-in out of the wheel into Fusion's AddIns folder. It no longer needs to be paired
  with a sidecar server at runtime. Community Store's zip remains the zero-terminal
  install. README's "run step 1 from the tag you point your client at" pairing rule is
  replaced: after 0.23 the add-in is the only half, so the install tag pins the add-in
  and the client is only a URL.
- **`--mode mock` / `mock.py`.** Retained after 0.24 as an opt-in development and
  rehearsal stdio mock (it needs no Fusion) and as the test fixture table; the package
  keeps its `mcp`/`jsonschema` dependencies for this dev path only. It is not part of
  the live transport, and its parity tests keep its replies aligned with the add-in.
  After 0.24 the CLI has no live server mode: `--install-addon`, `--init-token`,
  `--mode mock` and help remain; running with no mode starts no server.
- **README's three Quick start steps.** Of Option B's three steps, **only step 3**
  (`uvx ... --mode socket`, spawn a sidecar) disappears as a runtime step. Step 1
  (`--install-addon`) and step 2 (Run the add-in) remain only as installation/start
  steps; Community Store already removes step 1. After installation, the client is
  configured with the URL `http://127.0.0.1:9877/mcp` (`FUSION_MCP_HTTP_HOST` /
  `FUSION_MCP_HTTP_PORT` override; default port 9877). A 0.23.0 user needs no
  Python/uvx at runtime; only the one-time install from the wheel uses uvx, and
  Community Store needs none.
- **`report_issue` / `reporting.py`.** `report_issue` is the 106th tool and currently
  server-local: `reporting.py` is stdlib-only, holds the per-call journal in the server
  process, reads the package version via `importlib.metadata`, honours
  `FUSION_MCP_ISSUE_REPO`, and files through `gh`, else `GH_TOKEN`/`GITHUB_TOKEN`, else
  a prefilled-link fallback. The embedded server is now that process, so #301 moves
  `reporting.py` and the journal into the add-in, reads the version from the add-in
  manifest, and keeps the repo override and `gh` token/link filing best-effort from
  Fusion's process (the user's `PATH`/credentials; a GUI launch may not see a shell
  `PATH`, so the prefilled-link fallback stays part of the contract). The journal
  dies with Fusion, as it dies with the sidecar today.
- **`connection.py` and TCP-dependent dev tooling.** `FusionConnection` remains through
  0.23.x for the sidecar and for `scripts/health_check.py`, `scripts/reload_addin.py`
  and `scripts/check_fusion_api.py`; `scripts/install-addon.sh`'s `localhost:9876`
  message, `devcontainer/`'s relay/wrapper and `docs/TESTING.md`'s socket wording are
  part of the same TCP surface. #302 migrates the health/reload/audit scripts to the
  HTTP endpoint or retires them with the TCP socket in 0.24.0 (and gives
  `reload_handler` an HTTP path if the reload tool stays), so no documented command
  silently breaks when the socket disappears.
- **Authentication.** #253 landed the shared token for the TCP socket. This RFC is not
  the auth design: the embedded HTTP endpoint is loopback-only in phase 1, validates
  `Origin`, and disables its non-loopback `FUSION_MCP_HTTP_HOST` bind until a follow-up
  adds HTTP presentation (`Authorization: Bearer <token>`) using the same token file
  and constant-time compare. Existing non-loopback TCP users keep #253's token gate.

### Migration

**Issue numbering (0.16.x -> 0.17.0).** A 0.16.x user updates the add-in as usual (run
`--install-addon` from the new tag or let Community Store update it), restarts the
add-in, and can either keep the old client config for one minor (the TCP socket and
`--mode socket` still work) or switch the client to `http://127.0.0.1:9877/mcp` and
delete the sidecar entry. Before 0.18.0 (the next minor after the one-minor window)
the sidecar entry must be gone if the deprecation schedule is followed.

**Current numbering (0.22.x -> 0.23.0 -> 0.24.0).** Upgrade to 0.23.0:

1. The add-in updates (Community Store or `uvx ... --install-addon` with the 0.23.0
   tag). The add-in starts the embedded HTTP endpoint on `127.0.0.1:9877` (from
   `FUSION_MCP_HTTP_HOST`/`FUSION_MCP_HTTP_PORT`) **and** the legacy TCP socket on
   `127.0.0.1:9876` (from `FUSION_MCP_HOST`/`FUSION_MCP_PORT`).
2. Existing clients configured with `uvx ... --mode socket` keep working against
   0.23.0; the CLI prints a deprecation warning on stderr. No immediate change is
   required.
3. To drop the sidecar, point the client at `http://127.0.0.1:9877/mcp` (HTTP transport)
   and remove the `uvx ... --mode socket` command/args from the client config. No
   terminal, Python, or uvx is needed at runtime after this.
4. Before updating to 0.24.0, every client must use the HTTP URL: 0.24.0 removes the TCP
   socket, `--mode socket`, and the socket-backed stdio sidecar. `--install-addon` and
   `--init-token` remain, `--mode mock` remains opt-in for development, and the default
   loopback URL remains `http://127.0.0.1:9877/mcp`. Non-loopback HTTP waits on #303;
   if #303 is not in 0.24.0, non-loopback TCP stays under #253 and the removal slips
   rather than breaking the documented LAN setup.

## Live measurement on the running build

Measured 2026-12-28 on the running Fusion build, with the add-in loaded from the AddIns
folder (no reload):

```text
health reply: {"app_version": "2707.1.38", "active_document": "issue215-probe",
               "queue_depth": 0, "ok": true}
Fusion embedded interpreter on this build: Python 3.14.7 (Windows-10-10.0.19045-SP0)
```

The throwaway stub was injected through `execute_code`: it defined a stdlib
`ThreadingHTTPServer` + `BaseHTTPRequestHandler` on `127.0.0.1:0`, built a tool list
from the running add-in's `CommandHandler._COMMAND_NAMES`, started it on a daemon
thread, and kept `builtins.__mcp_http_stub` so a second `execute_code` could shut it
down. It was not committed. Raw `http.client` requests from the host and the real
`mcp` SDK v2.4.1 client both drove it while it lived inside Fusion's process. The
stub's tool list came from the handler's `_COMMAND_NAMES` (declared on `HandlerBase`,
read through the running `CommandHandler`).

Running `execute_code` reported `ok: true`, `executed: true`, and no design change
(`body_count_delta: 0`, `mass_g_delta: 0.0`, identical bbox; the snapshot warning is
expected because a script that starts a server is not statically read-only). The
listener was shut down and the port verified closed after the probe.

### 2026-07-28 (modern, stateless)

Request (POST `/mcp`, `Accept: application/json, text/event-stream`,
`Content-Type: application/json`, `MCP-Protocol-Version: 2026-07-28`,
`Mcp-Method: server/discover`; reformatted for width):

```json
{"jsonrpc":"2.0","id":1,"method":"server/discover","params":{"_meta":{
  "io.modelcontextprotocol/protocolVersion":"2026-07-28",
  "io.modelcontextprotocol/clientCapabilities":{},
  "io.modelcontextprotocol/clientInfo":{"name":"issue-255-probe","version":"1"}}}}
```

Response: HTTP `200`, `Content-Type: application/json`, 296 bytes (reformatted for
width):

```json
{"jsonrpc":"2.0","id":1,"result":{"supportedVersions":["2026-07-28",
  "2025-11-25","2025-06-18","2025-03-26"],"capabilities":{"tools":{}},
  "resultType":"complete","ttlMs":0,"cacheScope":"private",
  "_meta":{"io.modelcontextprotocol/serverInfo":{"name":"autodesk-fusion-mcp",
  "version":"0.22.0-stub"}}}}
```

`tools/list` (same headers with `Mcp-Method: tools/list`, `params._meta` as above)
answered HTTP `200`, `application/json`, 14,278 bytes, 105 tools; its result keys were
`tools`, `resultType`, `ttlMs`, `cacheScope`, `_meta`. The first tool was:

```json
{"name":"add_constraint",
 "description":"stub tool from CommandHandler._COMMAND_NAMES",
 "inputSchema":{"type":"object","properties":{}}}
```

(and the last was `unsuppress_feature`). The running add-in exposes **105** command
names; the
106-entry registry's extra entry is server-local `report_issue` (checked: registry
minus handler names = `{"report_issue"}`). Moving that tool into the add-in is #301.

### Legacy handshake versions (stateless)

Each version got `POST` `initialize` -> HTTP `200` `application/json` (reformatted):

```json
{"jsonrpc":"2.0","id":10,"result":{"protocolVersion":"2025-11-25",
  "capabilities":{"tools":{}},"serverInfo":{"name":"autodesk-fusion-mcp",
  "version":"0.22.0-stub"}}}
```

Measured result for `2025-11-25`, `2025-06-18` and `2025-03-26` respectively: 163
bytes each, `protocolVersion` echoed as the offered version; the `2025-03-26` calls
omitted `MCP-Protocol-Version` and still answered. `notifications/initialized` returned
HTTP `202` with no body (`Content-Type` absent). `tools/list` returned HTTP `200` with
`{"jsonrpc":"2.0","id":20,"result":{"tools":[...105...]}}` (14,120 bytes) for all
three versions.

### Real MCP SDK v2.4.1 client

Pointing `mcp.client.Client` at the stub URL over HTTP:

```text
mode=auto   -> protocol_version=2026-07-28, server_info.version=0.22.0-stub, tools=105
mode=legacy -> protocol_version=2025-11-25, server_info.version=0.22.0-stub, tools=105
```

Guard checks on the stub: a modern request whose `_meta` version disagreed with
`MCP-Protocol-Version: 2026-07-28` answered HTTP `400` with JSON-RPC error `-32020`
(`Header mismatch`); a request carrying `Origin: https://evil.example` answered HTTP
`403` (`Invalid Origin`).

**Conclusion:** the running Fusion 2707.1.38 build sustains both eras of the chosen
endpoint using only Fusion's stdlib Python 3.14.7. The RFC is viable; implementation
follows the issues below.

## Implementation split

The implementation is not this RFC. Follow-up issues carry it:

- **#300** — stdlib Streamable HTTP endpoint in the add-in: dual-era protocol matrix,
  Origin/loopback rules, EventBridge dispatch, conformance tests.
- **#301** — move the 106-tool registry, schema gate and MCP reply formatting/resources/
  prompts into the add-in as canonical modules (with shared-table/parity tests).
- **#302** — the one-minor migration: keep TCP + `--mode socket` in 0.23.x with a
  deprecation warning, update README/ARCHITECTURE/AGENTS, remove in 0.24.0.
- **#303** — HTTP `Authorization: Bearer` auth for non-loopback HTTP using the #253
  token, with the 401 refusal and startup guard.

## Out of scope

- Authentication design for non-loopback HTTP (a follow-up; #253 covers the TCP socket).
- Tool profiles / agent instructions (#236).
- Sheet metal (#221).
- Replacing the MCP SDK in the package's temporary stdio socket sidecar; that sidecar
  is removed after the one-minor window. `--mode mock` keeps the SDK for the dev mock.
