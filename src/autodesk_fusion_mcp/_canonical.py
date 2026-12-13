"""Import the add-in's own copies of the tables both halves share.

The add-in's file is canonical and lives in ``addon/server/``.  Inside a wheel that
directory is ``autodesk_fusion_mcp/addon/server``, because
``pyproject.toml`` maps it there;
in a source checkout it is beside ``src/``, two levels above the package.  Neither
layout gives those files a name the package can import in both, which is why they were
copied — so this resolves the directory and registers it as a namespace package, and
the canonical modules import through exactly the code they already contain, their own
relative imports included."""

from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path

_PACKAGE = f"{__package__}._addon_server"

#: The names a shim must keep as its own: copying them over would make the module answer
#: to the canonical file's identity, and ``import autodesk_fusion_mcp.<name>`` reads
#: them.
#: ``__file__`` and ``__doc__`` are deliberately *not* skipped: they move to the
#: canonical file, so ``help()`` prints the canonical docstring and
#: ``inspect.getsource(module)`` resolves to the file that ran.
_SKIP = frozenset({"__name__", "__loader__", "__spec__", "__package__"})


def _candidates(package_dir: Path) -> tuple[Path, Path]:
    """Where the add-in's ``server/`` can be, in the order they are tried.

    The installed copy first: inside a wheel it is beside this module, and a checkout
    that also holds an ``addon/`` is the tree the installed package was built from,
    whose copy the package is already shipping.  The tables it imports are siblings, so
    any of them would mark the directory; ``hints.py`` is the one :func:`server_dir`
    tests for.
    """
    parents = package_dir.parents
    above = parents[1] if len(parents) > 1 else package_dir.parent
    return (package_dir / "addon" / "server", above / "addon" / "server")


def server_dir(package_dir: Path | None = None) -> Path:
    """The add-in's ``server/`` directory, or a refusal naming both places looked in.

    *package_dir* is a seam for a test that builds a layout of its own; nothing
    reaches it from the package.  It is resolved, so the seam answers with the same
    absolute path whatever the caller's working directory.
    """
    if package_dir is None:
        base = Path(__file__).resolve().parent
    else:
        base = Path(package_dir).resolve()
    tried = _candidates(base)
    for candidate in tried:
        if (candidate / "hints.py").is_file():
            return candidate
    raise ImportError(
        "the add-in's tables are neither beside this package nor in the checkout above "
        "it: looked in " + ", ".join(str(path) for path in tried)
    )


def load(name: str) -> types.ModuleType:
    """Import ``addon/server/<name>.py`` as a submodule of a private namespace."""
    if _PACKAGE not in sys.modules:
        package = types.ModuleType(_PACKAGE)
        package.__path__ = [str(server_dir())]
        package.__package__ = _PACKAGE
        sys.modules[_PACKAGE] = package
    return importlib.import_module(f"{_PACKAGE}.{name}")


def adopt(namespace: dict[str, object], name: str) -> None:
    """Copy ``addon/server/<name>.py``'s namespace over *namespace*."""
    namespace.update(
        {key: value for key, value in vars(load(name)).items() if key not in _SKIP}
    )
