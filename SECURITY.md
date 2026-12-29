# Security policy

## Supported versions

| Version | Supported |
| ------- | --------- |
| 0.23.x  | Yes       |
| < 0.23  | No        |

This project is pre-1.0: fixes land on `main` and are released as tags. Releases from
0.16.0 publish to PyPI as `autodesk-fusion-mcp`; the 0.1.0 that was published under the
old package name belongs to the upstream project, pins `mcp>=1.0` with no upper bound
and breaks under mcp 2.x — install `autodesk-fusion-mcp` (a tag for reproducibility).

## Reporting a vulnerability

**Do not open a public issue.** Use GitHub's private reporting:
<https://github.com/shinobi81/autodesk-fusion-mcp/security/advisories/new>

Please include: affected version/tag, the Fusion build, the tool name, and the tool
result (this server returns failures as data — `ok`, `error_kind`, `error_message`,
`traceback` are useful verbatim).

You can expect an acknowledgement within a few days. As a single-maintainer project
there is no bounty programme and no formal SLA, but fixes for anything that can damage a
user's design or machine are prioritised.

## Design notes that are not vulnerabilities

- **Loopback is trusted by design; any other bind requires the shared token.** On
  `127.0.0.1` any local process can call any tool, including `execute_code`, which runs
  arbitrary Python inside Fusion — a deliberate local-trust model, documented in
  `AGENTS.md`. The default transport is the add-in's embedded Streamable HTTP endpoint
  on `127.0.0.1:9877/mcp`; the legacy TCP socket on `127.0.0.1:9876` and `--mode
  socket` are deprecated through 0.23.x and removed in 0.24.0. A bind other than
  loopback (`FUSION_MCP_HOST=0.0.0.0`, `FUSION_MCP_HTTP_HOST=0.0.0.0` or a LAN address)
  needs a token created by `autodesk-fusion-mcp --init-token`: the TCP socket refuses
  to start without one, and the HTTP listener disables itself without one. With one,
  every TCP connection must present the handshake and every HTTP request must present
  `Authorization: Bearer <token>` before a command is dispatched. It is one shared
  secret: no TLS, no per-client identity, no rate limiting. A listener found reachable
  from another machine *without* a token is the vulnerability — report that deployment,
  not the design.
- **`export_*` and `import_mesh` accept arbitrary paths**, so a caller can write
  outside the project directory. Same reasoning: the caller is already trusted to run
  code.
- **`execute_code` is marked destructive** for exactly this reason; permission
  prompts for MCP tools are the client's control, not the server's.

## Scope

In scope: the MCP server (`src/`), the add-in (`addon/`), the packaging and install
path, and anything that could corrupt a Fusion design or execute unintended code.

Out of scope: vulnerabilities in Autodesk Fusion itself (report those to Autodesk),
in third-party dependencies (report upstream, and here if this project needs to work
around it), and the local-trust model described above.
