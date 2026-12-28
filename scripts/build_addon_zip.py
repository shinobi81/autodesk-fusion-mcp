"""Build the add-in zip that Community Store installs from a GitHub Release.

Community Store expects one add-in folder in the archive, named after the manifest stem,
holding the manifest, its same-stem entry module and `server/`.  The wheel already
carries the same tracked files for `--install-addon`; this is the second packaging of
that set, so `git ls-files addon` is the source of truth and nothing untracked - a
`__pycache__`, a `.env`, an editor file - can reach a release.

Entries are written in sorted order with a fixed timestamp and mode, so two builds of
the same tree produce identical bytes.  Stdlib only, and 3.12-compatible syntax: the
release job runs it on the runner's own Python, which is not this package's floor.
"""

from __future__ import annotations

import importlib.util
import sys
import zipfile
from pathlib import Path
from typing import NoReturn

ROOT = Path(__file__).resolve().parents[1]
ADD_ON_DIR = "addon"

# Fixed metadata, so a rebuild of the same tracked files is byte-identical.
_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
_FILE_MODE = 0o100644 << 16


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
    spec.loader.exec_module(module)
    return module


CHECK = _load_checker()


def add_on_name(addon_dir: Path) -> str:
    """The stem of the one root manifest, which names the add-in's folder."""
    candidates = sorted(
        path
        for path in addon_dir.glob("*.manifest")
        if path.name.endswith(".manifest") and not path.name.startswith(".")
    )
    if len(candidates) != 1:
        names = ", ".join(_one_line(path.name) for path in candidates) or "none"
        _refuse(
            f"{addon_dir}: must hold exactly one *.manifest; "
            f"found {len(candidates)}: {names}"
        )
    manifest = candidates[0]
    if not manifest.is_file():
        _refuse(f"{addon_dir}: {_one_line(manifest.name)} is not a regular file")
    return manifest.stem


def build(output: Path, root: Path = ROOT) -> int:
    """Pack *root*'s tracked add-on files under <manifest stem>/ into *output*."""
    addon_dir = root / ADD_ON_DIR
    name = add_on_name(addon_dir)
    files = CHECK.tracked_add_on(root)
    if not files:
        _refuse(f"{addon_dir}: holds no tracked add-on files")
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(output, "w") as archive:
            for relative in sorted(files):
                info = zipfile.ZipInfo(f"{name}/{relative}", _TIMESTAMP)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = _FILE_MODE
                archive.writestr(info, files[relative])
    except OSError as error:
        _refuse(f"{output}: cannot be written: {_one_line(str(error))}")
    print(f"{output}: {len(files)} add-on files packed under {name}/")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Exit 0 when the zip is built, 2 if the arguments or tree are unusable."""
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) != 1:
        print(f"usage: {Path(__file__).name} <output.zip>", file=sys.stderr)
        return 2
    return build(Path(arguments[0]))


if __name__ == "__main__":
    raise SystemExit(main())
