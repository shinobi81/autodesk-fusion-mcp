"""Prove that a built wheel or sdist carries the add-in, byte for byte.

A tag install copies the add-in out of the *artifact*, so the files it installs must be
the ones git tracks - and nothing in the build says so.  They arrive through the
`package-dir` mapping in `pyproject.toml`, where a lost entry or a stale file in
`addon/` ships an installer that refuses, or one missing a module Fusion imports at
load time.  So this reads the artifact back and compares it with `git ls-files addon`:
missing, extra and byte-different are each findings, and so is a tracked file the
installer's whitelist skips - a file that ships and is never installed reads as
shipped, which is the silent half of the same bug.

The wheel and the sdist are checked because both are published, and the sdist rebuilds
the same mapping into a wheel.  A release also carries the Community Store zip, whose
add-in files sit under one top-level folder named after the manifest stem; this reads
the zip the same way and compares it with the same tracked set.

A directory argument stands for one build output (the documented local command points
at `dist`, because PowerShell and cmd do not expand `dist/*.whl`); it must hold both
distributions, since checking the half that is present would pass a release whose other
half was never built.  A file argument is a maintainer naming one artifact to read,
which is how the zip outside `dist/` is checked.

Stdlib only, and 3.12-compatible syntax: the release job runs it on the runner's own
Python, which is not this package's floor.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tarfile
import unicodedata
import warnings
import zipfile
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import NoReturn

ROOT = Path(__file__).resolve().parents[1]

# The suffixes the installer copies.  The copy decides what reaches Fusion and this
# check decides what the artifact may carry, so a tracked file outside the two of them
# is a finding rather than an omission.
WHITELIST: tuple[str, ...] = (".py", ".manifest")

# Below the add-on's root the copy takes `.py` only: Fusion reads the manifest beside
# the add-in's entry module, so a nested one is data the installer skips.
NESTED_WHITELIST: tuple[str, ...] = (".py",)

ADD_ON_DIR = "addon"

# Where the add-in lands inside the wheel: `autodesk_fusion_mcp.addon` is mapped to
# `addon/` as a package, so its files are stored under this prefix, not at the root.
PACKAGE_PREFIX = "autodesk_fusion_mcp/addon/"

_WHEEL_SUFFIX = ".whl"
_SDIST_SUFFIX = ".tar.gz"
_ZIP_SUFFIX = ".zip"

# What a build output carries.  A directory argument is expanded over these rather than
# over "whatever it holds", so notes or an SBOM beside the artifacts are not read.
_ARTIFACT_SUFFIXES: tuple[str, ...] = (_WHEEL_SUFFIX, _SDIST_SUFFIX)

# Windows device names that cannot be used as a file or folder component, matched
# against the component's stem the way Community Store's extractor does.
_RESERVED = re.compile(
    r"(?:con|prn|aux|nul|conin\$|conout\$|com[1-9¹²³]|lpt[1-9¹²³])",
    re.IGNORECASE,
)


def shipped_findings(shipped: dict[str, bytes], tracked: dict[str, bytes]) -> list[str]:
    """Every way *shipped* fails to be *tracked*: missing, extra, different, skipped.

    Both mappings are keyed by the path relative to `addon/`, so nothing here has to
    know which artifact shape it was read from.  A tracked file the installer skips is
    also a finding, whether or not its bytes match.
    """
    findings = [
        f"{path} is missing from the artifact"
        for path in sorted(tracked)
        if installable(path) and path not in shipped
    ]
    findings += [
        f"{path} is extra: not tracked in addon/"
        for path in sorted(shipped)
        if path not in tracked
    ]
    findings += [
        f"{path} differs from the tracked file"
        for path in sorted(tracked)
        if path in shipped and shipped[path] != tracked[path]
    ]
    findings += [
        f"{path} is tracked but the installer would not copy it"
        for path in sorted(tracked)
        if not installable(path)
    ]
    return findings


def root_manifests(names: Iterable[str]) -> list[str]:
    """The one-level, non-dot `*.manifest` names in *names*, sorted.

    Shared with `build_addon_zip.py`, so the folder the builder names and the folder
    the checker expects come from the same rule.
    """
    return sorted(
        name
        for name in names
        if "/" not in name and name.endswith(".manifest") and not name.startswith(".")
    )


def installable(path: str) -> bool:
    """Whether the installer's copy would take *path* out of `addon/`.

    The copy rule has two depths - `.py` anywhere, `.manifest` only at the root - so a
    suffix test alone would call a nested manifest copyable when nothing copies it.
    """
    suffixes = NESTED_WHITELIST if "/" in path else WHITELIST
    return PurePosixPath(path).suffix in suffixes


def _refuse(message: str) -> NoReturn:
    """One line on stderr and exit 2: cannot check, which is not a finding.

    The collapse is here rather than only at the call sites, because a message built
    from a path is one line only if the path is: a tracked file's name is the caller's
    input, and a newline in it is legal on POSIX.
    """
    print(_one_line(message), file=sys.stderr)
    raise SystemExit(2)


def _one_line(text: str) -> str:
    """*text* with its whitespace collapsed, so a refusal stays one stderr line."""
    return " ".join(text.split())


def expand_argument(path: Path) -> list[Path]:
    """The artifacts to read for *path*: itself, or the ones a directory holds.

    The expansion happens here rather than in the shell that runs the command, because
    the documented shell is not the one every maintainer has.  Only the two artifact
    suffixes are picked up, so a `dist/` holding notes or a signature beside them
    reads as the artifacts alone.

    A directory is a build output rather than a list of files, so it has to hold both
    kinds.  One kind alone is cannot check, not a clean run: an empty `dist/` would
    otherwise report success over nothing, and a `uv build` that produced only a wheel
    would otherwise pass the gate and publish without the sdist.
    """
    if not path.is_dir():
        return [path]
    found = sorted(
        candidate
        for suffix in _ARTIFACT_SUFFIXES
        for candidate in path.glob(f"*{suffix}")
        if candidate.is_file()
    )
    present = [
        suffix
        for suffix in _ARTIFACT_SUFFIXES
        if any(candidate.name.endswith(suffix) for candidate in found)
    ]
    missing = [suffix for suffix in _ARTIFACT_SUFFIXES if suffix not in present]
    if len(missing) == len(_ARTIFACT_SUFFIXES):
        _refuse(f"{path}: holds no {_WHEEL_SUFFIX} or {_SDIST_SUFFIX} to check")
    if missing:
        (held,) = present
        _refuse(
            f"{path}: holds a {held} but no {missing[0]} to check: a directory is a "
            "single build output, and both artifacts are published"
        )
    return found


def read_artifact(path: Path) -> dict[str, bytes]:
    """The artifact's add-in files, keyed by their path relative to `addon/`."""
    try:
        if path.name.endswith(_WHEEL_SUFFIX):
            return _read_wheel(path)
        if path.name.endswith(_SDIST_SUFFIX):
            return _read_sdist(path)
        if path.name.endswith(_ZIP_SUFFIX):
            return _read_addon_zip(path)
    except Exception as error:
        # Any failure reading an artifact - a bad archive, encrypted or unsupported
        # compression, a malformed filename - is cannot-check, not a traceback.
        # `tarfile` names every compression it tried, one per line, so collapse it.
        _refuse(f"{path}: cannot be read as an artifact: {_one_line(str(error))}")
    _refuse(
        f"{path}: neither a .whl, a .tar.gz nor a .zip, so there is no add-in copy "
        "to read"
    )


def _refuse_repeated(path: Path, names: list[str]) -> None:
    """Refuse *names* if any occurs twice, so no entry hides behind another."""
    if len(set(names)) == len(names):
        return
    repeated = sorted({name for name in names if names.count(name) > 1})[0]
    _refuse(f"{path}: repeats entry {repeated}")


def _read_wheel(path: Path) -> dict[str, bytes]:
    """The add-in files under `autodesk_fusion_mcp/addon/` in a wheel."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(path) as wheel:
            names = [
                name
                for name in wheel.namelist()
                if name.startswith(PACKAGE_PREFIX) and not name.endswith("/")
            ]
            _refuse_repeated(path, names)
            return {
                name.removeprefix(PACKAGE_PREFIX): wheel.read(name) for name in names
            }


def _refuse_unsafe_entry(path: Path, name: str) -> None:
    """Refuse *name* if it could escape the add-in folder or is not portable."""
    raw = name.removesuffix("/")
    parts = raw.split("/")
    if (
        not raw
        or "\\" in raw
        or any(
            part in ("", ".", "..")
            or part.rstrip(" .") != part
            or _RESERVED.fullmatch(part.partition(".")[0].rstrip(" "))
            for part in parts
        )
        or any(char in '<>:"|?*' or unicodedata.category(char) == "Cc" for char in raw)
    ):
        _refuse(f"{path}: unsafe entry {name!r}")


def _read_addon_zip(path: Path) -> dict[str, bytes]:
    """The add-in files under the single add-in folder in a Community Store zip.

    Community Store's extractor checks that the single top-level folder matches the
    manifest stem (`matching_addin_name`) and the publisher guide says to use the same
    spelling and case for folder and file stems.  The manifest and its same-stem entry
    module sit at that folder's root.  Entries outside that folder, a second top-level
    folder, a folder whose name is not the manifest stem, or a missing entry point
    would be refused by the Store or land outside the add-in, so each is a refusal
    here rather than a file silently ignored.
    """
    with warnings.catch_warnings():
        # zipfile emits UserWarnings while reading some archives; a refusal is one line.
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            names = [info.orig_filename for info in entries]
            for name in names:
                _refuse_unsafe_entry(path, name)
            _refuse_repeated(path, names)
            root_entries = sorted(name for name in names if "/" not in name)
            if root_entries:
                _refuse(f"{path}: {root_entries[0]} is outside the add-in folder")
            folders = sorted({name.split("/", 1)[0] for name in names})
            if len(folders) != 1:
                listed = ", ".join(folders) or "none"
                _refuse(f"{path}: must hold one add-in folder; found {listed}")
            (folder,) = folders
            prefix = f"{folder}/"
            relative = {
                info.orig_filename.removeprefix(prefix): archive.read(info)
                for info in entries
                if not info.orig_filename.endswith("/")
            }
    manifests = root_manifests(relative)
    if len(manifests) != 1:
        listed = ", ".join(manifests) or "none"
        _refuse(f"{path}: {folder}/ must hold one manifest; found {listed}")
    stem = PurePosixPath(manifests[0]).stem
    if stem != folder:
        _refuse(
            f"{path}: add-in folder {folder} does not name its manifest {manifests[0]}"
        )
    entry = f"{stem}.py"
    if entry not in relative:
        _refuse(f"{path}: {folder}/ holds no {entry} entry point")
    return relative


def _read_sdist(path: Path) -> dict[str, bytes]:
    """The add-in files under `*/addon/` in an sdist, keyed as a wheel's are.

    An sdist stores everything beneath one distribution directory, whose name carries
    the version, so the key starts after `addon/` rather than at a fixed offset.
    """
    marker = f"/{ADD_ON_DIR}/"
    with tarfile.open(path) as archive:
        entries = [
            (member.name.split(marker, 1)[1], member)
            for member in archive.getmembers()
            if member.isfile() and marker in member.name
        ]
        _refuse_repeated(path, [key for key, _ in entries])
        files: dict[str, bytes] = {}
        for key, member in entries:
            handle = archive.extractfile(member)
            # `isfile()` above already ruled this out; typeshed spells the return as
            # optional and the narrower check is cheaper than an assertion.
            if handle is None:
                continue
            files[key] = handle.read()
    return files


def tracked_add_on(root: Path) -> dict[str, bytes]:
    """The add-on files git tracks under *root*, keyed and read the same way."""
    try:
        completed = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--", ADD_ON_DIR],
            capture_output=True,
            check=False,
        )
    except OSError as error:
        _refuse(f"cannot run git in {root}: {_one_line(str(error))}")
    if completed.returncode != 0:
        _refuse(
            f"git ls-files failed in {root}: "
            f"{_one_line(completed.stderr.decode('utf-8', 'replace'))}"
        )
    prefix = f"{ADD_ON_DIR}/"
    files: dict[str, bytes] = {}
    for entry in completed.stdout.decode("utf-8", "replace").split("\0"):
        if not entry.startswith(prefix):
            continue
        path = root / entry
        try:
            files[entry.removeprefix(prefix)] = path.read_bytes()
        except OSError as error:
            # The index names files the working tree no longer has, so a tracked file
            # deleted without `git rm` lands here.  Unreadable is cannot check - the
            # answer absent git gets - and a traceback would exit 1 as a finding.
            _refuse(f"{path}: tracked but cannot be read: {_one_line(str(error))}")
    return files


def main(argv: list[str] | None = None) -> int:
    """Exit 0 when every artifact matches `addon/`, 1 on a finding, 2 if uncheckable."""
    arguments = sys.argv[1:] if argv is None else argv
    if not arguments:
        print(
            f"usage: {Path(__file__).name} "
            "<artifact.whl|artifact.tar.gz|artifact.zip|dir> ...",
            file=sys.stderr,
        )
        return 2
    artifacts = [
        artifact
        for argument in arguments
        for artifact in expand_argument(Path(argument))
    ]
    tracked = tracked_add_on(ROOT)
    if not tracked:
        _refuse(f"{ROOT}: git tracks no files under {ADD_ON_DIR}/")
    findings: list[str] = []
    for artifact in artifacts:
        artifact_findings = shipped_findings(read_artifact(artifact), tracked)
        findings.extend(f"{artifact}: {finding}" for finding in artifact_findings)
    if findings:
        for finding in findings:
            # One line per finding: the name inside one is input this script does not
            # choose, and a newline in a filename is legal on POSIX.
            print(_one_line(finding), file=sys.stderr)
        return 1
    copied = sum(1 for path in tracked if installable(path))
    for artifact in artifacts:
        print(f"{artifact}: {copied} add-on files match addon/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
