"""Prove a release SBOM describes the wheel's runtime dependencies and nothing else.

CycloneDX's requirements reader turns every line it cannot parse into a component,
so a requirements file that still carries the project itself (``-e .``) reaches the
release SBOM as a component named ``unknown``, and one exported without ``--no-dev``
adds every test and lint tool to an asset that claims to describe the wheel.  The
release generates the requirement list with ``--no-dev --no-emit-project``; this
checks the two artifacts together so a dropped flag or a changed export cannot ship
the wrong SBOM: the requirement file must hold pinned packages only, none from a
dependency group, and the SBOM's components must be exactly those packages.

Stdlib only and 3.12-compatible syntax: the release job runs it on the runner's own
Python, which is not this package's floor.
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path
from typing import Any, NoReturn

ROOT = Path(__file__).resolve().parents[1]

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*")
_REQUIREMENT = re.compile(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*==")
"""A pinned requirement line, with an optional extras list before ``==``."""


def normalize(name: str) -> str:
    """PEP 503 package-name normalization, so ``typing_extensions`` matches a dash."""
    return re.sub(r"[-_.]+", "-", name).lower()


def dependency_group_names(pyproject: dict[str, Any]) -> set[str]:
    """Every package named in any ``[dependency-groups]`` entry, normalized.

    Groups may include another group by reference, so follow those recursively; the
    ``visited`` set stops a cyclic include from recursing forever.
    """
    groups = pyproject.get("dependency-groups", {})
    names: set[str] = set()
    visited: set[str] = set()

    def visit(group: str) -> None:
        if group in visited or group not in groups:
            return
        visited.add(group)
        for entry in groups[group]:
            if isinstance(entry, str):
                match = _NAME.match(entry)
                if match is not None:
                    names.add(normalize(match.group(0)))
            elif isinstance(entry, dict) and "include-group" in entry:
                visit(entry["include-group"])

    for group in groups:
        visit(group)
    return names


def requirement_names(text: str) -> tuple[set[str], list[str]]:
    """The package names a requirements file pins, and anything that is not one.

    Only blank lines, comments and pinned requirements are accepted; an option line
    (``-e .``, ``--hash=...``) or an unreadable requirement is a finding rather than a
    component.
    """
    names: set[str] = set()
    findings: list[str] = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("-"):
            findings.append(
                f"requirements line {number}: {line!r} is not a pinned requirement"
            )
            continue
        match = _REQUIREMENT.match(line)
        if match is None:
            findings.append(
                f"requirements line {number}: cannot read a pinned package from "
                f"{line!r}"
            )
            continue
        name = normalize(match.group("name"))
        if name in names:
            findings.append(f"requirements line {number}: repeats {name}")
        names.add(name)
    return names, findings


def sbom_findings(
    sbom: dict[str, Any], expected: set[str], forbidden: set[str]
) -> list[str]:
    """How the SBOM's component list fails to be exactly *expected* runtime packages."""
    findings: list[str] = []
    components = sbom.get("components")
    if not isinstance(components, list) or not components:
        return ["SBOM lists no components"]
    present: set[str] = set()
    for index, component in enumerate(components, 1):
        if not isinstance(component, dict):
            findings.append(f"SBOM component {index} is not an object")
            continue
        raw_name = component.get("name")
        name = normalize(raw_name) if isinstance(raw_name, str) else ""
        description = component.get("description")
        described = description if isinstance(description, str) else ""
        if not name or name == "unknown":
            findings.append(
                f"SBOM component {index} is {raw_name!r}: "
                f"{described!r} is not a runtime dependency"
            )
            continue
        if "-e ." in described or "editable" in described.lower():
            findings.append(
                f"SBOM component {raw_name!r} describes an editable install: "
                f"{described!r}"
            )
        if name in forbidden:
            findings.append(
                f"SBOM component {raw_name!r} is from a dependency group or the "
                "project itself, not a runtime dependency"
            )
        if name in present:
            findings.append(f"SBOM lists component {raw_name!r} more than once")
        present.add(name)
    missing = sorted(expected - present)
    if missing:
        findings.append(f"runtime requirements missing from SBOM: {', '.join(missing)}")
    extra = sorted(present - expected)
    if extra:
        findings.append(
            f"SBOM components not in runtime requirements: {', '.join(extra)}"
        )
    return findings


def _refuse(message: str) -> NoReturn:
    """One line on stderr and exit 2: cannot check, which is not a finding."""
    print(" ".join(message.split()), file=sys.stderr)
    raise SystemExit(2)


def _read_text(path: Path, what: str) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as error:
        _refuse(f"{path}: cannot be read as {what}: {error}")


def check(sbom_path: Path, requirements_path: Path, root: Path = ROOT) -> list[str]:
    """Every finding for one SBOM against the requirement list that produced it."""
    try:
        sbom = json.loads(_read_text(sbom_path, "an SBOM"))
    except json.JSONDecodeError as error:
        _refuse(f"{sbom_path}: not JSON: {error}")
    if not isinstance(sbom, dict):
        _refuse(f"{sbom_path}: not a CycloneDX JSON object")
    requirements_text = _read_text(requirements_path, "a requirements file")
    try:
        pyproject = tomllib.loads(_read_text(root / "pyproject.toml", "pyproject.toml"))
    except tomllib.TOMLDecodeError as error:
        _refuse(f"{root / 'pyproject.toml'}: not TOML: {error}")

    expected, findings = requirement_names(requirements_text)
    forbidden = dependency_group_names(pyproject)
    project_name = pyproject.get("project", {}).get("name")
    if isinstance(project_name, str):
        forbidden.add(normalize(project_name))
    for name in sorted(expected & forbidden):
        findings.append(
            f"requirements name {name!r} is from a dependency group or the project "
            "itself, not a runtime dependency"
        )
    findings += sbom_findings(sbom, expected, forbidden)
    return findings


def main(argv: list[str] | None = None) -> int:
    """Exit 0 when the SBOM is the runtime closure, 1 on a finding, 2 if uncheckable."""
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) != 2:
        print(
            f"usage: {Path(__file__).name} <sbom.cdx.json> <requirements.txt>",
            file=sys.stderr,
        )
        return 2
    sbom_path, requirements_path = (Path(argument) for argument in arguments)
    findings = check(sbom_path, requirements_path)
    if findings:
        for finding in findings:
            print(" ".join(finding.split()), file=sys.stderr)
        return 1
    expected, _ = requirement_names(_read_text(requirements_path, "requirements"))
    print(f"{sbom_path}: {len(expected)} runtime components match {requirements_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
