"""The split reporting modules: isolated I/O, one facade, and a surface lock."""

from __future__ import annotations

import ast
import threading
import time
from pathlib import Path

from autodesk_fusion_mcp import _canonical, reporting

REPO_ROOT = Path(__file__).resolve().parents[1]
REPORTING_MODULES = (
    "reporting",
    "reporting_journal",
    "reporting_scrub",
    "reporting_draft",
    "reporting_filing",
    "reporting_surface",
)


def test_only_the_filing_module_imports_network_io():
    """Network I/O lives in ``reporting_filing`` alone; the rest is pure or local."""
    # ``socket`` is allowed only in the scrubber, for ``gethostname()``; every other
    # network/socket client must remain confined to the filing module.
    network_roots = {
        "aiohttp",
        "asyncio",
        "ftplib",
        "http",
        "httpx",
        "imaplib",
        "poplib",
        "requests",
        "smtplib",
        "socket",
        "ssl",
        "subprocess",
        "telnetlib",
        "urllib3",
    }
    owners: dict[str, set[str]] = {}
    for stem in REPORTING_MODULES:
        path = REPO_ROOT / "addon" / "server" / f"{stem}.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif (
                isinstance(node, ast.ImportFrom)
                and node.level == 0
                and node.module is not None
            ):
                if node.module == "urllib":
                    imported.update(f"urllib.{alias.name}" for alias in node.names)
                else:
                    imported.add(node.module)
        hazards = {
            name
            for name in imported
            if name.split(".")[0] in network_roots
            or (name.split(".")[0] == "urllib" and name != "urllib.parse")
        }
        if hazards:
            owners[stem] = hazards

    assert owners.get("reporting_scrub") == {"socket"}
    assert set(owners) - {"reporting_scrub"} == {"reporting_filing"}
    assert {"subprocess", "urllib.request"} <= owners["reporting_filing"]


def test_the_surface_lock_serializes_confirmed_calls_from_direct_callers(
    monkeypatch,
):
    """The pending/filed state is guarded here, not only by the HTTP server lock."""
    reporting.reset_session()
    try:
        surface = _canonical.load("reporting_surface")
        reporting.record(
            "fillet",
            {"radius": 0.2},
            error_kind="GEOMETRY_UNSUPPORTED",
            error_message="no acceptable edge",
        )
        first = reporting.handle({}, mode="mock", repo="shinji/repo")
        second = reporting.handle({}, mode="mock", repo="shinji/repo")
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def slow_file_issue(repo, *, title, body, url, run=None, post=None):
            calls.append(title)
            entered.set()
            assert release.wait(timeout=5)
            return {
                "ok": True,
                "filed": True,
                "url": "https://github.com/shinji/repo/issues/9",
                "issue_number": 9,
                "via": "gh",
            }

        monkeypatch.setattr(surface, "file_issue", slow_file_issue)
        results: dict[str, dict] = {}
        errors: list[BaseException] = []

        def confirm(draft: dict, started: threading.Event | None = None) -> None:
            if started is not None:
                started.set()
            try:
                results[draft["draft_id"]] = reporting.handle(
                    {"confirmed": True, "draft_id": draft["draft_id"]},
                    mode="http",
                    repo="shinji/repo",
                )
            except BaseException as exc:
                errors.append(exc)

        first_thread = threading.Thread(target=confirm, args=(first,))
        second_thread: threading.Thread | None = None
        second_started = threading.Event()
        try:
            first_thread.start()
            assert entered.wait(timeout=2)
            second_thread = threading.Thread(
                target=confirm, args=(second, second_started)
            )
            second_thread.start()
            assert second_started.wait(timeout=2)
            time.sleep(0.05)
            assert len(calls) == 1, (
                "a second confirmation entered while the lock was held"
            )
            assert second_thread.is_alive(), "the second confirmation did not wait"
        finally:
            release.set()
            first_thread.join(timeout=2)
            if second_thread is not None:
                second_thread.join(timeout=2)

        assert errors == []
        assert len(calls) == 1
        assert results[first["draft_id"]]["filed"] is True
        assert results[second["draft_id"]]["filed"] is False
        assert results[second["draft_id"]]["already_filed"].endswith("/issues/9")
    finally:
        reporting.reset_session()
