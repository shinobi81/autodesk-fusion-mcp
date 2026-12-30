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
    network = {"subprocess", "urllib.request"}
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
                imported.add(node.module)
        hit = imported & network
        if hit:
            owners[stem] = hit

    assert owners == {"reporting_filing": network}


def test_the_facade_exports_the_split_canonical_objects():
    assert reporting.record is _canonical.load("reporting_journal").record
    assert reporting.scrub is _canonical.load("reporting_scrub").scrub
    assert reporting.build_draft is _canonical.load("reporting_draft").build_draft
    assert reporting.file_issue is _canonical.load("reporting_filing").file_issue
    assert reporting.handle is _canonical.load("reporting_surface").handle


def test_the_surface_lock_serializes_confirmed_calls_from_direct_callers(
    monkeypatch,
):
    """The pending/filed state is guarded here, not only by the HTTP server lock."""
    reporting.reset_session()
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
    results: list[dict] = []

    def confirm(draft: dict) -> None:
        results.append(
            reporting.handle(
                {"confirmed": True, "draft_id": draft["draft_id"]},
                mode="http",
                repo="shinji/repo",
            )
        )

    first_thread = threading.Thread(target=confirm, args=(first,))
    second_thread = threading.Thread(target=confirm, args=(second,))
    first_thread.start()
    try:
        assert entered.wait(timeout=2)
        second_thread.start()
        time.sleep(0.05)
        assert len(calls) == 1, "a second confirmation entered while the lock was held"
        assert second_thread.is_alive(), "the second confirmation did not wait"
    finally:
        release.set()
        first_thread.join(timeout=2)
        second_thread.join(timeout=2)

    assert len(calls) == 1
    assert [result["filed"] for result in results] == [True, False]
    assert results[1]["already_filed"].endswith("/issues/9")
    reporting.reset_session()
