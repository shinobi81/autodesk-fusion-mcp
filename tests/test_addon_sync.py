"""Drift guards: assert addon-side and package-side tables stay in agreement.

The add-in's hint table, validation rules and mutation set are imported by the package,
not copied (``src/autodesk_fusion_mcp/_canonical.py``), so what is left to guard here is
the
pair still written in two places:

* ``HandlerBase._COMMAND_NAMES``  ↔  ``tools.py``'s tool names
* ``tools.VIEW_PRESETS``  ↔  ``HandlerBase._VIEW_DIRS``

If they drift, agents see different error envelopes / delta payloads / enums
depending on whether they're running against Fusion or mock mode.  These
tests fail loudly the moment a maintainer updates one side without the
other.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
#: The tables are read from the base, not from ``command_handler.py``: the split
#: left the three class attribute tables on ``HandlerBase`` and put only commands in
#: the domain modules, so emptying ``command_handler.py`` must not move this path.
HANDLER_BASE = REPO_ROOT / "addon" / "server" / "handler_base.py"
MUTATION_COMMANDS = REPO_ROOT / "addon" / "server" / "mutation_commands.py"


def _set_literal(value: ast.expr) -> set[str]:
    """The strings in a ``{...}`` / ``frozenset({...})`` literal."""
    # frozenset({...})  →  unwrap the set literal arg
    if (
        isinstance(value, ast.Call)
        and isinstance(value.func, ast.Name)
        and value.func.id == "frozenset"
        and value.args
    ):
        return set(ast.literal_eval(value.args[0]))
    return set(ast.literal_eval(value))


def _extract_class_attr_set(path: Path, class_name: str, attr: str) -> set[str]:
    """Pull ``ClassName.attr`` (a set/frozenset literal) out of *path* via AST.

    The invariant is "this table matches that schema", which is a property of the
    source rather than of running it, so the literal is read instead of imported.
    A dict literal reads as its keys, which is what ``_VIEW_DIRS`` is asked for.
    """
    tree = ast.parse(path.read_text())
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        if cls.name != class_name:
            continue
        for stmt in cls.body:
            # Annotated (``X: ClassVar[...] = {...}``) and plain assignments are
            # the same invariant; skipping the annotated form would let the table
            # drift out of this guard with a misleading "not found" error.
            if isinstance(stmt, ast.Assign):
                targets, value = stmt.targets, stmt.value
            elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                targets, value = [stmt.target], stmt.value
            else:
                continue
            if not any(isinstance(t, ast.Name) and t.id == attr for t in targets):
                continue
            return _set_literal(value)
    raise AssertionError(f"{class_name}.{attr} not found in {path}")


def _extract_module_attr_set(path: Path, attr: str) -> set[str]:
    """``path``'s module-level ``attr`` literal — the same read, one scope up."""

    def found(target: ast.expr, value: ast.expr | None) -> set[str] | None:
        if isinstance(target, ast.Name) and target.id == attr and value is not None:
            return _set_literal(value)
        return None

    tree = ast.parse(path.read_text())
    for stmt in tree.body:
        # Annotated (``attr: frozenset[str] = frozenset({...})``) and plain
        # assignments are the same invariant; see ``_extract_class_attr_set``.
        hit = None
        if isinstance(stmt, ast.AnnAssign):
            hit = found(stmt.target, stmt.value)
        elif isinstance(stmt, ast.Assign) and stmt.targets:
            hit = found(stmt.targets[0], stmt.value)
        if hit is not None:
            return hit
    raise AssertionError(f"{attr} not found at module level in {path}")


def _view_dirs() -> set[str]:
    """The camera presets ``HandlerBase._VIEW_DIRS`` declares."""
    return _extract_class_attr_set(HANDLER_BASE, "HandlerBase", "_VIEW_DIRS")


def test_the_mutation_list_has_one_source():
    """One literal, two import sites.

    The old guard compared two hand-written literals.  There is one literal now —
    the add-in's module, which the package imports by path — so what is left to
    assert is that both import sites reach it.  The content is pinned by
    ``test_the_mutation_set_is_exactly_these_commands``.
    """
    from autodesk_fusion_mcp import _mutation_commands, mock
    from autodesk_fusion_mcp.connection import _MUTATION_COMMANDS

    assert mock._MUTATION_MOCKS is _mutation_commands.MUTATION_COMMANDS
    assert _MUTATION_COMMANDS is mock._MUTATION_MOCKS


def test_every_mutation_command_is_a_command():
    """A name in the mutation list with no handler changes nothing and says so.

    It would still reach `mock_command` through the alias, so mock mode would report
    deltas for a command the add-in answers with UNKNOWN_COMMAND.
    """
    commands = _extract_class_attr_set(HANDLER_BASE, "HandlerBase", "_COMMAND_NAMES")
    mutations = _extract_module_attr_set(MUTATION_COMMANDS, "MUTATION_COMMANDS")

    assert mutations <= commands, f"not commands: {sorted(mutations - commands)}"


#: The mutation set as a contract, not a count: a lost name and a gained name are
#: different failures.  A name dropped from ``MUTATION_COMMANDS`` stops that command
#: reporting deltas, and every iterating test above still passes on the shorter set;
#: a name added without this list changing means someone widened what counts as a
#: mutation, which is a decision and not an edit.
_MUTATION_CONTRACT = {
    "auto_constrain",
    "boolean_operation",
    "chamfer",
    "circular_pattern",
    "create_base_flange",
    "create_bend",
    "create_box",
    "create_box_parametric",
    "create_cylinder",
    "create_flange",
    "create_hole",
    "create_sphere",
    "create_thread",
    "create_torus",
    "create_ucs",
    "delete_all",
    "delete_feature",
    "draft_faces",
    "execute_code",
    "extrude",
    "fillet",
    "flat_pattern",
    "import_step",
    "loft",
    "mirror",
    "move_body",
    "move_component",
    "offset_faces",
    "patch_surface",
    "rectangular_pattern",
    "revolve",
    "ruled_surface",
    "scale_body",
    "set_color",
    "set_parameter",
    "set_timeline_position",
    "shell",
    "split_body",
    "split_face",
    "stitch_surfaces",
    "suppress_feature",
    "sweep",
    "thicken_surface",
    "trim_surface",
    "undo",
    "unfold",
    "unsuppress_feature",
}


def test_the_mutation_set_is_exactly_these_commands():
    """Pinned by name; see ``_MUTATION_CONTRACT`` for why a count is not enough."""
    assert (
        _extract_module_attr_set(MUTATION_COMMANDS, "MUTATION_COMMANDS")
        == _MUTATION_CONTRACT
    )


def test_the_advertised_view_presets_are_the_ones_the_handler_handles():
    """``render_view``'s enum and ``VIEW_PRESETS`` are both ``_VIEW_DIRS``' keys.

    Read from the add-in source rather than from ``VIEW_PRESETS``, which the schema is
    built from: comparing the two would pass on an empty tuple.  The four isometric
    diagonals were handled and unadvertised, so a caller that asked for ``iso_ne`` was
    refused by the schema and understood by the handler.
    """
    from autodesk_fusion_mcp import tools

    advertised = tools.get_tool_by_name("render_view")
    assert advertised is not None
    enum = advertised["inputSchema"]["properties"]["view"]["enum"]

    assert set(tools.VIEW_PRESETS) == _view_dirs() | {"current"}
    assert set(enum) == _view_dirs() | {"current"}


def test_export_view_sheet_offers_the_presets_without_current():
    """Its schema lists ``_VIEW_DIRS`` alone, so it does not take ``VIEW_PRESETS``.

    "current" is not a view to render — the schema refuses it — so adopting the
    wider tuple here would advertise a refusal.
    """
    from autodesk_fusion_mcp import tools

    tool = tools.get_tool_by_name("export_view_sheet")
    assert tool is not None
    enum = tool["inputSchema"]["properties"]["views"]["items"]["enum"]

    assert set(enum) == _view_dirs()


def test_tools_match_addon_dispatch():
    """Every MCP tool must have an add-in handler, and vice versa.

    This is the drift guard that catches "added a tool to tools.py but
    forgot the CommandHandler entry" (and the reverse) at CI time.  The names in
    ``SERVER_LOCAL_TOOLS`` are the documented exception: the server answers them
    itself, before the wire, so no handler exists to declare them.
    """
    from autodesk_fusion_mcp.tools import SERVER_LOCAL_TOOLS, TOOLS

    tool_names = {t["name"] for t in TOOLS}
    dispatch = _extract_class_attr_set(HANDLER_BASE, "HandlerBase", "_COMMAND_NAMES")
    unhandled = sorted(tool_names - SERVER_LOCAL_TOOLS - dispatch)
    undeclared = sorted(dispatch - tool_names)
    assert tool_names - SERVER_LOCAL_TOOLS == dispatch, (
        f"tools.py and HandlerBase._COMMAND_NAMES have drifted.\n"
        f"  tools without handler: {unhandled}\n"
        f"  handlers without tool: {undeclared}"
    )


def test_the_server_local_tools_are_ones_the_add_in_must_not_carry():
    """Every exempted name is answered by the MCP server itself, before the wire."""
    from autodesk_fusion_mcp import server
    from autodesk_fusion_mcp.tools import SERVER_LOCAL_TOOLS

    assert sorted(SERVER_LOCAL_TOOLS) == ["report_issue"]
    source = Path(server.__file__).read_text(encoding="utf-8")
    http_server = (
        Path(__file__).resolve().parent.parent / "addon" / "server" / "http_server.py"
    ).read_text(encoding="utf-8")
    for name in SERVER_LOCAL_TOOLS:
        assert f'command_type == "{name}"' in source, (
            f"{name} is exempted from the add-in but _send does not intercept it"
        )
        assert f'name == "{name}"' in http_server, (
            f"{name} is exempted from the add-in but the HTTP endpoint does not "
            "intercept it"
        )


#: Schema-required arguments whose handler default is ``None``, and why each is safe.
#: ``add_joint`` requires ``face_one``/``face_two`` in its schema, and the handler
#: refuses an omitted pair through ``rules.joint_geometry_refusal``, so the schema is
#: deliberately the stricter side.  Anything new has to be added here, with the reason
#: it is safe, before the required-ness test passes.
NONE_DEFAULT_REQUIRED = {"add_joint": {"face_one", "face_two"}}


def test_every_handler_declares_exactly_its_schema_properties(handler_module):
    """A handler's signature and its schema name the same arguments, both ways.

    The schema is what an MCP caller is validated against; the handler's signature
    is what a direct-wire caller reaches, through the dispatch bind.  An argument
    only one side declares is either unreachable or unvalidated, so the two sets
    must be equal rather than merely overlapping.  The same holds for required-ness:
    an argument the schema makes mandatory must not have a handler default, or the
    direct-wire caller skips a check the MCP caller gets, and the reverse would
    refuse a call the schema permits.  A ``None`` handler default is the add-in's
    own "unset" - the handler refuses it with a typed message - so the schema is
    deliberately the stricter side there, but only for the parameters
    ``NONE_DEFAULT_REQUIRED`` names: a new one fails this test until it is added
    there with the reason it is safe.
    """
    from autodesk_fusion_mcp.tools import SERVER_LOCAL_TOOLS, TOOLS

    mismatched = {}
    for tool in TOOLS:
        name = tool["name"]
        if name in SERVER_LOCAL_TOOLS:
            continue  # client-side: no add-in handler exists, by design
        signature = inspect.signature(getattr(handler_module.CommandHandler, name))
        parameters = [
            parameter for parameter in signature.parameters if parameter != "self"
        ]
        schema = tool["inputSchema"]
        declared = list(schema.get("properties") or {})
        entry = {}
        if set(parameters) != set(declared):
            entry["handler_only"] = sorted(set(parameters) - set(declared))
            entry["schema_only"] = sorted(set(declared) - set(parameters))

        required = set(schema.get("required") or ())
        no_default = {
            parameter
            for parameter in parameters
            if signature.parameters[parameter].default is inspect.Parameter.empty
        }
        schema_requires = required - NONE_DEFAULT_REQUIRED.get(name, set())
        if no_default != schema_requires:
            entry["schema_required_handler_optional"] = sorted(
                schema_requires - no_default
            )
            entry["handler_required_schema_optional"] = sorted(
                no_default - schema_requires
            )
        if entry:
            mismatched[name] = entry

    assert not mismatched, mismatched


def test_an_annotated_table_is_read_the_same_as_a_plain_one(tmp_path):
    """The AnnAssign branch, exercised: a ClassVar table must not slip the guard."""
    source = tmp_path / "annotated.py"
    source.write_text(
        "from typing import ClassVar\n"
        "\n"
        "\n"
        "class Handler:\n"
        "    PLAIN = frozenset({'a'})\n"
        "    ANNOTATED: ClassVar[frozenset[str]] = frozenset({'b', 'c'})\n",
        encoding="utf-8",
    )
    assert _extract_class_attr_set(source, "Handler", "PLAIN") == {"a"}
    assert _extract_class_attr_set(source, "Handler", "ANNOTATED") == {"b", "c"}
