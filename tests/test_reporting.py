"""The journal, the scrubber and the draft: what is kept, and what leaves it."""

import hashlib

import pytest

from autodesk_fusion_mcp import _canonical, reporting
from autodesk_fusion_mcp import _reporting_filing as filing

canonical_filing = _canonical.load("reporting_filing")


@pytest.fixture(autouse=True)
def _clean_session():
    """Every test starts from an empty journal, no draft waiting and no filing."""
    reporting.reset_session()
    yield
    reporting.reset_session()


class TestJournal:
    def test_a_success_keeps_the_name_and_the_arguments_only(self):
        """A call's own answer can be a whole design tree, so it is never stored."""
        reporting.record(
            "get_scene_info",
            {"limit": 5},
            result={"ok": True, "bodies": ["Bracket", "Lid"], "image_base64": "AAAA"},
        )

        entry = reporting.journal()[-1]
        assert entry["tool"] == "get_scene_info"
        assert entry["params"] == {"limit": 5}
        assert entry["ok"] is True
        assert "bodies" not in entry
        assert "image_base64" not in repr(entry)

    def test_a_failure_keeps_the_envelope(self):
        reporting.record(
            "fillet",
            {"radius": 0.2},
            error_kind="GEOMETRY_UNSUPPORTED",
            error_message="no acceptable edge",
            hints=["pick another edge"],
            traceback_text="Traceback (most recent call last):\n  File y",
        )

        entry = reporting.journal()[-1]
        assert entry["ok"] is False
        assert entry["error_kind"] == "GEOMETRY_UNSUPPORTED"
        assert entry["error_message"] == "no acceptable edge"
        assert entry["hints"] == ["pick another edge"]
        assert entry["traceback"].startswith("Traceback")

    def test_a_health_result_keeps_the_fusion_build(self):
        """The body names the build, and `health` is the only answer carrying it."""
        reporting.record("health", {}, result={"ok": True, "app_version": "2706.1.17"})

        assert reporting.journal()[-1]["app_version"] == "2706.1.17"

    def test_an_ok_false_result_is_a_failure(self):
        reporting.record(
            "extrude", {}, result={"ok": False, "error_kind": "PROFILE_NOT_CLOSED"}
        )

        assert reporting.journal()[-1]["ok"] is False
        assert reporting.journal()[-1]["error_kind"] == "PROFILE_NOT_CLOSED"

    def test_the_window_keeps_the_newest_twenty(self):
        for index in range(25):
            reporting.record(
                "ping" if index % 2 else "health", {"i": index}, result={"ok": True}
            )

        entries = reporting.journal()
        assert len(entries) == reporting.JOURNAL_LIMIT == 20
        assert entries[0]["params"] == {"i": 5}
        assert entries[-1]["params"] == {"i": 24}

    def test_journal_returns_a_copy(self):
        reporting.record("ping", {}, result={"ok": True})
        reporting.journal().clear()

        assert len(reporting.journal()) == 1

    def test_a_non_iterable_hints_field_is_never_a_raise(self):
        """`record` runs on every routed call's hot path, outside any `try`."""
        # Deliberately the wrong type: no shipped path sends this, and the guard exists
        # for the one that eventually does. The ignore is the claim being tested.
        reporting.record("ping", {}, result={"ok": True}, hints=7)  # type: ignore[arg-type]

        assert reporting.journal()[-1]["hints"] == [], "a success still records"

        reporting.record("fillet", {}, result={"ok": False, "hints": 7})

        assert reporting.journal()[-1]["tool"] == "ping", (
            "an envelope the journal cannot read is dropped, not raised"
        )


class TestScrub:
    HOME = "C:\\Users\\bob"

    def test_the_home_directory_becomes_a_tilde(self):
        text, counts = reporting.scrub(
            r"Traceback: File C:\Users\bob\AppData\Roaming\Autodesk\addin.py",
            home=self.HOME,
        )

        assert text == r"Traceback: File ~\AppData\Roaming\Autodesk\addin.py"
        assert counts == {"home": 1}

    def test_an_absolute_path_outside_home_keeps_its_file_name(self):
        text, counts = reporting.scrub(
            r"opened D:\git\autodesk-fusion-mcp\src\thing.py", home=self.HOME
        )

        assert text == "opened thing.py"
        assert counts == {"path": 1}

    def test_a_design_file_path_becomes_a_placeholder(self):
        text, counts = reporting.scrub(
            r"saved C:\Users\bob\Desktop\Bracket v3.f3d", home=self.HOME
        )

        assert text == "saved <path>"
        assert counts == {"home": 1, "design": 1}

    def test_a_posix_absolute_path_is_reduced(self):
        text, counts = reporting.scrub(
            "from /opt/homebrew/lib/python3.14/x.py", home=self.HOME
        )

        assert text == "from x.py"
        assert counts == {"path": 1}

    def test_the_machine_and_the_user_name_are_placeholders(self):
        text, counts = reporting.scrub(
            "bobsdesktop ran it as bob", user="bob", host="bobsdesktop"
        )

        assert text == "<host> ran it as <user>"
        assert counts == {"host": 1, "user": 1}

    def test_clean_text_is_returned_unchanged_with_no_counts(self):
        text, counts = reporting.scrub(
            "draw_rectangle(width=5, height=3)", home=self.HOME
        )

        assert text == "draw_rectangle(width=5, height=3)"
        assert counts == {}

    def test_a_design_name_with_an_apostrophe_does_not_survive(self):
        """`Bob's Bracket.f3d` is an ordinary Fusion name, apostrophe and all."""
        text, counts = reporting.scrub(
            r"saved C:\Users\bob\Desktop\Bob's Bracket.f3d",
            home=self.HOME,
            user="bob",
            host="bobsdesktop",
        )

        assert text == "saved <path>"
        assert "Bob" not in text
        assert counts == {"home": 1, "design": 1}

    def test_a_design_on_a_network_share_does_not_survive(self):
        """A UNC root has no drive letter and no tilde, and names the server."""
        text, counts = reporting.scrub(
            r"saved \\fileserver\share\Bracket v3.f3d",
            home=self.HOME,
            user="bob",
            host="bobsdesktop",
        )

        assert text == "saved <path>"
        assert "fileserver" not in text
        assert counts == {"design": 1}

    def test_a_url_that_ends_in_a_design_extension_is_left_alone(self):
        """An issue body may quote a URL; it is not a path and must not be cut."""
        url = "see https://x.test/designs/a.f3d"
        text, counts = reporting.scrub(
            url, home=self.HOME, user="bob", host="bobsdesktop"
        )

        assert text == url
        assert counts == {}

    def test_a_drive_path_after_a_scheme_colon_still_becomes_a_placeholder(self):
        """A colon before a drive root is a scheme's, not the root's (RFC 8089)."""
        cases = (
            ("saved file:C:/proj/Bracket v3.f3d", "saved <path>"),
            (r"saved file:C:\proj\Bracket v3.f3d", "saved <path>"),
            (
                "import_mesh file_path:C:/proj/Bracket v3.f3d",
                "import_mesh file_path:<path>",
            ),
        )
        for text, expected in cases:
            scrubbed, counts = reporting.scrub(
                text, home=self.HOME, user="bob", host="bobsdesktop"
            )

            assert scrubbed == expected
            assert "Bracket" not in scrubbed
            assert counts == {"design": 1}

    def test_a_posix_design_behind_a_file_scheme_becomes_a_placeholder(self):
        """`file://` names a volume and a project, so it is a design path too."""
        text, counts = reporting.scrub(
            "opened file:///Volumes/Work/Bracket v3.f3d",
            home="/Users/bob",
            user="bob",
            host="bobsdesktop",
        )

        assert text == "opened <path>"
        assert "Volumes" not in text
        assert counts == {"design": 1}

    def test_a_path_on_a_network_share_keeps_only_its_file_name(self):
        """A journalled import path names a server and a share, not just a file."""
        text, counts = reporting.scrub(
            r"import_mesh failed for \\fileserver\share\notes.txt",
            home=self.HOME,
            user="bob",
            host="bobsdesktop",
        )

        assert text == "import_mesh failed for notes.txt"
        assert "fileserver" not in text
        assert counts == {"path": 1}

    def test_a_path_in_a_directory_with_a_space_keeps_only_its_file_name(self):
        """A client's name is the directory above the file (`My Client`), not a file."""
        text, counts = reporting.scrub(
            r"opened D:\Projects\My Client\x.py",
            home=self.HOME,
            user="bob",
            host="bobsdesktop",
        )

        assert text == "opened x.py"
        assert "My Client" not in text
        assert counts == {"path": 1}

    def test_a_shared_path_whose_share_has_a_space_keeps_only_its_file_name(self):
        """The share name is network identity, and it can carry a space."""
        text, counts = reporting.scrub(
            r"import_mesh failed for \\fileserver\My Share\notes.txt",
            home=self.HOME,
            user="bob",
            host="bobsdesktop",
        )

        assert text == "import_mesh failed for notes.txt"
        assert "My Share" not in text
        assert counts == {"path": 1}

    def test_prose_and_a_url_after_a_path_on_one_line_survive(self):
        """The path ends at its own file name, not at the last slash on the line."""
        text, counts = reporting.scrub(
            r"opened D:\a\b.txt and/or see https://x.test/u/1", home=self.HOME
        )

        assert text == "opened b.txt and/or see https://x.test/u/1"
        assert counts == {"path": 1}

    def test_two_absolute_paths_on_one_line_each_keep_their_file_name(self):
        """One greedy match spanning both paths would keep only the second's name."""
        text, counts = reporting.scrub(
            r"read D:\a\x.txt then C:\b\y.txt", home=self.HOME
        )

        assert text == "read x.txt then y.txt"
        assert counts == {"path": 2}

    def test_a_message_with_a_slash_keeps_its_diagnostic_code(self):
        """Measured on 2706.1.17: this exact wording lost `ASM_BL_SETBACK_TOO_LARGE`."""
        message = (
            "3 : Fillet1 / Compute Failed // ASM_BL_SETBACK_TOO_LARGE -   "
            "The fillet/chamfer could not be created where edges meet at a corner."
        )

        text, counts = reporting.scrub(message, home=self.HOME)

        assert text == message
        assert "ASM_BL_SETBACK_TOO_LARGE" in text
        assert counts == {}

    def test_the_labels_cover_every_count_key(self):
        """A count the draft cannot label would vanish from the human's screen."""
        assert set(reporting.REDACTION_LABELS) == {
            "home",
            "host",
            "user",
            "path",
            "design",
        }
        assert reporting.REDACTION_LABELS["home"] == "home directory → ~"

    def test_a_user_or_host_name_that_matches_a_placeholder_does_not_corrupt_it(self):
        """Placeholders survive a user/host named after part of them."""
        text, counts = reporting.scrub(
            "saved C:/proj/Bracket v3.f3d and <user> <host> <path>",
            home=self.HOME,
            user="path",
            host="user",
        )

        assert text == "saved <path> and <user> <host> <path>"
        assert counts == {"design": 1}

        text, counts = reporting.scrub(
            "<path>", home=self.HOME, user="pat", host="machine"
        )

        assert text == "<path>"
        assert counts == {}


def _draft(entries, params=None, **kwargs):
    return reporting.build_draft(
        params or {}, entries=entries, version="0.11.1", repo="shinji/repo", **kwargs
    )


class TestDraft:
    def test_the_steps_are_the_calls_that_led_to_the_failure(self):
        entries = [
            {"tool": "new_document", "params": {"name": "Bracket"}, "ok": True},
            {"tool": "draw_rectangle", "params": {"width": 5, "height": 3}, "ok": True},
            {
                "tool": "fillet",
                "params": {"radius": 0.2},
                "ok": False,
                "error_kind": "GEOMETRY_UNSUPPORTED",
                "error_message": "no acceptable edge",
                "hints": ["pick another edge"],
                "traceback": "",
            },
        ]

        draft = _draft(entries)

        assert draft["title"] == "fillet: GEOMETRY_UNSUPPORTED — no acceptable edge"
        assert '1. new_document(name="Bracket")' in draft["body"]
        assert "3. fillet(radius=0.2)" in draft["body"]
        assert draft["body"].count("← failed here") == 1
        assert "### Envelope" in draft["body"]
        assert "GEOMETRY_UNSUPPORTED" in draft["body"]

    def test_the_agent_prose_goes_in_expected_and_actual(self):
        entries = [{"tool": "ping", "params": {}, "ok": True}]

        draft = _draft(
            entries,
            {"summary": "fillet refused", "expected": "a fillet", "actual": "an error"},
        )

        assert "**Summary:** fillet refused" in draft["body"]
        assert "**Expected:** a fillet" in draft["body"]
        assert "**Actual:** an error" in draft["body"]

    def test_a_blank_error_message_drops_the_title_clause(self):
        """A `fillet: REGEN_FAILED — ` with nothing after the dash reads as broken."""
        entries = [
            {
                "tool": "fillet",
                "params": {},
                "ok": False,
                "error_kind": "REGEN_FAILED",
                "error_message": "",
            }
        ]

        assert _draft(entries)["title"] == "fillet: REGEN_FAILED"

    def test_the_older_failure_can_be_the_one_reported(self):
        entries = [
            {
                "tool": "extrude",
                "params": {},
                "ok": False,
                "error_kind": "REGEN_FAILED",
                "error_message": "older",
            },
            {"tool": "sketch_ok", "params": {}, "ok": True},
            {
                "tool": "fillet",
                "params": {},
                "ok": False,
                "error_kind": "TIMEOUT",
                "error_message": "newer",
            },
        ]

        draft = _draft(entries, {"failure_index": 1})

        assert "REGEN_FAILED" in draft["body"]
        assert "TIMEOUT" not in draft["body"]

    def test_a_failure_index_past_the_end_falls_back_to_the_newest(self):
        entries = [
            {
                "tool": "fillet",
                "params": {},
                "ok": False,
                "error_kind": "TIMEOUT",
                "error_message": "newest",
            }
        ]

        assert "newest" in _draft(entries, {"failure_index": 9})["body"]

    def test_at_most_ten_steps_are_described(self):
        entries = [{"tool": "ping", "params": {"i": i}, "ok": True} for i in range(20)]

        steps = _draft(entries)["steps"]

        assert len(steps) == 10
        assert "i=19" in steps[-1]

    def test_a_huge_argument_is_clipped_not_dropped(self):
        huge = {"tool_json": "x" * 50_000}
        entries = [{"tool": "cam_create_operation", "params": huge, "ok": True}]

        step = _draft(entries)["steps"][0]

        assert len(step) <= reporting.STEP_PARAM_LIMIT + 60
        assert "truncated" in step

    def test_a_health_answer_supplies_the_fusion_build(self):
        """The build comes from a real `health` answer, the only one that carries it."""
        reporting.record("health", {}, result={"ok": True, "app_version": "2706.1.17"})
        reporting.record("fillet", {}, error_kind="TIMEOUT", error_message="no answer")

        assert "2706.1.17" in _draft(reporting.journal())["body"]

    def test_without_health_the_build_is_unknown_not_guessed(self):
        entries = [
            {
                "tool": "fillet",
                "params": {},
                "ok": False,
                "error_kind": "TIMEOUT",
                "error_message": "no answer",
            }
        ]

        assert "Fusion unknown" in _draft(entries)["body"]

    def test_an_empty_journal_still_drafts(self):
        draft = _draft([], {"summary": "the tool descriptions are wrong"})

        assert "(no tool calls recorded in this session)" in draft["body"]
        assert draft["steps"] == []
        assert draft["title"].startswith("the tool descriptions are wrong")

    def test_the_body_and_the_title_are_scrubbed_including_agent_prose(self):
        entries = [
            {
                "tool": "ping",
                "params": {"note": r"C:\Users\bob\Desktop\x.txt"},
                "ok": True,
            }
        ]

        draft = _draft(
            entries,
            {"summary": r"opened C:\Users\bob\secret\plan.txt then it broke ✗"},
            home=r"C:\Users\bob",
        )

        assert "bob" not in draft["body"]
        assert "bob" not in draft["title"]
        assert "✗" in draft["body"]
        assert draft["redactions"], "a scrub that happened must be listed"
        assert draft["redactions"][0] == "home directory → ~ (2)"
        assert "bob" not in draft["steps"][0], "the step leaves the draft too"

    def test_the_returned_steps_are_scrubbed_like_the_body(self):
        """The draft's own `steps` field is scrubbed, not only the body it came from."""
        entries = [
            {
                "tool": "ping",
                "params": {"note": "C:/Users/bob/Desktop/x.txt"},
                "ok": True,
            }
        ]

        assert _draft(entries, home="C:/Users/bob")["steps"] == [
            'ping(note="~/Desktop/x.txt")'
        ]

    def test_the_envelope_carries_the_hints_and_the_traceback(self):
        entries = [
            {
                "tool": "fillet",
                "params": {},
                "ok": False,
                "error_kind": "SELF_INTERSECTION",
                "error_message": "the fillet crosses itself",
                "hints": ["reduce the radius"],
                "traceback": (
                    "Traceback (most recent call last):\n"
                    '  File "x.py", line 1, in run\n'
                    "SELF_INTERSECTION"
                ),
            }
        ]

        body = _draft(entries)["body"]

        assert "hints:\n  - reduce the radius" in body
        assert "traceback:\nTraceback (most recent call last):" in body
        assert "SELF_INTERSECTION" in body.split("### Envelope")[1]

    def test_a_long_traceback_keeps_its_last_lines(self):
        """The frames nearest the failure are the ones a maintainer reads."""
        frames = "\n".join(f'  File "x.py", line {n}, in f{n}' for n in range(400))
        entries = [
            {
                "tool": "fillet",
                "params": {},
                "ok": False,
                "error_kind": "REGEN_FAILED",
                "error_message": "regen failed",
                "traceback": (
                    f"Traceback (most recent call last):\n{frames}\nRuntimeError: boom"
                ),
            }
        ]

        body = _draft(entries)["body"]

        assert "(earlier frames dropped)" in body
        assert "RuntimeError: boom" in body
        assert "Traceback (most recent call last):" not in body

    def test_no_image_data_survives_a_render(self):
        entries = [
            {
                "tool": "render_view",
                "params": {"image_base64": "AAAA" * 50},
                "ok": True,
            }
        ]

        draft = _draft(entries)

        assert "image_base64" not in draft["body"]
        assert "AAAA" not in draft["body"]
        assert draft["steps"] == ["render_view()"]

    def test_a_draft_with_no_failure_carries_no_fingerprint(self):
        """Two "the geometry came out wrong" reports are two problems, both filed."""
        entries = [{"tool": "ping", "params": {}, "ok": True}]

        assert _draft(entries)["fingerprint"] is None

    def test_a_recorded_failure_carries_the_raw_fingerprint(self):
        entries = [
            {
                "tool": "fillet",
                "params": {},
                "ok": False,
                "error_kind": "TIMEOUT",
                "error_message": "no answer",
            }
        ]

        assert (
            _draft(entries)["fingerprint"]
            == hashlib.sha256(b"fillet\x00TIMEOUT\x00no answer").hexdigest()[:16]
        )

    def test_the_would_run_line_names_the_repo_and_not_the_body(self):
        entries = [{"tool": "ping", "params": {}, "ok": True}]

        would_run = _draft(entries)["would_run"]

        assert "gh issue create --repo shinji/repo" in would_run
        assert "<the body above>" in would_run

    def test_every_draft_gets_a_distinct_id(self):
        entries = [{"tool": "ping", "params": {}, "ok": True}]

        assert _draft(entries)["draft_id"] != _draft(entries)["draft_id"]


class TestTemplateUrl:
    def test_the_link_prefills_every_form_field_but_the_log(self):
        url = reporting.template_url(
            "shinji/repo",
            title="fillet: TIMEOUT",
            steps=["1. ping()"],
            expected="geometry",
            actual="an error",
            fusion_build="2706.1.17",
            tool="fillet",
            version="0.11.1",
        )

        assert url.startswith(
            "https://github.com/shinji/repo/issues/new?template=bug_report.yml&"
        )
        for field in reporting.PREFILLED_FIELDS:
            assert f"{field.replace('-', '%2D')}=" in url or f"{field}=" in url

    def test_a_home_path_in_expected_does_not_reach_the_link(self):
        """A form URL reaches browser history and screenshots: it is not private."""
        import urllib.parse
        from pathlib import Path

        home = str(Path.home())

        url = reporting.template_url(
            "shinji/repo",
            title="fillet: TIMEOUT",
            steps=["ping()"],
            expected=f"{home}/notes.txt",
            actual="an error",
            fusion_build="2706.1.17",
            tool="fillet",
            version="0.11.1",
        )

        assert urllib.parse.quote(home) not in url
        assert "notes.txt" in url, "the file name is what makes it readable"

    def test_text_that_is_already_scrubbed_is_unchanged(self, monkeypatch):
        """`template_url` is handed scrubbed fields, so a second pass moves nothing."""
        import urllib.parse

        scrub_module = _canonical.load("reporting_scrub")
        monkeypatch.setattr(scrub_module.getpass, "getuser", lambda: "pat")
        monkeypatch.setattr(scrub_module.socket, "gethostname", lambda: "machine")

        url = reporting.template_url(
            "shinji/repo",
            title="fillet: TIMEOUT",
            steps=['ping(note="~/Desktop/x.txt")'],
            expected="<path>",
            actual="~/a.txt",
            fusion_build="2706.1.17",
            tool="fillet",
            version="0.11.1",
        )

        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)

        assert query["steps"] == ['ping(note="~/Desktop/x.txt")']
        assert query["expected"] == ["<path>"]
        assert query["actual"] == ["~/a.txt"]

    def test_the_constant_matches_the_shipped_form(self):
        """The wheel does not carry the YAML, so drift has to fail here instead."""
        import re
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        text = (root / ".github/ISSUE_TEMPLATE/bug_report.yml").read_text(
            encoding="utf-8"
        )
        ids = set(re.findall(r"^\s+id: ([\w-]+)$", text, re.MULTILINE))

        assert ids == set(reporting.TEMPLATE_FIELDS)
        assert set(reporting.PREFILLED_FIELDS) == ids - {"log"}

    def test_the_package_version_is_read_from_the_add_in_manifest(self):
        import json
        from pathlib import Path

        manifest = Path(__file__).resolve().parents[1] / (
            "addon/AutodeskFusionMCP.manifest"
        )
        assert (
            reporting.package_version()
            == json.loads(manifest.read_text(encoding="utf-8"))["version"]
        )

    def test_an_unreadable_manifest_is_unknown_not_a_crash(self, monkeypatch, tmp_path):
        """A source run still imports the module; the manifest may be missing."""
        canonical = _canonical.load("reporting_draft")
        monkeypatch.setattr(canonical, "MANIFEST_PATH", tmp_path / "missing.manifest")

        assert reporting.package_version() == "unknown"


def _completed(returncode=0, stdout="", stderr=""):
    import subprocess

    return subprocess.CompletedProcess(
        args=["gh"], returncode=returncode, stdout=stdout, stderr=stderr
    )


class TestFiling:
    TITLE = "fillet: TIMEOUT — no answer"
    BODY = "steps"
    LINK = "https://github.com/shinji/repo/issues/new?template=bug_report.yml"

    def test_gh_is_used_when_it_is_installed_and_authenticated(self, monkeypatch):
        monkeypatch.setattr(filing.shutil, "which", lambda _name: "/usr/bin/gh")
        calls = []

        def run(args):
            calls.append(args)
            if args[1:3] == ["auth", "status"]:
                return _completed(0)
            return _completed(0, stdout="https://github.com/shinji/repo/issues/7\n")

        result = reporting.file_issue(
            "shinji/repo", title=self.TITLE, body=self.BODY, url=self.LINK, run=run
        )

        assert result == {
            "ok": True,
            "filed": True,
            "url": "https://github.com/shinji/repo/issues/7",
            "issue_number": 7,
            "via": "gh",
        }
        assert calls[-1][:4] == [calls[-1][0], "issue", "create", "--repo"]
        assert "shinji/repo" in calls[-1]

    def test_gh_installed_but_not_authenticated_falls_through_to_the_token(
        self, monkeypatch
    ):
        monkeypatch.setattr(filing.shutil, "which", lambda _name: "/usr/bin/gh")
        monkeypatch.setenv("GH_TOKEN", "t0ken")
        posted = []

        def post(url, payload, token):
            posted.append((url, payload, token))
            return 201, {
                "html_url": "https://github.com/shinji/repo/issues/8",
                "number": 8,
            }

        result = reporting.file_issue(
            "shinji/repo",
            title=self.TITLE,
            body=self.BODY,
            url=self.LINK,
            run=lambda args: _completed(1),
            post=post,
        )

        assert result["via"] == "token"
        assert result["issue_number"] == 8
        assert posted[0][0] == "https://api.github.com/repos/shinji/repo/issues"
        assert posted[0][2] == "t0ken"

    def test_no_credentials_degrades_to_the_link(self, monkeypatch):
        monkeypatch.setattr(filing.shutil, "which", lambda _name: None)
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)

        result = reporting.file_issue(
            "shinji/repo", title=self.TITLE, body=self.BODY, url=self.LINK
        )

        assert result["ok"] is True
        assert result["filed"] is False
        assert result["via"] == "none"
        assert result["url"] == self.LINK
        assert "GH_TOKEN" in result["reason"]

    def test_a_failed_gh_create_does_not_retry_through_the_token(self, monkeypatch):
        monkeypatch.setattr(filing.shutil, "which", lambda _name: "/usr/bin/gh")
        monkeypatch.setenv("GH_TOKEN", "t0ken")
        posted = []

        def run(args):
            if args[1:3] == ["auth", "status"]:
                return _completed(0)
            return _completed(1, stderr="could not resolve host github.com")

        result = reporting.file_issue(
            "shinji/repo",
            title=self.TITLE,
            body=self.BODY,
            url=self.LINK,
            run=run,
            post=lambda *a: posted.append(a) or (201, {}),
        )

        assert result["filed"] is False
        assert result["via"] == "gh"
        assert "could not resolve host" in result["reason"]
        assert result["url"] == self.LINK
        assert posted == [], "a network error is not a reason to file twice"

    def test_a_422_from_the_api_still_leaves_a_usable_link(self, monkeypatch):
        """A body past GitHub's limit is real: the human must still get the form."""
        monkeypatch.setattr(filing.shutil, "which", lambda _name: None)
        monkeypatch.setenv("GITHUB_TOKEN", "t0ken")

        result = reporting.file_issue(
            "shinji/repo",
            title=self.TITLE,
            body=self.BODY,
            url=self.LINK,
            post=lambda *a: (422, {"message": "body is too long"}),
        )

        assert result["filed"] is False
        assert result["status"] == 422
        assert result["url"] == self.LINK
        assert "too long" in result["reason"]

    def test_a_missing_gh_binary_is_not_an_exception(self, monkeypatch):
        monkeypatch.setattr(filing.shutil, "which", lambda _name: "/usr/bin/gh")
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)

        def run(args):
            raise FileNotFoundError("gh")

        result = reporting.file_issue(
            "shinji/repo", title=self.TITLE, body=self.BODY, url=self.LINK, run=run
        )

        assert result["filed"] is False
        assert result["url"] == self.LINK

    def test_gh_installed_but_unauthenticated_with_no_token_says_that(
        self, monkeypatch
    ):
        """`gh` on PATH and `gh auth status` refused is not the same as no `gh`."""
        monkeypatch.setattr(filing.shutil, "which", lambda _name: "/usr/bin/gh")
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)

        result = reporting.file_issue(
            "shinji/repo",
            title=self.TITLE,
            body=self.BODY,
            url=self.LINK,
            run=lambda args: _completed(1),
        )

        assert result["filed"] is False
        assert result["via"] == "none"
        assert "not authenticated" in result["reason"]
        assert "no gh on PATH" not in result["reason"]

    def test_a_gh_that_cannot_decode_its_output_is_not_an_exception(self, monkeypatch):
        """`subprocess.run(text=True)` raises UnicodeDecodeError on a cp1252 console.

        Both `gh` seams catch it: an auth check that raises leaves the call
        unauthenticated, and a create that raises answers as a failed attempt.
        """
        monkeypatch.setattr(filing.shutil, "which", lambda _name: "/usr/bin/gh")
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)

        def undecodable(args):
            raise UnicodeDecodeError("cp1252", b"\x81", 0, 1, "no mapping")

        unauthenticated = reporting.file_issue(
            "shinji/repo",
            title=self.TITLE,
            body=self.BODY,
            url=self.LINK,
            run=undecodable,
        )

        assert unauthenticated["via"] == "none"
        assert "not authenticated" in unauthenticated["reason"]

        def run(args):
            return (
                _completed(0) if args[1:3] == ["auth", "status"] else undecodable(args)
            )

        created = reporting.file_issue(
            "shinji/repo",
            title=self.TITLE,
            body=self.BODY,
            url=self.LINK,
            run=run,
        )

        assert created["filed"] is False
        assert created["via"] == "gh"
        assert "could not run" in created["reason"]
        assert created["url"] == self.LINK

    def test_gh_stderr_is_scrubbed_before_it_reaches_the_reason(self, monkeypatch):
        """gh's own config path names the account, and the human reads the reason."""
        from pathlib import Path

        monkeypatch.setattr(filing.shutil, "which", lambda _name: "/usr/bin/gh")
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        home = str(Path.home())

        def run(args):
            if args[1:3] == ["auth", "status"]:
                return _completed(0)
            return _completed(1, stderr=f"could not read {home}/.config/gh/hosts.yml")

        result = reporting.file_issue(
            "shinji/repo", title=self.TITLE, body=self.BODY, url=self.LINK, run=run
        )

        assert f"{home}/.config" not in result["reason"]
        assert "~/.config/gh/hosts.yml" in result["reason"]

    def test_a_gh_that_cannot_create_is_not_an_exception(self, monkeypatch):
        """A binary that answered auth status can still refuse to start."""
        monkeypatch.setattr(filing.shutil, "which", lambda _name: "/usr/bin/gh")
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)

        def run(args):
            if args[1:3] == ["auth", "status"]:
                return _completed(0)
            raise FileNotFoundError("gh")

        result = reporting.file_issue(
            "shinji/repo", title=self.TITLE, body=self.BODY, url=self.LINK, run=run
        )

        assert result["filed"] is False
        assert result["via"] == "gh"
        assert "could not run" in result["reason"]
        assert result["url"] == self.LINK

    def test_an_unreachable_api_is_not_an_exception(self, monkeypatch):
        monkeypatch.setattr(filing.shutil, "which", lambda _name: None)
        monkeypatch.setenv("GH_TOKEN", "t0ken")

        def post(url, payload, token):
            raise OSError("connection refused")

        result = reporting.file_issue(
            "shinji/repo", title=self.TITLE, body=self.BODY, url=self.LINK, post=post
        )

        assert result["filed"] is False
        assert result["via"] == "token"
        assert "connection refused" in result["reason"]
        assert "status" not in result, "no HTTP answer means no status to report"
        assert result["url"] == self.LINK

    def test_a_timed_out_gh_is_a_failed_attempt_not_an_exception(self, monkeypatch):
        import subprocess

        def _timeout(*args, **kwargs):
            assert kwargs["timeout"] == reporting.FILE_TIMEOUT
            raise subprocess.TimeoutExpired(cmd="gh", timeout=reporting.FILE_TIMEOUT)

        monkeypatch.setattr(filing.subprocess, "run", _timeout)

        completed = canonical_filing._run(["gh", "issue", "create"])

        assert completed.returncode == -1
        assert f"timed out after {reporting.FILE_TIMEOUT:g} s" in completed.stderr

    def test_the_api_post_sends_a_bearer_token_and_the_two_fields(self, monkeypatch):
        import json

        requests = []

        class _Answer:
            status = 201

            def read(self):
                return b'{"html_url": "github.example/x", "number": 9}'

            def __enter__(self):
                return self

            def __exit__(self, *exception):
                return False

        def urlopen(request, timeout):
            requests.append((request, timeout))
            return _Answer()

        monkeypatch.setattr(filing.urllib.request, "urlopen", urlopen)

        status, answer = canonical_filing._post(
            "https://api.github.com/repos/shinji/repo/issues",
            {"title": "t", "body": "b"},
            "t0ken",
        )

        request, timeout = requests[0]
        assert status == 201
        assert answer["number"] == 9
        assert timeout == reporting.FILE_TIMEOUT
        assert request.get_header("Authorization") == "Bearer t0ken"
        assert request.method == "POST"
        assert json.loads(request.data) == {"title": "t", "body": "b"}

    def test_an_http_refusal_is_an_answer_with_its_status(self, monkeypatch):
        """A 422 must reach `file_issue` as data, or the human loses the link."""
        import email.message
        import io
        import urllib.error

        def urlopen(request, timeout):
            raise urllib.error.HTTPError(
                request.full_url,
                422,
                "Unprocessable Entity",
                email.message.Message(),
                io.BytesIO(b'{"message": "body is too long"}'),
            )

        monkeypatch.setattr(filing.urllib.request, "urlopen", urlopen)

        status, answer = canonical_filing._post("https://api.github.com/x", {}, "t0ken")

        assert status == 422
        assert answer["message"] == "body is too long"

    def test_the_repo_comes_from_the_environment_when_it_is_set(self, monkeypatch):
        monkeypatch.setenv(reporting.REPO_ENV, "someone/fork")

        assert canonical_filing._repo() == "someone/fork"

    def test_the_repo_defaults_to_this_one(self, monkeypatch):
        monkeypatch.delenv(reporting.REPO_ENV, raising=False)

        assert canonical_filing._repo() == reporting.DEFAULT_REPO


def _no_run(args):
    raise AssertionError("this path must not shell out")


def _no_post(*args):
    raise AssertionError("this path must not reach the network")


class TestHandle:
    """The two phases: a draft nobody has seen files nothing, its id files once."""

    def _fail_once(self):
        reporting.record("ping", {}, result={"ok": True})
        reporting.record(
            "fillet",
            {"radius": 0.2},
            error_kind="GEOMETRY_UNSUPPORTED",
            error_message="no acceptable edge",
        )

    def test_the_first_call_drafts_and_files_nothing(self):
        self._fail_once()

        result = reporting.handle(
            {}, mode="mock", repo="shinji/repo", run=_no_run, post=_no_post
        )

        assert result["ok"] is True
        assert result["draft"] is True
        assert result["draft_id"]
        assert "no acceptable edge" in result["body"]
        assert "filed" not in result

    def test_confirm_without_a_draft_id_is_refused(self):
        self._fail_once()

        result = reporting.handle({"confirmed": True}, mode="mock", repo="shinji/repo")

        assert result["ok"] is False
        assert result["error_kind"] == "INVALID_INPUT"
        assert "draft_id" in result["hints"][0]

    def test_confirm_with_an_unknown_draft_id_is_refused(self):
        result = reporting.handle(
            {"confirmed": True, "draft_id": "deadbeef"}, mode="mock", repo="shinji/repo"
        )

        assert result["ok"] is False
        assert result["error_kind"] == "INVALID_INPUT"

    def test_confirm_with_the_live_id_files_in_mock_mode_without_touching_the_network(
        self,
    ):
        self._fail_once()
        draft = reporting.handle(
            {}, mode="mock", repo="shinji/repo", run=_no_run, post=_no_post
        )

        result = reporting.handle(
            {"confirmed": True, "draft_id": draft["draft_id"]},
            mode="mock",
            repo="shinji/repo",
            run=_no_run,
            post=_no_post,
        )

        assert result["ok"] is True
        assert result["filed"] is True
        assert result["via"] == "mock"
        assert result["url"].startswith("https://github.com/shinji/repo/issues/")

    def test_a_consumed_draft_id_cannot_file_twice(self):
        self._fail_once()
        draft = reporting.handle(
            {}, mode="mock", repo="shinji/repo", run=_no_run, post=_no_post
        )
        params = {"confirmed": True, "draft_id": draft["draft_id"]}

        reporting.handle(
            params, mode="mock", repo="shinji/repo", run=_no_run, post=_no_post
        )
        second = reporting.handle(
            params, mode="mock", repo="shinji/repo", run=_no_run, post=_no_post
        )

        assert second["ok"] is False
        assert second["error_kind"] == "INVALID_INPUT"

    def test_the_same_failure_twice_in_a_session_is_reported_as_already_filed(self):
        self._fail_once()
        for _ in range(2):
            draft = reporting.handle(
                {}, mode="mock", repo="shinji/repo", run=_no_run, post=_no_post
            )
            reporting.handle(
                {"confirmed": True, "draft_id": draft["draft_id"]},
                mode="mock",
                repo="shinji/repo",
                run=_no_run,
                post=_no_post,
            )

        again = reporting.handle(
            {}, mode="mock", repo="shinji/repo", run=_no_run, post=_no_post
        )

        assert again["already_filed"].endswith("/issues/1")
        confirm = reporting.handle(
            {"confirmed": True, "draft_id": again["draft_id"]},
            mode="mock",
            repo="shinji/repo",
            run=_no_run,
            post=_no_post,
        )
        assert confirm["filed"] is False
        assert confirm["already_filed"] == again["already_filed"]

    def test_at_most_eight_drafts_are_pending(self):
        self._fail_once()
        ids = [
            reporting.handle(
                {}, mode="mock", repo="shinji/repo", run=_no_run, post=_no_post
            )["draft_id"]
            for _ in range(9)
        ]

        oldest = reporting.handle(
            {"confirmed": True, "draft_id": ids[0]}, mode="mock", repo="shinji/repo"
        )

        assert oldest["ok"] is False, "the ninth draft pushed the first out"

    def test_a_draft_with_no_failure_behind_it_files_every_time(self):
        """No fingerprint to deduplicate: two wrong-geometry reports are two issues."""
        reporting.record("ping", {}, result={"ok": True})

        first = reporting.handle(
            {"summary": "the fillet looks wrong"},
            mode="mock",
            repo="shinji/repo",
            run=_no_run,
            post=_no_post,
        )
        assert first["fingerprint"] is None
        reporting.handle(
            {"confirmed": True, "draft_id": first["draft_id"]},
            mode="mock",
            repo="shinji/repo",
            run=_no_run,
            post=_no_post,
        )

        second = reporting.handle(
            {"summary": "the fillet looks wrong again"},
            mode="mock",
            repo="shinji/repo",
            run=_no_run,
            post=_no_post,
        )
        confirm = reporting.handle(
            {"confirmed": True, "draft_id": second["draft_id"]},
            mode="mock",
            repo="shinji/repo",
            run=_no_run,
            post=_no_post,
        )

        assert second["already_filed"] is None
        assert confirm["filed"] is True

    def test_a_confirmed_draft_outside_mock_mode_degrades_to_the_form_link(
        self, monkeypatch
    ):
        """With no credential the human still gets the prefilled form, and its link."""
        monkeypatch.setattr(filing.shutil, "which", lambda _name: None)
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        self._fail_once()
        draft = reporting.handle(
            {"expected": "a fillet"},
            mode="mock",
            repo="shinji/repo",
            run=_no_run,
            post=_no_post,
        )

        result = reporting.handle(
            {"confirmed": True, "draft_id": draft["draft_id"]},
            mode="http",
            repo="shinji/repo",
            run=_no_run,
            post=_no_post,
        )

        assert result["ok"] is True
        assert result["filed"] is False
        assert result["via"] == "none"
        assert result["url"].startswith(
            "https://github.com/shinji/repo/issues/new?template=bug_report.yml&"
        )
        assert "GH_TOKEN" in result["reason"]

    def test_the_body_and_title_filed_are_the_ones_the_draft_showed(self, monkeypatch):
        """A re-read journal, or a swapped title and body, files unreviewed text."""
        monkeypatch.setattr(filing.shutil, "which", lambda _name: "/usr/bin/gh")
        self._fail_once()
        draft = reporting.handle(
            {"expected": "a fillet"},
            mode="mock",
            repo="shinji/repo",
            run=_no_run,
            post=_no_post,
        )
        calls = []

        # A call made after the draft was printed: a confirmation that reread the
        # journal would file a body this human never saw.
        reporting.record("ping", {"note": "later"}, result={"ok": True})
        assert "later" not in draft["body"]

        def run(args):
            calls.append(args)
            if args[1:3] == ["auth", "status"]:
                return _completed(0)
            return _completed(0, stdout="https://github.com/shinji/repo/issues/3\n")

        result = reporting.handle(
            {"confirmed": True, "draft_id": draft["draft_id"]},
            mode="http",
            repo="shinji/repo",
            run=run,
            post=_no_post,
        )

        argv = calls[-1]
        assert result["filed"] is True
        assert argv[argv.index("--title") + 1] == draft["title"]
        assert argv[argv.index("--body") + 1] == draft["body"]

    def test_the_token_post_carries_the_approved_body_and_title(self, monkeypatch):
        monkeypatch.setattr(filing.shutil, "which", lambda _name: None)
        monkeypatch.setenv("GH_TOKEN", "t0ken")
        self._fail_once()
        draft = reporting.handle(
            {"expected": "a fillet"},
            mode="mock",
            repo="shinji/repo",
            run=_no_run,
            post=_no_post,
        )
        posted = []

        def post(url, payload, token):
            posted.append(payload)
            return 201, {
                "html_url": "https://github.com/shinji/repo/issues/4",
                "number": 4,
            }

        result = reporting.handle(
            {"confirmed": True, "draft_id": draft["draft_id"]},
            mode="http",
            repo="shinji/repo",
            run=_no_run,
            post=post,
        )

        assert result["filed"] is True
        assert posted == [{"title": draft["title"], "body": draft["body"]}]

    def test_a_filing_that_names_no_url_is_not_remembered(self, monkeypatch):
        """A URL-less filing cannot be shown again, so no draft may claim it."""
        monkeypatch.setattr(filing.shutil, "which", lambda _name: None)
        monkeypatch.setenv("GH_TOKEN", "t0ken")
        self._fail_once()
        draft = reporting.handle(
            {}, mode="mock", repo="shinji/repo", run=_no_run, post=_no_post
        )

        result = reporting.handle(
            {"confirmed": True, "draft_id": draft["draft_id"]},
            mode="http",
            repo="shinji/repo",
            run=_no_run,
            post=lambda *args: (201, {"number": 5}),
        )
        again = reporting.handle(
            {}, mode="mock", repo="shinji/repo", run=_no_run, post=_no_post
        )

        assert result["filed"] is True
        assert result["url"] == ""
        assert again["already_filed"] is None

    def test_reset_session_forgets_the_drafts_and_the_filings(self):
        self._fail_once()
        draft = reporting.handle(
            {}, mode="mock", repo="shinji/repo", run=_no_run, post=_no_post
        )
        reporting.handle(
            {"confirmed": True, "draft_id": draft["draft_id"]},
            mode="mock",
            repo="shinji/repo",
            run=_no_run,
            post=_no_post,
        )

        reporting.reset_session()
        confirm = reporting.handle(
            {"confirmed": True, "draft_id": draft["draft_id"]}, mode="mock"
        )
        again = reporting.handle({}, mode="mock", repo="shinji/repo")

        assert confirm["ok"] is False, "the filed draft's id died with the session"
        assert again["already_filed"] is None
        assert reporting.journal() == []
