"""The split reporting modules: isolated I/O, one facade, and a surface lock."""

from __future__ import annotations

import ast
import threading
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
PUBLIC_FACADE_NAMES = {
    "DEFAULT_REPO",
    "FILE_TIMEOUT",
    "FILED_LIMIT",
    "JOURNAL_LIMIT",
    "PENDING_LIMIT",
    "PREFILLED_FIELDS",
    "PostResult",
    "REDACTION_LABELS",
    "REPO_ENV",
    "RunResult",
    "STEP_PARAM_LIMIT",
    "STEPS_LIMIT",
    "TEMPLATE_FIELDS",
    "build_draft",
    "file_issue",
    "handle",
    "journal",
    "package_version",
    "record",
    "reset_journal",
    "reset_session",
    "scrub",
    "template_url",
}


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


def test_the_facade_exports_only_the_public_reporting_api():
    names = set(vars(reporting))
    assert names >= PUBLIC_FACADE_NAMES
    for absent in (
        "_journal",
        "_journal_lock",
        "_pending",
        "_filed",
        "_state_lock",
        "MANIFEST_PATH",
        "shutil",
        "subprocess",
        "urllib",
        "getpass",
    ):
        assert absent not in names, f"reporting facade still leaks {absent}"


class _CountingLock:
    """Real lock wrapped to signal when a second caller reaches it."""

    def __init__(self, inner):
        self._inner = inner
        self._guard = threading.Lock()
        self._count = 0
        self.second_enter = threading.Event()

    def __enter__(self):
        with self._guard:
            self._count += 1
            if self._count == 2:
                self.second_enter.set()
        return self._inner.__enter__()

    def __exit__(self, *exception) -> None:
        self._inner.__exit__(*exception)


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
        lock_proxy = _CountingLock(surface._state_lock)
        monkeypatch.setattr(surface, "_state_lock", lock_proxy)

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

        def confirm(draft: dict) -> None:
            try:
                results[draft["draft_id"]] = reporting.handle(
                    {"confirmed": True, "draft_id": draft["draft_id"]},
                    mode="http",
                    repo="shinji/repo",
                )
            except BaseException as exc:
                errors.append(exc)

        first_thread = threading.Thread(target=confirm, args=(first,))
        second_thread = threading.Thread(target=confirm, args=(second,))
        try:
            first_thread.start()
            assert entered.wait(timeout=2)
            second_thread.start()
            assert lock_proxy.second_enter.wait(timeout=2), (
                "the second confirmation never reached the surface lock"
            )
            assert len(calls) == 1, (
                "a second confirmation entered while the lock was held"
            )
            assert second_thread.is_alive(), "the second confirmation did not wait"
        finally:
            release.set()
            first_thread.join(timeout=2)
            second_thread.join(timeout=2)

        assert errors == []
        assert len(calls) == 1
        assert results[first["draft_id"]]["filed"] is True
        assert results[second["draft_id"]]["filed"] is False
        assert results[second["draft_id"]]["already_filed"].endswith("/issues/9")
    finally:
        reporting.reset_session()
