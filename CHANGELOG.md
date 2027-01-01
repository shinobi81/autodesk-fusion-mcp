# Changelog

All notable changes to this project are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
Versions before 0.3.0 use the shared date 2026-11-01, the day this project was tagged
and published; they are the fork history.

## [0.25.1] - 2027-01-01

A **patch**: `--mode proxy` (#373) and the consent-gated startup commands
`--fusion-status` / `--ensure-running` (#375) are additive CLI surface with no
contract change (the patch row's "an optional argument added"): existing tools,
arguments, reply keys and `error_kind`s are unchanged. Changing the documented client
default to the proxy is documentation only (`none` alone).

### Added

- **Lazy stdio proxy (`--mode proxy`)** (#373). A stdio MCP server that starts with
  Fusion closed: it answers the handshake, `tools/list`, resource lists and templates,
  prompts and the unknown-name refusals from the canonical tables shipped in the
  package, and dials `http://127.0.0.1:9877/mcp` only inside `tools/call` and
  `resources/read`. An unreachable endpoint answers `isError` with `NOT_CONNECTED` and
  hints; a known resource read degrades to the JSON error document mock mode returns;
  a call outliving the 45 s client timeout answers `TIMEOUT` with
  verify-before-retrying hints. Once the add-in is running, the next call succeeds with
  no client restart.
- **Consent-gated Fusion and add-in start** (#375). `--fusion-status` is a read-only
  probe classifying the endpoint as `ready`, `fusion_down`, `fusion_up_addin_down`,
  `starting_or_unknown`, `other_endpoint` or `remote_or_unsupported` (`--json` for one
  object). After the human agrees, `--ensure-running` enables Run on Startup in the
  installed manifest and the live Script property, launches Fusion detached and/or
  the add-in, verifies the live property, and reports failures as structured reasons;
  `--allow-restart-fusion` adds a graceful close/relaunch that aborts on a save
  prompt. The shipped manifest stays `runOnStartup: false`; the one-shot commands
  start no server.

### Changed

- **The lazy stdio proxy is the documented client default** (docs). README's client
  entries use `uvx autodesk-fusion-mcp --mode proxy`, because a client pointed at the
  raw HTTP URL reports the server as failed at session start whenever Fusion is
  closed. The HTTP URL stays documented as the zero-process alternative and for LAN
  setups. No runtime change.

## [0.25.0] - 2026-12-30

A **minor**: #368 gives a bridge timeout that already started its own kind,
`TIMEOUT_RUNNING`, so `TIMEOUT` no longer classifies every bridge timeout - a caller
branching on the old `TIMEOUT` meaning has to read the new kind (the minor row's "an
`error_kind` that was already classified, renamed or repurposed"). The rest of the
range is patch: #370 adds `health` reply keys (`busy`, `main_thread_answered`,
`current_command`, `elapsed_s`) and reports the split queue/execution budgets as
`queued_s`/`elapsed_s` (a key added; the timeout defect fixed), #369 guards
`drain_queue` against `doEvents` re-entrancy and bounds a drain pass, #365 turns a
script's `SystemExit` into a `SCRIPT_ERROR` refusal instead of escaping the bridge (a
refusal typed where it used to escape or answer `UNKNOWN`), #364 makes `execute_code`'s
`read_only` gate fail closed (a wrong `read_only: true` replaced by the answer the
call promised), #367 and #366 share the transport dispatch and split reporting
without a contract change, and #363 fixes the release SBOM to the runtime closure;
PRs #366 and #367 would be `none` alone.

### Added

- **A bridge timeout says whether the command may have applied** (#368). `WorkItem`
  carries a locked `PENDING -> CLAIMED -> RUNNING -> DONE` state machine (`CANCELLED`
  only from `PENDING`). A timeout that cancels a still-`PENDING` item answers
  `TIMEOUT` with `may_have_applied: false` and `state: pending`; a `CLAIMED`/`RUNNING`
  item keeps running, its result is discarded, and the reply carries the new
  `TIMEOUT_RUNNING` kind, `may_have_applied: true`, the observed state and
  verify-before-retry hints. `stop()` cancels only queued `PENDING` items.
- **The bridge splits queue and execution time** (#370). `submit(command,
  timeout=30.0, queue_timeout=None)` waits `queue_timeout` (default `min(timeout,
  10 s)`) for the item to start, then gives execution the `timeout` budget measured
  from its start (worst case 40 s, inside the client's 45 s). Both timeout envelopes
  carry `queued_s` and `elapsed_s` and state them in the message. CAM generation waits
  scale to the remaining execution budget minus a 5 s snapshot reserve
  (`_generation_wait_timeout`), and the timeout hint names the bound actually used.
- **`health` answers from a bridge watchdog while a command executes** (#370). A
  running command yields `busy: true`, `current_command`, `elapsed_s`, `queue_depth`,
  `main_thread_answered: false` and cached `app_version`/`active_document` without
  queueing; idle `health` still runs on the main thread and adds `busy: false`,
  `main_thread_answered: true`. `scripts/health_check.py` reports the fields while
  keeping its exit codes, and the HTTP client parses decimal fields as floats.

### Changed

- **A handler pumping `adsk.doEvents()` cannot re-enter `drain_queue`** (#369). A
  non-blocking drain lock makes the nested `notify` return immediately, and each pass
  is bounded by 1 s (`DRAIN_BUDGET_S`) and 64 items (`DRAIN_MAX_ITEMS`, checked
  between items so one long command still finishes), leaving the remainder for the
  next `notify` or the 200 ms timer. The fake runtime's `doEvents` now delivers
  `notify` to registered custom-event handlers instead of being a no-op.

### Fixed

- **`execute_code` fails closed on read-only classification** (#364). Imports,
  decorators, class definitions (and the three-argument `type()` form), keyword and
  star call arguments and calls through aliases or shadowed names now answer may
  write and earn no `read_only: true`; bare read-only names must be untouched Python
  builtins in callee position. Handler and mock tests cover the bypasses, and
  `docs/TOOLS.md` records the live probe (#325).
- **A script's `SystemExit` no longer escapes the bridge** (#365). `execute_code`
  catches `BaseException` and turns `SystemExit`, `KeyboardInterrupt` and
  `GeneratorExit` into a `SCRIPT_ERROR` refusal with the namespace and may-write
  hints; `drain_queue` records any remaining `BaseException` as `INTERNAL_ERROR` on
  the item, and `submit` answers the typed envelope with hints instead of raising (or
  vanishing under `-O`) on a `None` result.
- **The release SBOM lists runtime dependencies only** (#363). `release.yml` exports
  the runtime closure with `--no-hashes --no-dev --no-emit-project` and checks it
  with `scripts/check_sbom.py`, so test and lint tools and the project's own `-e .`
  line no longer appear.

### Under the hood

- **Shared transport dispatch** (#367). Mock mode and the HTTP endpoint now share
  `addon/server/dispatch.py` for schema-declared `None` filtering, schema gate
  refusals, journaling, `report_issue` interception and failure envelopes, with
  parity tests over both adapters. No contract change.
- **Reporting split into focused modules** (#366). `addon/server/reporting.py`
  becomes the unchanged public facade over `reporting_journal`, `reporting_scrub`,
  `reporting_draft`, `reporting_filing` and `reporting_surface`; scrubbing an
  already-scrubbed field stays unchanged and the network-isolation tests pin the
  filing module's seams.

## [0.24.0] - 2026-12-29

A **minor**: #315 adds the `create_base_flange` tool (the minor row's "a tool added"
case), and #323 removes the legacy TCP socket, `FusionConnection` and the
`--mode socket`/`--host`/`--port` CLI arguments that went with it; 0.23.0 deprecated
that transport for one minor - a caller has to change. #314 (an optional `as_name`
argument added; save-document refusals and `dataFile` reads fixed, with a
whitespace-only `name` no longer echoed as `name_ignored` - a fix, not a contract
break) and #319 (the
editable-document-limit failure now gets its own `FUSION_REFUSED` hints instead of
the generic numbered fallback) are patches; #321 (corrects the `undo` description
and mutation reason, no behaviour change) would be at most a patch. #313 (README
front page, capture, guards) is a documentation-and-test `none`, while #320
(ARCHITECTURE queue-drain correction) and #322 (CHANGELOG citation) are
documentation-only `none`.

### Added

- **`create_base_flange` makes a sheet-metal body from a closed sketch profile**
  (#315). It creates a base flange through `FlangeFeatures.createBaseFlangeInput`,
  and Fusion assigns its default sheet-metal rule on the call - no rule parameter or
  pre-assignment is needed (measured on `2707.1.38`: the design rule `Steel`,
  thickness 0.25 cm, bend radius 0.25 cm); `create_flange` can then fold a wall on
  the body. The `sheet-metal-enclosure` prompt now calls `create_base_flange` and
  passes its height as `create_flange`'s `distance`; the tool count is 107.
  `docs/VERIFYING.md` and `docs/TOOLS.md` record the `create_base_flange`,
  `create_flange`, `create_bend`, `flat_pattern` and `unfold` proof measured on
  `2707.1.38`, including the refusals and `flat_pattern`'s no-op warning (read
  `root.flatPattern.flatBody` through `execute_code` instead).
- **`save_document` branches a named copy with `as_name`** (#314). The optional
  `as_name` saves the active document as a named copy and keeps working on that
  copy, leaving the original saved document untouched (measured on `2707.1.38`). A
  saved document's copy goes into its own `dataFile.parentFolder`; an untitled one
  uses Fusion's active data folder, as `name` does. A non-blank `name` beside
  `as_name` is refused `INVALID_INPUT`, `name` and `as_name` must be strings, a blank
  `as_name` is refused, and a whitespace-only `name` is no longer echoed as
  `name_ignored`; handler and mock share the rule. `dataFile` reads around a
  successful `saveAs` are guarded: a save answers `saved: true` with `folder: null`
  instead of an error when the folder cannot be read, and a saved-document copy
  without a readable folder refuses `WORKSPACE_UNAVAILABLE` before writing.

### Changed

- **README.md is a front page** (#313). It opens on a one-line description and a
  real animated capture (`docs/images/demo.gif`, three `render_view` frames from
  Fusion `2707.1.38`), followed by What's new, Install shortest path first (Community
  Store Option A, pinned `uvx` Option B), `execute_code` with its read-only gate and
  bounds, and Trust linking the docs and the CI gates. SECURITY.md and SUPPORT.md drop
  the stale "install from a tag rather than PyPI" wording, and
  `tests/test_packaging.py` guards the What's new block's version and date and the
  local GIF capture (at most two megabytes).
- **The `undo` description and the queue-drain docs are corrected** (#320, #321,
  #322). The `undo` tool description and the mutation exemption reason now say a
  parametric undo steps the timeline marker back - the feature stays in the timeline
  rolled back rather than suppressed (`applied: false`, `is_suppressed: false`,
  measured on `2706.1.17`) - and `docs/ARCHITECTURE.md` states that each CustomEvent
  drains every queued item on the main thread instead of draining one item per event.
  No behaviour changed; the 0.4.0 CHANGELOG entry carries a dated correction citing
  (#316, #321), tightened by #322.

### Removed

- **The legacy transport is removed; the add-in is HTTP-only** (#323). The add-in
  starts only its embedded Streamable HTTP endpoint on `http://127.0.0.1:9877/mcp`
  (`FUSION_MCP_HTTP_HOST` / `FUSION_MCP_HTTP_PORT`); no TCP socket is opened on
  `127.0.0.1:9876`. `addon/server/socket_server.py`, the package's `FusionConnection`
  (`src/autodesk_fusion_mcp/connection.py`), the devcontainer TCP wrapper, the
  socket-framing fuzz target and its `fuzz/_bridge.py` helper are deleted. The CLI
  drops `--mode socket` and `--host`/`--port`: `--mode socket` (or `--mode=socket`),
  an unknown mode and a bare invocation exit 2 with a usage message naming the
  configured HTTP endpoint, while `--mode mock`, `--install-addon`, `--init-token`
  and `--help` remain and running with no mode starts no server. The token handling
  is HTTP-only, and the token-status log line prints only once the HTTP listener has
  started. The completed 0.23.x deprecation window, the migration steps and the
  per-path tooling fate are recorded in `docs/DEPRECATIONS.md` (#255, #323).

### Fixed

- **A save failure names Fusion's editable-document limit** (#319). The
  `3 : Failed to get temporary file` failure measured on `2707.1.38` - and clearer
  editable-document-limit wordings matched defensively, not observed live - now
  classifies as `FUSION_REFUSED` with hints naming the 10-editable-documents-at-once
  limit on the free/personal plan, closing or deleting documents in the Data Panel to
  free a slot, and deleting the project that holds them and restarting Fusion. The
  README troubleshooting table and AGENTS.md record the measured incident and the
  live-probe practice of reusing documents.

### Under the hood

- **Tests, guards and the journal tag follow the removal** (#323).
  `tests/test_addon_socket.py`, `tests/test_connection.py` and the socket-framing
  case in `tests/test_fuzz_targets.py` are gone; the `execute_code` script-error
  tests moved to `tests/test_addon_execute_code.py`; `tests/test_deprecation.py` now
  guards the removal and sweeps tracked source and docs for the removed transport
  outside the history records; `tests/test_addon_http.py` and
  `tests/test_server_protocol.py` pin the surviving HTTP endpoint and MCP/CLI
  surface, and the router's generic-exception journal tag changed from
  `NO_CONNECTION` to `INTERNAL_ERROR` (`src/autodesk_fusion_mcp/server.py:131`).

## [0.23.0] - 2026-12-29

A **minor**: #307 makes the add-in serve MCP itself over a stateless Streamable HTTP
endpoint - a new caller-facing capability beside the unchanged TCP one (the minor
row's "a tool added" case); #309 requires `Authorization: Bearer <token>` on it
whenever the shared token exists (loopback included), and #310 opens a one-minor
deprecation window for the TCP socket and `--mode socket` while moving the repo's
`scripts/` from TCP to HTTP. #306 (the MCP surface made canonical in the add-in) has
no contract break and would be a patch, while #295 and #296 (release-workflow
tooling), #297, #299 and #305 (tests), and #298, #304 and #308 (docs) would be
`none`.

### Added

- **The add-in serves MCP over a stateless Streamable HTTP endpoint** (#300, #307).
  It answers `POST /mcp` on `FUSION_MCP_HTTP_HOST` / `FUSION_MCP_HTTP_PORT` (default
  `127.0.0.1:9877/mcp`), JSON-only, serving the modern `2026-07-28` request format
  and the `2025-11-25`, `2025-06-18` and `2025-03-26` handshakes on one path. It
  validates `Content-Type`, `Origin`, `Accept` and `Mcp-Param`/MCP headers, caps
  bodies at 16 MiB, refuses batches and `GET`/`DELETE` (405), and keeps no sessions.
  Every non-`ping` tool command except `report_issue` dispatches through the existing
  EventBridge main-thread queue; metadata (lists, `server/discover`), prompts and
  `report_issue` answer in process, `ping` (including `resources/read` of the status
  resource) uses the bridge fast path, the other `resources/read` commands dispatch
  `get_scene_info`/`get_parameters`/`get_object_info` through the queue, and
  `health` keeps the 5 s bound.
- **`HttpConnection`**, the package's client for the embedded endpoint (#302, #310).
  `src/autodesk_fusion_mcp/http_client.py` speaks the `2025-11-25` JSON-RPC request
  format with `Authorization: Bearer <token>` whenever the shared token is
  configured, raising `HttpProtocolError` for HTTP/JSON-RPC failures separately from
  a rendered tool error. `scripts/health_check.py`, `scripts/reload_addin.py` and
  `scripts/check_fusion_api.py` now go through it; `reload_addin` reloads through
  `execute_code` on the main thread. `FusionError` moved to `errors.py` so both
  transports share one type.
- **`Authorization: Bearer <token>` on the HTTP endpoint** (#303, #309). When a
  shared token is configured, every HTTP request - loopback included - must present
  it before dispatch or receives HTTP 401 with `WWW-Authenticate: Bearer` and a typed
  `UNAUTHORIZED` refusal; `Origin` validation stays, and no token value is logged or
  echoed. A non-loopback `FUSION_MCP_HTTP_HOST` without a token disables only the
  HTTP listener (logged, and a message box naming `--init-token`), while startup and
  the legacy TCP listener continue.
- **The Community Store zip in every release** (#254, #295). `release.yml` builds
  `AutodeskFusionMCP-vX.Y.Z.zip` from `git ls-files addon` under the manifest's
  stem, refuses a tag that does not name the manifest version, checks the zip
  against the same tracked-file list as the wheel and sdist, and attests it alongside
  them - the five release assets.
- **`docs/DEPRECATIONS.md`** records the one-minor migration window (#255, #302,
  #310): the HTTP default, the deprecated socket, per-path tooling fate and
  migration steps.

### Changed

- **The MCP surface modules are canonical in the add-in** (#301, #306). The tool
  registry, result formatting, resources, prompts, `report_issue` journal/handling
  and the schema gate moved into `addon/server`, with the package's shims importing
  them by path; schema validation is stdlib-only (`jsonschema` stays a declared
  dependency for the parity tests only, with no runtime import), and no tool or
  schema behaviour changed.

### Deprecated

- **The TCP socket and `--mode socket` are deprecated through 0.23.x** (#302, #310).
  The add-in still starts the legacy TCP listener on `127.0.0.1:9876`
  (`FUSION_MCP_HOST` / `FUSION_MCP_PORT`) and the `#253` token behaviour is
  unchanged, so an unchanged 0.22.x sidecar keeps working. The 0.23.x package keeps
  `--mode socket` and prints a stderr-only `DeprecationWarning` naming
  `http://127.0.0.1:9877/mcp` and the 0.24.0 removal; `--mode mock` remains an opt-in
  development fixture. TCP, `--mode socket`, `FusionConnection` and the devcontainer
  TCP wrapper are removed in 0.24.0. README, ARCHITECTURE, AGENTS, SECURITY,
  TESTING, the devcontainer bridge (defaults to HTTP `9877`), `install-addon.sh` and
  `llms.txt` now describe the HTTP endpoint as the default; SUPPORT covers both
  listeners.

### Fixed

- **A release tag that does not name the tree's version is refused before the build**
  (#189, #296). `release.yml` compares the pushed tag with `pyproject.toml`'s
  `version` and exits naming both, so a mistyped tag cannot publish or attest a
  mislabelled wheel.

### Under the hood

- **The `addon` fakes derive a bounding box** (#185, #299): `FakeRoot` derives
  `boundingBox` from its own bodies and every occurrence tree beside the
  `physicalProperties` it already derived, so `_snapshot`'s bbox and
  `_orient_camera`'s centroid/distance arithmetic run through the fake root.
- **`handler_export` coverage** reaches its last two blocks (#187, #305):
  `_scene_center_and_radius` with bodies inside occurrences and `_orient_camera`
  with no design open.
- **Unjudgeable raise pins are keyed on file and reason** (#206, #297) so a
  duplicate raise, or one moved to another file, is reported rather than masked,
  while an edit above a pinned site does not rewrite the pin.
- **`docs/TOOLS.md` records resolved body names** for `set_color`, `move_body`,
  `export_stl` and `export_step` (#215, #298), with a fresh `export_step` live
  envelope measured on 2707.1.38.
- **The #255 Streamable HTTP design was recorded as a spec** (#304); #308 restored
  the ignore rule for the superpowers spec directory and removed the tracked file.

## [0.22.0] - 2026-12-28

A **minor**: #290 renames or drops the reply keys mock mode answers on 20 sketch,
assembly, inspection, parameter, export and `delete_all` tools - the same class of
change #281 took as 0.20.0's minor, so a client reading the old mock keys must
update. #292 (`add_constraint` `coincident` moved off an `UNKNOWN` refusal) and #293
(the view sheet's `isFitView` snapshot) would be a patch, and #284 (CI action pins)
a `none`.

### Changed

- **Mock replies for the remaining tools answer the add-in's exact key set** (#282,
  #290). `create_sketch` adds `z_offset`; `draw_rectangle` answers `sketch` and
  carries `ignored_z`/`note` when a z was dropped; `add_constraint`, `add_dimension`,
  `offset_curve`, `trim_curve` and `extend_curve` answer `sketch` and their own
  fields; `draw_circle` adds `center`; `draw_line` answers 3-value `start`/`end`;
  `draw_arc` drops `center`; `draw_spline` answers `points_count`; `create_polygon`
  matches the handler's keys; `create_component` answers `created`/`name`;
  `add_joint` and `create_as_built_joint` answer the full joint report;
  `create_rigid_group` answers `created`/`component_count`; `measure_distance` and
  `measure_angle` drop the echoed entities; `create_section_analysis` answers
  `created`; `check_interference` answers `interferences`/`count`; `set_appearance`
  answers `applied`/`target`/`appearance`; `get_parameters` adds `count` and
  cm-valued rows; `create_parameter` drops `comment`; `export_f3d` answers
  `exported`; `delete_all` answers `deleted`/`remaining`/`errors`. The reply-key
  parity test now covers all of them.
- **Parameter-only refusals are shared by handler and mock and judged before any
  design read** (#231, #290). An unknown `operation` on `extrude`, `revolve`,
  `sweep`, `loft` and `boolean_operation`, an invalid `design_type`, unknown joint
  axes and a one-profile loft answer `INVALID_INPUT` from one rule in
  `addon/server/rules.py` even with no active design - mock no longer answers
  `ok: true` for an unknown operation, and the `operation_not_judged` divergence is
  removed.

### Fixed

- **`add_constraint` `coincident` resolves `entity_one` as a sketch point** (#291,
  #292). The handler passed two curves to `constraints.addCoincident`, which takes
  a `SketchPoint` first, so a live call failed as `UNKNOWN` with a raw SWIG
  `TypeError`. `coincident` now resolves `entity_one` against `sketch.sketchPoints`
  like `midpoint` and passes the curve `entity_two` names; mock and the schema
  judge point-first types with point wording, and the fake rejects a curve in the
  point slot.
- **`export_view_sheet` snapshots and restores the caller's `isFitView`** (#186,
  #293). `_apply_view` sets `isFitView = True` per view while the camera snapshot
  carried only `eye`, `target`, `up` and `cameraType`; the flag now joins the
  snapshot and the restore. Measured transient on 2707.1.23 and 2707.1.38, so this
  hardens the snapshot shape rather than a reproduced caller-visible leak.

## [0.21.0] - 2026-12-27

A **minor**: #288 migrates the server to the MCP Python SDK v2 and moves answer
values a caller can read - `serverInfo.version` now names this package's
version, `resources/read` contents carry `mimeType: application/json`, and the
unknown-resource/prompt refusal is an `MCPError` (-32602) - while the `mcp`
floor and cap move to `mcp>=2.2.0,<3`. The dependency move alone would be a
patch; the moved answer values take the higher row.

### Changed

- **The server runs on the MCP Python SDK v2** (`mcp>=2.2.0,<3`; #172, #288).
  The lowlevel wiring moves from decorator registration to the `on_*`
  constructor handlers, so the server serves the 2026-07-28 protocol revision
  as well as the 2025-11-25 `initialize` handshake legacy hosts use. The
  handshake's `serverInfo.version` now reports this package's version; v1
  reported the `mcp` package's version.
- **`resources/read` answers `mimeType: application/json`** (#288), matching
  what `resources/list` advertises; v1's wrapper defaulted to `text/plain`.
- **Unknown resource and unknown prompt refusals** arrive as `MCPError`
  -32602 on the wire (#288); v1 sent JSON-RPC code 0.
- **Invalid tool arguments** are refused by the repo's own schema gate
  (#288): v2's SDK no longer validates tool arguments, so the refusal carries
  the gate's wording (`Unknown direction: 'both'. Expected one of: ...`) as an
  `is_error` result instead of v1's `Input validation error: <jsonschema
  message>`.

## [0.20.1] - 2026-12-27

A **patch**: #286 refuses a thickness no feature can build, replacing a wrong
success and an `UNKNOWN` refusal with `INVALID_INPUT` and no contract change; the
release PR touches only version files and this entry.

### Fixed

- **`shell` and `thicken_surface` refuse a thickness no feature can build**
  (#242, #286). `thickness` of `10**400` was admitted by `shell`'s type guard and
  unjudged by `thicken_surface`, so real mode raised an `OverflowError` that matched
  no hints rule and classified `UNKNOWN`, while mock answered `ok: true`. The shared
  `rules.thickness_refusal` now answers `INVALID_INPUT` - one sentence and its own
  hints per shape (not a number, too large for a float, not finite, zero or less) -
  raised by both handlers before the body lookup and answered by mock; mock no
  longer defaults a missing thickness to 0.1.

## [0.20.0] - 2026-12-27

A **minor**: the reply keys mock answers are renamed or dropped in #281, so a client
reading the old mock keys must update; #276 (dev dependency bumps) and #266 (CI action
pins) would be a patch and none on their own.

### Changed

- **Every feature, surface and primitive mock reply answers the add-in's exact key set**
  (#278, #281). Mock mode answered `body_name`, mock-only counts and echoed parameters
  where the add-in answers `feature_name` and the feature's own fields, so a rehearsal
  read keys that never come back live:
  - `extrude`, `revolve`, `sweep`, `loft`: `feature_name` instead of `body_name`;
    `loft` reports `profile_count` instead of `profile_sketch_names`; `sweep` drops
    `path_sketch_name`; `revolve` adds `axis_model_start`/`axis_model_end`.
  - `fillet`, `chamfer`, `shell`, `mirror`, `boolean_operation`, `scale_body`: the
    add-in's keys, including both uniform and non-uniform `scale_body` branches
    (`anchor` and `reference_sketch` added; `target_body`/`tool_body` become
    `target`/`tool` and `result_body` is dropped).
  - `create_hole` drops `body_name`; `create_thread` drops `body_name`, `face_index`,
    `is_modeled` and `note`, adds `face_diameter_cm` and `thread_diameter_cm` (both
    `null` - mock has no face to measure).
  - `patch_surface`, `stitch_surfaces`, `thicken_surface`, `ruled_surface` answer the
    add-in's keys; `trim_surface` answers `feature_name`, `body_name`, `kept_cells` and
    `cells` only.
  - sheet metal `create_flange`, `create_bend`, `flat_pattern`, `unfold` answer
    `feature_name`; the direct primitives `create_box`, `create_cylinder`,
    `create_sphere`, `create_torus` answer `created` plus their dimensions instead of
    `body_name`.
  - `suppress_feature`/`unsuppress_feature` answer `{suppressed|unsuppressed, feature}`.
  - The reply-key parity test added in #277 now covers 39 cases across the 36 feature,
    surface and primitive tools; `MOCK_DIVERGENCES` gains `revolve_axis_snap` (the
    snapped branch and the unjudged out-of-plane refusal need the sketch frame mock has
    no model of) and `no_op_warning_shape` (the envelope no-op warning differs in both
    directions), and `no_design_model` names `body_index`.
- **`revolve` refuses a bad axis value through the shared `rules.revolve_axis_refusal`**
  (#281). A zero-length `axis_direction_x/y/z`, a non-number or bool, NaN/Infinity, an
  int too large for a float (`10**400`) or a direction whose length overflows float
  arithmetic all answer `INVALID_INPUT` on both sides, judged before the sketch lookup
  like `extrude`'s direction. The direction length is computed with `math.hypot`, so
  extreme finite magnitudes normalise instead of underflowing or overflowing.
- **Dev dependencies** (#276): hypothesis 6.170.27 -> 6.177.1, mypy 2.4.1 -> 2.5.0,
  ruff 0.17.6 -> 0.17.8, and mypy's new transitive `librt` 0.16.0 -> 0.17.0. CI action
  pins are refreshed (#266).

## [0.19.0] - 2026-12-27

A **minor**: the mock reply keys renamed or dropped in #277, and three refusal rules
reclassified to `GEOMETRY_UNSUPPORTED` in #279.

### Changed

- **`draft_faces`, `split_body` and `split_face` mock replies carry the add-in's keys**
  (#277). Mock answered `body_name` where the add-in answers `feature_name`, `split_body`
  also answered a mock-only `result_bodies`, and `split_face` answered `faces_split`. The
  reply keys now match the add-in (`body_name` → `feature_name` on all three,
  `result_bodies` → `splitting_plane` or `splitting_body`, `faces_split` dropped), and the
  three mocks apply the add-in's plane and `splitting_body` refusals. `draft_faces`
  answers the bind guard's refusal for
  an absent required argument instead of inventing `angle: 5`. A client reading the old
  mock keys must update.
- **Two `hints.py` rules are retagged to `GEOMETRY_UNSUPPORTED`, and the
  point-on-a-body-with-no-edges rule is split out to agree with its raise site** (#279).
  Fusion's `FILLET_NO_EDGE_FOUND` / `no fillet edge found` and a joint geometry whose axis
  is zero-length now answer `GEOMETRY_UNSUPPORTED` where they answered `INVALID_INPUT`;
  a client that branches on the old tag will see the new one. The table rule for a point
  selector on a body with no edges (`has no edges, so no point`) now answers the
  `GEOMETRY_UNSUPPORTED` kind the raise site already typed that sentence with, and its
  table-level hints now address the empty body instead of a point miss. For
  a direct-wire (socket) or direct `mock_command` call, a malformed `edge_points` entry
  answers `INVALID_INPUT` with `[x, y, z]` shape hints instead of the match-failure/
  `edge_tolerance` hints; an MCP caller is still refused first by the tool schema
  (`edge_points needs at least 3 items`).

## [0.18.0] - 2026-12-27

A **minor**: two tools are added (`import_step`, `move_component`), the
`CONTRIBUTING.md` "a tool added" row; the face-selector additions and refusals in
the same range would be patches on their own.

### Added

- **`import_step`**, a native STEP import (#270). `import_step(file_path,
  component_name=None)` imports a `.step`/`.stp` file into the target component
  (root by default) and returns the created `component` and `occurrence`, its
  `bodies`, `body_count` and `bounding_box` in cm; the STEP's own units survive (a
  20×10×5 mm box lands as 2×1×0.5 cm). It joins `MUTATION_COMMANDS`, so `body_count`,
  `mass_g` and `bbox` move in `deltas`. A `.step`/`.stp` path passed to `import_mesh`
  is refused with a hint naming `import_step`; a missing path is `INVALID_INPUT`, and
  Fusion's `InternalValidationError : pResult` on a corrupt file is `FUSION_REFUSED`
  with import-specific hints. Measured on Fusion `2707.1.23`.
- **`move_component`**, rigid placement of a component occurrence (#271).
  `move_component(component_name, x=0, y=0, z=0, rotation_axis="z",
  rotation_angle=0)` rotates about the named world axis through the origin (degrees)
  then translates (cm) every body the occurrence holds, nested occurrences
  included, as one parametric Move feature (`Move1` in the timeline).
  `component_name` takes an occurrence label or a unique component name; a name held
  by two occurrences is refused listing every label. Measured on Fusion `2707.1.23`:
  `Occurrence.transform2` and `Component.transformOccurrences` are reset to identity
  by every design recompute and `MoveFeatures` refuses an `Occurrence`, which is why
  the tool moves the bodies with a Move feature that persists across `computeAll`. It
  joins `MUTATION_COMMANDS` and `NO_OP_EXEMPT`.
- **`face_indices` on `shell` and `draft_faces`**, beside the existing
  `face_selection`, taking indices from `list_faces` (#268). All four face tools
  (`shell`, `draft_faces`, `offset_faces`, `split_face`) share one selector rule.

### Fixed

- **`offset_faces` no longer ignores `face_selection` when `face_indices` is given**:
  the two selectors together are refused with one sentence, identical in mock mode
  (#268).
- **An empty `face_indices` list on `split_face` is refused**, and any out-of-range
  index names the body, its face count, the valid range and `list_faces` instead of
  Fusion's raw sentence; a non-whole or boolean index is refused from the parameters
  alone (#268).

## [0.17.0] - 2026-12-13

A **minor**, not the patch the `--version` fix alone would take: the token makes an
argument required, so an existing LAN deployment has to create one and reinstall the
add-in before it serves again (`CONTRIBUTING.md`, When to bump).

### Added

- **A socket token, required by any bind other than loopback.** `autodesk-fusion-mcp
  --init-token` writes 64 hex characters to `~/.autodesk-fusion-mcp-token` (mode `0600`;
  `--force` replaces an existing one), `FUSION_MCP_TOKEN_FILE` moves the path and
  `FUSION_MCP_TOKEN` supplies the value instead, for a container with no home directory
  to write to. Both ends read the same file, so nothing is per-command: the add-in
  refuses to **start** on a non-loopback host with no token, holding no port and
  building no server, and the first frame of every connection must then be
  `{"type": "auth", "token": ...}`, compared with `hmac.compare_digest`. Anything else
  is one `UNAUTHORIZED` envelope followed by a close. Loopback (`127.0.0.0/8`, `::1`,
  `localhost`) requires no token unless one exists. Measured on Fusion `2707.1.23`
  (#261).

### Changed

- **Starting the add-in on a non-loopback host no longer serves an unauthenticated
  socket**: it logs the refusal, shows it in a message box and returns. That is the
  contract break — a LAN install must create the token *and reinstall the add-in*
  (`uvx --from 'git+…@v0.17.0' autodesk-fusion-mcp --install-addon`), because the
  refusal lives in the add-in: one copied from 0.16.1 or earlier keeps serving an open
  socket whatever the server does. Fusion also remembers the failure and turns the
  add-in's *Run on Startup* off, so the restart after `--init-token` needs one **Run**
  (or that option re-enabled) before the add-in serves again. Loopback installs need
  nothing.

### Fixed

- **`--version` did not exist, so the release checklist could not check PyPI.** The flag
  the checklist runs against the published artifact answered `No such option:
  --version` and exit 2; it prints the installed package version now and exits without
  starting a server or connecting to Fusion. (#260)

## [0.16.1] - 2026-12-12

A documentation release, cut as a patch by operator decision rather than by the bump
`CONTRIBUTING.md` table: it touches only `README.md`, so that table's `none` row
applies. It is tagged because the note below is the one thing a reader who upgraded
cannot find anywhere else — the failure it describes has no envelope, so nothing in the
code reports it.

### Fixed

- **A client that shows none of the tools now has an answer in Troubleshooting.** A
  renamed console script makes the MCP client fail to *spawn*, which is silent by
  construction: no process means no reply, no `error_kind` and no log line in Fusion.
  `README.md` names the symptom and the fix — the command is `autodesk-fusion-mcp`, not
  `fusion360-mcp-server`.

## [0.16.0] - 2026-12-12

The project is `autodesk-fusion-mcp`. Autodesk dropped the "360" in January 2024, and this
project's PyPI name belonged to the upstream project, whose 0.1.0 breaks under mcp 2.x.

### Changed

- **Everything a user types or sees is renamed.** The distribution and console script
  are `autodesk-fusion-mcp`, the import package is `autodesk_fusion_mcp`, the add-in
  folder is `AutodeskFusionMCP`, the GitHub repo is `shinobi81/autodesk-fusion-mcp`, the
  log is `~/autodeskfusionmcp.log`, and the resource URIs are
  `autodesk-fusion-mcp://…` instead of `fusion360://…`. **Migration:** the command is
  `autodesk-fusion-mcp` — see the Quick start in `README.md` for the full
  `claude mcp add` line — and embedders import `autodesk_fusion_mcp`.
- **The add-in is a new add-in to Fusion.** Its manifest `id` is
  `76196c3d-7465-4e7f-964c-3535c78246f1` (was `6b98393d-7998-4d19-a8e5-c8b5e3d7f4a2`) and
  its folder is `AutodeskFusionMCP` (was `Fusion360MCP`), so the old copy must be deleted
  from Fusion's AddIns directory before `--install-addon` runs again. `autodeskProduct`
  moved from `Fusion360` to `Fusion`, the spelling Autodesk's own shipped add-ins use on
  2707.1.23.
- **Three names survive on purpose, and are guarded as surviving.** The upstream
  `faust-machines` URLs (another project's name), this changelog (a record of what
  shipped), and Autodesk's own `Autodesk Fusion 360` install directory — installing
  anywhere else is an install Fusion never looks at. `tests/test_packaging.py` fails on
  any other occurrence of the old name anywhere in the tracked tree.

### Fixed

- **A line from the add-in that would not parse reached the caller as `UNKNOWN`.** A
  complete line that failed `json.loads` escaped the receive path as a bare
  `JSONDecodeError`; it is a `FusionError` naming the protocol failure now. Pre-existing
  since the first commit.

## [0.15.0] - 2026-12-12

`face_indices` aims nine of the ten advertised CAM strategies, and `bore` says why it
cannot be aimed.

### Added

- **`slot`, `trace` and `engrave` take `face_indices`.** Six of the ten strategies could
  be aimed; the other four were refused from the parameters alone, so which parameter
  each would expose was unmeasured and `docs/TOOLS.md` said so. Measured on 2707.1.23 by
  creating one operation per strategy and reading every parameter whose value exposes a
  selection-shaped member: `slot` exposes `pockets`, `trace` `curves` and `engrave`
  `contours`, and none of the three has a `stockContours`, so each has exactly one
  contour parameter. `slot` and `trace` were then proved end to end — a
  `FaceContourSelection` written into the named parameter, a Ø6 mm flat end mill
  attached, `has_toolpath: true` after generating. `engrave` took the same selection and
  Fusion refused the *tool* for the strategy (`Tool (flat end mill) is not supported for
  the strategy`); what makes `engrave` accept a tool is unmeasured, and nothing claims a
  toolpath. All six earlier mappings were re-confirmed unchanged on the newer build.
- **The `bore` refusal carries its reason.** `bore` is the one advertised strategy with
  no selection this tool can write to: of its 385 parameters the only contour value is
  `containmentBoundary`, and a face selection written there answers `No machinable faces
  found`; the alternative, `circularFaces`, is a `CadObjectParameterValue` whose
  `BaseVector` reads back a copy, so it is not writable. The refusal now says holes come
  from the model.

### Fixed

- **`cam_geometry_refusal` raised for a non-string strategy.** Its `isinstance` guard sat
  behind a membership test that raised `TypeError: unhashable type` first, so a direct
  caller holding a socket payload got `UNKNOWN` with no hints. It is a judged branch with
  its own sentence now.
- **The `bore` refusal dropped "nothing was written".** A `Refusal`'s own hints replace
  `INVALID_INPUT`'s generic pair, so carrying only the reason lost the promise that pair
  makes. Both are carried.
- **The schema's `face_indices` description listed the geometry parameters by hand** and
  stopped at four values, which `trace`'s `curves` made wrong. It is derived from
  `CAM_GEOMETRY_PARAMETERS` now, and a test pins that every value the table holds appears
  in it.

## [0.14.1] - 2026-12-09

`execute_code` types a failing script as `SCRIPT_ERROR`, and says what Fusion refused when
the refusal came from inside it.

### Fixed

- **A script that raised answered `UNKNOWN` with no hints.** Only a syntax error was
  typed; everything else escaped to the dispatcher, where no message rule matches
  `name 'x' is not defined`, `division by zero` or a bad attribute on a namespace name —
  so a caller branching on `error_kind` learned nothing, against `AGENTS.md`'s promise
  that `SCRIPT_ERROR` means "fix the script `execute_code` was handed". The kind is now
  decided by the innermost traceback frame: a failure whose last frame is the script's own
  source (`<mcp>`) is `SCRIPT_ERROR`, carrying the offending line, the namespace it
  started with, and — for a script the read-only gate proves could have written — a
  warning that whatever it did before the failure is already done. A failure raised in
  `adsk` or any module the script called keeps the kind Fusion's rules give it, so
  `3 : Bad index parameter` still answers `FUSION_REFUSED` and a bare `TimeoutError` still
  answers `TIMEOUT`. Measured on 2707.1.23: a `NameError` on line 1 and a
  `ZeroDivisionError` on line 3 both carry the line; `bRepBodies.item(999)` inside a
  script keeps `FUSION_REFUSED`.

### Changed

- **Mock mode records that it cannot see this class of failure.** It never runs the
  script, so a script that would raise answers `executed: true`;
  `MOCK_DIVERGENCES["execute_code_runs_nothing"]` says so, where the syntax refusal is
  still shared.

## [0.14.0] - 2026-12-09

`offset_faces` refuses a distance that cannot move a face, and mock mode answers the
add-in's reply keys.

### Changed

- **Mock mode's `offset_faces` reply carries the add-in's keys.** It answered
  `{body_name, distance}` where the add-in answers `{feature_name, distance}`, so an
  agent rehearsing against mock read a key that never comes back and missed the one that
  does. Both entries that admitted the drift leave `MOCK_DIVERGENCES`
  (`offset_faces_reply_shape`, `offset_distance_zero`), whose own test fails until they
  do.

### Fixed

- **`offset_faces` judged its `distance` nowhere, and mock answered `ok: true` for a
  call Fusion refuses.** A distance of 0 moves no face: the add-in handed it to Fusion,
  which answered `3 : Invalid distance input` — a `FUSION_REFUSED` naming no field — and
  mock answered success with synthetic deltas. `offset_distance_refusal` now judges it
  from the parameter alone — not a number (a bool included), an int too large for a
  float, not finite, or zero — each `INVALID_INPUT` with its own sentence, raised before
  the body lookup and answered by mock. Measured on Fusion 2707.1.23: `0` and `10**400`
  refused with nothing built, `+0.2` building `OffsetFaces3` (188.4 → 207.24 g) and
  `-0.2` returning the box.

## [0.13.4] - 2026-12-08

Every `mass_g_*` figure counts a body held by a component once, not once per
occurrence above it.

### Fixed

- **`mass_g_*` counted every component-held body twice, and three times when
  nested.** The `deltas` snapshot read `root.physicalProperties.mass` and then added
  every occurrence's mass on top, on the assumption that the root's figure covered
  only the root's own bodies - the way `root.bRepBodies` does, which is why
  `body_count` needs the occurrence walk and mass does not. Measured on 2707.1.23: a
  root holding a 47.100 g body and a component holding a 188.400 g one answered
  `0.2355` kg for the root and reported `423.900` g for a 235.500 g design, so
  creating a 24 cm³ body inside a component read `mass_g_delta: +376.800` for a body
  weighing 188.400. A nested `Sub` was added at both levels of the occurrence list,
  which read 400.350 g for 196.250 g of geometry. The snapshot now reports the
  design's mass once, and the numbers reconcile with `get_physical_properties`
  summed over the bodies.
- **Mock mode's `get_physical_properties` disagreed with itself and with its own
  deltas.** It answered `mass: 0.785` beside `volume: 1.0` and `density: 0.00785` -
  100x out under any reading - while the synthetic deltas weighed the same one-body
  scene at 10 g. Both now come from one constant: a 1 cm³ steel body, 0.00785 kg
  and 7.85 g.

### Changed

- **`docs/VERIFYING.md` and `AGENTS.md`, *Response shape*, state what `mass_g_*`
  is**: the whole design's mass, every component's bodies included and counted once.
  The fakes (`tests/fakes/`) report Fusion's unit - kilograms - and list occurrences
  flat and recursively as measured, so a snapshot taken through them would catch the
  double add.

## [0.13.3] - 2026-12-08

`extrude` builds the side its `direction` names, and `offset_faces` pushes the face it is
given instead of copying it.

### Fixed

- **`extrude` read its `direction` by equality, so every value it could not read built on
  the positive side and answered `ok: true`** - echoing the value it ignored. Measured on
  2707.1.23: `"both"` and `"Negative"` each extruded `z` 0.0 → 1.0 with `ok: true`. It is
  now refused `INVALID_INPUT` from the parameters alone, through the same
  `rules.direction_refusal` that `thicken_surface` uses.
- **`direction: "negative"` built twice the height, centred.** The extent call it used,
  `ExtrudeFeatureInput.setDistanceExtent`, is retired on 2707.1.23 and its first argument
  is `isSymmetric`, not a sign - so `negative` asked for a symmetric extent: volume 18.0
  for `height: 1.0`, `z` -1.0 → 1.0. Positive and negative now go through
  `setOneSideExtent` with an `ExtentDirections` member: `z` -1.0 → 0.0, volume 9.0. **A
  caller who relied on the doubled solid now gets the one-sided one the argument always
  promised.**
- **`offset_faces` created a new sheet body instead of pushing the named face.** It called
  the *surface* offset, whose `createInput` documents `NewBody`/`NewComponent` as its only
  operations, with `NewBodyFeatureOperation` - so the named body was untouched
  (`body_count_delta` 1, `mass_g_delta` 0.000). It now calls `Offset Faces`
  (`offsetFacesFeatures`), which edits the body: a 4x3x2 box's top face 0.2 cm out reads
  `body_count_delta` 0, `mass_g_delta` 18.84, volume 26.4.

## [0.13.2] - 2026-12-06

`trim_surface` trims the sheet it names, and refuses what it cannot trim.

### Fixed

- **`trim_surface` trimmed every sheet its tool crossed, not the body named.**
  `TrimFeatures.createInput(trimTool)` computes cells for all of them, and the handler
  selected all but `keep_cells` across that whole collection: two sheets at z 5 and 5.5
  crossed by one plane, `body_name: "Body1"` and `keep_cells: [0]`, removed half of
  `Body1` and **all** of `Body2` - a body the caller never named - and answered
  `ok: true`.  `keep_cells` now indexes the named body's cells, every other sheet's
  cells stay unselected, and `ui.activeSelections` is not the lever it was guessed to
  be (measured: selecting the sheet first changed nothing).
- **The reply's `cells` is read before `add`.**  The add invalidates the input's
  `bRepCells` - a 2-cell and a 4-cell trim both answered `1` afterwards - so the count
  the reply printed disagreed with the indices the call had just accepted.
- **Refusals that arrived as `FUSION_REFUSED` now carry their kind and a hint.**  A tool
  that crosses nothing, misses the named body (naming the bodies it did cross), or
  leaves it in one cell answers `GEOMETRY_UNSUPPORTED`; a solid target or tool,
  `keep_cells` that keeps every cell, a negative or malformed index, an empty list and a
  `tool_name` naming `body_name` answer `INVALID_INPUT`.  The empty list and the index
  shapes are judged by the rule table, so mock mode refuses them too.

## [0.13.1] - 2026-12-06

`thicken_surface` builds the wall it is asked for, in both directions.

### Fixed

- **`thicken_surface` with `direction: symmetric` built four times the thickness asked
  for**, and answered `ok: true` with a plausible box.  Fusion's `isSymmetric` adds twice
  the argument on each side of the sheet - measured on 2707.1.23 at 0.2 -> 0.80,
  0.33 -> 1.32 and 0.05 -> 0.20, linear and the same on a ruled cylinder sheet - so the
  tool's own default built a wall four times the request.  The handler hands Fusion a
  quarter of it now: a 3x3 patch thickened by 0.2 answers `volume 1.800` over
  `area 9.0`, a slab 0.2 cm thick from `z 4.900` to `5.100`.  `positive` and `negative`
  already built exactly the argument and are unchanged.
- **An unreadable `direction` is refused as `INVALID_INPUT`** rather than quietly building
  on one side.  The handler reads `symmetric` by equality, so `"both"`, `"Symmetric"` or
  an empty string built the wrong solid silently - the same defect off by a side instead
  of by a factor.  The rule lives in the add-in's rule table, so mock mode refuses it too.

### Added

- **`thicken_surface` echoes `direction` in its reply**, as its siblings echo the argument
  that decides their geometry (`continuity`, `rule_type`, `line_position`).  The reply was
  identical for two directions that build different solids.

## [0.13.0] - 2026-12-06

A body name can now say which component it means, and `execute_code` stops dressing a
read in a mutation's warning. A minor rather than a patch because one reply key is
conditionally *gone*: `execute_code` no longer carries `deltas` (or the warning) for a
script it can prove cannot write, so a caller that read them unconditionally has to
handle their absence.

### Added

- **Three timeline tools** — `get_timeline` (entries with their applied state, health and
  the marker), `set_timeline_position` (move the marker to a position or a named feature,
  verified by reading it back) and `delete_feature` (one timeline entry, refusing a
  mid-history delete by policy unless `allow_cascade`). From #205, which landed inside
  this range.
- **`Component/Body` reaches a body inside a component** — and `Occurrence/Body`, for a
  component placed twice — in the one shared resolver, so every tool that *resolves* a
  `body_name` gains it with no new argument. (`create_box_parametric`'s `body_name` is
  the name to give the new body, not a selector, and is unchanged.) A component name
  holding exactly one body resolves to that body; a bare name several components share
  is refused rather than answered for whichever came first.
- **`BODY_AMBIGUOUS`**, a new `error_kind` for exactly that case, listing every
  qualified candidate (`Base/Body1, Sopra/Body1`).
- **`read_only: true`** on `execute_code`, for a script that provably cannot write: no
  attribute or subscript store, no `del` through one, and every call a collection
  accessor or a read-only builtin. The judgement is syntactic, so an unusual read may
  still carry the deltas.
- `list_faces`, `list_edges`, `get_physical_properties`, `get_object_info`,
  `get_bounding_box`, `list_components` and `get_scene_info` report `component` and
  `occurrence`; the occurrence label is Fusion's `fullPathName` (`Sopra:1+Child:1`),
  because `Occurrence.name` is only the leaf.

### Changed

- `body_index` counts the resolver's walk — the root's bodies, then every occurrence's —
  so it reaches a body in an assembly design, where `rootComponent.bRepBodies` is empty.
  A non-whole index is refused instead of handed to Fusion, whose own ``TypeError``
  was what came back before.
- `get_object_info`, `measure_distance` and `measure_angle` resolve through that same
  walk, so a nested body is reachable by name at all; `get_bounding_box` propagates
  every refusal except `BODY_NOT_FOUND` instead of answering `found: false`.
- `set_color` and `move_body` name the body they acted on, not the argument, and
  `export_stl`/`export_step` name a default path after the resolved body.

### Fixed

- A read-only script no longer wears the "nothing changed in the snapshot" warning, and
  is no longer snapshotted at all — measured costs on 2707.1.23 in #209.
- Mock mode no longer answers `ok: true` for a script that does not parse, and no longer
  attaches deltas and the no-op warning to a read-only `execute_code` reply.

## [0.12.1] - 2026-11-29

No tool, argument, reply key or `error_kind` changes: a patch by the table above. The
three tables the server shares with the add-in stop existing twice, and the catalogue
settles on the four columns it kept.

### Changed

- **The add-in's error table, validation rules and mutation set are imported, not
  regenerated.** They could not be imported before because `addon/` carries no
  `__init__.py`, so `src/` held a copy of each and `scripts/sync_mirrors.py` rendered
  them. The package now resolves the add-in's `server/` directory — beside the package
  inside a wheel, beside `src/` in a checkout — registers it as a private namespace
  package, and the three `src/` modules adopt its namespace at runtime, so the tables are
  one object rather than two that agree. That removes 2,085 lines of generated mirror,
  the 197-line script, and the tests that kept the copies in step. Measured on Fusion
  `2706.1.17`: an unknown body still answers `BODY_NOT_FOUND` with its hints, and a
  mutated table fails the suite instead of drifting quietly.
- **The type gate now covers those tables, not a copy of them.** One `mypy_path` entry
  and a `TYPE_CHECKING` re-import per shim make the checker read the canonical files, so
  `uv run mypy src` also reports a type error inside `addon/server/hints.py`. A test
  pins that the gate sees the real signatures rather than `Any`: it fails if the config
  entry goes.

### Fixed

- **The tool catalogue keeps four columns, maintained by hand.** The generated
  five-column form shipped earlier in this range and was withdrawn; the row now carries
  `Tool · Use cases · Fusion360 version · Description`, one `Use cases` line per case.

## [0.12.0] - 2026-11-29

A failure an agent hits can now become a GitHub issue, filed under the user's own
credentials, with the human's consent. One tool is added, which is why this is a minor -
and it is the first tool the add-in does not carry: the server answers `report_issue`
itself, so `HandlerBase._COMMAND_NAMES` and the wire format do not grow.

### Added

- **`report_issue`**, the 101st tool, in two phases because the human has to read the
text before it leaves the machine. The first call returns the exact title and body that
would be filed - assembled from an in-memory journal of the session's calls, with the
steps in order, the failing step marked, the envelope and the environment - plus a
`draft_id`. The second call, carrying that id and `confirmed=true`, files it. The id is
consumed by the filing, so a retry is refused rather than filing twice, and the text
filed is the stored text the draft returned: a test pins that a confirm which re-read
the journal fails.
- **Three credential paths, in order**: `gh` when it is on `PATH` and `gh auth status`
is clean; then `GH_TOKEN` or `GITHUB_TOKEN` through `urllib`; then a prefilled
`bug_report.yml` form link. Every non-filed outcome carries that link, so a machine with
no credential ends with an artefact rather than an error. A failed `gh` never retries
through the token - a network error is not a reason to file twice. `FUSION_MCP_ISSUE_REPO`
names another target repository.
- **A journal of the last 20 routed calls.** `_send` is now the schema gate plus
`_deliver`, so every call - mock or socket, success or refusal - is recorded once. A
result is never stored, only a call's name and arguments, and `image_base64` is stripped
on capture: a render is megabytes of the user's design. Memory only; the journal dies
with the process.
- **A scrubber**, one pass over the assembled body, the title and every returned step.
The home directory becomes `~`, a design file's path becomes `<path>`, any other absolute
path keeps its file name, and the machine and user names become `<host>` and `<user>`.
Every rule that fires is counted and printed under **Redacted:** so the human sees what
was removed. Measured on Fusion `2706.1.17`: a filed body reads `handler_base.py` where
the traceback said `C:\Dev\...\handler_base.py`, and a grep for the home path, user name
and host name in two filed issues found nothing.

### Changed

- **`FusionError` carries a `traceback`**, and `_fusion_error_result` renders it. The
add-in does not send that key on a `status: "error"` reply today - a handler failure's
traceback already travels inside `result` and was rendered - so this is the client's half
of a contract the wire does not yet exercise, plus one fewer place for the envelope to be
lost if it ever does.
- The tool catalogue reaches 101 in every surface that counts tools, and the
`docs/TOOLS.md` row ships `proven`: filed live through `gh` and through a token
against a scratch repository, cited as issues #192 and #193 - artefacts, closed as
not-planned, because Fusion refusing an impossible fillet is not a defect.

### Fixed

- **The scrubber's path rules.** A design name with an apostrophe in it (`Bob's
Bracket.f3d`), a design on a network share (`\\fileserver\share\...`), a `file:` URI and
a drive root behind a scheme's colon all survived scrubbing or were cut in the wrong
place; and the rules' greedy middle ran to the last separator on a line, so the live
`3 : Fillet1 / Compute Failed // ASM_BL_SETBACK_TOO_LARGE - ...` arrived as
`3 : Fillet1 chamfer could not be created ...`, deleting the diagnostic code, the only
useful part of the message, as if it were a directory above a file. A path now ends at
its own file name: the drive form chains on backslashes and stops at a colon or a second
root, the POSIX form stops at a slash followed by a space or another slash, and both
require a final component so a bare `/` is never rewritten to nothing.
- `record` is total: a journal entry it cannot read is dropped, never raised, because
`record` runs on every routed call's hot path outside any `try`.

## [0.11.1] - 2026-11-28

A dependency floor, and nothing else. No tool, parameter, response field or add-in file
changes, so this is a patch.

### Changed

- **`mcp>=1.30.0,<2`** (was `>=1.27.2`). The comment above the dependency block says the
  floors are *the first patched releases for known advisories*, and for the MCP SDK that
  had stopped being true: five advisories are patched in 1.30.0, and `1.27.2` sits inside
  all five ranges - unbounded session accumulation in the streamable HTTP transport,
  cross-origin redirects carrying custom headers and bodies, bearer tokens accepted for
  another resource server, a client fetching server-chosen `$ref` URLs while validating
  output schemas, and an OAuth client sending credentials to an authorization server the
  MCP server chose (**high**). `uv.lock` already resolved 1.30.0, which is why nothing
  in the suite or CI saw it; a tag install resolves from `pyproject.toml`, which is the
  population the floor exists for. This server is stdio-only and touches none of those
  transports, so its own runtime was never exposed.
- The `<2` cap stays: the 2.x line has its own vulnerable range below 2.2.0, and the code
  builds on the low-level SDK surface a major version is allowed to move.

## [0.11.0] - 2026-11-28

This release is about **what we know**, and about what only a running Fusion can tell
you. The catalogue reaches 100 tools, every row of `docs/TOOLS.md` now carries the
evidence behind it - 99 of 100 proved live on Fusion `2706.1.17`, the exception refused
for account reasons - and the campaign that produced those rows found five defects in
code the suite had called green. Each fix below names the refusal it used to answer.

Two tools are added, which is why this is a minor and not a patch.

### Added

- **`health`** - queued like any other command, answering `app_version`,
  `active_document` and `queue_depth` from Fusion's main thread. `ping` is answered by
  the socket thread *before* anything is queued, so a Fusion blocked on a modal dialog
  still answered `pong`; this is the signal an unattended agent needed. Measured with
  the main thread blocked: `ping` answered in 0.0 s, `health` failed at the 3 s
  `--timeout` it was given, and it answered in 0.0 s once the block lifted. 99 tools.
- **`save_document`**, and `checkpoint=True` on `execute_code` and
  `cam_create_operation`. Fusion has no local-file save through this API:
  `Document.save` takes a required description and `saveAs` a DataFolder and a name, so
  the tool saves in place, saves an untitled document by name into the active data
  folder, and refuses an untitled one with no name rather than choosing for the caller.
  `checkpoint` saves first and reports `saved_before`, or why it could not. 100 tools.
- **An `Evidence` cell on every tool row**, `proven — date, version, #pr: what was
  measured` or `unproven — why`, with the build in a generated `Proven` column beside
  it. The one unproven tool is `auto_constrain`, `NOT_ENTITLED` for this account.
- **`docs/WORK-LOOP.md`** - the loop a ranked item is taken through: ordering, live
  proof, the review rounds and their exit conditions, and the gates.

### Changed

- **A mutation that changed nothing says so.** A reply whose body count, mass and
  bounding box all came back identical now carries a `warning`, because `ok: true`
  alone reads as success to a caller that stops there. Eleven commands are exempt, each
  with its reason in `addon/server/mutation_commands.py`.
- **The combined coverage floor is 95**, not 59. The old number was set while the
  add-in's Fusion-only paths were the bulk of the misses; the export family, the
  viewport captures and the view sheet are covered offline now, and CI keeps its
  separate 95 on `src/`.
- **`cam_post_process` takes `program_number`** (default 1001), and the post receives
  it as its program name.
- **Docs, consolidated.** `docs/ROADMAP.md` is gone - its open items are issue #169 -
  `docs/PROVEN.md` folded into `docs/TOOLS.md`, and `ARCHITECTURE.md` moved into
  `docs/`. The merge recipe carries `--delete-branch`, since the admin merge path
  leaves the head branch behind.

### Fixed

- **`export_step` answered `3 : invlid argument geometry` for every call.** Fusion's
  `createSTEPExportOptions` takes a *Component*, and the handler passed a `BRepBody`.
  The tool now writes the component that owns the named body and says so: `scope`,
  `component`, `bodies_in_component`, and a `note` when more than one body went out.
- **`cam_post_process` failed every post** with `3 : Program number 'NaN' is out of
  range`: the setup's name was passed as the program name, which a post that sets
  `programNameIsInteger` reads as NaN.
- **`scale_body` answered `3 : invalid ref point` for every call.** `createInput`'s
  point is a reference, not a coordinate; the anchor is now a sketch point in a hidden
  reference sketch, and the reply names it.
- **`create_section_analysis` raised `'Component' object has no attribute
  'analyses'`.** The collection is `design.analyses.sectionAnalyses`, and its builder
  takes the plane and the distance together.
- **`flat_pattern` and `unfold` refused** with `stationaryFace is not valid, a side
  face may have been selected`: the stationary face was the *first* planar face, which
  on a sheet-metal part is a side wall. It is now the largest planar face.

### Removed

- `docs/PROVEN.md` (its rows live in `docs/TOOLS.md`), `docs/ROADMAP.md` (open items in
  issue #169), and `tests/test_proven.py`; a tool is now added proven, which is the
  rule in `AGENTS.md` that replaced the test.

## [0.10.0] - 2026-11-25

This release is about what the tools can *do*. Eight changes since 0.9.0, and every one
that could be was measured against a running Fusion 2706.1.17 rather than inferred from
the binding - which mattered, because three of them contradicted what the documentation
said and one took a live probe to discover at all. The exception is
`create_construction_axis`'s `face_index`, whose two arguments come from the shipped stub:
the tool builds through the documented call, but no live envelope proves it yet.

**Correction, 2026-11-27 (#163).** It does now: on Fusion 2706.1.17,
`create_construction_axis(method="perpendicular_at_point", body_name="Body2",
face_index=0, point_one=[0, 0, 2])` answered `created: true` with `name: "Axis1"`, and
`rootComponent.constructionAxes` held that axis. Nothing in the shipped behaviour changed;
the sentence above is left as the tag shipped it, and this paragraph is the correction.

### Added

- **`list_faces`** - a body's faces with their index, `surface_type`, planarity, area
  and centroid, plus the outward normal on a planar face, and `count`/`truncated` like
  `list_edges`. The indices `face_indices` takes could previously only be learned
  through `execute_code`. Measured: `geometry.normal` is **not** the outward normal - on
  a box the bottom and all four sides carry `isParamReversed`, so the tool negates where
  it is set, and six faces report six distinct directions. 98 tools now.
- **A tool on a CAM operation**, so its toolpath can generate. `cam_create_operation`
  takes `tool_diameter` (cm), `tool_length`, `tool_flutes` and `tool_number` and builds
  a complete flat end mill, or `tool_json` for a tool object used verbatim. A *partial*
  tool object is not refused: measured, it **crashed Fusion**, taking the document's
  unsaved state with it - which is why the builder emits the whole shape.
- **`tool_number` on its own selects a tool the document library already holds.** The
  reply says `from_library`, and a number nothing holds is `NAME_NOT_FOUND` naming the
  numbers that would work. `DocumentToolLibrary` has no by-number lookup, so the
  measured route is `count` plus `item(i)` and each tool's own `tool_number` parameter.
- **`create_construction_plane(method="tangent")` builds a plane.** It was advertised in
  the schema and refused by a rule - the last enum value a caller could send and never
  satisfy. It takes `body_name` and `face_index`, and two forms: `angle` + `plane` for a
  cylindrical face (`setByTangent`), or `point_one` for any face
  (`setByTangentAtPoint`).

### Changed

**Breaking:** the first two change what a caller sends or branches on.

- **`cam_create_setup`'s `stock_mode` is one measured table.** Fusion accepts `default`,
  `fixedbox`, `relativecylinder`, `fixedcylinder` and `solid`; the advertised
  `from_body` never worked and is refused as `3 : Invalid enumeration value.` The
  schema, the handler and mock mode all read one table, so `from_solid` is its name.
- **Five `hints.py` rules retagged**, to the taxonomy the rest of the add-in speaks: the
  CAM `setup/operation not found` rule is now `NAME_NOT_FOUND`, and `no faces matched`,
  `no edges matched selection`, `has no edges to select from` /
  `has no edges that can be rounded`, and the `no usable parameter range` rule are
  `GEOMETRY_UNSUPPORTED`. A client that branches on the old `INVALID_INPUT` for those
  will see the difference; `docs/ROADMAP.md` records the judgement calls that were
  deliberately *not* retagged.
- **`create_construction_axis("perpendicular_at_point")` takes `face_index`** (with
  `body_name`) and builds through `setByPerpendicularAtPoint(face, point)`. Its blanket
  refusal became one that names the arguments that are missing.
- **Hints stopped sending callers to `execute_code` for a face.** `list_faces` exists, so
  the hints and schema descriptions that named `execute_code` as the way to learn a face
  index name the tool instead.
- **The schema gained three arguments**: `body_name` + `face_index` on
  `create_construction_plane` (10 → 12) and `face_index` on `create_construction_axis`.

### Fixed

- **A CAM operation can generate a toolpath**, and a generation Fusion refuses now
  reports Fusion's own sentence instead of `TIMEOUT` after 25 s: a refused future never
  completes, so the bound belonged to the wrong cause.
- **A CAM operation created without a tool says so up front**, with `tool: null` and a
  warning, instead of leaving it to the next call's generation to fail.
- **Mock mode answers the CAM handlers' keys** across seven commands. It used to answer
  `toolpath_count` where the handler answers `generated` and `scope`, `output_file` where
  the live key is `output_folder`, and a `strategy` per operation the handler never sends
  - so an agent that rehearsed against mock got a `KeyError` against Fusion, after the
  expensive half of a sequence had already run.
- **Two construction-plane refusals name what Fusion does not**: a reference plane whose
  normal is parallel to the face's axis is refused here, because Fusion answers
  `2 : InternalValidationError : data_->execute(&obj, apiName)` and names neither the
  argument nor the fix; and a cone is refused on the angle form, because - measured - the
  binding documents "cylindrical or conical" and **every** reference plane is refused for
  a cone, while the at-a-point form works on it.

### Under the hood

- `handler_export` went from 44% to 93% coverage, and the combined figure from 94.10% to
  96.75%: the view sheet, the viewport capture, both `import_mesh` import paths and
  `export`'s `stl` dispatch are covered offline now. The fake runtime gained
  `adsk.core.CameraTypes`, and the viewport fake hands the camera out as a **copy** -
  Fusion's documented contract - so a dropped assignment fails instead of passing.
- `scripts/check_fusion_api.py` covers 197 `adsk` references, none missing.

## [0.9.0] - 2026-11-23

This release is mostly about what a caller is told when something goes wrong. Every
add-in refusal now reaches a caller with an `error_kind` and advice, the tool schemas are
enforced before Fusion is touched, and two CAM commands stopped inventing what Fusion
accepts. Three repaired sheet-metal/surface commands changed arguments, which is where a
script written against 0.8.5's schema will see the difference.

### Added

- **Six `error_kind` values**, chosen by the caller's next move rather than by which API
  failed: `NAME_NOT_FOUND`, `GEOMETRY_UNSUPPORTED`, `FUSION_REFUSED`,
  `WORKSPACE_UNAVAILABLE`, `SCRIPT_ERROR`, `INTERNAL_ERROR`. `INVALID_INPUT` keeps its
  meaning (an unusable parameter) and `BODY_NOT_FOUND`/`SKETCH_NOT_FOUND` stay because a
  client may already branch on them. 88 of 134 literal-message raises answered `UNKNOWN`
  with no hints before this; none do now, pinned by a test that fails on a new untyped
  one.
- **The tool schema is enforced in one place.** `_send` refuses an undeclared argument,
  a value outside a declared enum or bound, or a missing `required` field, so real and
  mock mode answer alike before Fusion sees the call. The 63 enum properties, 78 bounds
  and every `additionalProperties: false` were declared and unread before.
- **`scripts/check_fusion_api.py`** asks the running Fusion whether every
  `adsk.<dotted.path>` under `addon/server` exists - 190 references today. It is the
  check that would have caught the three invented names this repo shipped.
- **`cam_create_operation` takes `body_name` and `face_indices`** and applies a
  `FaceContourSelection` to the strategy's own geometry parameter (`contours`, `pockets`,
  `machiningBoundarySel`), discovered at run time, so the handler needs no map
  entry to find it. `CAM_GEOMETRY_PARAMETERS` in `rules.py` is still what mock
  mode answers from and what the refusal names the five strategies from.

### Changed

- **Breaking for the invented names: `cam_create_operation`'s strategy enum is Fusion's
  own.** Ten of the fifteen it carried were fiction (`2d_contour`, `2d_pocket`,
  `2d_adaptive`, `3d_adaptive`, `3d_pocket`, `3d_contour`, `3d_scallop`, `3d_parallel`,
  `drilling`, `thread_milling`) and Fusion refused them with `3 : Unknown strategy`;
  `face`, `bore`, `slot`, `trace` and `engrave` are kept, and five 2D/3D names are added.
- **Breaking: three repaired commands renamed arguments.** `create_flange`'s `height` is
  now `distance` and `bend_radius` is `bend_radius_override`; `create_bend` takes a
  required `stationary_face_index`; `trim_surface` requires `keep_cells` and accepts
  `tool_plane`. None of them worked before, so no working script breaks.
- **`InternalValidationError` answers `FUSION_REFUSED`**, not `INVALID_INPUT` - Fusion
  rejected the state, not the argument, and the rule's own hint always said so.
- **An unknown `joint_type`, `quadrant` or `key_point`** answers `INVALID_INPUT` naming
  the accepted set instead of `UNKNOWN`; so does an unknown CAM strategy, and a geometry
  selection on a strategy that has no parameter for one.
- **`cam_generate_toolpath(operation_name=…)` works without `setup_name`**, as its
  schema and message have always advertised, and a name a setup holds twice is refused by
  all three commands that resolve one.
- Hints stop naming `get_object_info` as a way to enumerate faces - it answers counts and
  no tool lists faces. The advice is `execute_code` with `body.faces.item(i)`.

### Fixed

- CAM generation: `GenerateToolpathFuture.wait()` does not exist on 2706, and the
  completion flag raises until generation begins - both made every generation call fail
  with `UNKNOWN` instead of a typed refusal.
- Nine repairs, each covered by a test written against Fusion's shipped API, and the
  `create_flange`/`create_bend`/`trim_surface` trio additionally proven live:
  `unfold`, `flat_pattern`, `thicken_surface`, `scale_body`, that trio,
  `patch_surface`'s continuity
  (now `groupContinuity`; still inert for sketch boundaries until the tool takes
  edges), and `create_construction_axis(perpendicular_at_point)`, which now refuses
  and names the face argument the tool does not have instead of failing inside
  Fusion.

### Removed

- Three unreachable helpers in `handler_surface.py` and the fake seams that existed only
  for them.

The suite went from 1245 to 1624 tests, combined coverage from 69.97% to 92.33%, and
`handler_cam` from 17% to 75%.

## [0.8.5] - 2026-11-15

Three merged PRs that remove duplication rather than add features, plus the
release-review work they forced. Two things a caller can observe: `render_view` accepts
three camera presets it was already handling, and mock mode's malformed-edge-point
refusal now uses the add-in's wording. Everything else is internal or tooling.

### Added

- **`uv run mypy src` is a required check** in the `test` CI job - `src/` only, because
  `addon/` reaches Fusion's `adsk`, which no checker can resolve. `[tool.mypy]` had been
  configured since 0.7 with nothing invoking it: a checker nothing runs reports nothing.
  Zero errors when it was wired up, and no `# type: ignore` was needed.
  `check_untyped_defs` stays off, so the result is a floor, not a claim about
  unannotated bodies.

- **`render_view`'s `view` enum gains `iso_ne`, `iso_nw` and `iso_sw`** - `_VIEW_DIRS`
  had handled all three since the presets were written, so the schema was refusing calls
  the add-in answered.

### Changed

- **`addon/server/command_handler.py` is a 32-line shell.** The 5,639-line class (97
  commands and 61 helpers) is now nine modules: a `HandlerBase` holding dispatch, the
  command tables and the helpers two domains call, plus one mixin per domain
  (`handler_sketch`, `handler_features`, `handler_primitives`, `handler_scene`,
  `handler_assembly`, `handler_surface`, `handler_export`, `handler_cam`). Bodies moved
  verbatim. The add-in's reload proof was reworked **before** any move, because it
  compared `vars(cls)` - deliberately, so an inherited method would not read as drift -
  which is exactly what a mixin split changes: it now walks `cls.__mro__` and reads a
  module list, and the string Fusion executes is itself executed in the suite.

- **`render_view`'s `view` enum reorders `left`/`right`** to `_VIEW_DIRS` key order. No
  handler behaviour depends on the order; a client reading the enum positionally would
  notice.

- **mock mode's malformed-edge-point refusal uses the add-in's wording** - "Each edge
  point needs three coordinates, got N" rather than "edge point needs three
  coordinates". The two copies had drifted and one shared function can only say one;
  `error_kind` and `hints` are unchanged.

- **`scripts/reload_addin.py` asks which add-in it is talking to before it reloads**,
  and refuses when the loaded path is not this checkout's. It used to send the reload
  first and report the path afterwards, on stdout, with a success exit - so a bare run
  from the wrong checkout re-executed another tree's modules and mentioned it later.

- **`scripts/sync_mirrors.py` and `scripts/reload_addin.py` survive `python -OO`.** Two
  separate bugs: a `__doc__` subscript, and `ast.parse` dropping docstrings so the
  mirror guard read a canonical's docstring as code above its cut and refused it. The
  guard now parses with `optimize=0` - it asks about the file, not the interpreter.

### Fixed

- **a non-list `edge_indices`/`edge_points` is refused, not crashed on.** A bare number
  raised `TypeError` out of the add-in's validator, so it reached the agent as `UNKNOWN`
  with no hints, and mock mode raised through `mock_command` with no envelope at all.
  Both answer `INVALID_INPUT` naming the field, and `hints.py` has a rule for it in both
  mirrors.

- **pyright can resolve `src/`** (`extraPaths`), so the editor stops reporting roughly
  200 false "unresolved import" errors over five real ones. The five are fixed, not
  silenced.

### Removed

- **`CommandHandler._COMMANDS`**, the lazily-built class attribute. It cached the
  *first* instance's bound methods for every later instance, which is why `event_bridge`
  had to reset it on reload. Dispatch is now built per instance from `_COMMAND_NAMES`.

- **`scripts/reload_addin.py --file`**, undocumented and unused.

## [0.8.4] - 2026-11-15

Three merged PRs, and the review of them. The behaviour change is in `create_thread`:
it refuses a thread whose designation does not match the face instead of letting Fusion
quietly resize the body to it. Everything here was checked against Fusion 2706.

### Added

- **`scripts/reload_addin.py`** - the add-in keeps `command_handler` in memory, so a
  `git pull` changes what is on disk and nothing about what Fusion executes, and
  `inspect.getsource` reads the *file*, so a stale class describes itself with the new
  code. The script sends `reload_handler` and compares the running class's method names
  with the methods the file declares, exiting 1 on drift in either direction. `--check`
  verifies without reloading. It says what it does not prove: bodies are not compared,
  and `event_bridge.py`/`socket_server.py` are not reloaded by it.

### Changed

- **`create_thread` refuses a designation that would resize the body.** An `M6x1`
  cosmetic thread on a Ø20 mm shaft left a **Ø5.88 mm** one - Fusion sizes the body to
  the thread - so a mistyped designation silently destroyed the geometry. It now
  compares the face's diameter with the thread's (major externally, minor in a tapped
  hole, read from the `ThreadInfo` Fusion builds) and refuses beyond `max(2%, 0.12 mm)`,
  naming the thread Fusion recommends for that diameter and diagnosing a wrong
  `is_internal` when the other polarity fits. `allow_resize=true` opts in. Either way
  the result reports `face_diameter_cm` and `thread_diameter_cm`.

### Fixed

- **the size check's first tolerance refused the canonical small-thread call.** A
  relative-only 2 % band tightened as the thread shrank and refused Ø3.00 mm stock
  against M3x0.5, while accepting a larger resize on an M6 - and then recommended the
  designation it had just refused. It has an absolute floor now, and the message never
  names the refused designation as the fix.
- **the "not cylindrical" refusal reached the caller as `UNKNOWN` with no hints** - a
  regression, since Fusion used to refuse it with a classified error. Both mirrors have
  the rule, and picking a non-cylindrical `face_index` is the likeliest mistake with
  this tool.
- **`scripts/smoke_envelope.py` could not run on a Windows console**: it printed `→`
  from the delta formatter to cp1252 and died with `UnicodeEncodeError`.
- **the reload script's first version read a reply shape that does not exist**
  (`reload_handler` answers flat; only `execute_code` nests under `result`), and its
  success line read as "everything is current" when it compares names only.
- **the add-in's fake thread table was derived, not measured**, and thread diameters
  differ by class: `M3x0.5` is 2.927 mm major externally and 3.086 mm internally. It is
  keyed by `(designation, is_internal)` with values measured on 2706, and
  `ThreadInfo.create` refuses a null class the way Fusion does.

## [0.8.3] - 2026-11-15

Three tools that had never worked now do, and the rest of the release is the dedupe
that was hiding them. Everything below was checked against Fusion 2706 in a scratch
document, emptied again afterwards; no tool was renamed and no response field was
removed, so a caller reading the old keys is unaffected.

### Fixed

- **`create_thread` never created a thread.** It handed a `ThreadDataQuery` to
  `ThreadFeatures.createInput`, which takes a `ThreadInfo` - measured on 2706 as
  "argument 3 of type `ThreadInfo`" - so every call returned an error envelope and
  mock mode was the only mode it worked in. It builds the `ThreadInfo` now, so
  `is_internal`, `thread_type`, `thread_designation` and `thread_class` reach the
  feature: verified live as `6g` for an external thread and `6H` for an internal one,
  which is what ISO 965 assigns. Fusion sizes the body to the designation - an `M6x1`
  cosmetic thread on a Ø20 mm shaft leaves a Ø5.88 mm one - and the tool says so.
- **`ruled_surface` could not call the API it documented.** It passed a raw edge and
  two arguments to `createInput`, whose shipped signature is
  `createInput(profile, distance, angle, type)` with a **Profile** first; every call
  raised. It builds the profile with `createBRepEdgeProfile` now and maps `rule_type`
  to `RuledSurfaceTypes`. Verified live on a sheet body's boundary edge: the surface
  appeared and the bounding box grew by exactly the distance asked for.
- **`project_geometry` called the retired `Sketch.project`,** which cannot express
  linkage, so its `is_linked` argument did nothing. It calls `project2` now; verified
  live, the projected curves carry `isLinked = False` and `True` on the sketch
  entities themselves.
- **Every mutation in the Manufacture workspace silently lost its `deltas`.**
  `_snapshot` read `app.activeProduct`, which is the CAM product there and has no
  `rootComponent`, so the snapshot returned nothing and no delta was attached - the
  signal this project tells agents to rely on. It goes through `_design()`, and so
  does `_orient_camera`, which had the same read one method away and made
  `render_view(view=...)` raise there.
- **`create_section_analysis` reported no name**, discarding the analysis `add()`
  returned, so the section it had just made could not be referenced. It reports
  `analysis_name`.
- **`AGENTS.md` said "Available tools (97)" and listed 96** - `list_edges` was absent,
  and nothing read the page. A guard now pins both directions against the registry.
- **`FUSION_MCP_PORT` had two parsers with two failure modes.** The server warns and
  falls back to 9876, the CLI default raised at start-up, and the add-in raised too.
  All three tolerate a typo now, and the add-in logs the fallback.
- **A ruled surface on a solid's edge returned `UNKNOWN` with no hints.** Fusion
  answers "invalid free edge" (every edge of a solid is shared by two faces) and no
  rule matched it; a rule in both mirrors says what a free edge is and how to
  get one.
- **Exporting to a bare filename raised.** `os.makedirs(os.path.dirname(path))` fails
  on an empty dirname, in the STL/STEP path and in the f3d one.

### Changed

- **`tools.py` 3,101 -> 2,479 lines.** fillet/chamfer, the two joint tools and the four
  profile-based features had hand-copied schema blocks; they share them now, and every
  entry is a `_tool(...)` call instead of a five-level dict literal. The wire format is
  unchanged: all 97 `(name, title, description, inputSchema, annotations)` tuples were
  compared with `json.dumps(sort_keys=True)` before and after.
- **`server.py`'s resource reads have one failure boundary** instead of five copies of
  it, and the resource templates are advertised from the table that renders them. The
  prompt texts are unchanged and still asserted through a real client session.
- **The add-in has one extreme-plane rule, one `_sketch()` resolver, one `_sweep`,**
  and one `_export_body` for STL and STEP - which is now tested (export had no test
  that could reach it before) rather than merged on trust.
- **`AGENTS.md`'s tool catalogue is an index** (448 -> 296 lines) pointing at
  `docs/TOOLS.md`, which is now the single place a tool's description lives.
- **Tests and prose:** 1,072 -> 1,119 tests, combined coverage 64% -> 68% (`src/`
  99%), and comments that narrated past incidents now state the constraint. Ten
  comments cited section numbers of files that are git-excluded or gitignored.

## [0.8.2] - 2026-11-15

A patch release whose payload is documentation and the guards that keep it honest. No
tool, parameter, response field or `error_kind` changed, and no line of the add-in's
code changed: the only code that moved is in `tests/`.

### Fixed

- **`SECURITY.md` answered "is my version supported?" with a series nobody was on.** It
  said `0.3.x` from 0.4.0 through 0.8.1 - five minors of telling every reader of the
  current release that their own version was unsupported, in the file `llms.txt` routes
  that question to. It says `0.8.x` now, and a test reads both rows against the series
  `pyproject.toml` states, so the Yes row must be that series and the No row everything
  below it. (#101)
- **`SECURITY.md`'s three design notes rendered as one bullet.** The `-` markers sat
  inside the paragraph - the shape the file had since it arrived in #5 - and
  markdownlint parses that as a single well-formed item, so no gate saw it. Three
  bullets again. (#102)

### Changed

- **Every command-shaped `uv sync` passes `--locked`** - four in CI (`ci.yml` three
  times, `fuzz.yml`'s group-only one) and five in the documents that tell someone to run
  it (`AGENTS.md`, `CONTRIBUTING.md`, `README.md`, `docs/TESTING.md` twice), plus the
  comment beside `pyproject.toml`'s dependency groups. `--frozen` installs whatever the
  lock says and never compares it with `pyproject.toml`, so a release PR that moved the
  version and forgot `uv lock` would have installed cleanly and stayed green. (#101)
- **`tests/test_packaging.py`'s docstring names the claims it guards again** - the four
  build-shape tests #94 added (the add-in's mapping into the wheel, `src/`'s package
  list, the add-on subpackages, `include-package-data`) and the quick-start half of the
  pin claim. (#102)

### Testing

- **Three records that could drift from the release are now read**: `SECURITY.md`'s
  supported-versions rows, the sync flag on every documented command, and the
  changelog's first heading, its date shape and its compare link. The sync flag is the
  sweep - every tracked markdown page but the changelog, plus every workflow, with
  `SYNC_DOCUMENTS` naming the four pages that must keep showing the command, so a reflow
  cannot empty it. The other two read their one file each, and fail rather than pass
  when the row, heading or link they look for is gone. (#101)

## [0.8.1] - 2026-11-14

A patch release for refusal and output behaviour. No tool, parameter, response field or
`error_kind` changed, and the add-in's own code is untouched: what moved is what
`--install-addon` refuses, how the installer and the artifact check print, and the exit
code the check answers when it cannot check.

### Fixed

- **`--install-addon` no longer installs an add-in Fusion cannot load.** It named the
  install from a `*.manifest` the shell installer would never have chosen: a dot-prefixed
  name (`AddIns/.Hidden`, a hidden folder whose `.Hidden.py` entry module does not exist)
  and, on Windows, a name whose suffix is only case-variant, which the case-sensitive copy
  rule then refused to copy. Both are refused now, as the development path already does.
  (#97)
- **A blank `version` is refused.** The check was truthiness, so `" "` passed and printed
  an empty `Version:` line from an install that went ahead anyway — the outcome that
  refusal exists to prevent. It is now "no non-whitespace character". (#99)
- **One printed value cannot become two lines.** Refusals, the success banner and the
  artifact check's findings all embed names, paths or the manifest's `version`; and a
  newline is legal in a POSIX filename, while a manifest's `version` is JSON text that
  may carry one. A single crafted manifest installed successfully and split the banner,
  and a tracked path carrying a newline split one finding into two. Each value is
  collapsed to one line, while the two-manifest refusal keeps its deliberate
  one-candidate-per-line listing. (#99)
- **`scripts/check_artifacts_ship_addon.py` answers a tracked-but-deleted add-on file
  with exit 2, not 1.** `git ls-files` names the index rather than the working tree, so
  deleting a tracked file without `git rm` produced a traceback and the exit code a real
  finding uses. It is cannot-check now, one line on stderr, as absent git and an
  unreadable artifact already were. (#97)

### Testing

- **`tests/test_addon_socket.py` and `fuzz/fuzz_socket_framing.py` tolerate a peer that
  closed first**, with `tests/test_fuzz_targets.py` and the socket test pinning each
  site. On darwin, `shutdown(SHUT_WR)` after the handler replied and closed raised
  `ENOTCONN`, which surfaced through both, so the `macos` job could fail on timing
  alone. Tests only, no shipped behaviour changed. (#98)

## [0.8.0] - 2026-11-14

A minor release, because two user-visible surfaces are added: both artifacts now carry
the Fusion add-in, and `fusion360-mcp-server` gains two options. No tool, parameter,
response field or `error_kind` changed, and no line of the add-in's code changed; only
the version in its manifest moved.

### Added

- **The release ships the add-in.** Before this, the wheel held only
  `src/fusion360_mcp/*` and its dist-info, and the sdist held `tests/` but not `addon/`,
  so a tag install could not reach Fusion without a clone: `uvx --from ...@vX.Y.Z`
  installed a server and left the user to run `scripts/install-addon.sh` from a
  checkout. Both artifacts now carry the ten tracked files under `addon/` - the wheel as
  `fusion360_mcp/addon/`, the sdist as `addon/` under its distribution directory - and
  the repository still keeps one copy. (#94)
- **`fusion360-mcp-server --install-addon [--addin-dir PATH]`** copies them into
  Fusion's AddIns folder and exits before any MCP work. `API/AddIns` is created when
  Fusion's own data folder exists. It refuses each of these, with a message on stderr
  and exit status 1: a source checkout; an `addon/` with no manifest, two manifests, or
  a manifest that is not a regular file; a manifest that is not JSON, or whose `version`
  is missing, empty or not a string; a missing Fusion data folder, or one that cannot be
  written to; a platform that is neither Windows nor macOS; a target that is a symlink
  **or a Windows junction**; a target that is a regular file; and a copy that did not
  land complete. A symlinked development install must be removed first, because
  re-running `scripts/install-addon.sh` recreates the link. (#94)
- **A pre-publish check that the artifacts really carry it.**
  `scripts/check_artifacts_ship_addon.py` reads the `.whl` and the `.tar.gz` back,
  compares `addon/**` byte-for-byte with `git ls-files addon`, applies the same copy
  rule the installer uses, and exits 0 clean / 1 finding / 2 cannot check. `release.yml`
  runs it after `uv build` and before the SBOM, the attestation and the publish; a
  directory argument expands itself, so the same command works on bash, PowerShell and
  cmd. (#94)
- **README Quick start installs from the release.** The clone and
  `./scripts/install-addon.sh` symlink path moved, unchanged in substance, to *Working
  on the add-in*. (#94)

### Changed

- `pyproject.toml` maps `addon/` into the package with `package-dir` entries and
  `package-data` for `*.manifest`, and lists `packages` explicitly: a find directive and
  an explicit list cannot coexist, so a new top-level package under `src/` ships in no
  artifact until it is listed, and a test derives the expected list from the tree. (#94)
- **No document states the measured coverage total any more.** It changed three times
  while #94 was built (61.47 -> 62.80 -> 62.84 -> 62.89), each change needing a
  full-suite run and edits to `docs/TESTING.md` and the `addopts` comment; the figure
  and `scripts/check_coverage_figures.py` are deleted together, along with the CI step
  that ran it and `scripts/__init__.py`, whose only importer was the deleted test. The
  floors (59 combined, 95 for `src/`) are enforced by the tools that read them, and
  nothing machine-checks a stale figure in prose any more. (#95)

## [0.7.3] - 2026-11-12

A documentation-and-tooling patch. Nothing in `src/` changed and no add-in code
changed: the range touches one file under `src/` or `addon/`, the manifest's version.
So nothing a caller of the server or the add-in can observe is different, which is
why this is a patch and not a minor: no tool, parameter, response field or
`error_kind` moved, and the Python floor is unchanged.

### Fixed

- **The README's install snippets pointed at `v0.3.1`.** All five of them — the two
  `claude mcp add` lines, the bare `uvx` invocation, and the Cursor and VS Code JSON
  configs — pinned a release four minors old, so a reader who followed the README
  installed 0.3.1 while 0.7.2 was current. They now name the release being cut, and a test
  fails when a documented pin stops matching `pyproject.toml`. (#85)
- **`scripts/install-addon.sh` derives the add-in's name from its manifest** instead of
  spelling it four times, so the folder it installs and the instructions it prints cannot
  disagree. That substitution is also why the script now refuses three states it used to
  pass through: with the name read from a glob, an `addon/` holding no manifest would
  compute an empty target and `rm -rf` the whole AddIns directory, taking every installed
  add-in with it; two manifests leave `basename` two operands and no name; and a match
  that is not a regular file would name the add-in after a file Fusion cannot load. Repo
  tooling only: `scripts/` is not in the sdist, verified with `tar tzf` on the 0.7.2
  build. (#89)

  **Corrected after release (#92).** The middle clause above is wrong: `basename`
  receives the first match and its suffix, so it does produce a name, and two manifests
  are not an error — without the count check the script installs silently under whichever
  manifest the glob lists first. The script's own comment said the same, and was fixed in
  #91.

### Changed

- **`addon/Fusion360MCP.manifest` states the released version.** It said `0.1.0` from the
  commit that created it until 0.7.2, sixteen tagged releases, and now tracks
  `pyproject.toml`, with a test that fails when the two disagree. This tag is the first
  whose tree carries the corrected value: the `v0.7.2` tag itself still says `0.1.0`.
  Fusion parses the manifest with strict JSON rules and does not validate the version, so
  nothing about the add-in's behaviour changes — only what a reader of that field sees.
  (#84)
- **`CONTRIBUTING.md`'s release steps put the changelog entry in the release PR.** It used
  to ask for the entry after the tag, which is not what 0.7.0 through 0.7.3 did — all four
  entries went in with their release PR. The step order and the PR title example now match
  the practice.

### Testing

- Three drift guards joined the suite: the manifest's add-in id, so a GUID change is a
  deliberate act; the lint and format commands the documents quote, so a documented command
  cannot stop being the one CI runs; and the add-in's name across its five copies.
  (#86, #87, #88)

## [0.7.2] - 2026-11-10

A lint-and-CI release with two add-in changes inside it. No tool, parameter or
response field was removed and no documented parameter changed meaning, so this is a
patch.

**Both changes live in the add-in**, so pull and reload it (`reload_handler` over the
socket, or Shift+S > Add-Ins > Run) to pick them up. Nothing breaks if you do not: the
dimension path hands Fusion the same arguments it already did. The wire protocol is
untouched, and the wheel carries only `src/`, so installing 0.7.2 on its own changes
nothing in real mode.

### Changed

- **`execute_code`'s syntax-error refusal is rendered once.** The parse used to be
  printed twice - in the message and again as the chained cause. The chained block is
  suppressed, and the parser's own rendering - file, line, the offending line and its
  caret - now travels in the message, which is what the agent reads, so suppressing the
  block loses nothing. (#76)
- **`add_dimension` narrows its entities where the lambda table reads them.** Seven
  `reportAttributeAccessIssue` findings were narrowing-loss rather than noise: the
  asserts that guarantee an entity is present are conditional on the type table, so the
  merged type was `Any | None` again by the time the table read `.boundingBox` and
  `.startSketchPoint`. The entities are narrowed into `first`/`second` inside each branch
  that already knows the answer. The arguments Fusion receives are unchanged, verified
  live on 2706 for a radial dimension and a distance between two lines. (#78)
- **`ruff`'s selection is `["E", "F", "I", "RUF", "B", "SIM"]`, and the tree is clean.**
  The 16 findings `B` and `SIM` reported are fixed in code: no `ignore`, no
  `per-file-ignores` and no new `noqa`. `scripts/` was added to both the lint and the
  format gate, which had covered four trees and skipped the directory the suite itself
  imports. (#76, #80)
- **CI checks that the coverage percentage the docs quote is the one the run measured.**
  `scripts/check_coverage_figures.py` runs after pytest and fails naming `file:line`; a
  document that stops quoting the figure fails as vacuous rather than passing nothing.
  The figure moved three times inside the lint parcel - 60.73, 61.27, 61.44 - and no gate
  saw it. (#77)

### Testing

- `tests/test_addon_joints.py` reads the joint tables from the imported `CommandHandler`
  instead of parsing the add-in with `ast`: the reason for the parse (an add-in that
  could not be imported) stopped being true when the lazy adapter landed. (#82)
- `add_dimension`'s second point, its three orientation enums and `angular`'s argument
  order are pinned, so a per-branch regression in the narrowed table cannot stay green.
  (#81)
- The bridge's failing-fire pin now proves the command still runs, and a second test pins
  that a fire that never works surfaces as `TIMEOUT` rather than propagating. (#76)
- The `execute_code` syntax-error test pins that the offending line and its caret reach
  the agent. (#76)

## [0.7.1] - 2026-11-09

The release where a dimension can name the curve it measures. No tool, parameter or
response field was removed and no documented parameter changed meaning, so this is a
patch: a schema-legal radial dimension now works, a `midpoint` constraint resolves the
point it was given, and refusals that used to arrive as `UNKNOWN` with no hints now
carry their `error_kind` and hints - a missing entity field, an unknown dimension or
constraint type, a point index that names no point, and Fusion's two opaque shell
messages.

**The behaviour lives in the add-in**, so pull and reload it (`reload_handler` over the
socket, or Shift+S > Add-Ins > Run). The wire protocol is untouched, so this server
still talks to an older add-in - but that add-in keeps classifying those refusals
`UNKNOWN`, and the wheel carries only `src/`, so installing 0.7.1 on its own changes
nothing in real mode.

### Fixed

- **`add_dimension` creates a radial or diameter dimension.** The guard demanded
  `entity_two` for every type, so `add_dimension("radial", 2.0, entity_one=0)` - legal
  under the schema - could not be created at all, and the refusal classified `UNKNOWN`
  with no hints. A table now says which entities each type needs, and the refusal names
  the field that is missing instead of both. Measured on 2706: a radial dimension on a
  sketch offset to z=5 applies, value 3.0. (#71)
- **`add_constraint("midpoint")` resolves its first entity against sketch points.** It
  was validated against `sketchCurves`, so a point index that also fell inside the curve
  list named the wrong item, and one past it was refused with advice about curves. The
  index is checked as a whole-number point index against `sketchPoints` now, and a
  missing first entity is refused instead of being reported as `entity_one: 0`. (#71)
- **`shell` refuses a wall Fusion cannot honour.** A non-finite, non-positive or
  non-numeric `thickness` reached Fusion and came back as `UNKNOWN` with no hints: the
  schema's `minimum` is enforced by the MCP layer, but the socket takes what a client
  sends and `json.loads` accepts `NaN` and `Infinity`. The wall is judged before the
  body lookup, a `bool` is not a distance, and mock mode refuses the same shapes.
  Measured on 2706: `0`, `-1` and `NaN` are each refused by name and the shell-feature
  count is unchanged, so nothing reaches Fusion. (#72)
- **Two Fusion shell refusals are classified.** Reading `insideThickness` before setting
  it returns `2 : InternalValidationError : res`, and an impossible wall returns
  `3 : Some input argument is invalid.` Each family has a rule in both hints mirrors, so
  neither arrives as `UNKNOWN`. (#72)

### Changed

- **`add_dimension`'s and `add_constraint`'s descriptions say what their parameters
  mean.** `entity_one` is a sketch point for `midpoint` and a curve for every other
  type. `add_dimension`'s `entity_two` is needed by distance, horizontal, vertical and
  angular only; `add_constraint`'s says it is not needed for fix, horizontal or
  vertical. No `required` entry changed, so every call that worked before still works.
  (#71)
- **`docs/ROADMAP.md`'s test-refactor section is closed**, naming the three parcels that
  retired the source scans and the three source reads that stay. (#73)

### Removed

- **`docs/BADGE.md`, and the plan to earn the OpenSSF Best Practices badge.** The badge
  is not being pursued, so the passing-criteria map and ROADMAP's registration section
  are gone with it; the evidence it cited was already where a reader looks - coverage
  floors in `docs/TESTING.md` and `pyproject.toml`, the local-trust design notes in
  `SECURITY.md`. The roadmap now carries one open item, a stricter lint selection. (#74)

### Testing

- **The rule-set drift guard reads both spellings.** It matched `select = [...]` only,
  which `CONTRIBUTING.md`'s prose form - `` rules `E`, `F`, ... `` - never had, so the
  copy a past sweep had to repair was the copy nothing guarded. Each document must now
  still quote the set, and a missing one fails loudly rather than passing vacuously.
  (#74)
- **940 tests**, coverage **60.73%** over `src/fusion360_mcp` and `addon/server`, with
  `src/` keeping its own 95 floor in CI. (#71, #72, #73, #74)

## [0.7.0] - 2026-11-09

The release where a box is centred on the point it is given, and the add-in becomes
importable. Minor rather than patch because `create_box` moves geometry: a box asked for
at `center_z=1` with height 2 used to span z 1..3 and now spans 0..2. No parameter was
renamed or removed and no tool changed shape, so every existing call still runs — but a
box lands half its height lower, and that is visible in any design built with the old
placement.

### Changed

- **`create_box` centres the box on `center_z`.** The orientation matrix was built at
  `center_z + height / 2`, so X and Y were centred on the caller's point while Z *started*
  there. The schema now says which it means, which it previously did not: `center_x`,
  `center_y` and `center_z` carry descriptions, and the three sizes name the axis they
  bound. Measured on Fusion 2706, `create_box(length=10, width=6, height=2, center_z=1)`
  returns a body spanning z 0.0..2.0. (#66)
- **The add-in is importable under pytest.** Nothing under `addon/` imports `adsk` at
  module scope any more: it resolves Autodesk's API through one lazy adapter
  (`addon/server/fusion_api.py`), and the log handlers are attached by an explicit
  `configure()` rather than at import. The suite therefore measures `addon/server` and
  injects its fakes through a single seam instead of writing `sys.modules`. No tool
  behaviour changes and the wire protocol is untouched, so an older add-in still talks to
  this server. (#68)

### Testing

- **Coverage measures the add-in, and `src/` keeps its own floor.** The combined floor is
  59 over both packages, because the add-in's CAM, export and viewport paths only run
  inside Fusion; CI adds
  `coverage report --include="src/fusion360_mcp/*" --fail-under=95` as a second gate, so
  a server regression cannot hide behind the add-in's number. 888 tests. (#68)
- **`create_hole`'s call-site guards are behavioural tests.** Five source scans became six
  tests that drive the handler against a hole-feature model; the sixth pins the planar-face
  skip the scans never covered. (#65)
- **Six documents that still said the add-in could not be imported are corrected**, and
  the three that said it in different words were found by the review. (#69)

## [0.6.4] - 2026-11-08

The release where a joint frame with no usable axis is refused instead of answered with
zeros. Nothing was removed, so this is a patch.

### Fixed

- **`add_joint` and `create_as_built_joint` refuse a degenerate joint frame.** The frame's
  three axes are ranked by `|dot|` against the requested world axis, so a zero-length
  vector ties with everything and wins arbitrarily: the caller was told `axis_world` was
  `[0, 0, 0]`, and the joint was built around whichever `JointDirections` member the tie
  happened to produce. The refusal names the offending axis, carries the whole frame, and
  classifies `INVALID_INPUT` with hints. Measured on 2706: a cylinder's joint frame reports
  exactly 1.0 for the squared length of all three axes, so the 1e-12 threshold cannot
  refuse real geometry. (#61)
- **`add_joint` no longer builds the frame for a rigid joint.** `rigid` is the default
  `joint_type` and resolves no direction, so a frame-wide guard would have refused a
  working default call because of an axis nothing asked for. (#61)

### Changed

- **The joints test suite no longer reads the add-in's source to check behaviour.** Fifteen
  of its sixteen tests parsed `command_handler.py` with `ast`; the eight behavioural ones
  now run the handler against the fakes, which model the seven motion setters, a driveable
  motion per joint type with the value attributes Fusion actually exposes, and
  `asBuiltJoints`. What remains is table-against-schema checking, which a test cannot
  observe any other way. No user-facing behaviour changes. (#63)

## [0.6.3] - 2026-11-08

The release where `shell` opens the face it was told to open, and a curve index past
the end or below zero is refused with its range and hints — instead of an
unclassified error or a silently wrapped index. Nothing was removed, so this is a
patch.

### Fixed

- **`shell` now opens the face `face_selection` names.** 0.6.2 fixed *which* faces were
  chosen; the feature still built a closed cavity around them. `ShellFeatureInput` has
  no `facesToRemove` property — assigning one attaches a plain Python attribute to the
  API wrapper. It reads back as stored (`inp.facesToRemove.count == 1`,
  `inp.isValid == True`) and never reaches Fusion. The faces now travel in the collection
  `createInput` documents for them. Measured on 2706: a 10x10x2 box shelled at
  `thickness=0.2` with `face_selection="top"` goes from 200 cm³ to **34.112 cm³**,
  with a 7.84 cm² rim where the top was and no inner ceiling, on both a history-less
  and a parametric body. Closes the known issue in 0.6.2. (#58)
- **A curve index that names no curve is refused.** `add_constraint`, `add_dimension`,
  `offset_curve`, `trim_curve`, `extend_curve` and `sweep` indexed the sketch's curve
  list with no guard, so an index past the end was `UNKNOWN` with no hints, a
  **negative** index wrapped to the end of the list and returned `ok: true` having
  touched a curve nobody named, and `True` indexed as 1. All nine sites now refuse with
  the field, the index and the sketch — plus, for an out-of-range index, the valid
  range — classify `INVALID_INPUT` with hints, and mock mode refuses the two checks
  that need no geometry. (#59)

### Changed

- **The add-in's entry points are annotated**, so `mypy` checks their bodies instead of
  skipping them. Annotating `drain_queue` immediately found a real error: `WorkItem.error`
  was inferred as `None` from its initialiser while the handler assigned a formatted
  traceback to it. That field is now `str | None`. (#57)

## [0.6.2] - 2026-11-08

The release where the joint and face tools say what Fusion actually did. Nothing was
removed; one field was added to `list_edges`, so this is a patch.

### Added

- **`list_edges` reports `is_degenerate`.** A degenerate edge has no geometry at all (a
  revolved cone's apex produces two), and no fillet can round it. Every selector skips
  them, so a selection can legitimately return fewer edges than `count` — the flag is
  what makes that difference visible, and it is the field `fillet`'s new refusal tells a
  caller to look for. (#55)

### Fixed

- **`pin_slot` joints took their directions in the wrong order.** `axis` is documented as
  the primary direction — the slot — but Fusion reads the first argument as the
  *rotation*, so the slot stayed on the perpendicular default and never slid where it was
  told. Measured on 2706; `pin_slot` joins `ball` in the reversed set. Found because
  `add_joint` now reports the directions Fusion returns. (#51)
- **`shell`, `draft_faces` and `offset_faces` with `face_selection="top"` matched the body's
  side walls.** The threshold came from the body's bounding box, so any face that merely
  *reached* the top matched: `shell` on a plain 10x10x2 box reported five faces removed.
  "Top" and "bottom" now mean the faces lying in that plane, the rule
  `edge_selection` got in 0.6.1, and `shell` shares it instead of duplicating the
  threshold. (#54)
- **`FILLET_NO_EDGE_FOUND` classified as `UNKNOWN` with no hints.** Fusion's refusal
  is now `INVALID_INPUT`, naming the two ways an edge is unroundable: degenerate, or
  shorter than the radius. (#55)
- **`execute_code` reported a failure when the script had closed its own document.** The
  close succeeded and the post-execute design-type check raised
  `4 : An API Object refers to a deleted Object`, so the envelope said the call failed.
  It now returns `document_closed: true`. (#52)

### Changed

- **The add-in type-checks clean.** Its 32 standing `mypy` errors are fixed with real
  guards and corrected signatures rather than ignores, and several now name the parameter
  that is missing instead of raising `'NoneType' object has no attribute ...`. (#53)

### Known issue

- **`shell` did not open a face (fixed in 0.6.3).** With the selection now correct,
  the geometry can be
  measured: `shell(top)` on a box still produces a closed hollow body, top face intact.
  Fusion is not honouring the removed-face list, so this release fixes *which* faces are
  chosen, not what Fusion then does with them. **Fixed in 0.6.3** — the face list never
  reached Fusion at all. On 0.6.2, do not read `faces_removed` as proof that a face opened;
  the geometry is the evidence, and 0.6.2 has none.

## [0.6.1] - 2026-11-08

The release that makes `edge_selection` mean what it says on bodies that are not
boxes. No API was removed: every parameter and response field is unchanged, which is
why this is a patch.

### Fixed

- **`fillet` / `chamfer` with `edge_selection="top"` or `"bottom"` refused on bodies
  whose top is a curved surface.** The threshold came from `body.boundingBox`, so a
  dome apex or sphere belly — a surface with no edge on it — put the plane where
  nothing can match. Measured live on 2706 with a plate and a spheroid joined on top
  (body spans z −2…4, all fourteen edges at z=0 or z=1): both selectors returned
  `No edges matched` and refused. They now return 5 edges each, and the plane comes
  from the edges: the highest / lowest one that *holds* an edge. A raking or curved
  edge can no longer invent a plane that holds nothing. (#46)
- **`edge_selection="vertical"` selected every closed edge.** The test compared an
  edge's two vertices, and a `Circle3D`'s vertices are the same point (measured), so
  the four corner lines came back with two rings on the body above. It reads the
  edge's own bounding box now. (#46)
- **Degenerate edges are no longer offered to a fillet.** A revolved cone has two
  edges flagged `isDegenerate` with no geometry at all, and `fillet` given one fails
  inside Fusion with `FILLET_NO_EDGE_FOUND`. Every selector skips them; `all` on that
  cone now rounds 3 of its 5 edges and succeeds instead of failing on all five.
  `list_edges` still reports them. (#46)
- **"No edges matched" and "Unknown edge_selection" classified as `UNKNOWN` with no
  hints.** Both now return `INVALID_INPUT` with a next step, and a body with no edges
  at all (a `create_sphere` body has none) says so instead of reporting that nothing
  matched — its hint would otherwise have sent the caller to `list_edges` on a body
  with nothing to list. (#46)

### Changed

- **`top` and `bottom` are defined by the edges, not by the body.** On a plain box the
  result is unchanged (four edges each). On a body where the two disagree — a flat top
  ring below a slanted edge, a domed top — the flat ring is what comes back, and a
  caller who wants an edge that merely reaches the top names it by index or point.
- **Mock mode refuses an edge-selector combination real mode refuses**: two selectors
  at once, a selector combined with an index list, an empty list, a non-integer index,
  a two-coordinate point, and an unknown `edge_selection`. Mock mode is where a
  sequence gets developed; it should not accept a call Fusion rejects. (#46)

## [0.6.0] - 2026-11-07

The release that lets a caller say **which body a feature touches**, and stops the API
reporting a result it had only echoed back.

### Added

- **`target_body` on `extrude`, `revolve`, `sweep` and `loft`.** Without it Fusion
  applies a `cut`/`join`/`intersect` to *every* body the profile reaches. It sets
  Fusion's own `participantBodies`; nothing is copied or recreated. Measured on 2706: a
  loft across the seam between two touching blocks cut both, a `join` with no target
  merged the second body into the first (two bodies became one), and naming the target
  prevented both. (#41, #42)
- **`keep_tool` on `boolean_operation`**, so a boolean can leave the tool body alone
  instead of consuming it. (#39)
- **`list_edges`**, and `edge_indices` / `edge_points` / `edge_tolerance` on `fillet`
  and `chamfer`, replacing the coarse `all`/`top`/`bottom`/`vertical` selector as the
  only option. Points snap to the nearest edge; a point too far away, or equally close
  to two edges, is refused with the measurement. (#36)
- **`sketch_name` on the seven `draw_*` tools and `create_polygon`**, so geometry can be
  added to an older sketch without relying on creation order, and on `extrude`,
  `revolve` and `sweep` for the profile side of a feature. (#35, #38)

### Changed

- **A mistyped `operation` is reported first**, before a bad body or sketch. It
  invalidates the whole call, so any other error was sending the caller to fix the
  wrong thing. It also no longer leaves a construction line behind on a non-zero
  revolve axis. (#41, #42)
- **The add-in's refusal messages are classified, not `UNKNOWN`**: the profile that
  reaches no body (`NO_TARGET_SWEEP_BODY`), a loft with fewer than two profiles, and a
  mistyped `operation` on every feature tool now return `INVALID_INPUT` with a next
  step. (#41, #42)
- **The add-in's CAM refusals are mirrored in mock mode**, including non-finite stock
  offsets and `tool_diameter`, so the development surface refuses what Fusion refuses.
  (#34)
- **`ruff format --check` is a CI gate** over `src/`, `tests/` and `fuzz/`; `addon/`
  stays linted but not format-gated, because it runs on Fusion's own interpreter.
  (#33)
- **`pyright` is one surface**: `pyrightconfig.json` is gone, `[tool.pyright]` in
  `pyproject.toml` is the only copy, and `uvx pyright` now reports **0 errors**
  repo-wide. (#32, #43)

### Fixed

- **`fillet` / `chamfer` edge selection** samples each edge over its own parameter
  range and checks tolerance before ambiguity; both were wrong against real geometry
  and right only against the fake. (#40)
- **`build_value_input`'s unitless path** handed a huge int to `createByReal`, which
  raised `OverflowError` and surfaced as `UNKNOWN` with no hints. (#34)

### Removed

- **`create_hole` no longer reports `cut_bodies`.** `Feature.bodies` reports the
  participants the call set, not what was cut — measured: a cut naming a body it never
  reaches still reports that body — so the field echoed its own input dressed as a
  result, and a caller could read it as proof the hole landed. The envelope's `deltas`
  are the measured answer. **This is a response-shape break**, which is why it is a
  minor release. (#44)

### Tests and CI

- The suite fails if the add-in gains PEP 758 syntax, which a formatter would otherwise
  write into code that runs on Fusion's interpreter. (#37)

## [0.5.0] - 2026-11-05

### Added

- `tests/test_packaging.py`, a drift guard for the Python support window. It compares
  `requires-python` against the `Programming Language :: Python :: 3.x` classifiers in
  both directions, rejects a re-introduced ruff `target-version`, and fails when
  `pyrightconfig.json` pins an interpreter below the floor. That last check was written
  after pyright was found reading `tomllib` through a stale 3.10 lens and reporting
  `Import "tomllib" could not be resolved` on the new test file.

### Changed

- **The project requires Python 3.14+ and is tested on 3.14 and 3.15.** CI runs both on
  Ubuntu; the `windows` and `macos` jobs now name Python 3.15 and pass `--python` to
  `uv sync` instead of floating on whatever the runner image ships, and the matrix leg
  does the same, so a job cannot report a version's check name while running a different
  interpreter.
- **ruff's `target-version` is gone.** ruff infers its target from
  `project.requires-python`, so the window is stated once. That second copy is what
  drifted: it still said `py310` long after 3.10 was end-of-life.
- `pyrightconfig.json` moves from `pythonVersion` 3.10 to 3.14, the last hand-maintained
  copy of the floor.
- The fuzz job runs Python **3.14**. `atheris==3.1.0` publishes cp312/cp313/cp314 wheels
  and no sdist, so with a `>=3.14` floor that is the only interpreter the group can be
  synced with; `uv lock` narrows it to the single cp314 wheel.
- `README.md`, `ARCHITECTURE.md`, `docs/BADGE.md` and `docs/TESTING.md` state the new
  window.

### Removed

- **Support for Python 3.10, 3.11, 3.12 and 3.13.** 3.10 reached end-of-life on
  2026-10-01, and 3.11 and 3.12 are already security-only, so the old floor promised
  support for interpreters nobody upstream can fix. A `pip install` on any of them now
  refuses at `Requires-Python` with a version message, rather than installing a server
  that fails at import. `uvx` users are unaffected — uv installs 3.14 for them.
- `tomli` and `exceptiongroup` from the lock. They existed only below 3.11, so raising
  the floor removes them, along with the per-interpreter fork entries that made the lock
  four times its current size.

## [0.4.1] - 2026-11-01

### Added

- `scripts/check_review_threads.py` and a `threads` CI job: a pull request with unresolved
  review threads now fails, listing each one. The branch ruleset already required
  `required_review_thread_resolution`, but the code owner's `gh pr merge --admin` bypasses
  the whole ruleset — which is how the revolve change below merged with seven open CodeQL
  findings. `AGENTS.md` (a new **Merging** section) and `CONTRIBUTING.md` state the rule.

### Fixed

- **`revolve` now turns the profile about the axis the caller asked for.** Two defects,
  both measured in Fusion 2706.1.17 against a profile on a sketch offset to model
  `z=-2` with `axis_origin=(0, 0, 0)`:
  - The axis line was built in the **sketch's** frame, so it landed at model `z=-2`
    instead of `z=0` — displaced by exactly the plane offset — and a direction given in
    model space was left unrotated on a `yz`/`xz` sketch. `axis_origin_*` and
    `axis_direction_*` are now documented and treated as **model space (cm)**, converted
    through `modelToSketchSpace`. The result reports `axis_model_start` /
    `axis_model_end`, and an origin off the sketch plane is snapped into it with
    `axis_snapped_to_sketch_plane` plus a `note` rather than silently displaced.
  - The profile proxy was fetched **before** the axis line was added to the same sketch,
    and Fusion invalidates a proxy when the sketch changes: every non-world axis failed
    with `3 : invalid profile(s) for Revolve Feature`. Held geometry and the axis fixed
    and varied only that order — fetched-before fails, fetched-after builds the feature.
- `axis_origin` is honoured for world-aligned directions too. Asking for a line parallel
  to model X through `(0, 5, 0)` used to return the X axis through the model origin, the
  origin argument silently dropped.
- A revolve axis that cannot lie in the profile's sketch plane is refused with the new
  `AXIS_OUT_OF_PLANE` error kind and hints, instead of being projected onto a different
  axis.
- The seven CodeQL findings raised against that change are fixed rather than dismissed:
  the `AXIS_OUT_OF_PLANE` hints no longer rely on implicit string concatenation, and a
  module-scoped test fixture no longer mixes `return` with `yield`.

### Changed

- A direction is normalised, so its magnitude no longer changes the axis.
- A world-aligned direction **with a non-zero `axis_origin`** now builds the axis the
  caller asked for instead of falling back to the axis through the model origin. When
  that offset axis cannot lie in the sketch plane — `axis_direction_z` on an `xy` sketch
  with `axis_origin=(3, 4, 0)`, say — it reports `AXIS_OUT_OF_PLANE` rather than silently
  revolving about a different line.

## [0.4.0] - 2026-11-01

**Correction, 2026-12-29 (#316, #321).** Undo never suppressed the feature: a
parametric undo steps the timeline marker back, so the feature stays in the timeline
rolled back (`applied: false, is_suppressed: false`, `health: healthy`, measured on
2706.1.17). Nothing in undo's behaviour changed since 0.4.0; the undo bullet below is
left as the tag shipped it, and this paragraph is the correction.

### Changed

- **`undo` no longer trusts Fusion's asynchronous undo.** It steps the timeline marker
  back one feature — synchronous, so the result is verified in the same call — and
  reports `verified: true` with the new marker. The feature is suppressed, not
  deleted. On a direct-mode design it issues Fusion's command and reports
  `undone: "issued"`, `verified: false`, with a hint to confirm via `get_scene_info`.
- The project is licensed **AGPL-3.0-or-later**, single expression. Upstream MIT
  attribution moved to `THIRD-PARTY-NOTICES.md` rather than shipping a parallel
  licence file.
- Dependencies upgraded to their first patched releases: `mcp` 1.26 → 1.30,
  `cryptography` 46 → 50, `starlette` 0.52 → 1.10, `anyio` 4.12 → 4.16, `certifi`,
  `pyjwt`, `uvicorn`, `pytest` 9. Clears 50 open advisories (3 critical, 16 high).
  The declared floors moved with them, because a tag install resolves from
  `pyproject.toml`, not from `uv.lock`.

### Added

- `NOT_ENTITLED` error kind for APIs Fusion refuses for entitlement reasons (seen on
  `auto_constrain`), with hints that say not to retry.
- `ignored_z`, `note` and model-space positions (`model_center`, `model_origin`,
  `model_start`/`model_end`, `model_points`) on sketch draw tools, and `hints`
  rendered on successful results as well as failures.
- `docs/TOOLS.md` — all 96 tools, grouped. The README is a landing page now.
- CodeQL, dependency review and OpenSSF Scorecard workflows; release workflow with
  CycloneDX SBOM and build provenance attestation.

### Fixed

- Drawing on a sketch created with `z_offset` no longer places geometry at double the
  offset. Fusion reads sketch-curve points in the sketch's own frame, so the caller's
  `z` composed with the plane transform.
- `get_scene_info` no longer fails with "this is not a parametric design" on a
  direct-mode design — the tool `undo`'s own hint points at.
- A dead connection returns a `FusionError` with a hint instead of `AttributeError`.
- Resource URIs use pydantic's `AnyUrl` and are no longer bare strings.
- The README claimed 93 tools (three were missing from the catalogue), cited Fusion
  2705, and told you to install from PyPI while explaining elsewhere that the PyPI
  build is broken.
- A body *named* after the other kind was misclassified: `Body 'Sketch1' not found` came
  back as `SKETCH_NOT_FOUND`, because that rule spanned the whole message and was matched
  first. Both `hints.py` mirrors anchor on the quoted name, and `BODY_NOT_FOUND` is
  matched before `SKETCH_NOT_FOUND`.

### Docs / project

- Property-based tests over `hints.classify` (the bug above came from them), coverage
  measured on every run and floored at 80%, and a macOS CI leg.
- `ARCHITECTURE.md` (main-thread boundary, error envelope, sketch/undo semantics),
  `examples/model-a-bracket.md` (a worked session), `SUPPORT.md`.
- `AGENTS.md` gained commands-first, how-to-add-a-tool, conventions and an explicit
  Boundaries section; the model-specific `.claude/CLAUDE.md` is gone.
- `CODEOWNERS`, issue templates, a PR template, Dependabot (with security updates),
  `SECURITY.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `llms.txt`.
- Line endings normalised to LF with `.gitattributes`; workflows linted with
  `yamllint` in CI.

## [0.3.1] - 2026-11-01

### Fixed

- **Sketch curves stay in the sketch plane.** On a sketch created with
  `z_offset=-0.65`, drawing with `z=-0.65` used to put the geometry at model −1.30 —
  the offset applied twice — and still report success. The normal component is now
  dropped and reported.

### Changed

- README install command moved to the release tag, and the changelog entries
  backfilled. - `ruff format` applied to the sketch code.

## [0.3.0] - 2026-11-01

### Changed

- Licence change: the work added in this repository became AGPL-3.0-or-later, with the
  inherited upstream code remaining MIT. Superseded by the AGPL-only licence above.

## [0.2.2] - 2026-11-01

### Fixed

- The add-in socket closes the connection on malformed input instead of hanging; a
  browser request line is never valid JSON. - `execute_code` is annotated as
  destructive, so clients can prompt for it.

### Docs

- `AGENTS.md` documents all 96 tools; a Markdown standard was adopted and applied.

## [0.2.1] - 2026-11-01

### Added

- `new_document` — create a design from a cold start, through the API, so components
  and joints are possible. - `draw_circles` — insert many circles in one solve (100
  circles: 912 ms → 98 ms).

### Fixed

- `measure_distance` reads `positionOne`/`positionTwo` from `MeasureResults`. - The
  client dials `127.0.0.1` instead of `localhost`, avoiding a ~2 s IPv6-first connect
  on Windows.

## [0.2.0] - 2026-11-01

### Added

- First tagged release: the MCP server, the Fusion add-in, 90+ tools, mock mode, and
  the structured error envelope (`ok`, `error_kind`, `hints`, `traceback`).

[0.25.1]: https://github.com/shinobi81/autodesk-fusion-mcp/compare/v0.25.0...v0.25.1
[0.25.0]: https://github.com/shinobi81/autodesk-fusion-mcp/compare/v0.24.0...v0.25.0
[0.24.0]: https://github.com/shinobi81/autodesk-fusion-mcp/compare/v0.23.0...v0.24.0
[0.23.0]: https://github.com/shinobi81/autodesk-fusion-mcp/compare/v0.22.0...v0.23.0
[0.22.0]: https://github.com/shinobi81/autodesk-fusion-mcp/compare/v0.21.0...v0.22.0
[0.21.0]: https://github.com/shinobi81/autodesk-fusion-mcp/compare/v0.20.1...v0.21.0
[0.20.1]: https://github.com/shinobi81/autodesk-fusion-mcp/compare/v0.20.0...v0.20.1
[0.20.0]: https://github.com/shinobi81/autodesk-fusion-mcp/compare/v0.19.0...v0.20.0
[0.19.0]: https://github.com/shinobi81/autodesk-fusion-mcp/compare/v0.18.0...v0.19.0
[0.18.0]: https://github.com/shinobi81/autodesk-fusion-mcp/compare/v0.17.0...v0.18.0
[0.17.0]: https://github.com/shinobi81/autodesk-fusion-mcp/compare/v0.16.1...v0.17.0
[0.16.1]: https://github.com/shinobi81/autodesk-fusion-mcp/compare/v0.16.0...v0.16.1
[0.16.0]: https://github.com/shinobi81/autodesk-fusion-mcp/compare/v0.15.0...v0.16.0
[0.15.0]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.14.1...v0.15.0
[0.14.1]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.14.0...v0.14.1
[0.14.0]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.13.4...v0.14.0
[0.13.4]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.13.3...v0.13.4
[0.13.3]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.13.2...v0.13.3
[0.13.2]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.13.1...v0.13.2
[0.13.1]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.13.0...v0.13.1
[0.13.0]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.12.1...v0.13.0
[0.12.1]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.12.0...v0.12.1
[0.12.0]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.11.1...v0.12.0
[0.11.1]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.11.0...v0.11.1
[0.11.0]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.8.5...v0.9.0
[0.8.5]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.8.4...v0.8.5
[0.8.4]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.8.3...v0.8.4
[0.8.3]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.8.2...v0.8.3
[0.8.2]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.8.1...v0.8.2
[0.8.1]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.8.0...v0.8.1
[0.8.0]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.7.3...v0.8.0
[0.7.3]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.7.2...v0.7.3
[0.7.2]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.7.1...v0.7.2
[0.7.1]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.6.4...v0.7.0
[0.6.4]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.6.3...v0.6.4
[0.6.3]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.6.2...v0.6.3
[0.6.2]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.6.1...v0.6.2
[0.6.1]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.4.1...v0.5.0
[0.4.1]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.3.1...v0.4.0
[0.3.1]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.2.2...v0.3.0
[0.2.2]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/shinobi81/fusion360-mcp-server/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/shinobi81/fusion360-mcp-server/releases/tag/v0.2.0
