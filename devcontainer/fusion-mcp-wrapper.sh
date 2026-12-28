#!/bin/bash
# LEGACY TCP wrapper for running autodesk-fusion-mcp from inside a Docker
# devcontainer.  Deprecated in 0.23.0 and removed in 0.24.0 together with the TCP
# socket and --mode socket.
#
# The embedded Streamable HTTP endpoint needs no wrapper or relay process: point
# the client directly at http://host.docker.internal:9877/mcp (see
# devcontainer/README.md) after running fusion-mcp-bridge.ps1.
#
# This script remains for a 0.23.x installation still using --mode socket: the
# Python process connects to localhost:9876, so the wrapper starts a TCP relay
# forwarding localhost:9876 → host.docker.internal:9876 and execs the sidecar.
#
# Configure your MCP client's stdio command to point at this script. Example:
#   .vscode/mcp.json or .claude/settings.json:
#     "command": "/absolute/path/to/devcontainer/fusion-mcp-wrapper.sh"

set -e

echo "DeprecationWarning: the devcontainer TCP wrapper is deprecated in 0.23.0 and will be removed in 0.24.0. Point your MCP client at http://host.docker.internal:9877/mcp instead." >&2

# Start TCP relay: container localhost:9876 → host.docker.internal:9876
python3 - <<'EOF' &
import socket, threading

def pipe(src, dst):
    try:
        while chunk := src.recv(4096):
            dst.sendall(chunk)
    finally:
        src.close()
        dst.close()

srv = socket.socket()
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(('127.0.0.1', 9876))
srv.listen(5)
while True:
    client, _ = srv.accept()
    try:
        remote = socket.socket()
        remote.connect(('host.docker.internal', 9876))
        for a, b in [(client, remote), (remote, client)]:
            threading.Thread(target=pipe, args=(a, b), daemon=True).start()
    except Exception:
        client.close()
EOF

# Let the relay bind before the MCP server tries to connect
sleep 0.5

# Locate uvx — prefer PATH, fall back to uv's default install location
UVX="$(command -v uvx || true)"
if [ -z "$UVX" ] && [ -x "${HOME}/.local/bin/uvx" ]; then
    UVX="${HOME}/.local/bin/uvx"
fi
if [ -z "$UVX" ]; then
    echo "ERROR: uvx not found. Install uv first:" >&2
    echo "  curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
    exit 1
fi

exec "$UVX" autodesk-fusion-mcp --mode socket
