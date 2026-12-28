# Devcontainer setup

Run an MCP client inside a Docker devcontainer (e.g. VS Code's Dev Containers extension)
while Fusion and its add-in run on the Windows host.

## The problem

The add-in's embedded Streamable HTTP endpoint listens on `127.0.0.1:9877` on the
**Windows host**. From inside a Docker container, `127.0.0.1` is the container's own
loopback — not the host where Fusion is running. Three things stand in the way:

1. The container's `localhost` does not reach the host
2. The Fusion add-in binds to `127.0.0.1` on Windows, so traffic arriving on another
   interface is dropped
3. Windows Firewall blocks inbound traffic from the Docker subnet by default

## The fix

```text
Devcontainer
  MCP client
    └── configured with URL http://host.docker.internal:9877/mcp
                                                                     │ to
                                                              host.docker.internal:9877
                                                                     │
Windows host (netsh portproxy)                                       │
  Docker bridge IP:9877 ──forwards──► 127.0.0.1:9877 ◄──────────────┘
                                            │
                                     Fusion MCP add-in
                                     (Streamable HTTP endpoint)
```

`fusion-mcp-bridge.ps1` (Windows-side, run once as Administrator) adds `netsh
portproxy` rules forwarding the Docker bridge adapter IPs to `127.0.0.1:9877`, plus a
Windows Firewall inbound rule scoped to the Docker subnet only. Both rules persist
across reboots. There is no relay process or wrapper script in the devcontainer for
the default HTTP setup.

### Legacy TCP setup (0.23.x only)

A client still using the deprecated 0.22.x stdio sidecar can point at
`devcontainer/fusion-mcp-wrapper.sh` and run the bridge script with `-Port 9876`.
The wrapper starts a TCP relay for `localhost:9876` and execs
`uvx autodesk-fusion-mcp --mode socket`; it warns on stderr because the TCP socket,
`--mode socket` and the wrapper are removed in 0.24.0. Migrate to the HTTP URL above
before then ([../docs/DEPRECATIONS.md](../docs/DEPRECATIONS.md)).  Remove old TCP
portproxy/firewall rules with `.\devcontainer\fusion-mcp-bridge.ps1 -Port 9876 -Remove`
(the default `-Remove` now targets 9877).

## Setup

### 1. Install the Fusion add-in (Windows)

Follow the main README — install the add-in from Community Store or
`autodesk-fusion-mcp --install-addon` and start it via
Shift+S → Add-Ins → AutodeskFusionMCP → Run. Confirm in TEXT COMMANDS:

```text
[MCP] Streamable HTTP MCP endpoint on http://127.0.0.1:9877/mcp
```

### 2. Run the Windows bridge script (once, as Administrator)

```powershell
.\devcontainer\fusion-mcp-bridge.ps1
```

The script:

1. Discovers Docker bridge adapter IPs (those in the 172.16–31.x range — avoids LAN/VPN
   adapters)
2. Adds a `netsh portproxy` rule per adapter forwarding to `127.0.0.1:9877`
3. Adds a Windows Firewall inbound rule scoped to those subnets

Idempotent. Re-run after Docker network changes. To remove:

```powershell
.\devcontainer\fusion-mcp-bridge.ps1 -Remove
```

### 3. Verify connectivity from the devcontainer

A raw HTTP request against the endpoint's legacy `ping` method proves the path:

```bash
python3 -c "
import json, urllib.request
req = urllib.request.Request(
    'http://host.docker.internal:9877/mcp',
    data=json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'ping',
                     'params': {}}).encode(),
    headers={'Content-Type': 'application/json',
             'Accept': 'application/json, text/event-stream',
             'MCP-Protocol-Version': '2025-11-25'})
print(urllib.request.urlopen(req, timeout=3).read().decode())
"
```

If you get `Connection refused`: the Fusion add-in isn't running, or its HTTP endpoint
is disabled. If you get `Connection timed out`: the portproxy or firewall rule is
missing — re-run the bridge script.

### 4. Configure your MCP client

Point the client at the HTTP URL `http://host.docker.internal:9877/mcp` — no stdio
command, `uvx`, Python or wrapper script in the container is needed.

**Claude Code (`.claude/settings.json`):**

```json
{
  "mcpServers": {
    "fusion": {
      "type": "http",
      "url": "http://host.docker.internal:9877/mcp"
    }
  }
}
```

**VS Code MCP (`.vscode/mcp.json`):**

```json
{
  "servers": {
    "fusion": {
      "type": "http",
      "url": "http://host.docker.internal:9877/mcp"
    }
  }
}
```

**Cursor (`~/.cursor/mcp.json`):**

```json
{
  "mcpServers": {
    "fusion": {
      "url": "http://host.docker.internal:9877/mcp"
    }
  }
}
```

If a shared token is configured on the add-in (required for any non-loopback bind,
and required on loopback when the token exists), the client must also send
`Authorization: Bearer <token>` on every request.

### 5. Test

Ask your MCP client to call the `ping` tool. If it answers `pong` true (`**ping** OK`
with `pong: True` in the text result), you're connected end-to-end.

## Prerequisites

- **Docker Desktop** on Windows (populates `host.docker.internal`)
- The Fusion add-in installed and running on Windows, with its Streamable HTTP endpoint
  on `127.0.0.1:9877`
- No `uv`, Python or wrapper script is needed in the container for the HTTP setup; the
  legacy TCP wrapper (0.23.x only) still needs `uv` and Python 3.14+.

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| HTTP test: connection refused | Fusion add-in not running, or its HTTP listener disabled | Shift+S → Add-Ins → AutodeskFusionMCP → Run; check the log |
| HTTP test: connection timed out | Bridge script not run, or firewall blocking | Re-run `fusion-mcp-bridge.ps1` as Administrator |
| HTTP `401` | Token configured; client did not send it | Configure `Authorization: Bearer <token>` or remove the token file and restart the add-in |
| Client shows no tools | Client URL not `http://host.docker.internal:9877/mcp` | Fix the client URL |
| Bridge script: no Docker adapters found | Docker Desktop not running, or unusual network setup | Check `Get-NetIPAddress` shows a 172.16–31.x adapter |
| `DeprecationWarning: devcontainer TCP wrapper` | Old stdio wrapper configured | Move the client to the HTTP URL; wrapper removed in 0.24.0 |

## Why not bind the add-in to 0.0.0.0?

That would expose the Fusion API on every interface — including LAN and VPN adapters.
The bridge approach scopes exposure to the Docker bridge subnet only, with a firewall
rule that drops everything else.
