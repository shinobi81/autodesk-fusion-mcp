"""``execute_code`` errors: script failures are SCRIPT_ERROR, Fusion's are not.

These moved here from the retired socket test module: the classification is about
the raising frame, not about any transport.
"""

from __future__ import annotations

import pytest

from addon.server import hints as addon_hints
from tests.fakes.design import FakeDesign


def test_execute_code_survives_a_script_that_closes_its_document(bound_handler):
    """The envelope used to say "failed" after the script had already succeeded.

    Fusion's design raises "4 : An API Object refers to a deleted Object" once its
    document is gone, and the handler read ``design.designType`` *after* the script
    ran - so closing a document from the REPL reported a failure that did not
    happen. Measured while cleaning up this session's scratch documents.
    """
    handler = bound_handler(FakeDesign())

    result = handler.execute_code("design.isValid = False\n'the script ran'")

    assert result["executed"] is True
    assert result["result"] == "the script ran"
    assert result["document_closed"] is True


def test_execute_code_does_not_claim_a_closed_document_when_it_is_alive(bound_handler):
    handler = bound_handler(FakeDesign())

    result = handler.execute_code("1 + 1")

    assert result["result"] == 2
    assert "document_closed" not in result


@pytest.mark.parametrize(
    ("code", "raises", "hint"),
    [
        (
            "answer = missing_name + 1",
            "NameError",
            "The script raised this at its line 1: answer = missing_name + 1",
        ),
        (
            "1 / 0",
            "ZeroDivisionError",
            "The script raised this at its line 1: 1 / 0",
        ),
        (
            "answer = design.no_such_attribute",
            "AttributeError",
            "The script raised this at its line 1: answer = design.no_such_attribute",
        ),
        # The exec path with the failure on a later line. Every part of the advice is
        # wrong in a different way if the line, the slice or the ``lineno - 1``
        # indexing is wrong, and a one-line script cannot show any of them: an eval-path
        # lineno that collapsed to 1, or a slice that always took line 0, passes the
        # three cases above.
        (
            "x = 1\ny = 2\nz = x / 0",
            "ZeroDivisionError",
            "The script raised this at its line 3: z = x / 0",
        ),
        # The eval path: the last expression's node keeps its lineno through
        # ``ast.Expression``, and a collapsed one would answer line 1.
        (
            "x = 1\ny = 2\nx / 0",
            "ZeroDivisionError",
            "The script raised this at its line 3: x / 0",
        ),
    ],
)
def test_execute_code_types_a_runtime_error_as_a_script_error(
    bound_handler, code, raises, hint
):
    """A script that raises is the script's fault: SCRIPT_ERROR, naming its own line.

    ``AGENTS.md`` promises the tag means "fix the script ``execute_code`` was handed",
    and no hint rule can match a Python runtime error - measured on 2707.1.23, a
    ``NameError`` answered ``UNKNOWN`` with no hints at all. So the kind is stated where
    it is known, by the frame the failure came from, rather than guessed from its text.
    """
    handler = bound_handler(FakeDesign())

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.execute_code(code)

    assert raised.value.error_kind == "SCRIPT_ERROR"
    assert raises in str(raised.value)
    # The whole hint, not a token from it: the line number, the source slice and the
    # colon are the three things an agent cannot rebuild from the error itself.
    assert hint in raised.value.hints
    assert any("The namespace is rebuilt" in h for h in raised.value.hints)


def test_an_adsk_refusal_inside_the_script_keeps_its_own_kind(bound_handler):
    """The script is not at fault when Fusion refuses from inside it.

    ``design.timeline`` raises ``3 : this is not a parametric design`` from the fake's
    own frame, and the direct-design rule already classifies that as
    ``FUSION_REFUSED``. Relabelling it ``SCRIPT_ERROR`` would send the caller to edit a
    script that was fine - which is why the distinction is the raising frame and not the
    message: both sentences arrive as bare strings.
    """
    handler = bound_handler(FakeDesign(timeline_raises=True))

    with pytest.raises(RuntimeError) as raised:
        handler.execute_code("entries = design.timeline.count")

    assert addon_hints.classify(raised.value)[0] == "FUSION_REFUSED"


@pytest.mark.parametrize("code", ["def (", "answer = missing_name + 1"])
def test_execute_code_does_not_chain_the_original_error(bound_handler, code):
    """The sentence is printed once, as ``error_message``.

    A chained cause would print the same failure a second time under "The above
    exception...", and the syntax path already had to suppress it by raising outside
    the ``except``; the runtime path does the same rather than reopening that. Only
    ``__context__`` is asserted: nothing in the code writes ``__cause__``, so a second
    assertion on it could not fail.
    """
    handler = bound_handler(FakeDesign())

    with pytest.raises(RuntimeError) as raised:
        handler.execute_code(code)

    assert raised.value.__context__ is None


def test_the_runtime_refusal_reaches_a_caller_as_an_envelope(bound_handler):
    """The reply is what the client reads, and it is what the PR claims.

    The cases above raise the refusal from the handler; ``execute_command`` is where it
    becomes ``ok: false``, ``error_kind`` and ``hints``, and that shape is the contract
    a caller branches on.
    """
    handler = bound_handler(FakeDesign())

    reply = handler.execute_command(
        {"type": "execute_code", "params": {"code": "answer = missing_name + 1"}}
    )["result"]

    assert reply["ok"] is False
    assert reply["error_kind"] == "SCRIPT_ERROR"
    assert reply["hints"][0].startswith("The script raised this at its line 1")
    # The seed the handler captured before the script ran - not the live namespace,
    # which by now holds ``__builtins__`` and the script's own names.
    assert reply["hints"][2] == (
        "The namespace held: adsk, app, component, design, math, ui."
    )


@pytest.mark.parametrize(
    ("code", "line_hint"),
    [
        (
            "import sys\nsys.exit(0)",
            "The script raised this at its line 2: sys.exit(0)",
        ),
        (
            "raise SystemExit(3)",
            "The script raised this at its line 1: raise SystemExit(3)",
        ),
    ],
)
def test_execute_code_turns_a_script_exit_into_a_script_error(
    bound_handler, code, line_hint
):
    """``sys.exit()`` must not unwind Fusion's main-thread callback out of the bridge.

    ``SystemExit`` is a ``BaseException``, so ``except Exception`` neither caught it
    nor converted it: it escaped ``execute_code``, ``execute_command`` and
    ``drain_queue``, unwound the custom-event callback, and left ``submit`` failing on
    an absent result instead of returning a ``SCRIPT_ERROR`` envelope.  A script
    cannot end the add-in, so the exit is the script's own failure and answers
    ``SCRIPT_ERROR``.
    """
    handler = bound_handler(FakeDesign())

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.execute_code(code)

    assert raised.value.error_kind == "SCRIPT_ERROR"
    assert "SystemExit" in str(raised.value)
    assert raised.value.hints[0] == line_hint
    assert raised.value.__context__ is None


@pytest.mark.parametrize(
    ("code", "name", "line_hint"),
    [
        (
            "raise KeyboardInterrupt",
            "KeyboardInterrupt",
            "The script raised this at its line 1: raise KeyboardInterrupt",
        ),
        (
            "raise GeneratorExit",
            "GeneratorExit",
            "The script raised this at its line 1: raise GeneratorExit",
        ),
    ],
)
def test_execute_code_converts_the_other_base_exceptions_too(
    bound_handler, code, name, line_hint
):
    """A script cannot interrupt or close the add-in either: both answer a refusal."""
    handler = bound_handler(FakeDesign())

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.execute_code(code)

    assert raised.value.error_kind == "SCRIPT_ERROR"
    assert name in str(raised.value)
    assert raised.value.hints[0] == line_hint
    assert raised.value.__context__ is None


def test_a_system_exit_from_a_module_the_script_called_is_still_a_script_error(
    bound_handler,
):
    """The innermost frame is outside ``<mcp>``, so the frame rule declines it.

    ``argparse`` calls ``sys.exit`` for ``--help``; ``script_runtime_refusal`` cannot
    label that a script error by frame, and re-raising the ``BaseException`` would
    escape ``execute_code`` and ``execute_command``.  The termination rule converts
    it instead, keeping the may-write and namespace advice.
    """
    handler = bound_handler(FakeDesign())

    with pytest.raises(addon_hints.Refusal) as raised:
        handler.execute_code(
            "import argparse\nargparse.ArgumentParser().parse_args(['--help'])"
        )

    assert raised.value.error_kind == "SCRIPT_ERROR"
    assert "SystemExit" in str(raised.value)
    assert raised.value.hints[0] == (
        "The script cannot exit or interrupt the add-in; return a value instead."
    )
    assert raised.value.hints[2] == (
        "The namespace held: adsk, app, component, design, math, ui."
    )
    assert raised.value.hints[3].startswith(
        "Whatever the script did before it failed is already done"
    )


def test_a_termination_refusal_reaches_a_caller_as_a_script_error_envelope(
    bound_handler,
):
    """The termination rule's conversion survives the envelope ``execute_command``
    builds."""
    handler = bound_handler(FakeDesign())

    reply = handler.execute_command(
        {
            "type": "execute_code",
            "params": {
                "code": "import argparse\n"
                "argparse.ArgumentParser().parse_args(['--help'])"
            },
        }
    )["result"]

    assert reply["ok"] is False
    assert reply["error_kind"] == "SCRIPT_ERROR"
    assert reply["error_message"] == "SystemExit: 0"
    assert reply["hints"][0] == (
        "The script cannot exit or interrupt the add-in; return a value instead."
    )


def test_execute_code_reports_a_syntax_error_without_chaining_it(bound_handler):
    """The message carries the syntax error; the cause must not repeat it.

    ``execute_code`` answers a ``RuntimeError`` whose text is the diagnostic the agent
    reads, built by ``rules.script_syntax_refusal`` and raised outside the ``except``
    that caught the ``SyntaxError`` — so the parser's message is printed once, and only
    as ``error_message``.  The kind is ``SCRIPT_ERROR``: the script is what has to be
    fixed, not a parameter.
    """
    handler = bound_handler(FakeDesign())

    with pytest.raises(RuntimeError) as raised:
        handler.execute_code("def (")

    message = str(raised.value)
    assert message.startswith("SyntaxError: ")
    assert "def (" in message and "^" in message, (
        "the offending line and its caret are the only view of the source the agent "
        "gets once the chained block is suppressed"
    )
    assert addon_hints.classify(raised.value) == (
        "SCRIPT_ERROR",
        ["Fix the script's syntax; the namespace is rebuilt per call."],
    )
    # The refusal is built by ``rules.script_syntax_refusal`` and raised outside the
    # ``except`` that caught the SyntaxError, so there is no context to chain in the
    # first place - and no cause either, which is what keeps the parser's message from
    # being printed twice.
    assert raised.value.__context__ is None


def test_execute_code_runs_without_a_document_when_the_script_does_not_use_it(
    bound_handler,
):
    """The Script tick runs on a fresh Fusion Home screen with no active design."""
    handler = bound_handler(FakeDesign())

    def no_design():
        raise RuntimeError(
            "No active design — call new_document to create one "
            "(Fusion has no document open)"
        )

    handler._design = no_design
    handler._root = no_design

    result = handler.execute_code("1 + 1")

    assert result["executed"] is True
    assert result["result"] == 2
    assert "document_closed" not in result


def test_execute_code_still_refuses_a_script_that_names_design_without_one(
    bound_handler,
):
    handler = bound_handler(FakeDesign())

    def no_design():
        raise RuntimeError("No active design — call new_document to create one")

    handler._design = no_design
    handler._root = no_design

    with pytest.raises(RuntimeError, match="No active design"):
        handler.execute_code("design.name")


def test_execute_code_without_a_document_runs_the_script_tick_once(bound_handler):
    """The startup tick script only needs app.scripts, not the design namespace."""
    from autodesk_fusion_mcp import startup

    script = startup.build_api_tick_script(
        addin_name="AutodeskFusionMCP",
        addin_id="76196c3d-7465-4e7f-964c-3535c78246f1",
        folder="C:/addon",
    )
    handler = bound_handler(FakeDesign())

    def no_design():
        raise RuntimeError("No active design — call new_document to create one")

    handler._design = no_design
    handler._root = no_design

    class Script:
        name = "AutodeskFusionMCP"
        id = "76196c3d-7465-4e7f-964c-3535c78246f1"
        folder = "C:/addon"
        isAddIn = True
        isRunning = True
        isRunOnStartup = False
        location = 2

    script_entry = Script()
    scripts = [script_entry]

    class App:
        pass

    app = App()
    app.scripts = scripts
    handler.app = app

    result = handler.execute_code(script)
    import json

    assert result["executed"] is True
    payload = json.loads(result["result"])
    assert payload["matches"][0]["after"] is True
    assert script_entry.isRunOnStartup is True
