"""Prove a release SBOM describes the wheel's runtime dependencies and nothing else.

CycloneDX's requirements reader turns every line it cannot parse into a component,
so a requirements file that still carries the project itself (``-e .``) reaches the
release SBOM as a component named ``unknown``, and one exported without ``--no-dev``
adds every test and lint tool to an asset that claims to describe the wheel.  The
release generates the requirement list with ``--no-dev --no-emit-project``; this
checks the two artifacts together: the requirement file must hold exact pinned
packages only, matching `uv.lock`'s runtime closure and none only in a dependency
group's closure, and the SBOM's components must carry exactly those packages and
versions,
with no ``unknown`` or editable-install component.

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
_REQUIREMENT = re.compile(
    r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*==\s*"
    r"(?P<version>(?:[0-9]+!)?[0-9]+(?:[._+-]?[A-Za-z0-9]+)*)"
    r"(?:\s*;\s*(?P<marker>.+))?$"
)
"""A pinned requirement, with optional extras and an optional environment marker.

The version is an exact version token (epoch, release, pre/post/dev and local
labels); compound or wildcard specifiers (``,``, ``<``, ``>``, ``~``, ``*``) are
rejected rather than recorded as a component version."""


def normalize(name: str) -> str:
    """PEP 503 package-name normalization, so ``typing_extensions`` matches a dash."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _requirement_roots(entries: Any) -> set[str]:
    """Normalized package names in a pyproject requirement list, if it is a list."""
    roots: set[str] = set()
    if not isinstance(entries, list):
        return roots
    for entry in entries:
        if isinstance(entry, str):
            match = _NAME.match(entry)
            if match is not None:
                roots.add(normalize(match.group(0)))
    return roots


def project_dependency_roots(pyproject: dict[str, Any]) -> set[str]:
    """The normalized runtime dependency names declared under ``[project]``."""
    project = pyproject.get("project")
    if not isinstance(project, dict):
        return set()
    return _requirement_roots(project.get("dependencies"))


def dependency_group_roots(pyproject: dict[str, Any]) -> set[str]:
    """Every package named in any ``[dependency-groups]`` entry, normalized.

    Groups may include another group by reference, so follow those recursively; the
    ``visited`` set stops a cyclic include from recursing forever.
    """
    groups = pyproject.get("dependency-groups", {})
    if not isinstance(groups, dict):
        return set()
    names: set[str] = set()
    visited: set[str] = set()

    def visit(group: str) -> None:
        if group in visited or group not in groups:
            return
        visited.add(group)
        entries = groups[group]
        if not isinstance(entries, list):
            return
        for entry in entries:
            if isinstance(entry, str):
                names.update(_requirement_roots([entry]))
            elif isinstance(entry, dict) and "include-group" in entry:
                included = entry["include-group"]
                if isinstance(included, str):
                    visit(included)

    for group in groups:
        visit(group)
    return names


def _dependency_edges(dependencies: Any) -> set[str]:
    """Normalized names from a lockfile dependency list, ignoring malformed rows."""
    edges: set[str] = set()
    if not isinstance(dependencies, list):
        return edges
    for dependency in dependencies:
        if isinstance(dependency, dict):
            dep_name = dependency.get("name")
            if isinstance(dep_name, str):
                edges.add(normalize(dep_name))
    return edges


def lock_graph(lock: dict[str, Any]) -> dict[str, set[str]]:
    """Adjacency of package name to normalized dependency names from ``uv.lock``.

    Optional dependencies are included conservatively for every package reachable
    from the roots: `uv.lock` records a requested extra on the dependency edge
    (``mcp -> pyjwt`` with ``extra = ["crypto"]``) rather than in the graph root,
    so following the optional table keeps extras such as ``cryptography`` in the
    runtime closure instead of under-reporting it.  This is conservative: an
    unrequested future extra would enter the closure too, which the release test
    catches by comparing this closure with the exported requirements.
    """
    graph: dict[str, set[str]] = {}
    packages = lock.get("package", [])
    if not isinstance(packages, list):
        return graph
    for package in packages:
        if not isinstance(package, dict):
            continue
        raw_name = package.get("name")
        if not isinstance(raw_name, str):
            continue
        edges = graph.setdefault(normalize(raw_name), set())
        edges.update(_dependency_edges(package.get("dependencies", [])))
        optional = package.get("optional-dependencies", {})
        if isinstance(optional, dict):
            for dependencies in optional.values():
                edges.update(_dependency_edges(dependencies))
    return graph


def closure(roots: set[str], graph: dict[str, set[str]]) -> set[str]:
    """Every package reachable from *roots* in *graph*, roots included."""
    seen: set[str] = set()
    stack = list(roots)
    while stack:
        name = stack.pop()
        if name in seen:
            continue
        seen.add(name)
        stack.extend(graph.get(name, ()))
    return seen


def runtime_names(pyproject: dict[str, Any], lock: dict[str, Any]) -> set[str]:
    """The normalized runtime dependency closure resolved from ``uv.lock``."""
    return closure(project_dependency_roots(pyproject), lock_graph(lock))


def forbidden_names(pyproject: dict[str, Any], lock: dict[str, Any]) -> set[str]:
    """Package names the runtime SBOM must not carry: dev closure, project name.

    A package reachable from both a dependency group and the project's runtime
    dependencies (``typing-extensions`` through ``mypy`` and ``anyio``) is allowed,
    because the wheel installs it.
    """
    graph = lock_graph(lock)
    runtime = runtime_names(pyproject, lock)
    development = closure(dependency_group_roots(pyproject), graph)
    forbidden = development - runtime
    project = pyproject.get("project")
    if isinstance(project, dict) and isinstance(project.get("name"), str):
        forbidden.add(normalize(project["name"]))
    return forbidden


def requirement_pins(text: str) -> tuple[dict[str, str], list[str]]:
    """The pinned packages a requirements file names, and anything that is not one.

    Only blank lines, comments and exact ``name==version`` requirements are accepted;
    an option line (``-e .``, ``--hash=...``), an unpinned specifier or an unreadable
    requirement is a finding rather than a component.
    """
    pins: dict[str, str] = {}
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
        match = _REQUIREMENT.fullmatch(line)
        if match is None:
            findings.append(
                f"requirements line {number}: cannot read a pinned package from "
                f"{line!r}"
            )
            continue
        name = normalize(match.group("name"))
        if name in pins:
            findings.append(f"requirements line {number}: repeats {name}")
        pins[name] = match.group("version")
    return pins, findings


def sbom_findings(
    sbom: dict[str, Any], expected: dict[str, str], forbidden: set[str]
) -> list[str]:
    """How the SBOM's components fail to be exactly *expected* at those versions."""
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
        version = component.get("version")
        if name in expected and version != expected[name]:
            findings.append(
                f"SBOM component {raw_name!r} version {version!r} does not match "
                f"requirement {expected[name]!r}"
            )
        if name in present:
            findings.append(f"SBOM lists component {raw_name!r} more than once")
        present.add(name)
    missing = sorted(set(expected) - present)
    if missing:
        findings.append(f"runtime requirements missing from SBOM: {', '.join(missing)}")
    extra = sorted(present - set(expected))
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
    except (OSError, UnicodeDecodeError) as error:
        _refuse(f"{path}: cannot be read as {what}: {error}")


def _load_toml(path: Path, what: str) -> dict[str, Any]:
    try:
        data = tomllib.loads(_read_text(path, what))
    except tomllib.TOMLDecodeError as error:
        _refuse(f"{path}: not TOML: {error}")
    return data


def check(
    sbom_path: Path, requirements_path: Path, root: Path | None = None
) -> tuple[list[str], int]:
    """Findings and runtime component count for one SBOM and its requirements file."""
    base = ROOT if root is None else root
    try:
        sbom = json.loads(_read_text(sbom_path, "an SBOM"))
    except json.JSONDecodeError as error:
        _refuse(f"{sbom_path}: not JSON: {error}")
    if not isinstance(sbom, dict) or sbom.get("bomFormat") != "CycloneDX":
        _refuse(f"{sbom_path}: not a CycloneDX JSON object")
    requirements_text = _read_text(requirements_path, "a requirements file")
    pyproject = _load_toml(base / "pyproject.toml", "pyproject.toml")
    lock = _load_toml(base / "uv.lock", "uv.lock")

    expected, findings = requirement_pins(requirements_text)
    runtime = runtime_names(pyproject, lock)
    forbidden = forbidden_names(pyproject, lock)
    for name in sorted(set(expected) & forbidden):
        findings.append(
            f"requirements name {name!r} is from a dependency group or the project "
            "itself, not a runtime dependency"
        )
    missing = sorted(runtime - set(expected))
    if missing:
        findings.append(
            f"runtime dependencies missing from requirements: {', '.join(missing)}"
        )
    outside = sorted(set(expected) - runtime - forbidden)
    if outside:
        findings.append(
            f"requirements packages not in runtime closure: {', '.join(outside)}"
        )
    findings += sbom_findings(sbom, expected, forbidden)
    return findings, len(expected)


def main(argv: list[str] | None = None) -> int:
    """Exit 0 when clean, 1 on a finding, 2 for usage or uncheckable input."""
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) != 2:
        print(
            f"usage: {Path(__file__).name} <sbom.cdx.json> <requirements.txt>",
            file=sys.stderr,
        )
        return 2
    sbom_path, requirements_path = (Path(argument) for argument in arguments)
    findings, count = check(sbom_path, requirements_path)
    if findings:
        for finding in findings:
            print(" ".join(finding.split()), file=sys.stderr)
        return 1
    print(f"{sbom_path}: {count} runtime components match {requirements_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
