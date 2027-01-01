# Deprecation and migration notes

This page records the one-minor compatibility window agreed in
[#255](https://github.com/shinobi81/autodesk-fusion-mcp/issues/255) and the
[streamable HTTP design](https://github.com/shinobi81/autodesk-fusion-mcp/pull/304):
0.23.0 introduced the embedded Streamable HTTP endpoint as the default transport and
**0.24.0** removes the legacy TCP socket and the socket-backed stdio sidecar.

## 0.24.0: the legacy transport is removed

0.24.0 completes the window. The add-in starts only its embedded Streamable HTTP
endpoint on `http://127.0.0.1:9877/mcp`; no TCP socket is opened on `9876`. The package
CLI has no live server mode: `--mode mock`, `--install-addon`, `--init-token` and
`--help` remain, `--mode socket` is rejected with a usage message naming the HTTP
endpoint, and running the CLI with no mode starts no server. Clients use the HTTP URL;
set `FUSION_MCP_HTTP_HOST` / `FUSION_MCP_HTTP_PORT` on the add-in to move it, and
send `Authorization: Bearer <token>` whenever a token is configured (required for any
non-loopback bind).

> A later release adds `--mode proxy`, a lazy stdio bridge to that same HTTP
> endpoint and the recommended client entry in `README.md`. It is not the removed
> sidecar: it opens no listening socket or persistent
> connection and dials the endpoint only when a tool or resource is read. Still later
> one-shot flags `--fusion-status` and `--ensure-running` report and, on consent,
> start Fusion/the add-in; they also start no server. The removal above is unchanged.

Everything below is the 0.23.x history this removal completes.

## 0.23.0: embedded Streamable HTTP default, TCP deprecated

The add-in now serves MCP itself on `http://127.0.0.1:9877/mcp`.

- `FUSION_MCP_HTTP_HOST` / `FUSION_MCP_HTTP_PORT` configure the endpoint (default
  `127.0.0.1` / `9877`; path `/mcp`).  These variables are separate from the legacy
  TCP socket's `FUSION_MCP_HOST` / `FUSION_MCP_PORT`.
- The endpoint is stateless and handles both the modern `2026-07-28` request format
  and legacy `2025-11-25` / `2025-06-18` / `2025-03-26` handshakes.
- Runtime needs no Python, `uvx`, terminal or second process: configure the client
  with the URL.  `--install-addon` remains the one-step installer that copies the
  add-in out of the release wheel, and Community Store removes even that step.
- `--mode mock` stays an opt-in development fixture.

### Legacy TCP socket and `--mode socket` (0.23.x only)

During 0.23.x the add-in **also** starts the legacy TCP socket on
`127.0.0.1:9876` (`FUSION_MCP_HOST` / `FUSION_MCP_PORT`) so an unchanged 0.22.x
client configured as a stdio sidecar still works.  The 0.23.x package keeps
`--mode socket` too, but that command is deprecated and prints a warning on **stderr
only** (stdout is the MCP stdio channel) naming `http://127.0.0.1:9877/mcp` and the
0.24.0 removal:

```bash
uvx autodesk-fusion-mcp --mode socket
```

An unchanged 0.22.x client keeps working against the 0.23.x add-in without printing
this warning; the warning is what the 0.23.x package adds. That warning text and its
stderr-only placement were pinned in 0.23.x; both pins retired with the command in
0.24.0.

The #253 token behaviour is unchanged through 0.23.x: loopback with no token needs
nothing, a token that exists is required on both listeners, a non-loopback TCP bind
without one refuses to start the add-in, and a wrong or missing socket token gets a
typed `UNAUTHORIZED` envelope.  On HTTP the same token is presented as
`Authorization: Bearer <token>` (#303) and a missing or wrong token gets HTTP `401`
with a typed `UNAUTHORIZED` refusal before dispatch.  HTTP also validates `Origin`
and only accepts this endpoint's loopback/configured origins.

## Migrating from 0.22.x to 0.23.0 (historical)

1. Update the add-in (Community Store or `uvx ... --install-addon` at the 0.23.0 tag)
   and restart it.  In the TEXT COMMANDS window it logs the HTTP endpoint on
   `http://127.0.0.1:9877/mcp` and the legacy TCP listener on `127.0.0.1:9876`.
2. Existing `--mode socket` clients keep working against 0.23.0; the 0.23.x package
   warns on stderr when run with `--mode socket`, while an unchanged 0.22.x client
   works without the warning.  Nothing else changes.
3. To drop the sidecar, change the client entry to the Streamable HTTP URL
   `http://127.0.0.1:9877/mcp` and delete the `uvx ... --mode socket`
   command/arguments.  Run clients on another host with
   `Authorization: Bearer <token>` and a non-loopback `FUSION_MCP_HTTP_HOST`, or set
   `FUSION_MCP_HTTP_HOST` to the LAN address; #303's HTTP bearer auth has landed, so
   the documented LAN setup moves to HTTP as well.
4. Before updating to **0.24.0**, every client must use the HTTP URL.  0.24.0 removes
   the TCP socket, `--mode socket`, the socket-backed stdio sidecar and
   `FusionConnection`; `--install-addon`, `--init-token`, `--mode mock` and help
   remain.  After 0.24.0 the CLI has no live server mode and running it with no mode
   starts no server.

## What happens to the TCP-dependent tooling

| Path | In 0.23.x | In 0.24.0 |
| --- | --- | --- |
| `src/autodesk_fusion_mcp/http_client.py` (`HttpConnection`) | New HTTP client for scripts and monitoring | Stays |
| `src/autodesk_fusion_mcp/server.py` | Stdio server for `--mode mock` (stays) and the deprecated `--mode socket` branch | Mock stays; socket branch and warning removed |
| `src/autodesk_fusion_mcp/connection.py` (`FusionConnection`) | Used only by the deprecated `--mode socket` sidecar | Removed |
| `scripts/health_check.py` | Polls `health` through the HTTP endpoint | Stays; same exit-code contract |
| `scripts/reload_addin.py` | Reloads through HTTP: `execute_code` reads the loaded path, one `execute_code` call finds the bridge and invokes `reload_handler` on the main thread, then `execute_code` verifies it | Stays; `reload_handler` remains an internal main-thread command |
| `scripts/check_fusion_api.py` | Runs the `adsk` audit through HTTP `execute_code` | Stays |
| `scripts/install-addon.sh` | Prints the HTTP endpoint and notes the TCP deprecation | Stays |
| `devcontainer/fusion-mcp-bridge.ps1` | Defaults to the HTTP port `9877` | Stays |
| `devcontainer/fusion-mcp-wrapper.sh` | Legacy TCP relay/wrapper for 0.23.x clients; warns on stderr | Removed; point the client at `http://host.docker.internal:9877/mcp` |
| `addon/server/socket_server.py`, `socket_server` reload note | Still listening for 0.23.x compatibility | Removed |
| `fuzz/fuzz_socket_framing.py` (and its cases in `tests/test_fuzz_targets.py`) | Fuzz the 0.23.x socket framing and token gate | Removed; the other three targets' tests stay |
| `docs/TESTING.md` | Describes HTTP scripts and the deprecated socket | Socket wording reduced to the removal notes |
| `--mode socket` | Works with stderr `DeprecationWarning` | Removed; rejected naming the HTTP endpoint |
| `--mode mock` | Opt-in stdio development fixture | Stays opt-in |
| `--install-addon`, `--init-token`, `--help` | Work | Stay |

## Guard

`tests/test_deprecation.py` guards the removal: the removed files are absent, the CLI
rejects `--mode socket` and a bare invocation with the HTTP endpoint named, and no
tracked source or doc outside this page, `CHANGELOG.md` and the guard module itself
advertises the removed transport (the CLI's own rejection line in `server.py` is the
one allowed mention). `tests/test_server_protocol.py` pins the surviving CLI surface.
