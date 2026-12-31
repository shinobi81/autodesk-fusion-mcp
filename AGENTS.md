# AGENTS.md

## Overview

An MCP server (107 tools) connecting AI coding agents to Autodesk Fusion for CAD
automation. Two pieces:

1. **Fusion add-in** — runs inside Fusion and serves the embedded Streamable HTTP MCP
   endpoint on `http://127.0.0.1:9877/mcp`; executes commands on the main thread
2. **MCP server package** (this repo) — `--install-addon`, `--init-token`, the
   `--mode mock` development fixture, the `--mode proxy` lazy stdio bridge,
   read-only `--fusion-status`, consent-gated `--ensure-running`, and the HTTP
   client used by scripts; the stdio socket sidecar was removed in 0.24.0

```text
MCP client ──Streamable HTTP :9877/mcp──> Fusion Add-in ──CustomEvent──> Main Thread
  (Claude Code,                            <──JSON──                 <──result──
   Codex, Cursor, …)
```

Fusion's API is not thread-safe, so the add-in dispatches every call to the main thread
through a CustomEvent work queue: a listener thread submits a work item and blocks on a
per-item `threading.Event` until the main thread completes it. Details:
`docs/ARCHITECTURE.md`; the 0.23.x -> 0.24.0 removal and tooling fate:
`docs/DEPRECATIONS.md`.

## Commands

```bash
uv sync --locked               # install deps into .venv; refuses a stale lock
uv run python scripts/check_fusion_api.py  # every adsk name under addon/server,
                               # checked over the HTTP endpoint against the running
                               # Fusion. Exit 1 for five reasons: a name Fusion does
                               # not have, no connection, the endpoint refusing its
                               # token, an audit that could not run (the usual cause:
                               # no document open), or a report it could not read -
                               # that last one prints nothing at all
uv run pytest -q               # suite runs without Fusion
uv run pytest -q --no-cov tests/test_tools.py   # subset: the coverage floor
                                                # applies to the whole suite
uv run ruff check src/ tests/ fuzz/ addon/ scripts/  # lint (this is what CI runs)
uv run ruff format --check src/ tests/ fuzz/ scripts/    # format gate (what CI runs)
uv run ruff format src/ tests/ fuzz/ scripts/  # apply it; addon/ is exempt
uv run mypy src                # type gate (what CI runs); addon/ is excluded
npx --yes markdownlint-cli2 "**/*.md" "#.venv" "#node_modules"
```

`addon/` is linted but not format-gated: it runs on Fusion's own interpreter, which
`requires-python` does not govern, so a rewrite legal for this package is not safe there.
Ruff's one drift into it is PEP 758 (`except A, B:`), which
`tests/test_addon_sources.py` fails the suite on.

`uv run` **rebuilds the package** when `pyproject.toml` changes, and Windows will not let
it replace `.venv/Scripts/autodesk-fusion-mcp.exe` while a running MCP server holds it
(`os error 32`). Use `uv run --no-sync …`, or stop the server first.

Coverage is two gates: `pytest` floors the combined `src/` + `addon/server` total at 95
in `addopts`, and CI separately requires 95 on `src/`, so an add-in regression cannot
buy slack for the published package. The combined floor sat at 59 while the add-in's
Fusion-only paths were the bulk of the misses; the export family, the viewport captures
and the view sheet are covered offline now (`tests/test_addon_export.py`), so the floor
is the number the suite actually holds. The lazy `adsk` adapter, the fake runtime, the
uncovered-by-design lines and the atheris targets: `docs/TESTING.md`.

## Adding a tool

**Nothing is added unproven.** A tool's PR carries the live envelope that proves it - step
8 - so its row lands as `proven` and the `Proven` cell names the build that answered.
`unproven` is only for the tools that predate this rule, `auto_constrain` today, and that
backlog only shrinks: a row nobody can demonstrate is not a tool to merge.

1. Handler method in the module that owns the domain — one of the `handler_*.py` modules
   `COMMAND_MODULES` lists, not `command_handler.py`, which composes them and declares
   nothing — and its name in `HandlerBase._COMMAND_NAMES`
   — `__init__` builds `self._commands` from that set, so a name with no method cannot be
   listed and a method with no name is unreachable
2. Tool definition in `addon/server/tools.py`, the canonical registry the package
   imports as `src/autodesk_fusion_mcp/tools.py` (`name` must match the command exactly)
3. Mock handler in `src/autodesk_fusion_mcp/mock.py` + `_DISPATCH` entry
4. Mutations also go in `addon/server/mutation_commands.py`, the one canonical set; mock
   mode and the connection read it through `src/autodesk_fusion_mcp/_mutation_commands.py`,
   which imports that file by path — `tests/test_shared_tables.py` fails if the two ever
   become two objects
5. Annotations: `readOnlyHint`, `destructiveHint`, `idempotentHint`
6. A row in `docs/TOOLS.md` and the name in the index in this file — the index is
   guarded, the description is not — written by hand in four cells: one `Use cases` line
   per case (`✅` or `❌`, with `— <why>` on every `❌`, joined with `<br>`), the version
   the passing case answered on, the short description, and a `<details>` record
   paragraph per passing case carrying ``YYYY-MM-DD, `version`, #pr: what was measured``
   — the PR is this one, and its body carries the envelope from step 8
7. A behavioural mock test (`tests/test_mock.py`); the tool count and each tool's argument
   count are pinned in `tests/test_tools.py`
8. A live call before the PR opens: reload the add-in from the branch
   (`scripts/reload_addin.py`), call the tool, and paste the envelope and `app.version`
   into the PR body. Then write the row from that envelope yourself: the version cell is
   the build it came from, the `Use cases` line is what was tried, and the record
   paragraph is what it answered — nothing derives a cell, so the row and the record stay
   in step only because you wrote both

The add-in forwards tool calls 1:1 — there is no mapping layer to touch — with one
documented exception: `health` has its own short bound (the embedded HTTP endpoint's
`_submit` uses 5 s instead of the generic 30 s), because its whole point is proving
the main thread answers; while a command is executing the bridge answers `health`
from a busy watchdog without queueing (`busy: true`, `main_thread_answered: false`) -
that says a command is running, not that it progresses, and it does not cover a
command still queued. Idle health's own budget is 5 s execution after up to 5 s queue
wait.

## Conventions

- Tool names are `snake_case` and must match the add-in command names.
- **Every `body_name` accepts `Component/Body`**, resolved in one place
  (`handler_base._resolve_body`): the whole string first, so a body really called `A/B`
  still works; then the qualifier; then a component name that holds exactly one body.
  A bare name several components share is refused as `BODY_AMBIGUOUS` with every
  candidate, never answered for whichever came first.
- **All lengths are centimetres** — Fusion's internal unit. Not millimetres.
- Wire format is stateless Streamable HTTP JSON-RPC at `http://127.0.0.1:9877/mcp`
  (default). The legacy stdio sidecar was removed in 0.24.0: `--mode mock` is the
  opt-in fixture, `--mode proxy` a lazy stdio bridge that answers the handshake and
  listings from the canonical tables and dials the endpoint only inside a call, and
  bare invocation starts no server. `ping` never touches the Fusion API.
  `--fusion-status` is read-only (one of `ready`, `fusion_down`,
  `fusion_up_addin_down`, `starting_or_unknown`, `other_endpoint`,
  `remote_or_unsupported`); `--ensure-running` runs only after the human agrees,
  enables Run on Startup (installed manifest, then the live Script property),
  launches Fusion detached or the add-in through guarded UI automation, and reports
  failures as structured reasons. Shipped manifest stays `runOnStartup: false`.
- **A bind other than loopback requires the shared token**; a loopback address
  (`127.0.0.0/8`, `::1`) or `localhost` requires none unless a token is configured, in
  which case every request must present it. `autodesk-fusion-mcp --init-token` writes
  64 hex characters to `~/.autodesk-fusion-mcp-token` (mode `0o600`) with
  `FUSION_MCP_TOKEN_FILE` overriding the path and `FUSION_MCP_TOKEN` the value. A
  non-loopback `FUSION_MCP_HTTP_HOST` disables the HTTP listener without one, and
  every HTTP request must carry `Authorization: Bearer <token>` (compared with
  `hmac.compare_digest`), with anything else refused by a typed 401 before dispatch.
  The filename, the two variables, the comparison and the refusal factories live once,
  in `addon/server/token.py`, which `src/autodesk_fusion_mcp/_token.py` imports by path.
- Errors are data (`ok: false`, `error_kind`, `hints`), never raised across the wire. A
  new failure mode gets a rule in `addon/server/hints.py` — the canonical table, which
  `src/autodesk_fusion_mcp/hints.py` imports by path rather than copying.
- A parameter the add-in can refuse from the parameters alone belongs in
  `addon/server/rules.py`, which the handler raises from and mock mode answers with: one
  message, one `error_kind`, both sides. `tests/test_rules.py` compares the two answers.
- A domain `handler_*.py` module is a mixin (the base itself, `handler_base.py`, is not):
  it inherits `HandlerBase` only under `TYPE_CHECKING`
  (`_Contract`, bound to `object` at runtime), so a checker sees `self._root` and the
  shared helpers while the hierarchy `CommandHandler` composes stays unchanged.
  `tests/test_addon_sources.py` enforces both halves, and `handler_base.py` says why.
- Every tool has a mock handler, so `--mode mock` works without Fusion.

## Scripted edits

- **Require the anchor to match — exactly once.** `str.replace` returns the string
  unchanged when the old text — the anchor — is absent, so a scripted edit that
  changed nothing exits zero and reads like one that worked. Count the occurrences:
  `text.count(old)` must be 1 — 0 means the anchor is gone, more than 1 means it is
  ambiguous; stop rather than write. Insert whole lines — a new bullet or section —
  rather than reflowing the paragraph an anchor sits in: prose in this file is
  hard-wrapped at the MD013 limit (`.markdownlint-cli2.jsonc`), so a reflow breaks an
  anchor that spans a line break.
- **Set the line ending explicitly.** `.gitattributes` puts text files on `eol=lf`,
  while `*.ps1`, `*.bat` and `*.cmd` are checked out with CRLF by policy (see that
  file). On Windows, text-mode writes turn every `\n` into CRLF in the working tree
  while the blob stays LF. Pass `encoding="utf-8"` and `newline="\n"` —
  `newline="\r\n"` for those three suffixes. A file
  read back with `newline=""`, or as bytes, keeps its CRLF, so leave `newline` at its
  default: `read_text(encoding="utf-8")`.

## Commit messages

A commit's message describes **that commit's** work; a PR's history is read as a
list, and a squash merge keeps the headlines in `main` forever.

- **Never build one by repeating the previous `git commit -m`.** #212 shipped two
  commits with the identical headline `fix: answer the third review round` for
  different work: an amend had reused the text, the next commit copied the line, and
  the second commit's body described the first one's change while the work it actually
  carried was described nowhere. The correction lives in the PR's comments, because
  history cannot be rewritten.
- **Read the list before the PR opens:** `git log --oneline <base>..HEAD`. Two identical
  headlines, or a headline whose scope does not match its `git show --stat`, are visible
  there and nowhere else after the squash.
- Conventional Commits, in the shapes the history uses: `feat(scope):`, `fix(scope):`,
  `docs:`, `chore(release): x.y.z`.

## Boundaries

- **Never push to `main`.** The ruleset requires a reviewed PR, a green CI run and
  resolved review threads; direct pushes and force-pushes are rejected. This applies to
  the maintainer too.
- **Never merge a PR that still has unresolved review threads.** Inline comments — the
  CodeQL/Dependabot findings especially — are review threads. Resolve every one first,
  by fixing it or by replying with why it does not apply. See _Merging_ below.
- Never create a GitHub release by hand: pushing a `v*` tag runs `release.yml`, whose
  publish step attaches the wheel, sdist, Community Store zip, SBOM and provenance. A
  release made first leaves the workflow failing and the assets unpublished
  (`CONTRIBUTING.md`, Releasing).
- Never commit secrets. `.env` is gitignored — keep it that way.
- `--ensure-running` is consent-gated: call read-only `--fusion-status`, ask the
  human, then run it. Never close or restart Fusion without `--allow-restart-fusion`,
  never force-kill Fusion, and never ship the manifest with `runOnStartup: true`.
- Never edit `.venv/` by hand, and do not run `uv sync` while an MCP server is running.
- Never call `close()` on the active Fusion document from `execute_code` — it crashed
  Fusion 2705.
- Do not "fix" `addon/` type errors by adding ignores; `adsk` cannot resolve outside
  Fusion and the directory is excluded on purpose.
- Do not edit `build/`, `.venv/`, or `uv.lock` by hand (`uv lock` regenerates it).

## Merging

A ranked item is worked through the loop in `docs/WORK-LOOP.md` — design, implement, live
proof, the review loop and its exit conditions, the gates, then the merge below.

`main` takes PRs only, and merging needs an approving review a solo author cannot give
themselves, so the merge is `gh pr merge <pr> --squash --admin --delete-branch`.
**`--admin` bypasses the entire ruleset**, including
`required_review_thread_resolution`, so the check is yours:

```bash
python scripts/check_review_threads.py <pr>   # exit 0 = mergeable, 1 = threads open
gh pr view <pr> --json reviews --jq '.reviews[] | "\(.author.login) [\(.state)]\n\(.body)"'
gh pr merge <pr> --squash --admin --delete-branch   # only after those two are clean
```

`--delete-branch` is part of the command, not a courtesy:
`delete_branch_on_merge` is set on the repository, and the admin merge path still
leaves the head branch behind — which is how 59 branches (25 local, 35 remote) had
piled up by 2026-11-28, every one with a merged PR and none holding unmerged work.

The `threads` CI job runs the same script, so open threads show up as a failing check. A
red `threads` check is never "fine, merge anyway", and failing to _query_ threads is a
failure too: an unchecked merge is not a clean merge. Bot findings are review threads
too — fix each one, or record in the thread why it does not apply.

## Available tools (107)

Grouped by area; `docs/TOOLS.md` has the argument-level description of each tool and
`addon/server/tools.py` (imported by `src/autodesk_fusion_mcp/tools.py`) is the
schema. A name not in this table is not a tool:
list_tools returns exactly these, and the add-in dispatches on the same strings.
`docs/TOOLS.md` records which of them has answered a real Fusion and what it answered —
date, `app.version` and PR in each row's `Evidence` cell, `unproven` with a reason where
nothing has, and the build in the `Proven` cell beside it.

| Area | Tools |
| --- | --- |
| Document | `new_document`, `save_document`, `get_design_type`, `set_design_type` |
| Scene & Query | `ping`, `health`, `get_scene_info`, `get_object_info`, `list_edges`, `list_faces`, `list_components`, `get_bounding_box` |
| Sketching | `create_sketch`, `draw_rectangle`, `draw_circle`, `draw_line`, `draw_arc`, `draw_spline`, `create_polygon`, `draw_circles`, `add_constraint`, `auto_constrain`, `add_dimension`, `offset_curve`, `trim_curve`, `extend_curve`, `project_geometry` |
| Features | `extrude`, `revolve`, `sweep`, `loft`, `fillet`, `chamfer`, `shell`, `mirror`, `create_hole`, `rectangular_pattern`, `circular_pattern`, `create_thread`, `draft_faces`, `split_body`, `split_face`, `offset_faces`, `scale_body`, `suppress_feature`, `unsuppress_feature` |
| Body Operations | `move_body`, `rename_body`, `boolean_operation`, `delete_all`, `undo` |
| Timeline | `get_timeline`, `set_timeline_position`, `delete_feature` |
| Direct Primitives | `create_box`, `create_cylinder`, `create_sphere`, `create_torus`, `create_box_parametric` |
| Surface Operations | `patch_surface`, `stitch_surfaces`, `thicken_surface`, `ruled_surface`, `trim_surface` |
| Sheet Metal | `create_base_flange`, `create_flange`, `create_bend`, `flat_pattern`, `unfold` |
| Construction Geometry | `create_construction_plane`, `create_construction_axis`, `create_ucs` |
| Assembly | `create_component`, `move_component`, `add_joint`, `create_as_built_joint`, `create_rigid_group`, `set_joint_value` |
| Inspection & Analysis | `measure_distance`, `measure_angle`, `get_physical_properties`, `create_section_analysis`, `check_interference`, `compare_meshes` |
| Appearance & Parameters | `set_appearance`, `set_color`, `get_parameters`, `create_parameter`, `set_parameter`, `delete_parameter` |
| Import | `import_mesh`, `import_step` |
| Export | `export_stl`, `export_step`, `export_f3d`, `export_view_sheet`, `export` |
| CAM / Manufacturing | `cam_create_setup`, `cam_create_operation`, `cam_generate_toolpath`, `cam_post_process`, `cam_list_setups`, `cam_list_operations`, `cam_get_operation_info` |
| Code Execution | `execute_code` |
| Perception | `render_view` |
| Diagnostics | `report_issue` |

## Response shape

Success is `ok: true` plus the tool's own fields and, on mutations, `deltas`
(`body_count_*`, `mass_g_*`, `bbox_before`/`bbox_after`). Failure is data, never an
exception: `ok: false`, `error_kind`, `error_message`, `hints`, `traceback`.

`error_kind` is a stable tag to branch on — `PROFILE_NOT_CLOSED`, `SKETCH_NOT_FOUND`,
`BODY_NOT_FOUND`, `BODY_AMBIGUOUS`, `SELF_INTERSECTION`, `REGEN_FAILED`, `BOOLEAN_NO_OP`,
`AXIS_OUT_OF_PLANE`, `INVALID_INPUT`, `NO_ACTIVE_DESIGN`, `DESIGN_TYPE_MISMATCH`,
`NOT_ENTITLED`, `TIMEOUT`, `TIMEOUT_RUNNING`, `UNKNOWN_COMMAND`, `NAME_NOT_FOUND`,
`GEOMETRY_UNSUPPORTED`, `FUSION_REFUSED`, `WORKSPACE_UNAVAILABLE`, `SCRIPT_ERROR`,
`INTERNAL_ERROR`, `UNAUTHORIZED`, `NOT_CONNECTED`, `UNKNOWN`.
`NOT_ENTITLED` is Fusion refusing the API for this account (seen on `auto_constrain`:
"not available since user is restricted") — not a parameter problem, so use an approach
that does not need that API.

Ten of these say what the caller's next move is:

- `NAME_NOT_FOUND` — enumerate the design (`get_scene_info`, `list_components`), then retry
  by name; for a CAM name, `cam_list_setups` then `cam_list_operations`, since no scene
  call lists a setup.
- `BODY_AMBIGUOUS` — several components hold a body of that name, and the refusal lists
  each qualified candidate: pass one as `Component/Body` (an occurrence name where the
  component is placed twice). Fusion does not make body names unique, so this is the
  ordinary state of a design assembled from components.
- `GEOMETRY_UNSUPPORTED` — pick a different face or edge; the body does not have that
  geometry.
- `FUSION_REFUSED` — Fusion did not do what was asked: check the state, then retry or
  change the call.
- `WORKSPACE_UNAVAILABLE` — open the workspace (Manufacturing, a viewport, the appearance
  library, the Data Panel), once.
- `SCRIPT_ERROR` — fix the script `execute_code` was handed.
- `INTERNAL_ERROR` — a bug in the add-in; report it.
- `UNAUTHORIZED` — the add-in requires the token and this request did not present it
  (`Authorization: Bearer <token>`): run `autodesk-fusion-mcp --init-token` (once),
  then restart the add-in. Nothing was dispatched, so no design state changed.
- `TIMEOUT_RUNNING` — the command was already claimed or running when the bridge gave
  up, so it may have applied: run `get_scene_info` (and the family's verify check)
  before retrying. A bridge `TIMEOUT` means it was cancelled while pending and never
  ran, so it is safe to retry once the main thread responds; other `TIMEOUT`s (e.g.
  the CAM generation bound) carry their own hints and are not this guarantee.
- `NOT_CONNECTED` — `--mode proxy` could not reach the add-in's HTTP endpoint: call
  `--fusion-status`, ask the human whether it may start Fusion and the add-in, then
  run `--ensure-running` and retry (or start Fusion and run the add-in manually).
  The proxy dials on demand, so no client restart is needed once the endpoint
  answers. If the connection dropped after the request was sent, the hints say to
  run `get_scene_info` before retrying a mutation.

Seven measured behaviours, worth reading instead of guessing:

- **A CAM operation needs a tool before it can generate, and a tool is a JSON object
  whose shape must be complete.** Measured on Fusion 2706.1.17: an operation with no tool
  fails at `generateToolpath` with `hasError` and `"Toolpath requires tool to be
  selected."`, while the future never completes — so the wait's own bound reported
  `TIMEOUT` for a cause Fusion had named. `Tool.createFromJson` accepts a complete tool
  object (every key a shipped library entry carries, including `holder` and one
  `start-values.presets` entry), `Operation.tool` takes the result, and Fusion registers
  it in `documentToolLibrary` by itself (`count` 0 → 1); generation then completes, and
  the operation reports `has_toolpath: true` through `cam_get_operation_info` (or
  `cam_list_operations`) — `cam_generate_toolpath` itself answers `generated`, `scope`
  and the name it resolved, and never whether the toolpath is valid.
  **A partial object is not refused — it crashed Fusion**
  (no `holder`, empty `start-values`), taking the document's unsaved state with it, which
  is why `addon/server/cam_tool.py` emits the whole shape — and why a caller-supplied
  `tool_json` is only shape-checked: 257 of Fusion's own 807 sample tools carry no
  `holder`, so requiring the blocks would refuse tools Fusion ships. The tool passes
  centimetres in and converts to the library's millimetres at that one boundary. Only the
  flat end mill is measured end to end; anything else wants `tool_json`.

- **Sketch draw tools report where the geometry landed, not where you asked.** Measured
  on Fusion 2706: curve points are read in the sketch's _own_ frame, so a `z` is projected
  onto the sketch plane rather than added to its offset, and repeating the plane's
  `z_offset` doubles it. The result carries
  `model_center`/`model_origin`/`model_start`/`model_end`/`model_points` (cm, model space),
  plus `ignored_z` and a `note` when a non-zero `z` was discarded. To move geometry, move
  the plane: `create_sketch(z_offset=...)`.
- **`revolve`'s axis is model space and must be coplanar with the profile.** Measured on
  Fusion 2706.1.17: `axis_origin_*` and `axis_direction_*` are model-space centimetres,
  a direction is normalised so its magnitude does not matter, and an axis leaving the
  sketch plane is refused as `AXIS_OUT_OF_PLANE`. Read
  `axis_model_start`/`axis_model_end` to confirm where it ran; an origin off the plane
  also carries `axis_snapped_to_sketch_plane: true`.
- **`extrude`'s `direction` is judged before anything is built, and `negative` builds one
  side.** Measured on 2707.1.23: a value the tool cannot read (`"both"`, a capitalised
  spelling) is refused `INVALID_INPUT` rather than extruded positive with `ok: true`;
  `positive` spans 0 → +h, `negative` −h → 0, `symmetric` −h/2 → +h/2. The side comes from
  `ExtentDirections` through `setOneSideExtent`, because `setDistanceExtent` is retired
  and its first argument is `isSymmetric` - passing `direction == "negative"` there built
  twice the height, centred (`#227`).
- **On `extrude`/`revolve`/`sweep`/`loft`, a `cut`, `join` or `intersect` hits every body
  the profile reaches — name `target_body` unless that is what you want.** Left out, the
  choice is Fusion's own inference (`participantBodies` empty); `target_body` sets that
  property and copies nothing. Measured on Fusion 2706: a loft whose sections spanned the
  seam between two touching blocks cut **both**. A body that does not exist is
  `BODY_NOT_FOUND`; naming one with `operation="new_body"` is `INVALID_INPUT`, since a
  new body is the feature's output, and a mistyped `operation` is refused before any of
  that — it invalidates the whole call.
- **`undo` steps the timeline back and says whether it could verify that.** Measured on
  Fusion 2706: on a parametric design the marker moves back one step synchronously and the
  reply is `{undone: true, verified: true, marker_position: n, timeline_count: m}` — the
  feature stays in the timeline, rolled back rather than suppressed (`applied: false`,
  `is_suppressed: false`, `health: healthy`, measured), so `timeline_count` does not drop.
  `{undone: false, verified: true, reason: ...}` means nothing was left to undo. Direct
  designs have no timeline, so the undo is asynchronous: `{undone: "issued", verified:
  false}`, to be confirmed with `get_scene_info`.
- **Fusion's editable-document limit stops saves persisting while `saveAs` still reports
  success.** Measured on Fusion 2707.1.38 during the #211/#221/#256 probes: after many
  fresh probe documents accumulated, `Document.saveAs` returned true and renamed the
  active document, then reading `doc.dataFile` raised
  `3 : Failed to get temporary file`; `doc.isSaved` read false, `doc.isModified` true,
  and the copy never appeared in the folder. Fusion's personal-use plan allows 10
  editable documents at once (Autodesk's support article "Changes to Autodesk Fusion
  for personal use"); deleting the probe project and restarting Fusion cleared it, and
  the next fresh probe saved source and copy with `is_modified: false`.
  `addon/server/hints.py` classifies this as `FUSION_REFUSED` with the limit and
  recovery steps. Live probes reuse documents instead of accumulating open ones — at
  most one source plus one copy per probe — and close or delete documents in the
  Data Panel when the limit is hit.

Read the deltas before rendering. `body_count_delta: 0, mass_g_delta: 0` means the
operation moved nothing **by those two measures** — read the bbox before concluding it did
nothing, because `move_body` moves geometry with both at zero. The box can also be
identical: a body moved inside another's extents leaves the union untouched, which is why
`move_body` carries no such warning at all. Check interference before retrying, and note
that with `keep_tool=True` the body count does not drop even when the cut worked, so read
`mass_g_delta`. A mutation whose
count, mass _and_ bbox all come back identical carries a `warning` saying so ("nothing
changed in the snapshot: …"), so a no-op is visible without reading three numbers.
`execute_code` is the exception in the other direction: a script that provably cannot
write — no store or delete through an attribute or a subscript, no import, decorator or
class definition, every call a collection accessor or an unshadowed read-only builtin
with no keyword or star argument — answers `read_only: true` and carries
neither the warning nor `deltas`, because a read that wears a mutation's warning teaches
an agent to skip it (`addon/server/rules.py::script_may_write` is the gate, `#209` the
measurement);
a command exempt from that judgement (thirteen today — `docs/TOOLS.md` lists them and
`addon/server/mutation_commands.py` records a reason for each) never carries the key.
Each `mass_g_*` is the **whole design's** mass — every body a component holds is in it,
counted once (measured on 2707.1.23, #222: summing `get_physical_properties` over the
bodies is what reconciles). Each field is `null` when its own side's mass could not be
read — the side that was read keeps its number, and the delta is `null` whenever either
is. That is not the same as `0.0`: unknown is not zero, and a `null` never triggers the
warning.
After a mutation, run the check for its family — [docs/VERIFYING.md](docs/VERIFYING.md)
names one per family, what correct looks like, and the reply field to read.
`render_view` costs 200KB–2MB of base64, so render at a checkpoint rather than after
every mutation: deltas say whether a feature did _something_, a render whether it did
the _right_ thing.

## MCP protocol features

- **Tool annotations** — `readOnlyHint`, `destructiveHint`, `idempotentHint` on every tool.
  Untrusted behavioural hints, not authorization. See the
  [MCP Tools specification](https://modelcontextprotocol.io/specification/2026-07-28/server/tools).
- **Resources** — `autodesk-fusion-mcp://status`, `autodesk-fusion-mcp://design`, `autodesk-fusion-mcp://parameters`
- **Resource templates** — `autodesk-fusion-mcp://body/{name}`, `autodesk-fusion-mcp://component/{name}`
- **Prompts** — `create-box`, `model-threaded-bolt`, `sheet-metal-enclosure`
- **Structured errors** — `isError=True` when the add-in reports a failure, carrying
  `error_kind`, `hints` and a traceback so an agent can branch on the failure mode.
- **Mock mode** — `--mode mock` returns test data without Fusion running
- **Lazy stdio proxy** — `--mode proxy` serves the canonical tools, resources and
  prompts over stdio with Fusion closed and dials the HTTP endpoint only when a tool
  or resource is read; an unreachable add-in makes a tool call answer `isError`
  `NOT_CONNECTED` with hints and a known resource read degrade to a JSON error
  document.
- **Consent-gated startup helper** — `--fusion-status` read-only classification and
  `--ensure-running` after human consent; `--allow-restart-fusion` for a graceful
  close/relaunch that aborts on a save prompt. Details and macOS caveats:
  `docs/STARTUP.md`.

## Important constraints

- **An add-in change is not done until Fusion answers it.** A fake proves the call's
  _signature_, never that Fusion accepts it: `ruled_surface` shipped with its
  `createInput` arguments in the wrong order, and the surface family was green-tested
  against fakes named after APIs that do not exist. So every add-in change gets a live
  check — reproduce the failure through the tool first, then call it again after the fix,
  and paste the envelope and `deltas` into the PR body with `app.version`. Geometry
  changes get a `render_view` at a checkpoint. Reload first: the running add-in is the
  class Fusion loaded at start-up, so an edit plus `scripts/reload_addin.py` is the only
  way the tool you call is the tool you wrote.
- **A fake declares Fusion's shipped arity and types.** Read the call site against the
  binding (`…\webdeploy\production\<hash>\API\Python\packages\adsk\`) or the C++ headers;
  do not copy the handler's argument list into the fake. Check the types Fusion _enforces_,
  not the ones its prose implies: measured on 2706, a raw `Point3D` is accepted where
  `setByThreePoints`, `setByPerpendicularAtPoint` and `ScaleFeatures.createInput`
  document a point entity, while a `ConstructionPlane` in a `BRepFace` slot is
  refused. `scripts/check_fusion_api.py` checks the names; only a call settles the
  rest.
- **One operation per tool call.** Fusion's API is not thread-safe and complex scripts
  crash the add-in.
- **No loops inside execute_code** — three similar features are three tool calls.
- **Keep execute_code under ~15 lines.** Prefer the dedicated tools.
- **Units are centimetres** — Fusion's internal API, not millimetres.
- **Split timeout budget.** A command waits at most 10 s to start
  (`QUEUE_WAIT_TIMEOUT_S`, capped by its own timeout) and then has a 30 s execution
  budget from start (`SNAPSHOT_RESERVE_S` = 5 s keeps CAM waits inside it for the
  snapshots); timeout envelopes carry `queued_s` / `elapsed_s` and the message names
  them. A slower command returns a timeout error.
- **body_name preferred over body_index**, so a lookup survives a rebuild.
- **Verify after each step** with `get_scene_info` or `get_object_info`.
- **Name everything** so later steps can reference it reliably.

## Troubleshooting

- "Not connected" means the add-in is not running: Fusion → Shift+S → Add-Ins → Run.
- A timeout means the main thread is blocked (modal dialog, heavy computation).
- If a merge looks live but Fusion behaves as before, the add-in is running the class it
  loaded at start-up: `uv run python scripts/reload_addin.py` reloads it and then proves
  the running class answers exactly the methods the command modules declare (see
  `docs/TESTING.md`).
- After any error, call `get_scene_info` to check whether the operation partially applied.
- Logs are written to `~/autodeskfusionmcp.log` by the add-in.
