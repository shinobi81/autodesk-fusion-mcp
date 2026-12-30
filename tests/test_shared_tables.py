"""The package holds no copy of the add-in's tables: it imports the add-in's files."""

from __future__ import annotations

import ast
import importlib
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from autodesk_fusion_mcp import (
    _canonical,
    _dispatch,
    _mcp_surface,
    _mutation_commands,
    _reporting_draft,
    _reporting_filing,
    _reporting_journal,
    _reporting_scrub,
    _reporting_surface,
    _rules,
    _schema_gate,
    _token,
    hints,
    reporting,
    tools,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_the_checkout_copy_is_found_two_levels_above_the_package(tmp_path):
    package = tmp_path / "src" / "autodesk_fusion_mcp"
    package.mkdir(parents=True)
    checkout = tmp_path / "addon" / "server"
    checkout.mkdir(parents=True)
    (checkout / "hints.py").touch()

    assert _canonical.server_dir(package) == checkout


def test_the_installed_copy_wins_when_both_exist(tmp_path):
    package = tmp_path / "site-packages" / "autodesk_fusion_mcp"
    installed = package / "addon" / "server"
    installed.mkdir(parents=True)
    (installed / "hints.py").touch()
    checkout = tmp_path / "addon" / "server"
    checkout.mkdir(parents=True)
    (checkout / "hints.py").touch()

    assert _canonical.server_dir(package) == installed


def test_a_layout_with_neither_copy_is_refused_naming_both_paths(tmp_path):
    package = tmp_path / "src" / "autodesk_fusion_mcp"
    package.mkdir(parents=True)

    with pytest.raises(ImportError) as refused:
        _canonical.server_dir(package)

    message = str(refused.value)
    assert str(package / "addon" / "server") in message
    assert str(tmp_path / "addon" / "server") in message


def test_the_installed_layout_is_this_checkout():
    assert _canonical.server_dir() == REPO_ROOT / "addon" / "server"


def test_load_registers_the_add_in_under_a_private_namespace():
    module = _canonical.load("hints")

    assert module.__name__ == "autodesk_fusion_mcp._addon_server.hints"
    assert module.__file__ is not None
    assert Path(module.__file__).resolve() == (
        REPO_ROOT / "addon" / "server" / "hints.py"
    )
    assert module is _canonical.load("hints"), "loaded twice"


def test_adopt_copies_the_namespace_and_keeps_the_shims_identity():
    namespace: dict[str, object] = {"__name__": "autodesk_fusion_mcp.synthetic"}

    _canonical.adopt(namespace, "hints")

    canonical = _canonical.load("hints")
    assert namespace["classify"] is canonical.classify
    assert namespace["_KIND_HINTS"] is canonical._KIND_HINTS
    assert namespace["__name__"] == "autodesk_fusion_mcp.synthetic"


def test_hints_is_the_canonicals_objects():
    canonical = _canonical.load("hints")

    assert hints.classify is canonical.classify
    assert hints.Refusal is canonical.Refusal
    assert hints._KIND_HINTS is canonical._KIND_HINTS


def test_one_hints_module_whichever_entry_point_is_imported_first():
    """The shim and the canonical module are one table, in a fresh interpreter.

    The order cannot vary: importing ``autodesk_fusion_mcp.hints`` runs the package's
    ``__init__``, which imports ``server``, which imports ``hints`` first.  What this
    pins is that the second import site finds the same objects, not a second copy.
    """
    code = (
        "import sys, autodesk_fusion_mcp.server, autodesk_fusion_mcp.hints as shim;"
        "canonical = sys.modules['autodesk_fusion_mcp._addon_server.hints'];"
        "assert shim.classify is canonical.classify;"
        "assert shim.Refusal is canonical.Refusal"
    )

    done = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO_ROOT, capture_output=True, text=True
    )

    assert done.returncode == 0, done.stderr


def test_rules_and_the_mutation_set_are_the_canonicals_objects():
    assert _rules.EDGE_SELECTIONS is _canonical.load("rules").EDGE_SELECTIONS
    assert _rules.sketch_plane_z_note is _canonical.load("rules").sketch_plane_z_note

    mutations = _canonical.load("mutation_commands")
    assert _mutation_commands.MUTATION_COMMANDS is mutations.MUTATION_COMMANDS
    assert _mutation_commands.no_op_warning is mutations.no_op_warning


def test_the_token_module_is_the_canonicals_objects():
    """The filename and the comparison are one copy, not two that agree today."""
    assert _token.read_token is _canonical.load("token").read_token
    assert _token.presented_ok is _canonical.load("token").presented_ok
    assert _token.TOKEN_FILENAME is _canonical.load("token").TOKEN_FILENAME


def test_the_registry_gate_surface_reporting_and_dispatch_are_canonical_objects():
    """The moved MCP modules are one copy, not a package copy and an add-in copy."""
    assert tools.TOOLS is _canonical.load("tools").TOOLS
    assert tools.list_tools is _canonical.load("tools").list_tools
    assert tools.get_tool_by_name is _canonical.load("tools").get_tool_by_name
    assert _schema_gate.schema_refusal is _canonical.load("schema_gate").schema_refusal
    assert _mcp_surface.format_result is _canonical.load("mcp_surface").format_result
    assert reporting.record is _canonical.load("reporting").record
    assert reporting.handle is _canonical.load("reporting").handle
    dispatch = _canonical.load("dispatch")
    assert _dispatch.dispatch_call is dispatch.dispatch_call
    assert _dispatch.filter_params is dispatch.filter_params
    assert _dispatch.failure_envelope is dispatch.failure_envelope


def test_the_reporting_split_modules_are_the_canonicals_objects():
    """The facade re-exports the canonical pieces, one object per role."""
    assert reporting.record is _canonical.load("reporting_journal").record
    assert reporting.scrub is _canonical.load("reporting_scrub").scrub
    assert reporting.build_draft is _canonical.load("reporting_draft").build_draft
    assert reporting.file_issue is _canonical.load("reporting_filing").file_issue
    assert reporting.handle is _canonical.load("reporting_surface").handle
    assert _reporting_journal.record is _canonical.load("reporting_journal").record
    assert _reporting_scrub.scrub is _canonical.load("reporting_scrub").scrub
    assert (
        _reporting_draft.build_draft is _canonical.load("reporting_draft").build_draft
    )
    assert (
        _reporting_filing.file_issue is _canonical.load("reporting_filing").file_issue
    )
    assert _reporting_surface.handle is _canonical.load("reporting_surface").handle


def test_a_refusal_rules_builds_is_the_class_hints_classifies():
    """Two `Refusal` classes would send every refusal through the regex table."""
    refusal = _rules._hints.Refusal("INVALID_INPUT", "why")

    assert type(refusal) is hints.Refusal
    assert hints.classify(refusal)[0] == "INVALID_INPUT"


def test_the_shim_keeps_its_own_identity_so_a_reload_reexecutes_it():
    """``_SKIP`` names the four keys ``adopt`` must not steal from the shim."""
    assert hints.__name__ == "autodesk_fusion_mcp.hints"
    assert hints.__package__ == "autodesk_fusion_mcp"
    assert hints.__loader__ is not None
    assert (
        hints.__spec__ is not None
        and hints.__spec__.name == "autodesk_fusion_mcp.hints"
    )

    importlib.reload(hints)

    assert hints.classify is _canonical.load("hints").classify, "reload lost the table"


def test_the_type_gate_is_configured_for_the_canonical_tables():
    """`mypy_path`'s entry and every shim's ``TYPE_CHECKING`` imports.

    That configuration is *sufficient* is the next test's job; this one pins what a
    future edit would have to keep in place for it to work at all.
    """
    configuration = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text("utf-8"))
    assert configuration["tool"]["mypy"]["mypy_path"] == ["$MYPY_CONFIG_FILE_DIR"]

    shims = {
        "hints": "hints.py",
        "rules": "_rules.py",
        "mutation_commands": "_mutation_commands.py",
        "token": "_token.py",
        "tools": "tools.py",
        "reporting": "reporting.py",
        "reporting_journal": "_reporting_journal.py",
        "reporting_scrub": "_reporting_scrub.py",
        "reporting_draft": "_reporting_draft.py",
        "reporting_filing": "_reporting_filing.py",
        "reporting_surface": "_reporting_surface.py",
        "schema_gate": "_schema_gate.py",
        "mcp_surface": "_mcp_surface.py",
        "dispatch": "_dispatch.py",
    }
    for name, filename in shims.items():
        path = REPO_ROOT / "src" / "autodesk_fusion_mcp" / filename
        tree = ast.parse(path.read_text(encoding="utf-8"))
        guarded = [
            node
            for node in tree.body
            if isinstance(node, ast.If) and _is_type_checking(node.test)
        ]
        imported = [
            statement.module
            for block in guarded
            for statement in block.body
            if isinstance(statement, ast.ImportFrom)
        ]
        assert f"addon.server.{name}" in imported, path


def _is_type_checking(test: ast.expr) -> bool:
    """``TYPE_CHECKING`` or ``typing.TYPE_CHECKING`` - both mean the same thing."""
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def test_the_type_gate_sees_the_tables_rather_than_any():
    """`ignore_missing_imports` turns a table into `Any` and still prints Success.

    Run from ``src/``, not the repository root: mypy puts the working directory on its
    search path, so from the root ``addon.server.hints`` resolves even with no config at
    all, and the probe would pass on the very deletion it exists to catch.  From
    ``src/`` only ``mypy_path`` resolves it - the config is still found by walking up.
    """
    probe = (
        "from autodesk_fusion_mcp.hints import _KIND_HINTS, classify;"
        "reveal_type(classify);"
        "reveal_type(_KIND_HINTS)"
    )

    done = subprocess.run(
        [sys.executable, "-m", "mypy", "-c", probe],
        cwd=REPO_ROOT / "src",
        capture_output=True,
        text=True,
    )

    assert done.returncode == 0, done.stdout + done.stderr
    assert "def (exc: BaseException | str) -> tuple[str, list[str]]" in done.stdout, (
        done.stdout
    )
    assert "dict[str, tuple[str, ...]]" in done.stdout, done.stdout


def test_a_shallow_package_dir_is_refused_the_same_way():
    """`server_dir` refuses by name, whatever the depth of the path it is handed."""
    with pytest.raises(ImportError) as refused:
        _canonical.server_dir(Path("/a"))

    message = str(refused.value)
    assert "addon" in message
    assert str(Path("/a").resolve() / "addon" / "server") in message


def test_every_name_the_canonical_module_exports_is_the_shims_object():
    """A partial adoption would keep the suite green and lose most of a table."""
    shims = {
        "hints": hints,
        "rules": _rules,
        "mutation_commands": _mutation_commands,
        "token": _token,
        "tools": tools,
        "reporting": reporting,
        "reporting_journal": _reporting_journal,
        "reporting_scrub": _reporting_scrub,
        "reporting_draft": _reporting_draft,
        "reporting_filing": _reporting_filing,
        "reporting_surface": _reporting_surface,
        "schema_gate": _schema_gate,
        "mcp_surface": _mcp_surface,
        "dispatch": _dispatch,
    }

    interpreter_owned = {"__builtins__", "__warningregistry__"}
    for name, shim in shims.items():
        for key, value in vars(_canonical.load(name)).items():
            # ``_SKIP`` is the four names a shim keeps as its own.  The two named here
            # are the interpreter's: ``__builtins__`` is in every module dict, and
            # ``__warningregistry__`` appears the first time anything warns from a
            # function defined in the module - so the same tree grows it on one
            # platform and not another (macOS 3.15 grew it).  ``__file__`` and
            # ``__doc__`` are deliberately *not* here: ``_canonical`` adopts them on
            # purpose, and this walk is the only place that asserts it.
            if key in _canonical._SKIP or key in interpreter_owned:
                continue
            assert getattr(shim, key) is value, (name, key)
