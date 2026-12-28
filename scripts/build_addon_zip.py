"""Build the add-in zip that Community Store installs from a GitHub Release.

Community Store expects one add-in folder in the archive, named after the manifest stem
(its extractor matches the two, and the publisher guide asks for the same spelling and
case), holding the manifest, its same-stem entry module and `server/`.  The wheel
already carries the same tracked files for `--install-addon`; this is the second
packaging of that set, so `git ls-files addon` is the source of truth and nothing
untracked - a `__pycache__`, a `.env`, an editor file, an untracked manifest - can
reach a release.

Entries are written in sorted order with a fixed timestamp and Unix file mode, so a
rebuild of the same tree on the same interpreter produces identical bytes.  Stdlib only,
and 3.12-compatible syntax: the release job runs it on the runner's own Python, which is
not this package's floor.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import zipfile
from contextlib import suppress
from pathlib import Path, PurePosixPath
from typing import NoReturn

ROOT = Path(__file__).resolve().parents[1]
ADD_ON_DIR = "addon"

# Fixed metadata, so a rebuild of the same tracked files is byte-identical.
_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
_FILE_MODE = 0o100644 << 16
_UNIX_FILE_SYSTEM = 3


def _one_line(text: str) -> str:
    """*text* with its whitespace collapsed, so a refusal stays one stderr line."""
    return " ".join(text.split())


def _refuse(message: str) -> NoReturn:
    """One line on stderr and exit 2: cannot build, which is not a clean build."""
    print(_one_line(message), file=sys.stderr)
    raise SystemExit(2)


def _load_checker():
    """The checker, loaded by path so the builder reads one tracked set with it."""
    path = Path(__file__).with_name("check_artifacts_ship_addon.py")
    spec = importlib.util.spec_from_file_location("check_artifacts_ship_addon", path)
    if spec is None or spec.loader is None:
        _refuse(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as error:
        _refuse(f"cannot load {path}: {_one_line(str(error))}")
    return module


CHECK = _load_checker()


def build(output: Path, root: Path = ROOT, *, tag: str | None = None) -> int:
    """Pack *root*'s tracked add-on files under <manifest stem>/ into *output*.

    *tag* is the pushed ref when the release job builds the zip: Community Store
    rejects a package whose manifest version is not that tag, so a mismatch fails here
    before the asset exists.
    """
    if not output.name:
        _refuse(f"{output}: not a file name")
    addon_dir = root / ADD_ON_DIR
    files = CHECK.tracked_add_on(root)
    manifests = CHECK.root_manifests(files)
    if len(manifests) != 1:
        names = ", ".join(_one_line(name) for name in manifests) or "none"
        _refuse(
            f"{addon_dir}: must track exactly one root *.manifest; "
            f"found {len(manifests)}: {names}"
        )
    manifest = manifests[0]
    name = PurePosixPath(manifest).stem
    if f"{name}.py" not in files:
        _refuse(f"{addon_dir}: tracked add-on has no {name}.py entry point")
    try:
        info = json.loads(files[manifest].decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as error:
        _refuse(
            f"{addon_dir}/{manifest}: cannot be read as JSON: {_one_line(str(error))}"
        )
    version = info.get("version") if isinstance(info, dict) else None
    if not isinstance(version, str) or not version:
        _refuse(f"{addon_dir}/{manifest}: declares no version")
    if tag is not None and tag != f"v{version}":
        _refuse(
            f"tag {_one_line(tag)} does not name the manifest version "
            f"{_one_line(version)}"
        )
    temporary = output.with_name(f".{output.name}.tmp")
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(temporary, "w") as archive:
            for relative in sorted(files):
                entry = zipfile.ZipInfo(f"{name}/{relative}", _TIMESTAMP)
                entry.create_system = _UNIX_FILE_SYSTEM
                entry.compress_type = zipfile.ZIP_DEFLATED
                entry.external_attr = _FILE_MODE
                archive.writestr(entry, files[relative])
        os.replace(temporary, output)
    except OSError as error:
        with suppress(OSError):
            temporary.unlink(missing_ok=True)
        _refuse(f"{output}: cannot be written: {_one_line(str(error))}")
    print(f"{output}: {len(files)} add-on files packed under {name}/")
    return 0


def _usage() -> None:
    print(f"usage: {Path(__file__).name} [--tag TAG] <output.zip>", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    """Exit 0 when the zip is built, 2 if the arguments or tree are unusable."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    tag = None
    if "--tag" in arguments:
        index = arguments.index("--tag")
        if index + 1 >= len(arguments):
            _usage()
            return 2
        tag = arguments[index + 1]
        del arguments[index : index + 2]
    if len(arguments) != 1:
        _usage()
        return 2
    return build(Path(arguments[0]), tag=tag)


if __name__ == "__main__":
    raise SystemExit(main())
