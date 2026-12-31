# Testing

How the suite runs, what it deliberately cannot run, and what has to be green before a
pull request merges. Why the fakes exist and what they model is in
[ARCHITECTURE.md](ARCHITECTURE.md#testing-strategy); this page is the operator's view.

## Checking that Fusion is actually alive

`scripts/health_check.py` polls the add-in's `health` command through the embedded
Streamable HTTP endpoint (`FUSION_MCP_HTTP_HOST` / `FUSION_MCP_HTTP_PORT`, default
`http://127.0.0.1:9877/mcp`), which runs on the main thread: `ping` is answered by the
HTTP handler thread before a command is queued, so a Fusion blocked on a modal dialog
still says `pong`. The script's exit codes are its contract — `0` answered (either the
idle main thread or the busy watchdog while a command is executing), `1` no answer
inside `--timeout` when no command was executing or a failure answer, `2` nothing is
listening (`argparse` uses 2 for a usage error too), `3` the add-in has no `health`
command and needs reloading — and its docstring says what it cannot do: reload the
add-in (itself a main-thread command), kill Fusion (that takes the unsaved document),
or tell a wedged command from a long one. While a command is executing the bridge's
busy watchdog answers `health` (`busy: true`, `main_thread_answered: false`): that is
an answer (exit 0), but it says a command is running, not that it progresses — a hung
command keeps `busy: true` indefinitely, so compare `elapsed_s` and `queue_depth`
across polls. The watchdog covers only an executing command, not one still queued;
idle `health` has a 5 s execution bound after up to 5 s queue wait while the client's
health timeout defaults to 5 s.

The dev scripts use the HTTP endpoint: `scripts/reload_addin.py` sends
`execute_code` over HTTP to locate the running add-in bridge and invoke
`reload_handler` on the main thread, and `scripts/check_fusion_api.py` runs its
`execute_code` audit over HTTP. 0.24.0 removed the deprecated TCP client and
stdio sidecar; the tooling fate table is in [DEPRECATIONS.md](DEPRECATIONS.md).

## Running it

```bash
uv sync --dev --locked                   # deps into .venv, no Fusion needed
uv lock                                  # only if you changed pyproject.toml
uv run pytest -q                         # the whole suite, ~16s
uv run pytest -q --no-cov tests/test_tools.py   # one file, without the coverage floor
uv run pytest -q -k revolve              # by name
uv run ruff check src/ tests/ fuzz/ addon/ scripts/      # what CI runs
uv run ruff format --check src/ tests/ fuzz/ scripts/    # what CI runs (addon/ is exempt)
uv run mypy src                          # what CI runs (src/ only; addon/ is exempt)
```

Nothing in the suite needs Fusion, a network, or a display. Four suites shell out to
git: `tests/test_packaging.py` runs `git ls-files` to read the tracked documents,
`tests/test_deprecation.py` runs `git ls-files` to sweep source and docs for removed
transport terms, `tests/test_artifact_check.py` runs `git ls-files addon`, and
`tests/test_addon_zip.py` also initialises a temporary repository to build a zip.
Some tests drive shell commands
through `bash`: the install tests run `scripts/install-addon.sh`, and the release
tag-version guard test runs its extraction and refusal commands. POSIX always provides
one, and the suite fails rather than skips without it — tests that run the shell would
otherwise vanish from a green run — while Windows skips those tests with the reason when
only the WSL stub is found. The HTTP endpoint tests bind `127.0.0.1` and close
immediately.

`scripts/check_sbom.py` guards the release SBOM: it checks the CycloneDX file against
the runtime-only requirement export and `uv.lock`'s runtime closure.
`tests/test_sbom_check.py` covers its findings; `tests/test_packaging.py` pins the
release step and runs the export.

## The coverage floor

`addopts` in `pyproject.toml` measures coverage on every run and fails below the floor
recorded there: **95** for the whole suite, which measures `src/autodesk_fusion_mcp` **and**
`addon/server`. CI adds a second gate at the same number for the package alone —
`uv run coverage report --include="src/autodesk_fusion_mcp/*" --fail-under=95` — so an add-in
regression cannot buy slack for what users install.

The combined floor was **59** for as long as the add-in's Fusion-only paths were the
bulk of the misses: the CAM handlers run inside Fusion, and nothing offline reached
them. That is no longer the shape of the tree. `tests/test_addon_export.py` covers the
export family against a fake export manager — body STL/STEP and f3d, both default output
paths, and, once the fake runtime gained `adsk.core.CameraTypes` and the module grew a
viewport that writes bytes and hands the camera out as the *copy* Fusion documents,
`render_view`'s capture and decode, `export_view_sheet` end to end, `import_mesh`'s two
import paths and `export`'s STL dispatch. So the floor is the number the suite actually
holds, with enough headroom that a branch no test can reach is marked `# pragma: no
cover` and justified, rather than being paid for by moving the floor.

Both gates live in `addopts`/CI rather than in one file's scope, so a subset is run with
`--no-cov`. The uncovered statements are all printed by `--cov-report=term-missing`; of
those, the three below are by design, named by symbol because line numbers drift on
every edit and a stale one reads as a waiver for code that no longer exists:

- `addon/server/schema_gate.py`'s `schema_refusal` guard for a schema that declares no
  `properties` (reached through `server._schema_refusal`): every shipped tool declares
  them, so no call reaches it.
- The two lines inside `arun()` (`async with stdio_server()` and the `app.run` it
  awaits); `anyio.run(arun)` itself runs in the tests.
- `__main__.py`'s click entry point.

The measured total is deliberately not written down in any document that describes the
current tree: it moves whenever a test reaches new lines, so a quoted figure is a claim
that has to be re-edited rather than a fact anyone acts on. The test job prints it, and
the floors above are what the tools enforce. `CHANGELOG.md` still quotes the totals of
past releases, which are true of the releases they describe.

## The fake runtime

The add-in is imported under pytest as an ordinary module. Nothing under `addon/` imports
`adsk` at module scope: it resolves Autodesk's API through the lazy adapter in
`addon/server/fusion_api.py`, and `tests/conftest.py`'s `handler_module` fixture
injects a fake `adsk` into that adapter from `tests/fakes/` (`runtime.py` for the API
surface, `app.py` for the application, `sketch.py` and `design.py` for geometry and the
document tree). `bound_handler` then wires a handler to a fake design, which is how most
add-in tests reach a method.

**`adsk.doEvents()` pumps the fake CustomEvent handlers.** The fake adapter's
`doEvents` delivers `notify(None)` to every handler registered through
`FakeApplication.registerCustomEvent`; a handler that pumps events while an
`EventBridge` is live exercises the bridge's re-entrant `drain_queue` path the way
Fusion does, and with no bridge registered the call is a no-op (most handler tests).

`tests/test_addon_importable.py` pins the invariant in a subprocess: the package, the
handler and the bridge all import with no `adsk` installed, and importing them creates no
files.

Because `adsk` still cannot resolve offline, `addon/` is excluded from pyright and mypy
in `pyproject.toml` on purpose. Do not "fix" it with type ignores: ruff plus the suite
still cover the directory.

**`FakeRoot` carries both snapshot measures.** `boundingBox` is derived from its own
bodies and every occurrence below them, and `physicalProperties` from the same tree, so
the snapshot's box is a number instead of `null` for any design whose tree holds a
B-rep body (#185). `render_view`'s named views read that box when the root component
holds a body of its own and aim at the model centroid rather than the origin fallback;
an occurrence-only design keeps the fallback, and a render with no design open (its
`_design()` raises) still renders, aimed at the origin. `export_view_sheet`'s frame
walks the root's visible bodies and the visible bodies of its direct occurrences, so a
top-level occurrence-only design is framed from its component bodies. The fixture
body's box and mass are the numbers a test reads; tests that need an unreadable
measure subclass `FakeRoot` to raise. The fake does not apply occurrence placement
transforms to the box: it unions each body's fixture box and never consults
`occurrence.transform`, because the fake does not model placed body geometry.

**A body name is not an identity, so the resolver gets its own fixtures.**
`tests/test_addon_body_resolution.py` builds the state Fusion actually produces - several
components each holding a `Body1`, one component placed twice, a body genuinely called
`A/B` - because `FakeOccurrence.bRepBodies` proxies the component's bodies, so an
occurrence that carries bodies is already modelled. `FakeOccurrence.fullPathName` is a
property over `name` (measured on `2707.1.23`: a nested occurrence is `Sopra:1+Child:1`
while `name` stays the leaf, `Child:1`), so a test that nests sets it and every other
fixture falls back to the leaf. Each test pins one step of `_resolve_body`'s order:
delete a step and one goes red. Mock mode judges the qualifier's
*form* but not ambiguity, which needs the live bodies; that is recorded in
`MOCK_DIVERGENCES["no_design_model"]`, and `tests/test_rules.py` holds the parity rows.

**`execute_code`'s read-only gate is static, and its tests are both directions.**
`addon/server/rules.py::script_may_write` parses the script and answers "may write" for
anything it cannot classify, so the rule's tests (`tests/test_rules.py`) carry a list of
read-only scripts *and* a list that must not be called read-only — an assignment, a
`del` through an attribute or a subscript, a `.add(`/`.deleteMe()` call, `open`, an
import, a decorator, a class definition, a keyword or star call argument, or a call
through an alias or shadowed name. Conservatism is the point: a missed write would
make a silent no-op invisible again.
`tests/test_addon_no_op.py` pins the two replies through `execute_command` (a read:
`read_only: true`, no deltas, no warning; a no-op write: both) and that a script which
does not parse is still `SCRIPT_ERROR`.

**A script that raises is typed by its frame, not its message.**
`addon/server/rules.py::script_runtime_refusal` reads the innermost traceback frame: a
failure whose last frame is the script's own - the `<mcp>` filename `execute_code`
compiles under - is `SCRIPT_ERROR`, carrying the offending line and the seed
namespace as advice, and anything raised outside the script's own source keeps
whatever the message table gives it - most stdlib failures land `UNKNOWN` with no
hints, though a bare `TimeoutError` still answers `TIMEOUT`.
`addon/server/rules.py::script_termination_refusal` covers the exception to that frame
rule: `SystemExit`, `GeneratorExit` and `KeyboardInterrupt` are `BaseException`
subclasses that `except Exception` would let escape, so a module-raised `sys.exit()`
(such as `argparse --help`) still answers `SCRIPT_ERROR` instead of unwinding the
main-thread callback.
`tests/test_addon_execute_code.py` holds both halves in one file: a `NameError`, a
`ZeroDivisionError` and a bad attribute on a namespace name answer `SCRIPT_ERROR`,
while a fake whose `design.timeline` raises the direct-design sentence still answers
`FUSION_REFUSED` from its own frame. The test has to be that pair, because a message
rule cannot make the distinction - `name 'x' is not defined` and `3 : invalid ref
point` both arrive as bare strings - and the raising frame is the only evidence of
whose fault the failure is.

**The startup helper is tested through seams.** `tests/test_startup.py` covers the
status classifier and probe (loopback/token, `other_endpoint`), the installed-manifest
rewrite (field preservation, read-only refusal, symlink target, atomic cleanup), the
canonical `adsk.core.Script` match/tick script, the CLI flags and every
`--ensure-running` flow including the graceful-restart save-prompt abort.
`tests/test_startup_platform.py` covers UTF-16/UTF-8 launcher INI parsing, production
root/candidate selection, macOS bundle/open commands, typed process snapshots, the
registry row index, click-point scaling and the restart state machine; the live
Windows-only ctypes wrappers are marked `# pragma: no cover` and covered by the live
proof. macOS launch/sign-in/TCC behaviour is documented as unverified in
[STARTUP.md](STARTUP.md). `tests/test_addon_run_guard.py` pins the add-in's duplicate
`run()` guard. `tests/test_addon_execute_code.py` covers the no-document path the
Script tick uses on a fresh Fusion Home screen.

**The shared token is tested at the wire.** `tests/test_addon_token.py` owns the module
(path precedence, a blank or unreadable file, `hmac.compare_digest` against a wrong,
wrong-length, non-string and non-ASCII input, the `0600` write, and `--init-token`
through `CliRunner`), `tests/test_addon_http.py` drives the HTTP
`Authorization: Bearer` gate (missing, wrong, wrong-length, duplicate, non-ASCII and
wrong-scheme headers all 401 before dispatch, loopback parity, startup refusal and no
token value in logs), and `tests/test_http_client.py` drives the real HTTP endpoint from
the package client side (bearer auth, typed tool errors, `health`/audit field parsing).

**The transport dispatch is shared and parity-tested.** `addon/server/dispatch.py`
owns the argument filter, schema gate, `report_issue` interception, journal and
failure envelopes used by both `server._send` and the add-in's `_send_command`.
`tests/test_dispatch.py` drives both adapters over `None` filtering, schema refusals,
refused/failed/intercepted `report_issue`, delivery errors and success journaling;
`tests/test_shared_tables.py` pins the package shim to the canonical objects, and
`tests/test_addon_importable.py` imports it without `adsk`.

## Checking the running add-in

The add-in loads `command_handler` from the checkout and keeps it in memory, so a
`git pull` changes what is on disk and nothing about what Fusion executes. `inspect`
cannot tell you either: `getsource` reads the *file*, so a stale class describes itself
with the new code - a live check can pass for days after a merge that was never loaded.
Edits to a command go to the domain module that owns it, one of the `handler_*.py`
modules `COMMAND_MODULES` lists; `command_handler.py` only composes them.

```bash
uv run python scripts/reload_addin.py            # reload, then verify
uv run python scripts/reload_addin.py --check    # verify only, change nothing
```

The script speaks to the embedded HTTP endpoint (`FUSION_MCP_HTTP_HOST` /
`FUSION_MCP_HTTP_PORT`, default `http://127.0.0.1:9877/mcp`). It asks the add-in which
file it loaded and prints that path before it sends
anything, and goes no further unless the path is this checkout's
`command_handler.py`: a copy in an AddIns folder is a failure, not a note. Unless you
passed `--check` it then sends one `execute_code` call that finds the running add-in
bridge and invokes `reload_handler`, which re-executes the modules in `RELOAD_ORDER` -
the sibling modules a handler module imports at module scope, the canonical MCP surface
modules (`tools`, `schema_gate`, `mcp_surface`, the `reporting*` modules, `dispatch`),
then the command modules `COMMAND_MODULES` lists, `command_handler` last - and prints
that list, then the line naming the modules it does not reload; `--check` re-executes
nothing, so it prints neither. It then compares the running class's **method names**,
read up its `__mro__`,
with the methods the command modules declare. `COMMAND_MODULES` is the one list of
command modules, and `tests/test_reload_addin.py` fails if the add-in's copy of the
reload order drifts from the script's, or if a module that declares commands is in
neither. Exit 1 means the sets differ, or the loaded path was another tree's. What "ok"
therefore means is narrow, and the script's own output says so: editing a method *body*
changes no name and still prints ok, so reload whenever you have pulled, not only when
the check complains.

What it cannot cover: `event_bridge.py`, `http_server.py` and `token.py` (and the
entry module `AutodeskFusionMCP.py`) are not reloaded, and that line is printed only by
a reload - restart the add-in for those. The HTTP listener captures the token at
construction, so a rotated token needs a restart too, and the script's line says so.
The check also needs an **open document**, a precondition rather than a printed line: it
rides on `execute_code`, which resolves the active design, so with none open it fails
and says so instead of reporting.

## The policy

New functionality arrives with tests in the same pull request, and a bug fix starts with
a test watched failing for the right reason. This is the rule in `CONTRIBUTING.md`, in
`.github/PULL_REQUEST_TEMPLATE.md` (tick-boxes for the suite, the linter and markdownlint)
and in `AGENTS.md` under "Adding a tool". The mock is part of it: every tool has a
handler in `src/autodesk_fusion_mcp/mock.py`, and `tests/test_addon_sync.py` fails if a
command
exists on one side but not the other.

When a fuzz target finds something, the order is: keep the crashing input, turn it into
a regression test in `tests/test_fuzz_targets.py`, then fix. The fuzz job is not a
required check, so a finding never blocks an unrelated pull request; the regression test
is what keeps it fixed.

## The fuzz targets

Three targets live in `fuzz/`: `fuzz_hints_classify`, `fuzz_parameter_units` and
`fuzz_hole_geometry`. The socket-framing target retired with the TCP socket in 0.24.0
([DEPRECATIONS.md](DEPRECATIONS.md)). Atheris is **Linux-only and CI-only** - it
publishes no Windows wheel, and the `fuzz` dependency group in `pyproject.toml`
carries a marker that keeps it empty everywhere else. Run them from the repository
root, in module mode:

```bash
uv sync --locked --only-group fuzz --python 3.14
uv run --no-sync python -m fuzz.fuzz_hints_classify -max_total_time=60 -rss_limit_mb=2048
```

`-m` is not a style choice. The targets import their shared plumbing package-relatively
(`from ._common import decode`), so `python fuzz/fuzz_hints_classify.py` fails on that
import; module mode is the only mode that works, and it also puts the repository root on
`sys.path`, which is how `from addon.server... import` resolves. The group is pinned to
Python 3.14 because that is the only interpreter inside the project's `>=3.14` window that
atheris 3.1.0 has a wheel for: it publishes cp312, cp313 and cp314 wheels and nothing for
3.15 (no wheel, no sdist), so at 3.15 the group does not resolve at all.

Two more things the job depends on:

- **No `PYTHONOPTIMIZE`.** The targets' invariants are bare `assert`s. `-O` compiles them
  out, and a fuzzer that reports clean because it checks nothing is worse than no fuzzer.

Every target exposes `check(data: bytes) -> None`, which is also how
`tests/test_fuzz_targets.py` drives the same invariants inside the ordinary suite - that
part runs on any platform, atheris or not.

## The merge gate

A pull request merges when all of this is true, and the ruleset on `main` enforces it:

- one approving review, from a code owner for the paths in `.github/CODEOWNERS`;
- green CI (`.github/workflows/ci.yml`): the test, windows, macos, docs and threads jobs.
  The `test` job is a required status check; renaming it unprotects merges silently;
- no unresolved review threads, bot findings included. `scripts/check_review_threads.py`
  checks it and the `threads` CI job runs the same script, because the code owner's
  `gh pr merge --admin` bypasses the ruleset that would otherwise enforce it.

The fuzz job is deliberately outside that list: atheris is available on Linux only, and
the invariants it explores already run in the ordinary suite through
`tests/test_fuzz_targets.py`, so a fuzz finding is turned into a regression test rather
than gating an unrelated pull request.
