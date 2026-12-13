"""Fuzz target: a malformed complete line must cost the connection, not dispatch.

Browsers can reach the loopback port, so the newline framing loop is a trust
boundary: an HTTP request line is never valid JSON, and skipping bad lines let
the body of a cross-protocol ``POST`` be dispatched as a command (#11). The
contract the handler owes is one ``Invalid JSON`` reply that ends the stream --
whatever follows the bad line is never dispatched. Bytes that do not form a
complete line are merely incomplete: ``b""``, a truncated blob and blank lines
must stay silent.

Every input has to survive, so the frames are counted the way the handler
reads them rather than the way the wire looks: it strips a line before parsing
it, and it parses bytes, which can fail on UTF-8 before JSON is ever tried.
"""

import json
import socket
import threading
from contextlib import suppress

from addon.server.socket_server import AutodeskFusionMCPServer

from ._bridge import RecordingBridge

INVALID_JSON_REPLY = {"status": "error", "message": "Invalid JSON"}
# Bounds a handler that never closes, and a reply stream that never ends.
TIMEOUT_S = 2.0


def _verdict(line: bytes) -> tuple[str, object]:
    """What ``_handle_client`` does with one stripped, non-blank line, and the frame.

    ``"dispatch"`` is a well-formed frame, returned parsed so nothing parses the
    same bytes twice. ``"invalid"`` is a syntax error, which is answered with one
    ``Invalid JSON`` reply and the connection. ``"not_text"`` is a line the parser
    refuses *without* a syntax error, so the handler closes without replying:
    ``json.loads`` raises ``UnicodeDecodeError`` for bytes it cannot decode, and
    ``RecursionError`` once nesting is deeper than it will descend, and neither is
    a ``JSONDecodeError``. Both belong here because this arm asserts nothing about
    replies -- it holds under the handler as it stands and under the deferred
    answer-the-undecodable fix, and #11 is about what gets *dispatched*.
    """
    try:
        return "dispatch", json.loads(line)
    except json.JSONDecodeError:
        return "invalid", None
    except ValueError:
        return "not_text", None
    except RecursionError:
        return "not_text", None


def _frames(data: bytes) -> tuple[list[object], str | None]:
    """The frames the handler owes a dispatch, and how the first bad one fails.

    Only complete lines count, and counting stops at the first one the handler
    refuses -- that is where it returns, so every later line is mute. The
    residual buffer counts when it parses on its own, because the handler's
    no-newline fallback dispatches such a blob: ``b"123"`` and
    ``b'{"type": "ping"}'`` are tolerable input that really does reach the
    bridge, and a count that left them out would report them as a crash.
    """
    expected: list[object] = []
    bad = None
    for line in data.split(b"\n")[:-1]:  # complete lines only
        stripped = line.strip()  # the handler strips before it parses
        if not stripped:
            continue
        verdict, frame = _verdict(stripped)
        if verdict != "dispatch":
            bad = verdict
            break
        expected.append(frame)
    else:
        tail = data.rsplit(b"\n", 1)[-1].strip()
        if tail:
            verdict, frame = _verdict(tail)
            if verdict == "dispatch":
                expected.append(frame)
    return expected, bad


#: The token the guarded pass arms.  Any value would do; this one is the documented
#: shape, and a payload whose *first* frame is that handshake is exempted from the
#: assertion below because there the handshake really is the command.
_TOKEN = "a" * 64


def _starts_with_handshake(expected: list[object]) -> bool:
    """Whether the first frame dispatched is the handshake the gate would accept.

    The gate's answer, not a stricter one: ``_authenticate`` takes any object whose
    ``type`` is ``auth`` with a matching token, extra keys and all, so a model demanding
    exactly those two keys would report a rejection the add-in does not make.
    """
    first = expected[0] if expected else None
    return (
        isinstance(first, dict)
        and first.get("type") == "auth"
        and first.get("token") == _TOKEN
    )


def _exchange(data: bytes, *, token: str | None = None):
    """Push *data* through one ``_handle_client`` and collect its bridge and replies."""
    bridge = RecordingBridge()
    server = AutodeskFusionMCPServer(bridge, token=token)
    # _handle_client loops on this flag, but the peer closing its write side is
    # what actually ends the loop; nothing runs at all while it is False.
    server._running = True

    ours, addin = socket.socketpair()
    thread = threading.Thread(target=server._handle_client, args=(addin,), daemon=True)
    thread.start()

    replies: list[dict] = []
    try:
        # Bounded before the send, not after it: a large payload can fill both
        # socket-pair buffers and block in sendall, and a timeout set afterwards
        # never governs the call that hung.
        ours.settimeout(TIMEOUT_S)
        with suppress(socket.timeout):
            ours.sendall(data)
        # End of input: the handler's recv returns b"" and it exits. Nothing
        # would close the connection otherwise, so the read below is bounded.
        # A peer that already closed has ended the stream too, which is all this
        # call was for, and the reply it sent is already in the buffer to be
        # read - so the error belongs with the peer's close rather than in a
        # traceback out of the target. macOS reports it as ENOTCONN where Windows
        # does not (measured); the Linux CI has never reported one.
        with suppress(OSError):
            ours.shutdown(socket.SHUT_WR)
        buffer = b""
        with suppress(socket.timeout):
            while True:
                chunk = ours.recv(65536)
                if not chunk:
                    break
                buffer += chunk
        replies = [json.loads(line) for line in buffer.split(b"\n") if line.strip()]
    finally:
        # Unconditional and before any assertion, so a payload that fails the
        # contract still closes both ends and joins the thread.
        ours.close()
        thread.join(TIMEOUT_S)
        if thread.is_alive():
            # Still blocked in recv: force the handler out through its own end.
            with suppress(OSError):
                addin.shutdown(socket.SHUT_RDWR)
            with suppress(OSError):
                addin.close()
            thread.join(TIMEOUT_S)
    return bridge, replies


def check(data: bytes) -> None:
    # Out of range for the job -- libFuzzer's default max_len is 4096 -- and the
    # cheap way to keep the "cannot hang, cannot leak" claim true: past this
    # size the sendall below could fill both socket-pair buffers and block, and
    # the handler's own 16 MB _MAX_BUFFER_BYTES break would stop it reading the
    # frames this model counts. Neither is what the target pins.
    if len(data) > 1 << 16:
        return

    expected, bad = _frames(data)
    bridge, replies = _exchange(data)
    # Nothing after a refused line was dispatched -- the handler returns on it --
    # and that list is the whole claim for "not_text" too. Its reply is
    # undecided: undecodable bytes are closed silently today because
    # UnicodeDecodeError escapes the handler's `except json.JSONDecodeError`,
    # and that gap is deferred, so asserting the *absence* of the error reply
    # would turn the target red the day it is fixed. Replies are pinned only
    # where the answer is settled.
    #
    # Compare what was dispatched, not merely how much: #11 was a command read
    # out of an HTTP body, which a count alone cannot see. Canonicalised
    # through json.dumps because a payload may carry NaN, which never equals
    # itself.
    dispatched = [json.dumps(command, sort_keys=True) for command in bridge.commands]
    owed = [json.dumps(frame, sort_keys=True) for frame in expected]
    assert dispatched == owed, (bridge.commands, expected)
    if bad == "invalid":
        errors = [reply for reply in replies if reply == INVALID_JSON_REPLY]
        assert errors == [INVALID_JSON_REPLY], replies
        # Last of the stream: the handler returned on the bad line, so nothing
        # from after it was dispatched.
        assert replies and replies[-1] == INVALID_JSON_REPLY
    elif bad is None:
        assert all(reply.get("status") == "success" for reply in replies), replies

    # The gate (#253) is the one branch that decides whether anything is dispatched at
    # all, so the same input is driven through a server that requires a token: nothing
    # may reach the bridge, and nothing may be answered with success, unless the
    # handshake is what the payload leads with.
    if not _starts_with_handshake(expected):
        guarded, guarded_replies = _exchange(data, token=_TOKEN)
        assert guarded.commands == [], guarded.commands
        assert not any(reply.get("status") == "success" for reply in guarded_replies), (
            guarded_replies
        )


def main(argv: list[str]) -> None:
    # atheris has no Windows wheel, so it is imported here and never at module
    # level: the target has to import on every platform for the tests.
    import atheris

    atheris.Setup(argv, check)
    atheris.Fuzz()


if __name__ == "__main__":
    import sys

    main(sys.argv)
