"""Drift guards for the claims this repository makes about itself.

The Python floor is stated in ``requires-python``, in the ``Programming Language ::
Python :: 3.x`` classifiers, and in ``[tool.pyright]`` (a type checker cannot
infer it).  Once, these disagreed for four years while nobody looked — the floor
said 3.10 and 3.10 was already EOL.  These tests read the floor and fail the
suite when any surface falls out of step with it, when a tool grows a second copy
of the floor that can drift independently, when a document quotes a lint rule set
the configuration no longer has, when CI stops running a gate those configurations
describe, when the add-in's Fusion manifest declares a version the release does
not, when it changes the id it declares, when that add-in is renamed in one place and
not the others, when a documented install snippet pins a release other than the one
being cut or the quick start stops installing the add-in from it, when a document names
a lint command CI does not run, when a page that states the type gate stops naming the
command CI runs, when the release stops refusing a tag that does not name the tree's
version, when the release stops checking that both artifacts carry the add-in or stops
building, checking or attesting the Community Store zip, when the README drops the
Community Store channel, when the build stops mapping the add-in into the package, maps
an
add-on package the tree does not hold or leaves a package it does hold out of the wheel,
or is told to include package data, when `SECURITY.md` answers the supported-versions
question with a series nobody is on, when a workflow or a documented command syncs from
a lock nobody checks, when no workflow syncs at all - or when one of the pages
`SYNC_DOCUMENTS` names stops showing that command - or when the changelog opens at a
release other than the one being cut, when the README's What's new block stops naming
the release being cut or its date, or its front-page capture stops being a local GIF
under 2 MB, or when the CLI stops reporting the version the package declares, or stops
answering with `unknown` when there is none.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import NoReturn

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = REPO_ROOT / "pyproject.toml"
CHANGELOG = REPO_ROOT / "CHANGELOG.md"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
ADD_IN_MANIFEST = REPO_ROOT / "addon" / "AutodeskFusionMCP.manifest"
"""The add-in's manifest. Its filename is the add-in's name - see ``ADD_IN_NAME``."""

ADD_IN_NAME = ADD_IN_MANIFEST.stem


def _pyproject() -> dict:
    with PYPROJECT.open("rb") as fh:
        return tomllib.load(fh)


def _floor_minor() -> int:
    """The minor of ``requires-python``, e.g. 14 for ``">=3.14"``."""
    spec = _pyproject()["project"]["requires-python"]
    match = re.fullmatch(r">=\s*3\.(\d+)", spec)
    assert match, (
        f"requires-python is {spec!r}; this guard only understands a bare '>=3.X' "
        "floor, and a compound specifier would be misread instead of failing"
    )
    return int(match.group(1))


def _classifier_minors() -> set[int]:
    return {
        int(classifier.rsplit(".", 1)[-1])
        for classifier in _pyproject()["project"]["classifiers"]
        if classifier.startswith("Programming Language :: Python :: 3.")
    }


def test_classifiers_do_not_claim_unsupported_pythons():
    floor = _floor_minor()
    claimed = sorted(minor for minor in _classifier_minors() if minor < floor)
    assert claimed == [], (
        f"classifiers claim 3.{claimed} but requires-python floors at 3.{floor}"
    )


def test_the_floor_itself_is_classified():
    floor = _floor_minor()
    assert floor in _classifier_minors(), (
        f"3.{floor} is the requires-python floor but has no classifier"
    )


def test_ruff_has_no_second_copy_of_the_floor():
    assert "target-version" not in _pyproject()["tool"].get("ruff", {}), (
        "ruff must infer its target from project.requires-python; a second copy drifts"
    )


def test_pyright_pins_exactly_the_floor():
    """pyright cannot infer from ``requires-python``, so its value needs a guard.

    "At or above" is not enough.  Pinned *below* the floor, pyright reports errors
    on supported code — a 3.10 pin resolves ``tomllib`` (stdlib from 3.11) as a
    missing import, which is exactly how this was found.  Pinned *above* it, the
    checker accepts syntax the package still advertises as unsupported.  The
    checked version must be the lowest one we support.
    """
    declared = _pyproject()["tool"].get("pyright", {}).get("pythonVersion")
    assert declared is not None, (
        "pyproject.toml's [tool.pyright] states no pythonVersion; pyright cannot "
        "infer it from requires-python"
    )
    assert int(declared.split(".")[1]) == _floor_minor(), (
        f"[tool.pyright] pins {declared}; the floor is 3.{_floor_minor()}"
    )


def test_there_is_no_second_pyright_config():
    """``pyrightconfig.json`` silently wins over ``[tool.pyright]``; keep one.

    Two config files is how ``pythonVersion`` said 3.10 for a year while the lint
    target said something else, and it is why the same change had to touch the
    same value twice.  If a second file ever returns, it must be because someone
    deleted this test on purpose.
    """
    second = REPO_ROOT / "pyrightconfig.json"
    assert not second.exists(), (
        "pyrightconfig.json takes precedence over [tool.pyright] in pyproject.toml; "
        "a second config file shadows the one this suite checks"
    )


def test_documents_quoting_the_ruff_selection_match_the_config():
    """A quoted rule set in docs is a claim about this config.

    Stale copies have surfaced across more than one change, one of them in a table that
    argued an external criterion was met.  Quoting the list in a document is fine;
    quoting a list the configuration no longer has is a false claim that no reader can
    be expected to catch.  ``CONTRIBUTING.md`` is the one document that still spells
    the set out, in prose - ``rules `E`, `F`, ...`` - and it must still be found: a
    quote that quietly disappears takes the guard with it.
    """
    configured = sorted(_pyproject()["tool"]["ruff"]["lint"]["select"])
    doc = REPO_ROOT / "CONTRIBUTING.md"
    pattern = re.compile(r"rules ((?:`[A-Z]+`(?:, )?)+)")
    offenders = []
    assert doc.exists(), f"{doc.name} is gone; this guard would pass vacuously"
    hits = 0
    for number, line in enumerate(doc.read_text(encoding="utf-8").splitlines(), 1):
        found = pattern.search(line)
        if found is None:
            continue
        hits += 1
        stated = sorted(re.findall(r'["`]([A-Z]+)["`]', found.group(1)))
        if stated != configured:
            offenders.append(f"{doc.name}:{number} quotes {stated}")
    assert hits, f"{doc.name} no longer quotes the rule set; the guard is vacuous"
    assert offenders == [], f"{'; '.join(offenders)}; pyproject configures {configured}"


def _ci_lines() -> list[str]:
    return CI_WORKFLOW.read_text(encoding="utf-8").splitlines()


def _ci_step_start(lines: list[str], name: str) -> int | None:
    return next(
        (i for i, line in enumerate(lines) if line.strip() == f"- name: {name}"),
        None,
    )


def _step_lines(lines: list[str], name: str, next_step_prefix: str) -> list[str]:
    """A ``- name: <name>`` step's lines, header to the next step at its indent."""
    start = next(
        (i for i, line in enumerate(lines) if line.strip() == f"- name: {name}"),
        None,
    )
    if start is None:
        return []
    indent = len(lines[start]) - len(lines[start].lstrip())
    rest = lines[start + 1 :]
    end = next(
        (
            offset
            for offset, line in enumerate(rest)
            if line.strip().startswith(next_step_prefix)
            and len(line) - len(line.lstrip()) == indent
        ),
        len(rest),
    )
    return [lines[start], *rest[:end]]


def _ci_step_lines(name: str) -> list[str]:
    """The lines of ci.yml's ``- name: <name>`` step, header to the next step.

    Scoped to the step rather than to the file: a command that exists somewhere in
    the workflow gates nothing when the job around it never runs.  Returns ``[]``
    when the step is gone, which the caller reports.
    """
    return _step_lines(_ci_lines(), name, "- name:")


def _ci_lint_step_lines() -> list[str]:
    """The `Lint` step, which every `ruff` guard in this module is scoped to."""
    return _ci_step_lines("Lint")


def _ci_lint_job_preamble() -> list[str]:
    """The `Lint` step's job header plus every key between it and the step.

    A step that only runs on `push`, or whose job is conditional, is not a gate
    on a pull request.  The keys are returned rather than parsed so the caller can
    name the job and reject a conditional one in the same breath.
    """
    lines = _ci_lines()
    start = _ci_step_start(lines, "Lint")
    if start is None:
        return []
    job = next(
        (
            i
            for i in range(start - 1, -1, -1)
            if re.fullmatch(r"  [\w-]+:\s*", lines[i])
        ),
        None,
    )
    if job is None:
        return []
    return lines[job:start]


def _ci_step_commands(name: str) -> list[str]:
    """The ``uv run`` commands a step executes, in file order.

    Deliberately a line scan, not a YAML parse: PyYAML is not a dependency, and each
    command is a single line - either the value of a ``run:`` key or one line of a
    ``run: |`` block.  Comment lines fail the ``uv run`` test, so a commented-out
    command cannot satisfy a guard.
    """
    commands = []
    for line in _ci_step_lines(name):
        stripped = line.strip()
        if stripped.startswith("run:"):
            inline = stripped.removeprefix("run:").strip()
            if inline.startswith("uv run"):
                commands.append(inline)
        elif stripped.startswith("uv run"):
            commands.append(stripped)
    return commands


def _ci_ruff_commands() -> list[str]:
    """The `uv run ruff …` shell lines the `Lint` step executes."""
    return [
        command
        for command in _ci_step_commands("Lint")
        if command.startswith("uv run ruff")
    ]


def test_ci_gates_the_formatter_as_well_as_the_linter():
    """`ruff check` alone left four unformatted files on `main` across two changes.

    Nothing ran the formatter, so the drift only surfaced when someone typed
    `ruff format` by hand — and the notes that said the gate was clean were
    notes, not a gate.  A claim no gate backs is the failure mode this whole
    module exists to prevent, so the gate itself is asserted here.

    `addon/` must stay out of the formatter line: it runs on Fusion's own
    interpreter, which `requires-python` does not govern, and finishing its one
    remaining reformat would move the add-in to 3.14-only syntax.  If that
    exclusion is ever lifted, lift it here too.

    The shape is pinned on purpose — one `Lint` step, one formatter command, the
    directories spelled out — because every looser form of this test was a form that
    passed with the gate disarmed.
    """
    block = _ci_lint_step_lines()
    assert block, "ci.yml has no `- name: Lint` step"
    preamble = _ci_lint_job_preamble()
    assert preamble and preamble[0].strip() == "test:", (
        "the Lint step must live in the `test` job: the ruleset's required checks "
        f"are `test (3.14)` and `test (3.15)`, so a gate in any other job is not "
        f"required; found {preamble[:1]}"
    )
    disarmed = [
        line.strip()
        for line in preamble + block
        if line.strip().startswith(("if:", "continue-on-error:"))
    ]
    assert disarmed == [], (
        f"the `test` job and its Lint step must not be conditional: {disarmed}"
    )
    commands = _ci_ruff_commands()
    assert "uv run ruff check src/ tests/ fuzz/ addon/ scripts/" in commands, (
        f"the Lint step no longer lints every directory in one gate: {commands}"
    )
    format_commands = [cmd for cmd in commands if "ruff format --check" in cmd]
    assert len(format_commands) == 1, (
        "the Lint step must run `ruff format --check` exactly once, "
        f"found {format_commands}"
    )
    # Strip the fixed prefix rather than slicing by index: an index into a
    # command someone reorders is a guard that fails for the wrong reason.
    prefix = "uv run ruff format --check "
    command = format_commands[0]
    assert command.startswith(prefix), (
        f"the formatter gate is not shaped like `{prefix}…`: {command}"
    )
    assert command.removeprefix(prefix).split() == [
        "src/",
        "tests/",
        "fuzz/",
        "scripts/",
    ], (
        "the formatter gate must cover src/ tests/ fuzz/ scripts/ and exclude addon/ "
        "(Fusion's interpreter is not governed by requires-python): "
        f"{command}"
    )


def _add_in_manifest() -> dict:
    """The Fusion manifest as data.

    Strict JSON, because Fusion parses it with the same rules: a comment or a trailing
    comma makes the add-in unloadable, not merely this module red.
    """
    manifest = ADD_IN_MANIFEST
    assert manifest.exists(), (
        "addon/AutodeskFusionMCP.manifest is gone; these guards would pass vacuously"
    )
    return json.loads(manifest.read_text(encoding="utf-8"))


def test_the_add_in_manifest_declares_the_version_being_released():
    """The manifest Fusion registers carries a version, and nothing read it.

    The add-in and the server ship together - one changelog, one tag - so the manifest
    is not free to lag behind ``pyproject.toml``.  It said 0.1.0 from the commit that
    created it until 0.7.2, sixteen tagged releases, which is the same shape of stale
    claim this module exists to stop.
    """
    facts = _add_in_manifest()
    assert "version" in facts, (
        "addon/AutodeskFusionMCP.manifest states no version; "
        "this guard would pass vacuously"
    )
    declared = facts["version"]
    packaged = _pyproject()["project"]["version"]

    assert declared == packaged, (
        f"addon/AutodeskFusionMCP.manifest declares {declared}, "
        f"pyproject.toml {packaged}; "
        "bump both in the release PR (CONTRIBUTING.md, Releasing)"
    )


def _tracked_markdown(*, exclude: tuple[str, ...] = ()) -> list[str]:
    """Every tracked ``*.md`` path, repo-relative.

    ``git ls-files`` rather than a glob: the suite runs in the working tree, where a
    glob would also sweep the venv, and the tracked set is what a reader can reach on
    GitHub.  Files that are not markdown are out of scope on purpose - the install
    snippets live in prose - so a stale tag in an issue template still needs a human.
    """
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", "*.md"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert listed.returncode == 0, (
        "git ls-files failed, so every documented pin went unread "
        f"({listed.returncode}): {listed.stderr.strip()}"
    )
    return [p for p in listed.stdout.split("\0") if p and p not in exclude]


INSTALL_PIN = re.compile(
    r"git\+https://github\.com/shinobi81/autodesk-fusion-mcp@v(?P<version>[0-9][\w.+-]*)"
)
"""A pinned install command: ``git+https://…@vX.Y.Z``.

The captured version runs to the end of the token rather than to the third dot, so a
prerelease such as ``0.8.0rc1`` compares whole instead of reading as ``0.8.0``.
"""

HISTORY_DOCUMENTS = ("CHANGELOG.md",)
"""Documents that record what past releases said, rather than what to install now."""


def _pinned_versions(text: str) -> list[tuple[int, str]]:
    """Every (line number, pinned version) in one document, in file order."""
    return [
        (number, match.group("version"))
        for number, line in enumerate(text.splitlines(), start=1)
        for match in INSTALL_PIN.finditer(line)
    ]


def _stale_pin_findings(pages: dict[str, str], release: str) -> list[str]:
    """One ``path:line pins vX`` finding per pin naming a version but *release*."""
    return [
        f"{name}:{number} pins v{version}"
        for name, text in pages.items()
        for number, version in _pinned_versions(text)
        if version != release
    ]


def test_every_documented_install_pin_is_the_version_being_released():
    """Readers copy the install snippets, so a stale pin installs a stale server.

    ``README.md`` pinned ``@v0.3.1`` in five snippets from 0.4.0 until 0.7.2 - four
    minors behind, in the one place a new user is guaranteed to look - and nothing read
    it.  Same shape as the manifest version, same fix: the release PR moves the pin, and
    this fails when it does not.

    ``CONTRIBUTING.md`` shows ``@vX.Y.Z`` as a placeholder, which the pattern does not
    match, and ``HISTORY_DOCUMENTS`` is exempt because it records what past releases
    said rather than telling anyone what to install.
    """
    release = _pyproject()["project"]["version"]
    pages = {
        relative: (REPO_ROOT / relative).read_text(encoding="utf-8")
        for relative in _tracked_markdown(exclude=HISTORY_DOCUMENTS)
    }
    findings = _stale_pin_findings(pages, release)

    assert findings == [], (
        f"documented install snippets must pin the release being cut (v{release}): "
        + "; ".join(findings)
        + ". A document that quotes a pin as history rather than as an instruction "
        "belongs in HISTORY_DOCUMENTS, with a reason."
    )
    assert _pinned_versions(pages.get("README.md", "")), (
        "README.md pins no install version, so this guard would pass vacuously; if the "
        "snippets moved, point this assertion at the page that carries them: "
        + ", ".join(sorted(pages))
    )


def _install_snippet(version: str) -> str:
    """The install command the README's snippets are built from."""
    return (
        "uvx --from "
        f"'git+https://github.com/shinobi81/autodesk-fusion-mcp@v{version}' "
        "autodesk-fusion-mcp --install-addon"
    )


def test_a_stale_install_pin_is_named_with_its_path_and_line():
    pages = {"docs/INSTALL.md": f"intro\n{_install_snippet('0.3.1')}\n"}

    assert _stale_pin_findings(pages, "0.7.2") == ["docs/INSTALL.md:2 pins v0.3.1"]


def test_a_pin_at_the_release_is_not_a_finding():
    pages = {"README.md": _install_snippet("0.7.2")}

    assert _stale_pin_findings(pages, "0.7.2") == []


def test_the_prerelease_suffix_is_compared_whole_not_truncated_to_the_numbers():
    pages = {"README.md": _install_snippet("0.8.0rc1")}

    assert _stale_pin_findings(pages, "0.8.0") == ["README.md:1 pins v0.8.0rc1"]
    assert _stale_pin_findings(pages, "0.8.0rc1") == []


def test_the_release_placeholder_is_not_a_pin_at_all():
    assert _pinned_versions(_install_snippet("X.Y.Z")) == []


def test_the_changelog_is_excluded_because_it_records_what_past_releases_said():
    """A release note states what that release shipped; it must not be re-pinned."""
    assert "CHANGELOG.md" in HISTORY_DOCUMENTS
    assert "CHANGELOG.md" not in _tracked_markdown(exclude=HISTORY_DOCUMENTS)
    # Exclusion is load-bearing, not luck: in the corpus it would be a stale pin.
    history = {"CHANGELOG.md": _install_snippet("0.3.1")}

    assert _stale_pin_findings(history, "0.7.2") == ["CHANGELOG.md:1 pins v0.3.1"]


def test_the_quick_start_installs_the_add_in_from_the_release():
    """The parcel's whole point: a reader who installs the tag gets a working add-in.

    The pin guard keeps the version honest; this keeps the *command* there, and keeps
    it the release form.  A README that reverts to "clone, then run the flag from a
    checkout" still mentions ``--install-addon`` before the catalogue, so the shape of
    the command is what this asserts: ``uvx --from`` of a pinned tag, and no clone-only
    script anywhere in the quick start.
    """
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    quick_start = readme.split("## What it can do", 1)[0]
    commands = [line for line in quick_start.splitlines() if "--install-addon" in line]

    assert commands, "the quick start must show --install-addon"
    assert all("uvx --from" in line for line in commands), (
        "step 1 must install from the release with uvx --from, not from a checkout: "
        + " | ".join(commands)
    )
    assert all(INSTALL_PIN.search(line) for line in commands), (
        "step 1 must pin @vX.Y.Z, so the command cannot install a moving target: "
        + " | ".join(commands)
    )
    assert "scripts/install-addon.sh" not in quick_start, (
        "the clone path belongs in *Working on the add-in*, not in the quick start"
    )
    assert "scripts/install-addon.sh" in readme, (
        "the development path must still be documented, in its own section"
    )


ADD_IN_INSTALL_ID = "76196c3d-7465-4e7f-964c-3535c78246f1"
"""The ``id`` the manifest declares, pinned so that changing it is a deliberate act.

Nothing in this repository reads the value, and Fusion's own persisted registration
record (``%APPDATA%/Autodesk/Autodesk Fusion/<install>/JSLoadedScriptsinfo``)
keys an installed add-in on its name and the path of its entry module, not on this
id - so there is no second copy to compare against and no install to check from here.
The pin buys exactly one thing, and states it: an edit to the constant accompanied by
a stated reason, instead of a stray value in a manifest nobody reads.
"""


def test_the_add_in_manifest_keeps_the_id_it_declares():
    """The add-in's ``id`` is unread, and unread is how the version beside it drifted.

    So it is pinned as a change detector: it passes on the current tree by
    construction, which is not evidence that it works, and it was falsified by mutating
    the manifest - a different GUID, a non-GUID spelling, and the key deleted.  Any
    textual change is deliberately not caught: the comparison normalises case and
    surrounding braces, because a respelling that parses as the same GUID changes no
    identity, and a guard that failed on one would be a guard failing for the wrong
    reason.
    """
    facts = _add_in_manifest()

    assert "id" in facts, (
        "addon/AutodeskFusionMCP.manifest declares no id; "
        "this guard would pass vacuously"
    )
    declared = str(facts["id"]).strip("{} ").lower()

    assert declared == ADD_IN_INSTALL_ID, (
        f"addon/AutodeskFusionMCP.manifest declares the id {facts['id']!r}, not "
        f"{ADD_IN_INSTALL_ID!r}. No install can be checked from here, so this pin "
        "exists to make an id change deliberate: if the change is intended, update "
        "ADD_IN_INSTALL_ID and say why in the change."
    )


GATE_DOCUMENTS = (
    "README.md",
    "CONTRIBUTING.md",
    "AGENTS.md",
    "docs/TESTING.md",
    ".github/PULL_REQUEST_TEMPLATE.md",
)
"""Documents that tell a contributor which lint command to run.

The sweep reads every tracked markdown page except ``HISTORY_DOCUMENTS``, so a new page
that spells the gate the way these do is checked the moment it exists; this tuple is the
other half - the pages that must keep saying it, so a reflow that drops the line cannot
empty the check silently.
"""

RUFF_COMMAND = re.compile(r"uv run ruff\b(?P<args>[^`\n]*)")
"""A ``uv run ruff`` invocation, up to a backtick or the end of the line.

Stopping at the backtick keeps a command inside inline code from swallowing the prose
after it, and stopping at the newline keeps a table row or a fenced block from merging
with the next line.  Loosening either half makes the sweep read other people's words.
"""


def _ci_directories(ci: list[str]) -> set[str]:
    """The top-level directories the CI lint commands name."""
    return {token for command in ci for token in command.split() if token.endswith("/")}


def _ruff_gate_command(args: list[str], directories: set[str]) -> str | None:
    """The gate an argument list names, or ``None`` if it names a targeted run.

    A gate is a verb and then top-level directories, ending at the first token that is
    not one of them - which is where a trailing comment, prose in parentheses, or a
    display flag begins, and none of those changes which directories get linted.  A flag
    *before* the directories leaves none to read, and a line with none of them is a
    targeted run (`--select`, one file), free to differ from the gate.
    """
    if args[:2] == ["format", "--check"]:
        verb, rest = "format --check", args[2:]
    elif args[:1] in (["check"], ["format"]):
        verb, rest = args[0], args[1:]
    else:
        return None
    named = []
    for token in rest:
        if token not in directories:
            break
        named.append(token)
    if not named:
        return None
    return f"uv run ruff {verb} {' '.join(sorted(named))}"


def _ruff_gate_claims(text: str, directories: set[str]) -> list[tuple[int, str]]:
    """(line number, normalised gate) for every gate-shaped ``uv run ruff`` line."""
    claims = []
    for number, line in enumerate(text.splitlines(), start=1):
        match = RUFF_COMMAND.search(line)
        if match is None:
            continue
        command = _ruff_gate_command(match.group("args").split(), directories)
        if command is not None:
            claims.append((number, command))
    return claims


def _documented_ruff_findings(pages: dict[str, str], ci: list[str]) -> list[str]:
    """One finding per documented gate that is not one of the gates CI runs.

    The apply form (``ruff format`` without ``--check``) is allowed, because the
    documents also say how to fix what the gate reports - but only as the gate command
    with ``--check`` removed, so the directories cannot drift apart.
    """
    directories = _ci_directories(ci)
    allowed: set[str] = set()
    for command in ci:
        gate = _ruff_gate_command(
            command.removeprefix("uv run ruff").split(), directories
        )
        if gate is not None:
            allowed.add(gate)
            allowed.add(gate.replace("format --check", "format"))
    return [
        f"{name}:{number} documents `{command}`, which CI does not run "
        f"(the Lint step runs: {', '.join(f'`{each}`' for each in ci)})"
        for name, text in pages.items()
        for number, command in _ruff_gate_claims(text, directories)
        if command not in allowed
    ]


def _unreadable_ci_commands(ci: list[str]) -> list[str]:
    """CI's lint commands this guard cannot classify.

    Reported rather than mirrored: with a flag before the directories, no document text
    can satisfy both halves of the guard, so the edit that needs making is here, not in
    five markdown pages.
    """
    directories = _ci_directories(ci)
    return [
        command
        for command in ci
        if _ruff_gate_command(command.removeprefix("uv run ruff").split(), directories)
        is None
    ]


def _undocumented_gate_commands(pages: dict[str, str], ci: list[str]) -> list[str]:
    """One finding per gate document that does not name each gate CI runs.

    Both halves, not just "a command": a page that keeps the linter line and drops the
    formatter line teaches a gate that let four unformatted files reach `main`.
    """
    directories = _ci_directories(ci)
    required: dict[str, str] = {}
    for command in ci:
        gate = _ruff_gate_command(
            command.removeprefix("uv run ruff").split(), directories
        )
        if gate is not None:
            required.setdefault(gate, command)
    findings: list[str] = []
    for name in GATE_DOCUMENTS:
        documented = {
            command
            for _, command in _ruff_gate_claims(pages.get(name, ""), directories)
        }
        findings.extend(
            f"{name} no longer documents `{raw}`"
            for gate, raw in required.items()
            if gate not in documented
        )
    return findings


# Fixtures, not truth: hand-written copies for the helper tests.  The guard itself
# re-reads `ci.yml` through `_ci_ruff_commands()`, and swapping that for these would
# make it vacuous against CI drift - the failure this module exists to prevent.
CI_CHECK = "uv run ruff check src/ tests/ fuzz/ addon/ scripts/"
CI_FORMAT = "uv run ruff format --check src/ tests/ fuzz/ scripts/"


def test_a_documented_lint_command_missing_a_directory_is_a_finding():
    pages = {"README.md": "install\nuv run ruff check src/ tests/ fuzz/ addon/\n"}

    (finding,) = _documented_ruff_findings(pages, [CI_CHECK, CI_FORMAT])

    assert "README.md:2" in finding
    assert "scripts/" in finding


def test_a_demonstration_command_is_not_read_as_the_gate():
    """A targeted run, a bare invocation, and a shuffled gate are not findings."""
    pages = {
        "README.md": "uv run ruff check --select B010 src/ tests/\n"
        "uv run ruff --version\n"
        "uv run ruff check\n"
        "uv run ruff check tests/ src/ fuzz/ addon/ scripts/\n"
    }

    assert _documented_ruff_findings(pages, [CI_CHECK, CI_FORMAT]) == []


def test_the_apply_form_must_be_the_gate_without_check():
    apply_same = {"AGENTS.md": "uv run ruff format src/ tests/ fuzz/ scripts/\n"}
    apply_narrower = {"AGENTS.md": "uv run ruff format src/ tests/\n"}

    assert _documented_ruff_findings(apply_same, [CI_CHECK, CI_FORMAT]) == []
    (finding,) = _documented_ruff_findings(apply_narrower, [CI_CHECK, CI_FORMAT])
    assert "AGENTS.md:1" in finding


def test_every_gate_document_documents_both_halves_of_the_gate():
    """A page naming only the linter states half a gate.

    `ruff check` alone let four unformatted files reach `main`, so a document that stops
    naming `format --check` teaches that half back - quieter than a wrong command, and
    just as wrong.
    """
    pages = {name: "nothing here\n" for name in GATE_DOCUMENTS}
    pages["README.md"] = f"{CI_CHECK}\n"
    pages["CONTRIBUTING.md"] = f"{CI_CHECK}\n{CI_FORMAT}\n"

    findings = _undocumented_gate_commands(pages, [CI_CHECK, CI_FORMAT])

    assert any("README.md" in each and "format --check" in each for each in findings)
    assert any("AGENTS.md" in each for each in findings)
    assert not any("CONTRIBUTING.md" in each for each in findings)


def test_every_documented_lint_command_is_the_one_ci_runs():
    """Contributors copy the lint line, so a drifted one runs a gate CI does not.

    The drift was caught by eye; nothing read these lines, so the next edit
    could move any of the five documents back to a three-directory gate.  The sweep is
    automatic over tracked markdown, and `GATE_DOCUMENTS` keeps the pages that must say
    it from going quiet, which is the shape that let the README's install pins rot.
    """
    ci = _ci_ruff_commands()
    assert ci, "ci.yml's Lint step runs no `uv run ruff` command"
    unreadable = _unreadable_ci_commands(ci)

    assert unreadable == [], (
        "CI runs a lint command this guard cannot classify, so no document could "
        f"satisfy it - teach `_ruff_gate_command` or drop the flag: {unreadable}"
    )
    pages = {
        relative: (REPO_ROOT / relative).read_text(encoding="utf-8")
        for relative in _tracked_markdown(exclude=HISTORY_DOCUMENTS)
    }
    findings = _documented_ruff_findings(pages, ci)
    undocumented = _undocumented_gate_commands(pages, ci)

    assert findings == [], (
        "a document names a lint command CI does not run: "
        + "; ".join(findings)
        + ". A targeted or demonstration command is not read here, only the "
        "gate-shaped one; the release notes in HISTORY_DOCUMENTS are exempt as history."
    )
    assert undocumented == [], (
        "these documents no longer state every command the gate runs, so a contributor "
        f"following them would not run the gate: {undocumented}"
    )


TYPE_CHECK_GATE = "uv run mypy src"
"""What ci.yml's `Type check` step must run, and what the pages below must name."""

TYPE_CHECK_DOCUMENTS = (
    "README.md",
    "CONTRIBUTING.md",
    "AGENTS.md",
    "docs/TESTING.md",
    ".github/PULL_REQUEST_TEMPLATE.md",
)
"""Pages that state the type gate - the same five ``GATE_DOCUMENTS`` names, in its
order, because all five name the command; a reflow that drops the line from any of them
fails here."""


def _documents_command(text: str, command: str) -> bool:
    """Whether *text* names *command*, and not merely a narrower command.

    A command ends at a backtick, whitespace or the end of the text, so a targeted run
    such as ``uv run mypy src/foo.py`` cannot satisfy the guard.  One trailing slash is
    tolerated, because it is the same command to a shell.
    """
    return re.search(re.escape(command) + r"/?(?:`|\s|$)", text) is not None


def test_the_type_gate_guard_covers_every_gate_document():
    """A page that teaches a gate must not escape the type gate's guard.

    The two tuples answer the same question - which pages tell a contributor what CI
    runs - so they hold the same names, in the same order: ``TYPE_CHECK_DOCUMENTS``'s
    docstring says "in its order", and comparing sets let a reorder keep the test green
    while that sentence went false.  Equality alone still leaves neither tuple read as
    *names*: each is only ever iterated, so a page deleted from the other set as well
    shrinks both guards at once and the suite stays green - which is how the gate came
    to be documented in three of five pages.  Hence the literal: ``CONTRIBUTING.md``,
    ``docs/TESTING.md`` and ``.github/PULL_REQUEST_TEMPLATE.md`` are pinned nowhere
    else.
    """
    assert (
        TYPE_CHECK_DOCUMENTS
        == GATE_DOCUMENTS
        == (
            "README.md",
            "CONTRIBUTING.md",
            "AGENTS.md",
            "docs/TESTING.md",
            ".github/PULL_REQUEST_TEMPLATE.md",
        )
    )


def test_every_type_gate_document_names_the_command_ci_runs():
    """The type gate is one command in one step, and all five gate documents state it.

    `[tool.mypy]` with no command running it was a checker that reported nothing, so the
    step and the pages that teach it are one gate: a reflow that drops the line from a
    page teaches the gate back.  `GATE_DOCUMENTS` reads the two `ruff` commands only, so
    nothing noticed; the same five pages all state this one, so the guard reads them by
    name - a page that merely mentions `mypy` in prose does not teach the gate.
    """
    commands = _ci_step_commands("Type check")

    assert commands == [TYPE_CHECK_GATE], (
        f"ci.yml's `Type check` step must run exactly `{TYPE_CHECK_GATE}`; if the step "
        f"was reshaped, teach this guard rather than dropping it: {commands}"
    )
    missing = [
        name
        for name in TYPE_CHECK_DOCUMENTS
        if not _documents_command(
            (REPO_ROOT / name).read_text(encoding="utf-8"), TYPE_CHECK_GATE
        )
    ]

    assert missing == [], (
        f"these pages no longer name the type gate `{TYPE_CHECK_GATE}`, so a "
        f"contributor following them does not run it: {missing}"
    )


def test_a_targeted_type_check_does_not_satisfy_the_gate():
    """A page naming one file has not named the gate, so the match must end.

    Without the trailing-boundary rule this is a substring test, and a document that
    shows `uv run mypy src/autodesk_fusion_mcp/mock.py` would keep the guard quiet.
    """
    targeted = "uv run mypy src/autodesk_fusion_mcp/mock.py\n"

    assert _documents_command(f"{TYPE_CHECK_GATE}\n", TYPE_CHECK_GATE)
    assert _documents_command(f"- [ ] `{TYPE_CHECK_GATE}`\n", TYPE_CHECK_GATE)
    assert not _documents_command(targeted, TYPE_CHECK_GATE)


def test_a_ci_command_the_classifier_cannot_read_is_reported_not_mirrored():
    """A flag before the directories leaves no document able to satisfy both halves."""
    flagged = [
        "uv run ruff check --output-format github src/ tests/ fuzz/ addon/ scripts/",
        CI_FORMAT,
    ]

    (finding,) = _unreadable_ci_commands(flagged)

    assert "--output-format" in finding


# The two ways prose names the installed add-in: a path under Fusion's AddIns
# directory, and the entry in the Scripts and Add-Ins dialog.  `Add-Ins → Run`,
# `Add-Ins → Stop` and `Add-Ins → Add` name the dialog's buttons rather than its
# entries, so those words are skipped; the set has its own test so it cannot be
# widened silently.  The dialog arrow is written three ways in this repo - `→`, `->`
# and `>` - and all three mean the same thing to a reader.
ADD_INS_PATH = re.compile(r"AddIns[/\\](?P<name>[A-Za-z0-9_.-]+)")
ADD_INS_DIALOG = re.compile(r"Add-Ins\s*(?:→|->|>)\s*(?P<name>[A-Za-z0-9_.-]+)")
DIALOG_BUTTONS = frozenset({"Run", "Stop", "Add"})
ADD_IN_DOCUMENTS = ("README.md", "devcontainer/README.md")
ADD_IN_FILE_SUFFIXES = (".manifest", ".py")


def _add_in_name_claims(text: str) -> list[tuple[int, str]]:
    """(line number, name a document gives the add-in) for every mention in *text*.

    A mention ending in `.manifest` or `.py` is naming the add-in's file, not a
    differently-named add-in, so the suffix comes off before the comparison.
    """
    claims = []
    for number, line in enumerate(text.splitlines(), start=1):
        for pattern in (ADD_INS_PATH, ADD_INS_DIALOG):
            for match in pattern.finditer(line):
                name = match.group("name").rstrip(".")
                for suffix in ADD_IN_FILE_SUFFIXES:
                    name = name.removesuffix(suffix)
                if name not in DIALOG_BUTTONS:
                    claims.append((number, name))
    return claims


def _add_in_name_findings(pages: dict[str, str], name: str) -> list[str]:
    """One finding per mention that calls the add-in something other than *name*."""
    return [
        f"{page}:{number} calls the add-in {found!r}; the manifest calls it {name!r}"
        for page, text in pages.items()
        for number, found in _add_in_name_claims(text)
        if found != name
    ]


def _documents_naming_the_add_in(pages: dict[str, str]) -> list[str]:
    """Documents that never name the add-in at all, in name order.

    Presence only: a wrong name is `_add_in_name_findings`'s finding, and asking this
    one for equality would report the same page twice.
    """
    return sorted(
        page
        for page in ADD_IN_DOCUMENTS
        if not _add_in_name_claims(pages.get(page, ""))
    )


def test_the_entry_module_is_named_after_the_manifest():
    entry = ADD_IN_MANIFEST.with_suffix(".py")

    assert entry.exists(), (
        f"Fusion loads {ADD_IN_NAME}.py beside {ADD_IN_MANIFEST.name}; {entry.name} is "
        "missing. The two files are one identity - a rename has to carry both."
    )


ADD_INS_TAIL = Path("Autodesk/Autodesk Fusion 360/API/AddIns")
"""Where the script puts the add-in, relative to whichever root it reads.

It reads ``$APPDATA`` on msys/cygwin and ``$HOME`` on darwin, and *both* are redirected
into the test's own directory.  ``OSTYPE`` is a bash shell variable, so redirecting only
the branch this bash appears to take would leave the other one able to reach the real
Fusion install - where the script's ``rm -rf "$TARGET"`` would delete it.
"""

DARWIN_ADD_INS_TAIL = Path("Library/Application Support") / ADD_INS_TAIL
"""The same place under ``$HOME``, where the script installs when ``OSTYPE`` is darwin.

Both tails are created, so the test passes whichever branch the platform's bash takes
and finds the install by search rather than by assuming one.  Forcing ``OSTYPE`` is
then belt and braces: bash 3.2 on macOS may overwrite an inherited ``OSTYPE``, and
this way that exercises the darwin branch instead of turning the macOS leg red.
"""


def _no_usable_bash(platform: str | None = None) -> None:
    """Never return: fail where bash is guaranteed, skip where it may be absent.

    A skip is invisible in a green suite, and every install test below that runs the
    real script would lose its subject, so a missing shell on a platform that always
    ships one would quietly delete the guard. POSIX always provides bash, so its
    absence there is a broken environment and must be red. Windows may legitimately
    have only the WSL stub, so there it is a reported skip.

    ``platform`` is a parameter so both outcomes can be tested here, on either platform.
    """
    actual = os.name if platform is None else platform
    if actual == "nt":
        pytest.skip("no usable bash: only Windows' WSL stub was found")
    pytest.fail(
        f"no usable bash on {actual}, where one is guaranteed; looked for `bash` on "
        "PATH and for Git for Windows' bash.exe — install bash or fix PATH, because "
        "every install test below that runs the real script goes through it"
    )


def _bash() -> str:
    """A bash that is not Windows' WSL stub, or an explained stop.

    ``C:\\Windows\\System32\\bash.exe`` sits on PATH on every Windows runner and exits
    with "no installed distributions", so resolving ``bash`` by name alone can hand this
    test a shell that never runs the script.
    """
    candidates = [
        shutil.which("bash"),
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files\Git\usr\bin\bash.exe",
    ]
    usable = [
        candidate
        for candidate in candidates
        if candidate
        and "system32" not in candidate.lower()
        and Path(candidate).exists()
    ]
    if not usable:
        _no_usable_bash()
    return usable[0]


def _installer_tree(tmp_path: Path, *stems: str) -> Path:
    """A throwaway repo holding only what the script reads: itself and its manifests.

    The script resolves ``addon/`` from its own location, so this copy is
    self-contained and the repository's ``addon/`` is never written to.  Variadic on
    purpose: the refusal test needs a tree with none and with two.
    """
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "addon").mkdir()
    shutil.copy2(REPO_ROOT / "scripts" / "install-addon.sh", repo / "scripts")
    for stem in stems:
        shutil.copy2(ADD_IN_MANIFEST, repo / "addon" / f"{stem}.manifest")
    return repo


def _run_installer(
    repo: Path, tmp_path: Path, ostype: str = "msys"
) -> subprocess.CompletedProcess:
    """Run the copied script against a throwaway add-ins root.

    Decoding is explicit UTF-8: the script prints ``✓``, which cp1252 cannot hold.  Both
    roots the script can read are redirected, and the script's path is passed
    POSIX-style, because a literal ``C:\\...`` argument reaches bash with backslashes it
    does not resolve.

    ``ostype`` is a parameter rather than a constant so the success test can drive both
    of the script's install branches.  Forcing it is not a claim of control: a bash may
    overwrite an inherited ``OSTYPE``, which is why the fixture creates both add-ins
    directories and the install is found by search.
    """
    root = tmp_path / "root"
    (root / ADD_INS_TAIL).mkdir(parents=True, exist_ok=True)
    (root / DARWIN_ADD_INS_TAIL).mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [_bash(), (repo / "scripts" / "install-addon.sh").as_posix()],
        env={**os.environ, "OSTYPE": ostype, "APPDATA": str(root), "HOME": str(root)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


NEIGHBOUR = "NeighbourAddIn"
"""Somebody else's add-in, put in the add-ins directories before the script runs.

The script's ``rm -rf`` removes ``$TARGET``, which becomes the whole add-ins directory
when ``ADD_IN_NAME`` comes out empty. "Nothing was installed" cannot see that: an
emptied directory is an empty list. A neighbour can. Both tails get one, so no test
depends on which of the script's two branches the platform's bash takes.
"""


def _seed_a_neighbour(tmp_path: Path) -> None:
    """Create ``NEIGHBOUR`` inside both add-ins directories, as Fusion would have."""
    root = tmp_path / "root"
    for tail in (ADD_INS_TAIL, DARWIN_ADD_INS_TAIL):
        (root / tail / NEIGHBOUR).mkdir(parents=True, exist_ok=True)


def _installed(tmp_path: Path) -> dict[Path, list[str]]:
    """Every add-ins directory under the redirected roots, and what landed in each.

    Found by search, so the test never assumes which of the script's two branches ran:
    the one directory it installed into is the non-empty one.
    """
    return {
        path: [child.name for child in path.iterdir()]
        for path in (tmp_path / "root").rglob("AddIns")
        if path.is_dir()
    }


def test_a_missing_bash_is_fatal_where_posix_guarantees_one() -> None:
    """Every install test runs the real script; a skip would delete them from a green
    run.

    So the absence of a shell is a failure on a platform that always ships one, and a
    reported skip only on Windows, where it may legitimately have nothing but the WSL
    stub. Both outcomes are asserted here rather than trusted to ``os.name``.

    ``pytest.raises`` cannot do this alone: ``Skipped`` does not match ``Failed``, so an
    unexpected skip would propagate and mark *this* test skipped — green, and the guard
    gone. The exception is caught as ``BaseException`` (which is what pytest's outcome
    exceptions derive from) and its exact type is asserted, so the ``XFailed`` subclass
    of ``Failed`` cannot stand in for a failure either.
    """
    with pytest.raises(BaseException) as on_posix:
        _no_usable_bash("posix")
    assert type(on_posix.value) is pytest.fail.Exception, (
        f"a POSIX platform must fail, not {type(on_posix.value).__name__}: a skip "
        "would delete the install tests from a green run"
    )

    with pytest.raises(BaseException) as on_windows:
        _no_usable_bash("nt")
    assert type(on_windows.value) is pytest.skip.Exception


def test_bash_routes_an_absent_shell_through_the_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pin the call: an inline copy of the policy in ``_bash`` was the original defect.

    The test above pins the policy for a platform argument; this pins that ``_bash``
    hands the decision to it with **no** argument, so the default resolves ``os.name``.
    A duplicated inline branch would satisfy a behaviour-only assertion — both platforms
    raise the same thing either way — so the call itself is recorded.
    """
    real_policy = _no_usable_bash
    seen: list[str | None] = []

    def _recording_policy(platform: str | None = None) -> None:
        seen.append(platform)
        real_policy(platform)

    real_exists = Path.exists
    monkeypatch.setattr(sys.modules[__name__], "_no_usable_bash", _recording_policy)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setattr(
        Path,
        "exists",
        lambda self, **kw: (
            False if str(self).startswith("C:") else real_exists(self, **kw)
        ),
    )
    expected = pytest.skip.Exception if os.name == "nt" else pytest.fail.Exception

    with pytest.raises(BaseException) as stopped:
        _bash()

    assert seen == [None], (
        f"_bash passed {seen!r} to the policy; it must let the default read os.name"
    )
    assert type(stopped.value) is expected, type(stopped.value).__name__


@pytest.mark.parametrize("ostype", ["msys", "darwin"])
@pytest.mark.parametrize("stem", [ADD_IN_NAME, "RenamedAddIn"])
def test_the_install_script_installs_under_the_name_its_manifest_declares(
    tmp_path: Path, stem: str, ostype: str
) -> None:
    """The installed folder follows the manifest's filename, whatever it is called.

    ``RenamedAddIn`` is the case that can fail: the script used to spell the name, so a
    manifest called anything else still installed as ``AutodeskFusionMCP``.  The first
    parameter keeps a failure naming the real add-in instead of a fixture.

    Both of the script's install branches are driven, because one of them existed with
    nothing executing it: ``darwin`` installs under ``$HOME/Library/...`` and ``msys``
    under ``$APPDATA``.
    """
    repo = _installer_tree(tmp_path, stem)

    result = _run_installer(repo, tmp_path, ostype)

    assert result.returncode == 0, result.stderr
    installed = {path: kids for path, kids in _installed(tmp_path).items() if kids}
    assert len(installed) == 1, installed
    (add_ins,) = installed
    assert installed[add_ins] == [stem]
    assert (add_ins / stem / f"{stem}.manifest").exists(), (
        "the installed entry is not the add-in's own directory"
    )
    assert f"'{stem}'" in result.stdout, (
        "the instructions printed to the user name a different add-in than the folder "
        "that was installed"
    )
    other = "RenamedAddIn" if stem == ADD_IN_NAME else ADD_IN_NAME
    assert other not in result.stdout, (
        f"the output still names {other!r} as well as {stem!r}; one of the lines the "
        "script prints has its own copy of the name again"
    )
    assert result.stdout.count(stem) >= 3, (
        "the banner, the Target line and the Add-Ins instruction each name the add-in "
        f"by its derived name; only {result.stdout.count(stem)} still do"
    )


@pytest.mark.parametrize(
    ("stems", "expected"),
    [
        ((), "found 0"),
        ((".hidden",), "found 0"),
        (("AutodeskFusionMCP", "Second"), "Second.manifest"),
    ],
)
def test_the_install_script_refuses_when_addon_holds_no_single_manifest(
    tmp_path: Path, stems: tuple[str, ...], expected: str
) -> None:
    """Zero manifests and two are both refused, with a message naming the problem.

    Neither state is survivable: with none, ``ADD_IN_NAME`` would come out empty, so
    ``TARGET`` would be the add-ins directory itself and the script's ``rm -rf`` would
    take every add-in in it; with two, the script would install silently under whichever
    manifest the glob lists first. The count check refuses both — drop it and two
    manifests install silently, while the empty case is still refused by the
    regular-file check, because ``-f ""`` is false — so only losing both reaches the
    ``rm -rf``.
    """
    repo = _installer_tree(tmp_path, *stems)
    _seed_a_neighbour(tmp_path)

    result = _run_installer(repo, tmp_path)

    assert result.returncode != 0
    assert expected in result.stderr
    kids = _installed(tmp_path)
    assert len(kids) == 2, (
        f"the fixture's two add-ins directories should both still exist, found {kids}; "
        "a deleted directory would make the next assertion vacuous"
    )
    assert all(names == [NEIGHBOUR] for names in kids.values()), (
        "the script installed something, or removed the add-ins that were already there"
    )


def test_the_install_script_refuses_a_manifest_that_is_not_a_file(
    tmp_path: Path,
) -> None:
    """A directory called `*.manifest` matches the glob and would name the add-in.

    The glob does not stat, so without this check a lone ``Bogus.manifest/`` counts as
    the one manifest and installs under ``Bogus``, with no manifest for Fusion to read.
    A dangling symlink escapes the same way; ``-f`` refuses both.
    """
    repo = _installer_tree(tmp_path)
    (repo / "addon" / "Bogus.manifest").mkdir()
    _seed_a_neighbour(tmp_path)

    result = _run_installer(repo, tmp_path)

    assert result.returncode != 0
    assert "Bogus.manifest" in result.stderr, result.stderr


@pytest.mark.skipif(
    os.name == "nt",
    reason="making a symlink on Windows needs a privilege the CI account lacks",
)
def test_the_install_script_refuses_a_dangling_manifest_symlink(
    tmp_path: Path,
) -> None:
    """A symlink to nowhere is not a regular file, so ``-f`` refuses it by name.

    The glob does not stat, so a ``Ghost.manifest`` pointing at a missing path counts as
    the one manifest until the check below the count refuses it. This is the half of the
    docstring above that runs on POSIX only.
    """
    repo = _installer_tree(tmp_path)
    _seed_a_neighbour(tmp_path)
    (repo / "addon" / "Ghost.manifest").symlink_to(repo / "gone")

    result = _run_installer(repo, tmp_path)

    assert result.returncode != 0
    assert "Ghost.manifest" in result.stderr, result.stderr
    kids = _installed(tmp_path)
    assert len(kids) == 2, kids
    assert all(names == [NEIGHBOUR] for names in kids.values()), (
        "the script installed under a name no manifest declared"
    )


def _unmarked_mentions(text: str) -> list[str]:
    """Lines of *text* that spell the add-in's name without saying they meant to.

    ``name-ok:`` is the escape hatch for a mention that is deliberately not a copy of
    the name - a migration note, a path, a URL - so closing the class does not mean
    deleting information to get a suite green.
    """
    return [
        line
        for line in text.splitlines()
        if ADD_IN_NAME in line and "name-ok:" not in line
    ]


def test_the_install_script_never_spells_the_add_ins_name() -> None:
    """The name has one source: the manifest. A comment is a copy too.

    The behavioural tests only read the script's output, so a hardcoded name in a
    comment is invisible to them - which is how `line 2` survived the first fix. This
    is the only assertion that closes that class, and it cannot see whether the script
    runs, which is why it sits beside the tests that do.
    """
    script = (REPO_ROOT / "scripts" / "install-addon.sh").read_text(encoding="utf-8")

    assert _unmarked_mentions(script) == [], (
        f"scripts/install-addon.sh spells {ADD_IN_NAME!r} again on "
        f"{_unmarked_mentions(script)!r}; the name must come from the manifest. A "
        "deliberate mention is marked `name-ok:` on its own line."
    )
    assert _unmarked_mentions(f"# name-ok: moved from {ADD_IN_NAME}\n") == []
    assert _unmarked_mentions(f"# installing into {ADD_IN_NAME}\n") != []


def test_the_install_script_reinstalls_over_an_existing_install(tmp_path: Path) -> None:
    """The second run must go through the removal path, not fail on an existing link.

    That path is the only destructive line in the script, and a fresh ``tmp_path`` per
    test never reached it. ``ln -s`` onto an existing entry fails, so a removed or
    broken removal branch turns the second run red here rather than on a developer's
    machine.
    """
    repo = _installer_tree(tmp_path, ADD_IN_NAME)
    _seed_a_neighbour(tmp_path)
    first = _run_installer(repo, tmp_path)
    assert first.returncode == 0, first.stderr

    second = _run_installer(repo, tmp_path)

    assert second.returncode == 0, second.stderr
    assert "Removing existing installation" in second.stdout, (
        "the second run did not go through the removal path; this test would pass "
        "without exercising the one destructive line in the script"
    )
    kids = _installed(tmp_path)
    assert len(kids) == 2, kids
    assert all(NEIGHBOUR in names for names in kids.values()), (
        "the removal took an add-in that was already there, so it removed more than "
        "the install it was replacing"
    )
    installed = {
        path: sorted(set(names) - {NEIGHBOUR})
        for path, names in kids.items()
        if set(names) - {NEIGHBOUR}
    }
    assert len(installed) == 1, installed
    (add_ins,) = installed
    assert installed[add_ins] == [ADD_IN_NAME]
    assert (add_ins / ADD_IN_NAME / f"{ADD_IN_NAME}.manifest").exists(), (
        "the entry is not a link to the add-in's own directory"
    )


@pytest.mark.skipif(
    os.name == "nt",
    reason="Git Bash copies instead of linking, so there is no dangling link to make",
)
def test_the_install_script_replaces_a_link_whose_target_is_gone(
    tmp_path: Path,
) -> None:
    """`[ -L "$TARGET" ]` is the only half of the removal test that a live link misses.

    A developer who moves or renames the checkout leaves exactly this: a symlink in
    AddIns pointing at a path that no longer exists. `[ -e ]` is false for it, so
    without the `-L` half the script skips the removal and `ln` then dies with "File
    exists".
    """
    repo = _installer_tree(tmp_path, ADD_IN_NAME)
    root = tmp_path / "root"
    for tail in (ADD_INS_TAIL, DARWIN_ADD_INS_TAIL):
        target = root / tail / ADD_IN_NAME
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(tmp_path / "moved-away")

    result = _run_installer(repo, tmp_path)

    assert result.returncode == 0, result.stderr
    assert "Removing existing installation" in result.stdout


@pytest.mark.skipif(os.name == "nt", reason="Git Bash copies instead of linking")
def test_the_install_is_a_live_link_to_the_add_on_directory(tmp_path: Path) -> None:
    """The script's purpose is that edits to addon/ reach Fusion without reinstalling.

    Nothing asserted that until now: the install tests accept a copy as readily as a
    link, because Git Bash produces a copy. On POSIX the entry must be a symlink that
    resolves to the add-on directory it was made from.
    """
    repo = _installer_tree(tmp_path, ADD_IN_NAME)
    result = _run_installer(repo, tmp_path)
    assert result.returncode == 0, result.stderr

    installed = {path: kids for path, kids in _installed(tmp_path).items() if kids}
    (add_ins,) = installed
    entry = add_ins / ADD_IN_NAME

    assert entry.is_symlink(), (
        "the install is a copy, so edits to addon/ would never reach Fusion; the "
        "script is documented to link"
    )
    assert entry.resolve() == (repo / "addon").resolve()


@pytest.mark.skipif(os.name != "nt", reason="pins the Windows behaviour")
def test_the_install_is_a_copy_on_windows(tmp_path: Path) -> None:
    """Git Bash's ``ln -s`` copies, which is the premise the ``-L`` test skips on.

    That skip is only honest while this holds: if a Windows image ever creates real
    links, the removal path's ``-L`` half becomes reachable here and
    ``test_the_install_script_replaces_a_link_whose_target_is_gone`` should stop
    skipping — which is what this test failing would tell you.
    """
    repo = _installer_tree(tmp_path, ADD_IN_NAME)
    result = _run_installer(repo, tmp_path)
    assert result.returncode == 0, result.stderr

    installed = {path: kids for path, kids in _installed(tmp_path).items() if kids}
    (add_ins,) = installed
    entry = add_ins / ADD_IN_NAME

    assert not entry.is_symlink(), (
        "Git Bash created a real link, so the -L branch of the removal path is "
        "reachable on this platform and its test should stop skipping"
    )
    assert not os.path.isjunction(entry), (
        "the entry is a junction, which reports as neither a symlink nor a copy; the "
        "-L branch is reachable through it"
    )
    assert entry.is_dir()


def test_a_document_naming_the_add_in_uses_its_name():
    pages = {
        "README.md": "Shift+S → Add-Ins → WrongName → Run\n"
        "cp -r addon …/API/AddIns/WrongName\n",
        "docs/OTHER.md": "Shift+S → Add-Ins → Run\n",
    }

    findings = _add_in_name_findings(pages, ADD_IN_NAME)

    assert any("README.md:1" in each for each in findings)
    assert any("README.md:2" in each for each in findings)
    assert not any("OTHER.md" in each for each in findings)


def test_the_documents_that_install_the_add_in_still_name_it():
    pages = {name: "nothing here\n" for name in ADD_IN_DOCUMENTS}
    pages["README.md"] = "Shift+S → Add-Ins → AutodeskFusionMCP → Run\n"

    missing = _documents_naming_the_add_in(pages)

    assert missing == ["devcontainer/README.md"]


def test_every_document_naming_the_add_in_uses_its_name():
    """The copies of the name the suite can read, and only one of them is functional.

    Fusion loads ``<name>.py`` beside ``<name>.manifest``, so those two are one
    identity; the install script and the two pages are the copies a reader follows
    afterwards.  A rename that carries four of five leaves someone hunting a folder
    that is not there.

    The script prints the name more often than this reads it - the ``TARGET`` it
    installs into and the instruction it echoes are checked here, and
    ``test_the_install_script_never_spells_the_add_ins_name`` covers a mention in the
    script's own text - so the claim here is about the copies a reader follows, not
    every occurrence.

    The sweep reads tracked markdown, so a new page is covered the moment it exists, and
    README plus devcontainer/README.md must keep naming the add-in - otherwise a rename
    could quietly delete the mentions instead of updating them.
    """
    pages = {
        relative: (REPO_ROOT / relative).read_text(encoding="utf-8")
        for relative in _tracked_markdown(exclude=HISTORY_DOCUMENTS)
    }
    findings = _add_in_name_findings(pages, ADD_IN_NAME)
    missing = _documents_naming_the_add_in(pages)

    assert findings == [], (
        "a document calls the add-in something other than its manifest name: "
        + "; ".join(findings)
        + ". A dialog button (Run, Stop, Add) is not read as a name."
    )
    assert missing == [], (
        "these documents no longer name the add-in at all, so the check would pass "
        f"vacuously: {missing}"
    )


def test_a_path_naming_the_manifest_file_still_calls_the_add_in_by_name():
    """`AddIns/AutodeskFusionMCP.manifest` names the add-in, not a differently-named
    one."""
    text = (
        "copy it to AddIns/AutodeskFusionMCP.manifest, "
        "beside AddIns/AutodeskFusionMCP.py\n"
    )

    assert _add_in_name_claims(text) == [
        (1, "AutodeskFusionMCP"),
        (1, "AutodeskFusionMCP"),
    ]


def test_the_dialog_entry_is_read_through_ascii_arrows_too():
    """The repo writes the same instruction with `>` in places; that is not a name."""
    for arrow in ("→", "->", ">"):
        assert _add_in_name_claims(f"Shift+S → Add-Ins {arrow} OtherTab\n") == [
            (1, "OtherTab")
        ]


def test_the_dialog_button_skip_list_is_exactly_the_buttons():
    """A wider skip list silences a name with no test noticing; pin it."""
    assert {"Run", "Stop", "Add"} == DIALOG_BUTTONS


def test_the_build_maps_the_add_on_into_the_package():
    """The wheel ships the add-in, so a tag install can put it into Fusion.

    `addon/` lives outside `src/`, so a plain `packages.find` never sees it: the two
    `package-dir` entries are what put its files in the wheel, and dropping either
    ships a wheel whose `--install-addon` refuses as "a checkout".
    """
    tool = _pyproject()["tool"]["setuptools"]

    assert tool["package-dir"]["autodesk_fusion_mcp.addon"] == "addon"
    assert tool["package-dir"]["autodesk_fusion_mcp.addon.server"] == "addon/server"
    assert "autodesk_fusion_mcp.addon" in tool["packages"]
    assert "autodesk_fusion_mcp.addon.server" in tool["packages"]
    assert tool["package-data"]["autodesk_fusion_mcp.addon"] == ["*.manifest"]


def test_every_package_under_src_is_listed_explicitly():
    """`packages` replaced `packages.find`, so a new top-level package ships nothing
    until it is listed here - a silent omission, not a build error."""
    listed = set(_pyproject()["tool"]["setuptools"]["packages"])
    under_src = {
        ".".join(path.parent.relative_to(REPO_ROOT / "src").parts)
        for path in (REPO_ROOT / "src").rglob("__init__.py")
    }

    assert under_src - listed == set(), (
        "these packages exist under src/ but are not in [tool.setuptools] packages, so "
        "they would ship in no artifact"
    )


def _add_on_packages() -> set[str]:
    """Every package under `addon/`, named as setuptools sees it in the wheel.

    A package is a directory holding an `__init__.py`; the add-on's root holds none,
    which is why `pyproject.toml` maps it for data rather than listing it as one.  The
    tree decides, so renaming `server/` fails here instead of only at build time.
    """
    root = REPO_ROOT / "addon"
    return {
        "autodesk_fusion_mcp.addon." + ".".join(init.parent.relative_to(root).parts)
        for init in root.rglob("__init__.py")
        if init.parent != root
    }


def test_the_add_on_subpackages_are_the_ones_on_disk():
    """`autodesk_fusion_mcp.addon` has no `__init__.py`; every directory that has one
    is a
    package, and a package the build never sees ships in no artifact."""
    listed = set(_pyproject()["tool"]["setuptools"]["packages"])
    mapped = {name for name in listed if name.startswith("autodesk_fusion_mcp.addon.")}

    assert mapped == _add_on_packages(), (
        "the packages under addon/ are the ones holding an __init__.py, and each must "
        "be in [tool.setuptools] packages"
    )
    assert not (REPO_ROOT / "addon" / "__init__.py").exists(), (
        "the add-on root is mapped for package-data, not as a package, because it has "
        "no __init__.py; adding one changes what the wheel ships"
    )


def test_include_package_data_is_not_set():
    """Turning it on changes what ships, from a setting nobody re-reads; the two
    package-dir entries are the whole claim about the add-in's files."""
    tool = _pyproject()["tool"]["setuptools"]

    assert "include-package-data" not in tool


RELEASE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release.yml"

RELEASE_CHECK = "uv run --no-project python scripts/check_artifacts_ship_addon.py dist"
"""The exact command the release runs, and the one CONTRIBUTING.md must spell.

One line, so the comparison is text against text: a command wrapped across two lines
reads as undocumented, which is why the document carries it unbroken.  It names the
``dist`` directory rather than ``dist/*.whl dist/*.tar.gz``, because a shell that does
not expand the glob - PowerShell and cmd on this project's primary OS - would hand the
literal pattern to the check and have it refused.
"""

TAG_VERSION_STEP = "Check the tag names the tree's version"
TAG_VERSION_EXTRACT = (
    "version=$(sed -n '/^\\[project\\]/,/^\\[/s/^version = \"\\(.*\\)\"$/\\1/p' "
    "pyproject.toml)"
)
TAG_VERSION_PRESENT = (
    '[ -n "$version" ] || { '
    "echo 'pyproject.toml has no version = \"...\" line under [project]'; exit 1; }"
)
TAG_VERSION_COMPARE = '[ "v$version" = "$GITHUB_REF_NAME" ] || {'
TAG_VERSION_REFUSAL = (
    'echo "tag $GITHUB_REF_NAME does not name the tree\'s version $version"; exit 1; }'
)
"""The release's tag-version guard, one constant per shell line, so the workflow
and its drift guard name the same text."""


def _release_workflow() -> str:
    """The release workflow without comment lines, so comments cannot satisfy guards."""
    return "\n".join(
        line
        for line in RELEASE_WORKFLOW.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )


def test_the_release_checks_that_both_artifacts_ship_the_add_in():
    """The wheel's add-in copy is the parcel; a release that ships without it looks
    identical from the outside, so the check runs before publish and is documented."""
    workflow = _release_workflow()
    contributing = (REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")

    assert RELEASE_CHECK in workflow
    assert RELEASE_CHECK in contributing, (
        "CONTRIBUTING must name the exact command release.yml runs, so a maintainer "
        "can check a local build with it"
    )
    build = workflow.index("uv build")
    assert build < workflow.index(RELEASE_CHECK) < workflow.index("gh release create")


ADD_ON_ZIP = "assets/AutodeskFusionMCP-${GITHUB_REF_NAME}.zip"
"""The Community Store zip's path in the release job, named after the pushed tag."""


def test_the_release_builds_checks_and_attaches_the_community_store_zip():
    """Community Store installs from a release zip; without it there is no Store
    install action, and a zip built from any set but the tracked add-in files would
    ship a broken add-in.  The zip stays out of dist/, because pypi-publish uploads
    every file there and refuses a non-distribution."""
    workflow = _release_workflow()
    contributing = (REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")

    build = workflow.index("scripts/build_addon_zip.py")
    check = workflow.index("scripts/check_artifacts_ship_addon.py", build)
    publish = workflow.index("gh release create")
    pypi = workflow.index("uses: pypa/gh-action-pypi-publish@")
    attest = workflow.index("uses: actions/attest-build-provenance@")
    assert workflow.index(RELEASE_CHECK) < build
    assert workflow.index("uv build") < build < check < pypi
    assert check < attest < publish
    assert 'zip="assets/AutodeskFusionMCP-${GITHUB_REF_NAME}.zip"' in workflow, (
        "the zip path must be built and attached under the tag's name"
    )
    assert 'scripts/build_addon_zip.py --tag "${GITHUB_REF_NAME}" "$zip"' in workflow, (
        "the zip build must refuse a tag that is not the manifest's version"
    )
    assert 'scripts/check_artifacts_ship_addon.py "$zip"' in workflow
    assert f'"{ADD_ON_ZIP}"' in workflow[publish:], (
        "the zip must be attached to the release itself"
    )
    assert (
        'subject-path: "dist/*.whl, dist/*.tar.gz, assets/AutodeskFusionMCP-*.zip"'
        in workflow
    )
    assert "dist/AutodeskFusionMCP" not in workflow
    assert "scripts/build_addon_zip.py" in contributing
    normalized = " ".join(contributing.split())
    assert (
        "it is `gh release create` with the wheel, the sdist, `sbom.cdx.json`, "
        "`provenance.sigstore.json` and the Community Store zip "
        "`AutodeskFusionMCP-vX.Y.Z.zip` — the five assets a tag is meant to carry"
    ) in normalized


SBOM_STEP = "Generate SBOM (CycloneDX)"
SBOM_EXPORT = (
    "uv export --frozen --no-hashes --no-dev --no-emit-project "
    "--format requirements-txt -o /tmp/req.txt"
)
CYCLONEDX_BOM_VERSION = "9.0.2"
SBOM_UVX = (
    f"uvx --from cyclonedx-bom=={CYCLONEDX_BOM_VERSION} "
    "cyclonedx-py requirements /tmp/req.txt"
)
SBOM_CHECK = (
    "uv run --no-project python scripts/check_sbom.py assets/sbom.cdx.json /tmp/req.txt"
)


def _sbom_checker():
    """Load `scripts/check_sbom.py` by path, since `scripts/` is not a package."""
    path = REPO_ROOT / "scripts" / "check_sbom.py"
    spec = importlib.util.spec_from_file_location("check_sbom_packaging", path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_release_sbom_is_runtime_only_and_checked():
    """The release SBOM describes the wheel's runtime dependencies, not the
    development environment.  The export must exclude the dev group and the project
    itself (whose ``-e .`` line CycloneDX turns into an ``unknown`` component), the
    CycloneDX version must be pinned to the exact expected release, and the generated
    SBOM must pass the contents check before it is published."""
    step = _release_step_lines(SBOM_STEP)
    assert step, "release.yml has no SBOM step"
    text = "\n".join(step)
    assert SBOM_EXPORT in text, (
        "the SBOM export must select only runtime dependencies: "
        "--no-dev --no-emit-project"
    )
    assert "grep" not in text, "the SBOM step must not filter the export with grep"
    assert text.count("cyclonedx-bom") == 1
    uvx_matches = re.findall(r"uvx --from (\S+)", text)
    assert uvx_matches == [f"cyclonedx-bom=={CYCLONEDX_BOM_VERSION}"], (
        "the CycloneDX generator must be pinned exactly once to "
        f"{CYCLONEDX_BOM_VERSION}, found {uvx_matches}"
    )
    assert SBOM_UVX in text
    assert "--output-format JSON -o assets/sbom.cdx.json" in text
    assert text.count("cyclonedx-py") == 1
    assert text.count("uvx") == 1
    assert SBOM_CHECK in text
    assert text.index(SBOM_EXPORT) < text.index(SBOM_UVX)
    assert text.index(SBOM_UVX) < text.index(SBOM_CHECK)

    workflow = _release_workflow()
    sbom = workflow.index(f"- name: {SBOM_STEP}")
    assert sbom < workflow.index("uses: actions/attest-build-provenance@")
    assert sbom < workflow.index("uses: pypa/gh-action-pypi-publish@")
    assert sbom < workflow.index("gh release create")

    # Run the export here: a lock that reintroduced a dev package or the project's
    # editable line would still satisfy the workflow text above only if the command
    # were changed; this pins what the command actually emits on this tree.
    completed = subprocess.run(
        [
            "uv",
            "export",
            "--frozen",
            "--no-hashes",
            "--no-dev",
            "--no-emit-project",
            "--format",
            "requirements-txt",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    checker = _sbom_checker()
    pinned, findings = checker.requirement_pins(completed.stdout)
    assert findings == [], findings
    assert not any(line.startswith("-") for line in completed.stdout.splitlines()), (
        "the runtime export must not emit an option line such as -e ."
    )
    assert {"anyio", "click", "jsonschema", "mcp"} <= pinned.keys()
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
    forbidden = checker.forbidden_names(_pyproject(), lock)
    assert not (pinned.keys() & forbidden), (
        f"dev closure leaked into the runtime export: "
        f"{sorted(pinned.keys() & forbidden)}"
    )
    closure = checker.runtime_names(_pyproject(), lock)
    assert set(pinned) == closure, (
        "the export must equal uv.lock's runtime closure: "
        f"{sorted(set(pinned) ^ closure)}"
    )


def _release_step_lines(name: str) -> list[str]:
    """The lines of release.yml's ``- name: <name>`` step, header to the next step."""
    return _step_lines(_release_workflow().splitlines(), name, "- ")


def _release_job_preamble() -> list[str]:
    """The ``release`` job's header lines from its name to its ``steps:`` key."""
    lines = _release_workflow().splitlines()
    start = next(
        (i for i, line in enumerate(lines) if line.strip() == "release:"), None
    )
    if start is None:
        return []
    end = next(
        (
            i
            for i, line in enumerate(lines[start + 1 :], start + 1)
            if line.strip() == "steps:"
        ),
        None,
    )
    return lines[start:end] if end is not None else []


def _run_tag_guard(
    cwd: Path, ref: str | None = None, script: str | None = None
) -> subprocess.CompletedProcess:
    """Run the guard (or one extraction command) in *cwd*, optionally with a ref."""
    guard_lines = (
        TAG_VERSION_EXTRACT,
        TAG_VERSION_PRESENT,
        TAG_VERSION_COMPARE,
        TAG_VERSION_REFUSAL,
    )
    env = dict(os.environ)
    if ref is not None:
        env["GITHUB_REF_NAME"] = ref
    return subprocess.run(
        [_bash(), "-c", script if script is not None else "\n".join(guard_lines)],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def test_the_release_refuses_a_tag_that_does_not_name_the_tree_version(
    tmp_path: Path,
):
    """A v* tag publishes the tree, so its name must match pyproject's version; the
    guard runs before setup/build and its extraction reads the value the suite sees."""
    workflow = _release_workflow()
    contributing = (REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    guard_lines = (
        TAG_VERSION_EXTRACT,
        TAG_VERSION_PRESENT,
        TAG_VERSION_COMPARE,
        TAG_VERSION_REFUSAL,
    )

    step = _release_step_lines(TAG_VERSION_STEP)
    assert step, "release.yml has no tag-version guard step"
    stripped = [line.strip() for line in step]
    assert "run: |" in stripped, "the guard step must be a run step"
    run = stripped.index("run: |")
    script = [line for line in stripped[run + 1 :] if line]
    assert script == list(guard_lines), (
        f"the guard step must execute exactly the guarded lines, got {script}"
    )

    preamble = _release_job_preamble()
    assert preamble and preamble[0].strip() == "release:", (
        "release.yml has no release job header"
    )
    disarmed = [
        line.strip()
        for line in preamble + step
        if line.strip().startswith(("if:", "continue-on-error:"))
    ]
    assert disarmed == [], f"the tag-version guard must not be conditional: {disarmed}"

    checkout = workflow.index("uses: actions/checkout@")
    guard = workflow.index(f"- name: {TAG_VERSION_STEP}")
    setup_uv = workflow.index("uses: astral-sh/setup-uv@")
    build = workflow.index("uv build")
    assert checkout < guard < setup_uv < build

    extracted = _run_tag_guard(
        REPO_ROOT, script=f"{TAG_VERSION_EXTRACT}; printf '%s' \"$version\""
    )
    assert extracted.returncode == 0, extracted.stderr
    expected = _pyproject()["project"]["version"]
    assert extracted.stdout == expected, (
        "the workflow's version extraction must read the version tests see in "
        f"pyproject.toml: expected {expected!r}, got {extracted.stdout!r}"
    )

    positive = _run_tag_guard(REPO_ROOT, ref=f"v{expected}")
    assert positive.returncode == 0, positive.stdout
    assert positive.stdout == ""

    mismatch = f"v{expected}-scratch"
    refused = _run_tag_guard(REPO_ROOT, ref=mismatch)
    assert refused.returncode != 0
    assert f"tag {mismatch} does not name the tree's version {expected}" in (
        refused.stdout
    )

    scoped = tmp_path / "scoped"
    scoped.mkdir()
    (scoped / "pyproject.toml").write_text(
        '[project]\nversion = "1.2.3"\n\n[tool.other]\nversion = "9.9.9"\n',
        encoding="utf-8",
    )
    chosen = _run_tag_guard(
        scoped, script=f"{TAG_VERSION_EXTRACT}; printf '%s' \"$version\""
    )
    assert chosen.returncode == 0, chosen.stderr
    assert chosen.stdout == "1.2.3"

    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "pyproject.toml").write_text('[project]\nname = "x"\n', encoding="utf-8")
    unreadable = _run_tag_guard(empty, ref=f"v{expected}")
    assert unreadable.returncode != 0
    assert 'pyproject.toml has no version = "..." line under [project]' in (
        unreadable.stdout
    )

    normalized = " ".join(contributing.split())
    assert "refuses a tag that does not name the tree's version" in normalized


def test_the_readme_puts_community_store_above_the_pinned_uvx_install():
    """Community Store installs and updates the add-in without a shell; uvx installs a
    pin.  A reader needs both, in that order, with the source to add."""
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    community = readme.index("### Option A: Community Store")
    uvx = readme.index("### Option B: uvx")
    quick_end = readme.index("## What it can do")

    assert quick_end > uvx > community
    quick = readme[community:quick_end]
    assert "Open **Sources**" in quick
    assert "`shinobi81`" in quick
    assert "`https://github.com/shinobi81/autodesk-fusion-mcp`" in quick
    assert "choose **Install**" in quick
    assert "named `AutodeskFusionMCP`" in quick
    assert "updates from Community Store" in " ".join(readme.split())


def test_the_readme_whats_new_block_names_the_release_and_its_date():
    """The What's new block is replaced each release, so it must name the current one.

    A block with no version or date is indistinguishable from the previous release's,
    and the README would quietly describe the wrong release.  The version comes from
    pyproject.toml and the date from CHANGELOG.md's heading for it, so the front page,
    the package and the changelog move together; both are read from an anchored heading
    so a stale version mentioned elsewhere in the section cannot pass.
    """
    release = _pyproject()["project"]["version"]
    changelog = CHANGELOG.read_text(encoding="utf-8")
    dated = re.compile(
        DATED_HEADING.format(release=re.escape(release)), re.MULTILINE
    ).search(changelog)
    assert dated, f"CHANGELOG.md has no dated heading for {release}"
    released = dated.group(1)

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    heading = "## What's new"
    start = readme.find(heading)
    assert start != -1, f"README.md has no `{heading}` section"
    end = readme.find("\n## ", start + len(heading))
    section = readme[start : end if end != -1 else len(readme)]

    expected = f"### {release} — {released}"
    assert re.search(rf"^{re.escape(expected)}$", section, re.MULTILINE), (
        f"README.md's What's new block must carry `{expected}` - the version from "
        "pyproject.toml and the date from CHANGELOG.md's heading for it; replace the "
        "block each release"
    )


CAPTURE_BUDGET_BYTES = 2_000_000


def _gif_image_count(payload: bytes) -> int:
    """Count the image descriptors in a GIF, enough to tell still from animated.

    Walks the block structure instead of importing an image library: header, logical
    screen descriptor, optional colour tables, extensions and image blocks until the
    trailer.
    """
    if not payload.startswith((b"GIF87a", b"GIF89a")) or len(payload) < 13:
        return 0
    packed = payload[10]
    index = 13
    if packed & 0x80:
        index += 3 * (2 ** ((packed & 0x07) + 1))

    def skip_sub_blocks(pos: int) -> int | None:
        while pos < len(payload):
            size = payload[pos]
            pos += 1
            if size == 0:
                return pos
            pos += size
        return None

    count = 0
    while index < len(payload):
        marker = payload[index]
        if marker == 0x3B:
            break
        if marker == 0x21:
            if index + 2 > len(payload):
                break
            next_index = skip_sub_blocks(index + 2)
            if next_index is None:
                break
            index = next_index
            continue
        if marker == 0x2C:
            if index + 10 > len(payload):
                break
            count += 1
            packed = payload[index + 9]
            index += 10
            if packed & 0x80:
                index += 3 * (2 ** ((packed & 0x07) + 1))
            if index >= len(payload):
                break
            index += 1  # LZW minimum code size
            next_index = skip_sub_blocks(index)
            if next_index is None:
                break
            index = next_index
            continue
        break
    return count


def test_the_gif_frame_counter_tells_a_still_gif_from_the_animated_capture():
    """The frame count must reject a static placeholder, not just check the magic."""
    still = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")
    animated = base64.b64decode(
        "R0lGODlhAQABAPAAAP8AAAAAACH/C05FVFNDQVBFMi4wAwEAAAAh+QQAAAAAACwAAAAAAQABAAACAkQBACH5B"
        "AAKAAAALAAAAAABAAEAgAAA/wAAAAICRAEAOw=="
    )

    assert _gif_image_count(still) == 1
    assert _gif_image_count(animated) == 2


def test_the_readme_links_a_local_gif_capture_at_most_two_megabytes():
    """The front page shows the thing working, and the asset stays in the repo.

    A GIF is the format the issue asks for (at most 2,000,000 bytes, no audio); its
    bytes live in the repository so a reader on GitHub sees it (relative links match
    the rest of the README), and the link sits above What's new, under the one-line
    description.  The badge URLs are remote images and are not the capture.
    """
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    images = [
        path
        for path in re.findall(r"!\[[^\]]*\]\(([^)]+)\)", readme)
        if not path.startswith(("http://", "https://"))
    ]
    assert images, "README.md links no local capture image"
    target = images[0]

    assert target.startswith("docs/images/"), (
        f"the front-page capture lives under docs/images/, not {target}"
    )
    assert readme.index(f"]({target})") < readme.index("## What's new"), (
        "the capture must sit above What's new, directly under the description"
    )
    capture = REPO_ROOT / target
    assert capture.is_file(), f"README.md links {target}, which is not in the repo"
    payload = capture.read_bytes()
    assert payload.startswith((b"GIF87a", b"GIF89a")), (
        f"{target} is not a GIF; the capture is expected to be an animated GIF"
    )
    frames = _gif_image_count(payload)
    assert frames >= 2, (
        f"{target} has {frames} GIF frame(s); the capture is an animated demonstration"
    )
    assert len(payload) <= CAPTURE_BUDGET_BYTES, (
        f"{target} is {len(payload)} bytes; the capture budget is "
        f"{CAPTURE_BUDGET_BYTES} bytes (2 MB)"
    )


SECURITY_POLICY = REPO_ROOT / "SECURITY.md"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"

SYNC_DOCUMENTS = ("AGENTS.md", "CONTRIBUTING.md", "README.md", "docs/TESTING.md")
"""Markdown documents that tell someone to run `uv sync`, so each is read by name.

by name, not only by discovery, for the reason `GATE_DOCUMENTS` gives: a page that
stopped showing the command would otherwise leave the check with nothing to read.
"""

SYNC_LINE = re.compile(r"^\s*(?:-\s+)?(?:run:\s+)?uv sync\b")
"""A line that *invokes* `uv sync` - not one that names it in a table or sentence.

Anchored at the line's start, so prose survives: `README.md`'s "os error 32 during
`uv sync`" table cell and `AGENTS.md`'s "do not run `uv sync` while an MCP server is
running" are mentions, not instructions.  A *prefixed* invocation (`uv lock && uv
sync`) is deliberately out of scope; it would read as a mention and, if the page lost
its plain line, would be reported as no longer showing the command.
"""

DATED_HEADING = r"^## \[{release}\] - (\d{{4}}-\d{{2}}-\d{{2}})$"
"""The shape every changelog entry uses: the version and an ISO date, on one line."""


def _workflow_names() -> list[str]:
    """The workflow files, relative to the repository root."""
    return [
        path.relative_to(REPO_ROOT).as_posix()
        for path in sorted(WORKFLOWS.glob("*.y*ml"))
    ]


def _sync_lines(text: str) -> list[tuple[int, str]]:
    """The `(line number, line)` pairs of *text* that invoke `uv sync`."""
    return [
        (number, line.strip())
        for number, line in enumerate(text.splitlines(), 1)
        if SYNC_LINE.match(line)
    ]


def _sync_offenders(text: str) -> list[tuple[int, str]]:
    """The syncs in *text* that do not assert the lock.

    The flags are read as *tokens*, after the comment is cut off: `run: uv sync --dev  #
    add --locked later` invokes an unlocked sync, and a substring test would let the
    comment satisfy it.
    """
    offenders = []
    for number, line in _sync_lines(text):
        command = line.split("#", 1)[0]
        arguments = command.split("uv sync", 1)[1].split()
        if "--locked" not in arguments or "--frozen" in arguments:
            offenders.append((number, line))
    return offenders


def _supported_versions(text: str | None = None) -> list[tuple[str, str]]:
    """The `(version, supported)` rows of `SECURITY.md`'s table, in file order."""
    if text is None:
        text = SECURITY_POLICY.read_text(encoding="utf-8")
    rows = re.findall(
        r"^\|\s*([^|]+?)\s*\|\s*(Yes|No)\s*\|\s*$",
        text,
        re.MULTILINE,
    )
    assert rows, "SECURITY.md has no '| version | Yes/No |' table to read"
    return rows


def test_the_supported_version_table_names_the_release_being_cut():
    """`SECURITY.md` answers "is my version supported?" for every reader who asks.

    It said `0.3.x` from 0.4.0 until 0.8.1 - five minors - so every reader of the
    current release was told their own version was unsupported, and `llms.txt` routes
    that question here.  Same shape as the README pins: the release moves it, and this
    fails when it does not.

    Both rows are read: the cases an assertion on the Yes row alone would miss are a
    *gap* - a table supporting `0.8.x` while refusing everything below `0.7`, which
    leaves 0.7 unaddressed - and an over-refusal, `0.8.x` with `< 0.9`.

    The `major.minor` formula encodes this project's pre-1.0 semantics, where a 0.x
    minor is where breaks land, so exactly one series is supported and a
    patch-granular policy (`< 0.8.1`) is refused on purpose.  At 1.0.0 the formula would
    demand `1.0.x` where `1.x` is the conventional answer, and both rows should be
    changed deliberately then rather than discovered here.
    """
    series = ".".join(_pyproject()["project"]["version"].split(".")[:2])
    answers = _supported_versions()
    supported = [version for version, answer in answers if answer == "Yes"]
    refused = [version for version, answer in answers if answer == "No"]

    assert supported == [f"{series}.x"], (
        f"SECURITY.md must support {series}.x and nothing else, but its Yes row reads "
        f"{supported}; the tag being cut is the version a report is about"
    )
    assert refused == [f"< {series}"], (
        f"SECURITY.md must refuse everything below {series}, but its No row reads "
        f"{refused}; a version in neither row is one the policy does not answer for"
    )


def test_every_sync_asserts_the_lock_is_current():
    """`--frozen` installs whatever the lock says; `--locked` fails when it is stale.

    The release PR moves `pyproject.toml` and `uv.lock`, and nothing compares the two:
    a lock left at the previous version installs cleanly and every job stays green.  So
    the sync is the guard, and it has to be the asserting flag.

    Every tracked markdown page is swept as well as every workflow, because a new page
    saying `uv sync --frozen` must be read the moment it exists - the sweep the ruff,
    pin and add-in-name guards all use.  `SYNC_DOCUMENTS` is the other half: the pages
    it names must still *show* the command, or the check has nothing to read and passing
    over nothing is not passing.
    """
    documents = {
        relative: (REPO_ROOT / relative).read_text(encoding="utf-8")
        for relative in _tracked_markdown(exclude=HISTORY_DOCUMENTS)
    }
    workflows = {
        relative: (REPO_ROOT / relative).read_text(encoding="utf-8")
        for relative in _workflow_names()
    }

    silent = [
        relative for relative in SYNC_DOCUMENTS if not _sync_lines(documents[relative])
    ]
    assert not silent, (
        "these documents no longer show a `uv sync` command, so this guard would pass "
        "over them silently: " + ", ".join(silent)
    )
    assert any(_sync_lines(text) for text in workflows.values()), (
        "no workflow runs `uv sync` any more, so nothing in CI asserts the lock"
    )
    offenders = [
        f"{relative}:{number}: {line}"
        for relative, text in {**workflows, **documents}.items()
        for number, line in _sync_offenders(text)
    ]
    assert not offenders, (
        "every sync must pass --locked (asserting the lock matches pyproject.toml) "
        "and not --frozen (which installs from a stale lock happily): "
        + "; ".join(offenders)
    )


def test_the_changelog_opens_at_the_version_being_released():
    """Nothing read `CHANGELOG.md`'s content, so a wrong heading passed every gate.

    The test references to the file exist to *skip* it as history; the notes in it are
    never read back.  A release entry is immutable once tagged, so the version it claims
    has to be the one being cut, and it needs a date in the shape the file uses
    everywhere else.

    The date's *value* cannot be checked from here and is not claimed to be.  This file
    does not use an `## [Unreleased]` section, and adding one would fail the heading
    assertion rather than being tolerated silently.  The compare link is checked for its
    presence, not for its target.
    """
    release = _pyproject()["project"]["version"]
    headings = re.findall(
        r"^## \[([^\]]+)\]", CHANGELOG.read_text(encoding="utf-8"), re.MULTILINE
    )

    assert headings, "CHANGELOG.md has no '## [x.y.z]' headings"
    assert headings[0] == release, (
        f"CHANGELOG.md opens at {headings[0]} while pyproject says {release}; "
        "the entry being written is the release being cut"
    )
    dated = re.compile(DATED_HEADING.format(release=re.escape(release)), re.MULTILINE)
    assert dated.search(CHANGELOG.read_text(encoding="utf-8")), (
        f"CHANGELOG.md's {release} heading carries no '- YYYY-MM-DD' date in the shape "
        "every other entry uses"
    )
    assert f"[{release}]: " in CHANGELOG.read_text(encoding="utf-8"), (
        f"CHANGELOG.md has no compare link for {release}, so the entry points nowhere"
    )


def test_the_supported_rows_reader_takes_only_the_answer_column():
    """Hand-written rows, so a later edit to `SECURITY.md`'s table cannot change shape.

    The live file is read by the guard above; these fixtures pin what the reader takes
    from it - the two data rows, trimmed, and not the header or the rule beneath it.
    """
    table = (
        "| Version | Supported |\n"
        "| ------- | --------- |\n"
        "| 0.8.x   | Yes       |\n"
        "| < 0.8   | No        |\n"
    )

    assert _supported_versions(table) == [("0.8.x", "Yes"), ("< 0.8", "No")]


def test_a_mention_of_the_sync_is_not_an_invocation():
    """`README.md` says "os error 32 during `uv sync`" - prose, not a command.

    Both shapes are in the repository, so the anchor is pinned here rather than trusted:
    a table cell and a sentence stay out, and only the line that starts with the command
    comes back.
    """
    page = (
        "| `os error 32` during `uv sync` | stop the server first |\n"
        "- Never run `uv sync` while an MCP server is running.\n"
        "uv sync --dev --locked    # deps\n"
    )

    assert _sync_lines(page) == [(3, "uv sync --dev --locked    # deps")]


def test_a_comment_cannot_satisfy_the_flag():
    """`--locked` has to be an argument of the command, not a note on the same line."""
    assert _sync_offenders("run: uv sync --dev  # add --locked later\n"), (
        "a trailing comment satisfied the flag"
    )
    assert _sync_offenders("run: uv sync --dev --locked\n") == []
    assert _sync_offenders("run: uv sync --dev --locked --frozen\n"), (
        "--frozen must be an offender even beside --locked"
    )


def test_the_dated_heading_accepts_only_the_shape_every_entry_uses():
    """The date is checked for its shape; its value cannot be checked from here."""
    pattern = re.compile(DATED_HEADING.format(release=re.escape("0.8.1")), re.MULTILINE)

    assert pattern.search("## [0.8.1] - 2026-11-14")
    assert not pattern.search("## [0.8.1] - 14/11/2026")
    assert not pattern.search("## [0.8.1] - 2026-11-14 "), (
        "a trailing character must not slip past the end anchor"
    )
    assert not pattern.search("## [0.8.2] - 2026-11-14")


TOOL_CATALOGUES = {
    "AGENTS.md": (1, "Area"),  # | Area | `a`, `b`, ... |
    "docs/TOOLS.md": (0, "Tool"),  # | `tool` | description |
}
"""Documents that promise a catalogue of every tool: which cell holds the name, and the
header that opens the table it lives in.

``AGENTS.md`` said "Available tools (97)" and listed 96: ``list_edges`` was missing,
and nothing noticed, because no guard read the page.  The count in prose was never the
problem - the missing row was.

Everything here is narrow on purpose:

* the **column** matters - ``AGENTS.md`` indexes names in the second cell of a 17-row
  table, ``docs/TOOLS.md`` documents them in the first, and reading whole rows would
  let a description that mentions ``entityToken`` count as a tool;
* the **header** matters - ``docs/TOOLS.md`` also carries a legend table whose first
  cells are ``x``, ``y`` and ``z``, and those are not tools;
* the **section** matters - ``AGENTS.md`` names ``render_view`` again in its
  Response-shape prose, so reading the whole page would keep the guard green after its
  row was deleted.
"""

CATALOGUE_HEADING = "## Available tools"
"""Where ``AGENTS.md``'s catalogue starts; the next ``## `` ends it."""


def _catalogue_section(text: str) -> str:
    start = text.find(CATALOGUE_HEADING)
    if start == -1:
        return text
    end = text.find("\n## ", start + len(CATALOGUE_HEADING))
    return text[start : end if end != -1 else len(text)]


def _catalogue_names(text: str, column: int, header: str) -> set[str]:
    """Backticked identifiers in *column* of the tables opened by *header*."""
    names: set[str] = set()
    in_table = False
    for line in _catalogue_section(text).splitlines():
        if not line.startswith("|"):
            in_table = False
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if not in_table:
            # This row is the header of a new table: only tables that say "Tool" or
            # "Area" here hold tool names.
            in_table = bool(cells) and cells[0].lower() == header.lower()
            continue
        if len(cells) > column:
            names.update(re.findall(r"`([a-z][a-z0-9_]*)`", cells[column]))
    return names


@pytest.mark.parametrize("path, spec", TOOL_CATALOGUES.items())
def test_the_catalogue_lists_exactly_the_tools(path, spec):
    """Both directions: no tool without a row, no row without a tool.

    The first direction is the one that would have caught ``list_edges``; the second
    stops a row naming something that is not a tool, which is how a rename leaves a
    ghost that still reads as documentation.
    """
    from autodesk_fusion_mcp.tools import TOOLS

    column, header = spec
    text = (REPO_ROOT / path).read_text(encoding="utf-8")
    if path == "AGENTS.md":
        # Fail closed: a reworded heading would scope nothing, and the guard would
        # go back to accepting a row from any table on the page.
        assert CATALOGUE_HEADING in text, (
            f"{path} has no {CATALOGUE_HEADING!r} heading; the guard scopes to it"
        )
    names = {tool["name"] for tool in TOOLS}
    listed = _catalogue_names(text, column, header)

    assert not names - listed, (
        f"{path} documents no row for {sorted(names - listed)}. Every tool in "
        "tools.py needs a catalogue entry, or an agent reading the page cannot "
        "find it."
    )
    assert not listed - names, (
        f"{path} documents {sorted(listed - names)}, which are not tools. A "
        "renamed or deleted tool leaves a ghost row that reads as documentation."
    )


TOOL_TABLE = "| Tool | Description |\n| --- | --- |\n"
"""The shape ``docs/TOOLS.md`` uses, for the guard's own tests."""


def test_the_catalogue_guard_catches_a_missing_tool():
    """The guard's own test: one that cannot fail protects nothing."""
    text = TOOL_TABLE + "| `draw_circle` | a circle |\n"

    assert _catalogue_names(text, 0, "Tool") == {"draw_circle"}
    assert {"draw_circle", "draw_rectangle"} - _catalogue_names(text, 0, "Tool") == {
        "draw_rectangle"
    }


def test_the_catalogue_guard_catches_a_ghost_row():
    text = TOOL_TABLE + "| `draw_circle` | a circle |\n| `draw_rectangle` | boxed |\n"

    assert _catalogue_names(text, 0, "Tool") - {"draw_circle"} == {"draw_rectangle"}


def test_the_catalogue_guard_ignores_a_table_it_was_not_pointed_at():
    """``docs/TOOLS.md`` carries a legend whose first cells are ``x``, ``y``, ``z``."""
    text = TOOL_TABLE + "| `draw_circle` | a circle |\n"
    text += "\n| Axis | Direction |\n| --- | --- |\n| `x` | -X |\n"

    assert _catalogue_names(text, 0, "Tool") == {"draw_circle"}


def test_the_catalogue_guard_reads_only_the_catalogue_section():
    """A table after the section must not stand in for a row.

    The bait is a *table*, not prose: prose outside the section is already
    filtered by the `|` check, so a prose bait left this test green with the
    section logic deleted - which is what a first attempt at it did.
    """
    page = (
        "## Available tools\n\n| Area | Tools |\n| --- | --- |\n"
        "| Perception | `render_view` |\n\n## Response shape\n\n"
        "| Area | Tools |\n| --- | --- |\n| Other | `undo` |\n"
    )

    assert _catalogue_names(page, 1, "Area") == {"render_view"}


def test_the_catalogue_guard_reads_only_the_name_column():
    """A description mentioning a word in backticks is not a row."""
    page = TOOL_TABLE + "| `draw_circle` | sets `entityToken` on the body |\n"

    assert _catalogue_names(page, 0, "Tool") == {"draw_circle"}


def test_the_prose_tool_count_matches_the_registry():
    """Every surface that restates the tool count says the registry's number.

    The count is read from the registry rather than written down here.  #205 shipped
    with stale 101s in these files, because the registry went 101 -> 104 over three
    tasks while they still said 101 — so this paragraph does not restate the tally.  The
    interpolation fails the next tool; the "no other number" pass below catches a stale
    count in a sentence nobody thought to list, which a listed-strings guard missed.
    """
    from autodesk_fusion_mcp.tools import TOOLS

    count = len(TOOLS)
    surfaces = {
        "AGENTS.md": (f"({count} tools)", f"## Available tools ({count})"),
        "README.md": (
            f"{count} tools over the",
            f"{count} tools in",
        ),
        "docs/TOOLS.md": (f"All {count} tools this server exposes",),
        "llms.txt": (f"all {count} tools",),
        ".github/ISSUE_TEMPLATE/config.yml": (f"the {count} tools",),
        "addon/server/tools.py": (
            f"all {count} of them share",
            f"rather than {count} schema edits",
        ),
    }
    for path, needles in surfaces.items():
        text = (REPO_ROOT / path).read_text(encoding="utf-8")
        for needle in needles:
            assert needle in text, (path, needle)

        # Every "N tools" in the file, not only the strings listed above: a stale count
        # in a sentence nobody thought to list is exactly how llms.txt came to say 101
        # in one paragraph and 104 in another.  A file that mentions no count passes
        # silently, which is why the needles above stay.
        numbers = {int(n) for n in re.findall(r"(\d+) tools", text)}
        assert numbers <= {count}, (path, numbers)


def test_the_prose_group_count_matches_the_index():
    """``README.md`` advertises "N groups"; N is the rows of AGENTS.md's index."""
    section = _catalogue_section((REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8"))
    rows = [
        line
        for line in section.splitlines()
        if line.startswith("| ")
        and not line.startswith("| ---")
        and not line.startswith("| Area")
    ]
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert f"{len(rows)} groups" in readme, (len(rows), rows[:2])


# Assembled so this guard does not have to exempt its own file.
OLD_NAME = re.compile(r"fusion" + "360", re.IGNORECASE)
"""The identifiers this project carried: the module, the add-in folder and the slug."""

OLD_NAME_PROSE = re.compile("Fusion" + " " + "360")

_AUTODESK_OWNS = (
    "Autodesk Fusion 360/API",  # their install path, with the API tail
    "/Autodesk Fusion 360",  # the same path, written without it
    "FUSION_ROOT_NAME",  # the constant that spells their folder, once
    "formerly Fusion 360",  # the one historical note
)
#: Autodesk's own executable, bundle ids and product folder keep the retired
#: product spelling; they are not this project's identifiers and are assembled
#: here so this guard's own source does not trip it.
_AUTODESK_OWNED_SPELLINGS = (
    "fusion" + "360.exe",
    "com.autodesk.fusion" + "360",
    "com.autodesk.mas.fusion" + "360",
    "autodeskinc.fusion" + "360",
    "autodesk fusion " + "360",
)
"""The product's former marketing name, which is not always written as an identifier."""


def _tracked_text_files() -> list[Path]:
    """Every tracked file that decodes as text, repo-relative paths resolved.

    ``git ls-files`` for `_tracked_markdown`'s reason: the tracked set is what a reader
    can reach, and a glob would sweep the venv, `dist/` and the git-ignored scratch
    directories whose own notes legitimately discuss the old name.
    """
    listed = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=False,
    )
    assert listed.returncode == 0, (
        f"git ls-files failed ({listed.returncode}): {listed.stderr.decode().strip()}"
    )
    files = []
    for name in listed.stdout.decode().split("\0"):
        if not name:
            continue
        path = REPO_ROOT / name
        if not path.is_file() or b"\0" in path.read_bytes()[:4096]:
            continue
        files.append(path)
    return files


def test_the_old_name_survives_only_where_it_names_someone_else():
    """`autodesk-fusion-mcp` everywhere, but two survivors are not ours to rename.

    An upstream URL names another project (``faust-machines``), and `CHANGELOG.md` is a
    record of what shipped — its entries name the identifiers of their own release, and
    the entry documenting this rename has to name them to describe it.  Everything else
    is a miss that costs something real: `.github/CODEOWNERS` paths stop matching
    without an error, coverage's ``source=`` would cover nothing, and an install snippet
    would fetch a repository that no longer answers.
    """
    offenders = []
    for path in _tracked_text_files():
        relative = path.relative_to(REPO_ROOT).as_posix()
        for number, line in enumerate(
            path.read_text(encoding="utf-8", errors="replace").splitlines(), 1
        ):
            identifier = OLD_NAME.search(line)
            if not (identifier or OLD_NAME_PROSE.search(line)):
                continue
            if "faust-machines" in line:
                continue
            if "keep: former name" in line:
                # The one place a reader is told what to delete: a migration note
                # that cannot name the old add-in folder is not a note.
                continue
            if relative == "CHANGELOG.md":
                continue
            if identifier is None and any(marker in line for marker in _AUTODESK_OWNS):
                # Autodesk's name for their own folder, and one historical note -
                # neither is this project's name.  Narrow on purpose: a line that also
                # spells an old identifier is still a miss, or the install paths would
                # excuse the add-in folder they contain.
                continue
            if any(spelling in line.lower() for spelling in _AUTODESK_OWNED_SPELLINGS):
                # Fusion's own executable and bundle identifiers, not our old module
                # or add-in folder name.
                continue
            offenders.append(f"{relative}:{number}: {line.strip()[:70]}")

    assert offenders == [], (
        f"{len(offenders)} old-name occurrence(s) outside the allowlist: "
        + "; ".join(offenders[:10])
    )


# Both CLI guards live here, beside the artifact they report from, rather than with
# `TestCliSurface` in `tests/test_server_protocol.py` - that file holds the option
# surface and one `--version` run through `python -m`, while these pin the installed
# distribution against `pyproject.toml` and the fallback that keeps `--version` from
# raising when it can read no version.  `_pyproject()` lives here, and so does the habit
# of running a real command: `scripts/install-addon.sh` is executed above, through
# `_run_installer` against a fake HOME.  The review round on #260 declined the same
# move.
def test_cli_reports_the_packaged_version_without_starting_fusion(
    monkeypatch: pytest.MonkeyPatch,
):
    """The release check reads two things from one command, so it makes two claims.

    The first is click's rendered template, ``%(prog)s, version %(version)s``, carrying
    the name production runs under.  The prog name is passed here rather than derived,
    so what this pins is the template; the ``python -m`` entry point's own ``prog_name``
    is pinned by ``test_module_version_uses_the_console_script_name``.  The second is
    drift between the installed distribution and ``pyproject.toml``, which an un-synced
    environment fails while the repository is consistent - kept separate from the
    template, where it read as a version mismatch and said nothing about ``uv sync``.
    """
    from click.testing import CliRunner

    from autodesk_fusion_mcp import reporting, server

    def unexpected_start(*args: object, **kwargs: object) -> NoReturn:
        pytest.fail("--version must not start the MCP server")

    installed = reporting.package_version()
    monkeypatch.setattr(server, "build_server", unexpected_start)
    result = CliRunner().invoke(
        server.main, ["--version"], prog_name="autodesk-fusion-mcp"
    )

    # A failure inside the command surfaces here: an unhandled exception is caught,
    # with nothing written to stderr, so `exception` is the field that names it.
    assert result.exception is None, result.exception
    assert result.stdout == f"autodesk-fusion-mcp, version {installed}\n"
    declared = _pyproject()["project"]["version"]
    assert installed == declared, (
        f"the installed distribution reports {installed} while pyproject.toml declares "
        f"{declared}: the environment and the repository disagree, so the template "
        "check above proved nothing - run `uv sync`"
    )


def test_cli_answers_unknown_when_no_version_can_be_read(
    monkeypatch: pytest.MonkeyPatch,
):
    """The half of ``--version`` that a comment alone was guarding.

    ``reporting.package_version`` returning ``"unknown"`` is pinned in
    ``test_reporting.py``; this is the other half - that the CLI prints it instead of
    raising, which is why the decorator passes ``version=`` and not ``package_name=``.
    Click raises when that name does not resolve, so the release check would fail
    instead of reporting what it found.

    ``server`` reads the version when it is imported, so the module is reloaded rather
    than patched afterwards, and the manifest path is back in place before a second
    reload so that no later test inherits a command answering ``"unknown"``.  That
    reload rebinds ``server.main`` only: the console script runs
    ``autodesk_fusion_mcp.main``, bound when the package is imported, which a reload of
    ``server`` cannot reach.
    """
    import importlib

    from click.testing import CliRunner

    from autodesk_fusion_mcp import _canonical, reporting, server

    canonical_draft = _canonical.load("reporting_draft")
    try:
        with monkeypatch.context() as patch:
            patch.setattr(canonical_draft, "MANIFEST_PATH", REPO_ROOT / "missing")
            importlib.reload(server)
            result = CliRunner().invoke(
                server.main, ["--version"], prog_name="autodesk-fusion-mcp"
            )
            assert result.exception is None, result.exception
            assert result.stdout == "autodesk-fusion-mcp, version unknown\n"
    finally:
        # After the patch is undone, or this bakes "unknown" back in.
        importlib.reload(server)

    # The `finally` above is load-bearing, so it is asserted rather than trusted.
    restored = CliRunner().invoke(
        server.main, ["--version"], prog_name="autodesk-fusion-mcp"
    )
    assert restored.stdout == (
        f"autodesk-fusion-mcp, version {reporting.package_version()}\n"
    ), "the finally left server.main answering 'unknown'; later tests inherit it"
