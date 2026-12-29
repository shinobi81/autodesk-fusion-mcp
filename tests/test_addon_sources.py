"""The add-in must stay parseable by Fusion's interpreter, not only by ours.

``addon/`` runs on the Python Fusion ships, which ``project.requires-python`` does
not govern — that is why ``ruff format`` is deliberately not run over the
directory.  PEP 758 (3.14) made the parentheses around an ``except`` tuple
optional, so a formatter targeting this package's floor rewrites

    except (TypeError, ValueError):

into

    except TypeError, ValueError:

which is legal for this package and not legal on an older interpreter.  It has
been rewritten that way by a local formatter hook four times in one session, and
CI cannot see it: ``ruff check`` parses both spellings to the same tree at the
3.14 target, and the formatter gate excludes ``addon/`` on purpose.

So this module is the copy that notices.  It reads the add-in's source tokens
rather than running a regex over the text, because prose about ``except`` in a
docstring must not be able to trip a guard that blocks every pull request.
"""

from __future__ import annotations

import ast
import importlib
import io
import tokenize
from pathlib import Path

import pytest

ADDON = Path(__file__).resolve().parent.parent / "addon"


def unparenthesised_except_tuples(source: str) -> list[int]:
    """Line numbers where an ``except`` clause names two types without brackets.

    Walks the token stream, so a docstring or a comment quoting the forbidden
    form is invisible.  An ``except`` whose header reaches a top-level comma
    before its colon is the form; ``except (A, B)`` keeps the comma inside the
    brackets, where the depth counter ignores it.
    """
    hits: list[int] = []
    tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    for index, token in enumerate(tokens):
        if token.type != tokenize.NAME or token.string != "except":
            continue
        depth = 0
        for follower in tokens[index + 1 :]:
            if follower.type == tokenize.OP:
                if follower.string in "([{":
                    depth += 1
                elif follower.string in ")]}":
                    depth -= 1
                elif follower.string == "*":
                    # `except*` groups: same syntax question, same answer.
                    continue
                elif depth == 0 and follower.string == ",":
                    hits.append(token.start[0])
                    break
                elif depth == 0 and follower.string == ":":
                    break
            if follower.type in (tokenize.NEWLINE, tokenize.ENDMARKER):
                break
    return hits


def addon_sources() -> list[Path]:
    return sorted(ADDON.rglob("*.py"))


def test_the_addon_has_sources_to_check():
    """A glob that matched nothing would make every case below vacuous."""
    assert addon_sources(), f"no Python files under {ADDON}"


@pytest.mark.parametrize(
    "path", addon_sources(), ids=lambda path: str(path.relative_to(ADDON))
)
def test_no_add_in_file_names_an_except_tuple_without_brackets(path):
    hits = unparenthesised_except_tuples(path.read_text(encoding="utf-8"))
    assert hits == [], (
        f"{path.relative_to(ADDON)}:{hits} uses PEP 758 syntax. It is legal for "
        "this package and not legal on Fusion's interpreter; restore the "
        "parentheses, and stop the formatter that removed them"
    )


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("except (TypeError, ValueError):", id="parenthesised"),
        pytest.param("except OSError:", id="no comma"),
        pytest.param("except (TypeError, ValueError) as exc:", id="aliased"),
        pytest.param("except* (TypeError, ValueError):", id="starred"),
        pytest.param("except (\n    TypeError,\n):", id="wrapped"),
    ],
)
def test_the_checker_accepts_a_header_without_a_top_level_comma(body):
    """What these pin is one property: the comma is not at the header top level.

    That is why `except OSError:` (no comma at all) and `except*` (PEP 654
    grouping, which Fusion interpreter may not even parse) belong here: the
    checker tokenises rather than parses, and must not false-positive on either.
    """
    source = "try:\n    pass\n" + body + "\n    pass\n"
    assert unparenthesised_except_tuples(source) == [], body


@pytest.mark.parametrize(
    "body",
    ["except TypeError, ValueError:", "except* TypeError, ValueError:"],
)
def test_the_checker_trips_on_the_forbidden_form(body):
    """The guard's own test: a checker that cannot fail protects nothing."""
    source = "try:\n    pass\n" + body + "\n    pass\n"
    assert unparenthesised_except_tuples(source) == [3], body


def test_the_checker_ignores_the_phrase_inside_a_docstring():
    """Prose must not block every pull request."""
    source = '"""Turns `except A, B:` into something else."""\n'
    assert unparenthesised_except_tuples(source) == []


def test_the_checker_ignores_the_phrase_in_a_comment():
    """The docstring case is tested above; this pins the same claim for comments."""
    source = "x = 1  # turns except A, B: into except (A, B):\n"
    assert unparenthesised_except_tuples(source) == []


def test_the_checker_accepts_a_single_exception_with_an_alias():
    source = "try:\n    pass\nexcept OSError as exc:\n    pass\n"
    assert unparenthesised_except_tuples(source) == []


# ---------------------------------------------------------------------------
# The mixin contract: a domain class uses ``HandlerBase``'s members without
# inheriting them.  ``handler_surface.py`` established the pattern; this keeps
# the other seven from being the odd ones out, which is what a checker reports
# as sixteen-odd ``reportAttributeAccessIssue`` findings.
# ---------------------------------------------------------------------------

HANDLER_DIR = ADDON / "server"
#: ``handler_base`` *is* the base and ``command_handler`` composes it with the mixins,
#: so neither declares the contract; every other ``handler_*.py`` is one mixin.
NOT_A_MIXIN = frozenset({"handler_base.py", "command_handler.py"})


def mixin_modules() -> list[Path]:
    return sorted(
        path
        for path in HANDLER_DIR.glob("handler_*.py")
        if path.name not in NOT_A_MIXIN
    )


def declares_the_base_contract(tree: ast.Module) -> bool:
    """Whether the module aliases ``HandlerBase`` to ``_Contract``."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        if not (isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING"):
            continue
        for statement in node.body:
            if not (isinstance(statement, ast.ImportFrom) and statement.level == 1):
                continue
            if statement.module != "handler_base":
                continue
            if any(
                alias.name == "HandlerBase" and alias.asname == "_Contract"
                for alias in statement.names
            ):
                return True
    return False


@pytest.mark.parametrize("path", mixin_modules(), ids=lambda path: path.stem)
def test_a_mixin_declares_the_base_contract_to_the_type_checker(path):
    """``self._root`` and friends exist at call time, not by inheritance.

    ``CommandHandler`` composes ``HandlerBase`` with one mixin per domain, so a
    mixin's own class body has none of the base's members.  Naming the base under
    ``TYPE_CHECKING`` shows a checker the contract without touching the hierarchy
    ``CommandHandler`` builds at runtime - which is what makes this a declaration
    and not an import.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    mixins = [
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name.endswith("Commands")
    ]

    assert mixins, f"{path.name} declares no *Commands class; is it still a mixin?"
    assert declares_the_base_contract(tree), (
        f"{path.name}: declare the contract - `if TYPE_CHECKING:` (import "
        "TYPE_CHECKING from typing) with `from .handler_base import HandlerBase as "
        "_Contract` inside it, and `else: _Contract = object`"
    )
    for node in mixins:
        bases = [ast.unparse(base) for base in node.bases]
        assert bases == ["_Contract"], (
            f"{path.name}: {node.name} inherits {bases}; a mixin inherits the "
            "contract only under TYPE_CHECKING, so the runtime base stays `object`"
        )


@pytest.mark.parametrize("path", mixin_modules(), ids=lambda path: path.stem)
def test_no_mixin_inherits_the_base_at_runtime(path):
    """The declaration must not move ``CommandHandler``'s hierarchy by one link."""
    module = importlib.import_module(f"addon.server.{path.stem}")
    mixins = [
        value
        for value in vars(module).values()
        if isinstance(value, type)
        and value.__module__ == module.__name__
        and value.__name__.endswith("Commands")
    ]

    assert mixins, f"{path.stem} defines no *Commands class to import"
    for cls in mixins:
        assert cls.__bases__ == (object,), (
            f"{path.stem}.{cls.__name__} inherits {cls.__bases__} at runtime; "
            "`_Contract` must resolve to `object` outside a type checker"
        )
