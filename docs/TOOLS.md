# Tools

All 107 tools this server exposes, grouped by what they do. Every tool returns the same
envelope — `ok`, plus tool-specific fields, plus `deltas` for mutations — and failures come
back as data (`error_kind`, `hints`, `traceback`) rather than exceptions.

A mutation whose snapshot did not move — body count, mass and bounding box all
identical — also carries `warning: "nothing changed in the snapshot: …"`, because
`ok: true` alone reads as success to a caller that stops there. It is information, never
a refusal: clipping nothing can be exactly what was asked. Commands whose success the
snapshot cannot judge (`set_parameter`, `suppress_feature`, `unsuppress_feature`, `undo`,
`move_body`, `move_component`, `delete_all`, `delete_feature`, `set_color`, `create_ucs`,
`auto_constrain`, `split_face`, `create_thread`) never carry it, each for a reason
recorded beside it in
`addon/server/mutation_commands.py`. A command that sets a `warning` of its own keeps it
— the CAM handlers use one for a partial failure — because that sentence describes the
call that was just made, and this key never replaces it. A `mass_g_before`,
`mass_g_after` or `mass_g_delta` of `null` means the mass could not be read, and the
warning is never raised on one.

Units are **centimetres** throughout: Fusion's internal unit, not millimetres. Tools
marked **(2026+)** use APIs that need a Fusion build from 2026 or later; the rest were
checked against **Fusion 2706.1.17**'s API.

## Reading the tables

Each row is one tool, across four columns:

- **Tool** — the name an MCP client calls, and the string the add-in dispatches on.
- **Use cases** — one line per case, `✅` or `❌`, joined with `<br>`, with `— <why>` on
  every `❌`. This is the column that says whether a tool is tested: a row with no `✅`
  has no passing case, and a row with both tells you exactly which behaviour was tried.
- **AutodeskFusion version** — the `app.version` the passing case answered on, or `—` when
  there is no passing case to name. The Diagnostics table heads it
  `autodesk-fusion-mcp version` instead, because the data is read where there is no
  Fusion build to cite: a draft built by the MCP server records Fusion's version when the
  call reached it and the package version otherwise.
- **Description** — what the tool does, in the short form a caller scans.

`✅` means a passing envelope exists for that case, and the record below the table says
when, against which build and where the envelope is. `❌` means **no passing evidence**:
either the case was attempted and refused, or it has never been exercised — the note
after the label separates the two. A `❌` never means "this is broken"; it means nobody
has a passing answer on record. "We tried and it failed" and "we have not tried" are
different facts, and the column earns its place by keeping them apart.

The `<details><summary>Record</summary>` block under each table is where the measurements
live: one paragraph per passing case, carrying the date, the `app.version` and the PR
whose body holds the envelope, then what that call answered, verbatim. The table is the
index; the record is the evidence behind it. A tool with no passing case gets the one
line that says why there is no build to name.

- A trailing `(#NNN)` on a measurement names another PR, whose body carries that
  envelope.

Every row here is written by hand, from the live call it records — nothing generates this
file, and no script checks it. Adding a tool means adding its row and its record
paragraph; changing a case means editing the `Use cases` cell and the record together.
The tables are not column-padded, so a row can be edited without touching its neighbours.

## Scene & Query

| Tool | Use cases | AutodeskFusion version | Description |
| ---- | ---- | ---- | ---- |
| `ping` | ✅ answered `{status: pong}` | 2706.1.17 | Health check (instant, no Fusion API) |
| `health` | ✅ answered `app_version` `2706.1.17`<br>❌ (historical, pre-#328 before the busy watchdog) main thread wedged — no answer in the 3 s bound — `Lost connection to Fusion: timed out` — while the main thread ran a 12 s `execute_code` and `ping` answered in 0.00 s (#161) | 2706.1.17 | Health check: `app_version`, `active_document`, `queue_depth`, `busy`, `main_thread_answered`, plus `current_command` and `elapsed_s` when busy; idle replies prove the main thread answered, a busy reply comes from the bridge watchdog while a command is executing (it says a command is running, not that it progresses), and it times out when the main thread is wedged with no command executing, where `ping` still answers |
| `get_scene_info` | ✅ reported a 62-entry timeline's 5 bodies, each with the component that holds it (#205)<br>✅ reported each body's `occurrence` beside its `component` (#212 — on 2707.1.23) | 2707.1.23 | Design name, bodies (the root's own and every occurrence's, with `component` and `occurrence`), sketches and features (each the root's own count), camera |
| `get_object_info` | ✅ answered a body's face/edge/vertex counts, volume and bbox, naming its `component` (#205)<br>✅ refused a bare `Body1` two components share as `BODY_AMBIGUOUS`, naming `Base/Body1` and `Sopra/Body1` (#212)<br>✅ answered `Base/Body1` (volume 8.0) and `Sopra/Body1` (volume 1.0), each naming its component (#212) | 2707.1.23 | Detailed info about a named body or sketch; `name` takes `Component/Body`, and a bare name two components share is refused rather than answered for the first match |
| `list_edges` | ✅ answered a box's twelve edges with index and midpoint<br>✅ resolved `body_name="Sopra"` to the component's single body and reported `component: Sopra` with its 12 edges (#212) | 2707.1.23 | A body's edges: index, endpoints, midpoint, length, curve type, and the `component`/`occurrence` the name resolved to; `body_name` takes `Component/Body` |
| `list_faces` | ✅ answered a box's six faces with index<br>✅ resolved `body_name="Sopra"` (6 faces) and `"Base/Body1"` (6 faces), reporting `component` in each (#212) | 2707.1.23 | A body's faces: index, surface type, planarity, area, centroid, normal when planar, and the `component`/`occurrence` the name resolved to; `body_name` takes `Component/Body` |
| `get_bounding_box` | ✅ answered a box's min/max/size/center<br>✅ refused a bare `Body1` two components share as `BODY_AMBIGUOUS` instead of `found: false`, and still answered `Sopra` as `type: component` (#212) | 2707.1.23 | Axis-aligned bbox (min/max/size/center) for body or component; a body name takes `Component/Body`, and a component answers with the union of its bodies |
| `list_components` | ✅ answered `Component1` with `count`<br>✅ reported each occurrence's own `occurrence` name beside the component's, the qualifier a twice-placed component needs (#212 — reported on 2707.1.23) | 2707.1.23 | List all components in the design; every occurrence row carries its `occurrence` name, the root row carries `null` |

<details><summary>Record</summary>

**`ping`** — 2026-11-26, `2706.1.17`, #158: answered `{status: pong}` — from the 0.23.x
socket fast path, never from the handler (historical; that transport was removed in
0.24.0)

**`health`** — 2026-11-28, `2706.1.17`, #164: answered `app_version` `2706.1.17`,
`active_document` and `queue_depth: 0` from the main thread after the add-in was
restarted, and failed at the 3 s `--timeout` while the thread was blocked (#161); the
hand-off and the depth it reads are pinned by `tests/test_addon_bridge.py`,
`tests/test_addon_importable.py` and `tests/test_addon_scene_reads.py`

**`get_scene_info`** — 2026-11-26, `2706.1.17`, #158: reported a one-body parametric
design's bodies, counts and camera. 2026-11-29, `2706.1.17`, #205: reported all five
bodies of a 62-entry timeline, each row naming the component that holds it, with
`bodies_count: 5` derived from the rows listed — all five live in occurrences, which a
root-only walk counts as 0. `sketches_count` and `features_count` are the *root's*
counts: the entries live in occurrences, so read 0 as "the root holds none", not "none".
2026-12-06, `2707.1.23`, #212: each body row carries the `occurrence` it sits in beside
its `component` — `Body1 (component: Base, occurrence: Base:1)` — the label the
`BODY_AMBIGUOUS` refusal sends a caller here to read.

**`get_object_info`** — 2026-11-26, `2706.1.17`, #158: answered a body's counts, volume
and box. 2026-11-29, `2706.1.17`, #205: the same call on a body inside a component
answers with `component` naming it, walking the root first and then every occurrence —
the order `list_edges`/`list_faces` already used. A name is not an identity: that
design's five bodies are all called `Body1`, and the reply's `component` key is how a
caller could tell which one it got. 2026-12-06, `2707.1.23`, #212: which one it got was
the first the walk reached, silently — so the bare name is now refused
(`BODY_AMBIGUOUS`, "held by 2 bodies: Base/Body1, Sopra/Body1") and
`Base/Body1` answers volume 8.0 with `component: Base` while `Sopra/Body1` answers
volume 1.0 with `component: Sopra`.

**`list_edges`** — 2026-11-26, `2706.1.17`, #158: answered a box's twelve edges with
index and midpoint. 2026-12-06, `2707.1.23`, #212: `body_name="Sopra"`, a component
holding one body, resolved to that body and reported `component: Sopra` with 12 edges.

**`list_faces`** — 2026-11-26, `2706.1.17`, #158: answered a box's six faces with index,
surface_type and normal (#147). 2026-12-06, `2707.1.23`, #212: `body_name="Sopra"` — the
call the issue measured as `BODY_NOT_FOUND` — answered six faces with
`component: Sopra`, and `"Base/Body1"` answered six with `component: Base`.

**`get_bounding_box`** — 2026-11-26, `2706.1.17`, #158: answered a box's
min/max/size/center. 2026-12-06, `2707.1.23`, #212: `Body1`, held by `Base` and
`Sopra`, refused as `BODY_AMBIGUOUS` naming both — where the component fallback used to
swallow the lookup and answer `found: false` — and `Sopra` still answered
`type: component`, min `[0,0,0]`, max `[1,1,1]`.

**`list_components`** — 2026-11-26, `2706.1.17`, #158: answered `Component1` with
`count`. 2026-12-06, `2707.1.23`, #212: reported each occurrence's own name beside its
component's — `Base (occurrence: Base:1)`, `Sopra (occurrence: Sopra:1)` — which is the
qualifier a component placed twice needs, and the one the `BODY_AMBIGUOUS` hint points at.
A nested occurrence's `occurrence` is Fusion's `fullPathName` (`Sopra:1+Child:1`, measured
on `2707.1.23`: `Occurrence.name` is only the leaf, `Child:1`, and two parents may share
it), and the leaf is accepted as a qualifier while no other occurrence shares it.

</details>

## Document

| Tool | Use cases | AutodeskFusion version | Description |
| ---- | ---- | ---- | ---- |
| `new_document` | ✅ created an active parametric design document | 2706.1.17 | Create a design document and make it active — the way in from a cold start; a document made in Fusion's UI is not the same thing and rejects `addNewComponent` |
| `save_document` | ✅ refused an untitled document with no name (nothing written)<br>✅ branched a saved document to a named copy in its own folder; active document became the copy (2707.1.38) (#314)<br>❌ `name` + `as_name` together, a blank `as_name` or a non-string `name` — refused `INVALID_INPUT` (2707.1.38) (#314) | 2707.1.38 | Save the active document in place, an untitled one by `name` into Fusion's active data folder, or as a named copy with `as_name` (a saved document's copy goes into its own folder, an untitled one's into the active folder; the active document becomes the copy and the original is untouched — no local-file save exists in this API); answers `saved`, `name`, `folder`, `saved_as` and `is_modified`; a non-blank `name` passed for an already-saved document without `as_name` is ignored and echoed as `name_ignored` |
| `get_design_type` | ✅ answered `parametric` with `design_type_id` | 2706.1.17 | Check if the design is parametric or direct |
| `set_design_type` | ✅ switched parametric -> direct -> parametric | 2706.1.17 | Switch design type (parametric/direct recovery) |

<details><summary>Record</summary>

**`new_document`** — 2026-11-26, `2706.1.17`, #158: created an active parametric design
document

**`save_document`** — 2026-11-27, `2706.1.17`, #162: refused an untitled document with
no name (nothing written), saved it by name into the active data folder (`saved_as:
true`, `is_modified: false`), then — after `create_box` modified it, `isSaved:
True`/`isModified: True` — saved in place (`saved_as: false`, `is_modified: false`, read
back as `True False`); `checkpoint=True` reported `saved_before: true` on `execute_code`
and `cam_create_operation`; saving an *unmodified* document twice answered `saved: true`
both times with no version added. 2026-12-29, `2707.1.38`, #314: `as_name` on untitled
`Issue211 Probe Untitled r6` saved it into the active folder `Admin Project` (`name:
"Issue211 Probe Source r6"`, `saved_as: true`, `is_modified: false`); after a second
`create_box` modified it, `as_name: "Issue211 Probe Copy r6"` branched the saved
document into its own folder `Admin Project` (`saved_as: true`, `is_modified: false`, no
`name_ignored`), and `health` reported `active_document: "Issue211 Probe Copy r6"`; the
copy held both bodies (`bodies_count: 2`) and a read-only `execute_code` reported the
copy `is_saved: true`, `is_modified: false`, `parent_folder` and `active_folder` both
`Admin Project`, with both `Issue211 Probe Source r6` and `Issue211 Probe Copy r6` in
the folder; `save_document(name="   ")` saved the copy in place (`saved_as: false`, no
`name_ignored`), a non-blank `name` alone answered `name_ignored`, and a non-string
`name`, `name` + `as_name` together and a blank `as_name` each refused `INVALID_INPUT`
(nothing written); on a degraded Fusion (before the restart) whose `dataFile` raised
`3 : Failed to get temporary file` after `saveAs` returned true, the reply carried
`saved: true` with `folder: null` rather than `FUSION_REFUSED`

**`get_design_type`** — 2026-11-26, `2706.1.17`, #158: answered `parametric` with
`design_type_id`

**`set_design_type`** — 2026-11-28, `2706.1.17`, #164: switched parametric -> direct ->
parametric: `changed: true` both ways

</details>

## Sketching

| Tool | Use cases | AutodeskFusion version | Description |
| ---- | ---- | ---- | ---- |
| `create_sketch` | ✅ created `Sketch1` on xy with a z offset | 2706.1.17 | New sketch on xy/yz/xz plane, optional offset |
| `draw_rectangle` | ✅ reported `model_origin` for a 10x10 rectangle | 2706.1.17 | Rectangle in most recent sketch, or in `sketch_name` |
| `draw_circle` | ✅ drew a R1.5 cm circle at (5,3) and reported `model_center` | 2706.1.17 | Circle in most recent sketch, or in `sketch_name` |
| `draw_line` | ✅ drew (-5,8)->(5,8.4) and reported `model_start`/`model_end` | 2706.1.17 | Line in most recent sketch, or in `sketch_name` |
| `draw_arc` | ✅ drew a 90 deg arc of radius 2 centred (15,3) | 2706.1.17 | Arc (center + start + sweep angle) |
| `draw_spline` | ✅ a four-point `fit_points` spline through (20,0)..(26,2) | 2706.1.17 | Fit-point or control-point spline |
| `create_polygon` | ✅ added a 6-sided R2 cm polygon at (-8,3) | 2706.1.17 | Regular polygon (3–64 sides) |
| `draw_circles` | ✅ three R0.5 circles at 2 cm spacing in one deferred solve | 2706.1.17 | Several equally spaced circles in one solve — far faster than one call per circle |
| `add_constraint` | ✅ applied `horizontal` to a sloped `SketchLine` by index<br>✅ made sketch point 5 coincident with curve 0 — point 5 moved from `(20,3)` to `(20,0)` and line 4 moved to `(20,0)->(30,0)`, on line 0's extension (its segment spans `(0,0)->(10,0)`) (2707.1.38) (#292)<br>❌ `coincident` `entity_one` `-1` (or `99`) — refused as `INVALID_INPUT`, "entity_one -1 is outside sketch 'Sketch1': it has 7 point(s), indexed 0..6", hinting that coincident takes a POINT for `entity_one` and a CURVE for `entity_two` (2707.1.38) (#292)<br>❌ `coincident` with no `entity_one` — refused as `INVALID_INPUT`, "a coincident constraint needs entity_one (a point index) - sketch 'Sketch1' has 7 point(s)" (2707.1.38) (#292) | 2707.1.38 | Geometric constraint (coincident, parallel, tangent, etc.); `entity_one` is a sketch POINT for `midpoint` and `coincident` |
| `auto_constrain` | ❌ every case — only a refusal is exercised: `NOT_ENTITLED`, `3 : AutoConstrain is not available since user is restricted` (2026-11-28, `2706.1.17`) — the account, not the call | — | **(2026+)** Auto-constrain a sketch via the AutoConstrain API — 3 result options (thorough / fast / tolerance-adjusting) |
| `add_dimension` | ✅ applied a `distance` of 10 between two rectangle edges | 2706.1.17 | Driving dimension (distance, angle, radial, diameter) |
| `offset_curve` | ✅ offset a spline by 1 cm | 2706.1.17 | Offset connected sketch curves |
| `trim_curve` | ✅ trimmed a 20 cm line at its crossing, keeping (0,0)-(10,0) | 2706.1.17 | Trim at intersections |
| `extend_curve` | ✅ extended a line past its end | 2706.1.17 | Extend to nearest intersection |
| `project_geometry` | ✅ projected a body's 30 edges into a new sketch | 2706.1.17 | Project edges/bodies onto sketch plane |

<details><summary>Record</summary>

**`create_sketch`** — 2026-11-26, `2706.1.17`, #158: created `Sketch1` on xy with a z
offset

**`draw_rectangle`** — 2026-11-26, `2706.1.17`, #158: reported `model_origin` for a
10x10 rectangle

**`draw_circle`** — 2026-11-28, `2706.1.17`, #164: drew a R1.5 cm circle at (5,3) and
reported `model_center`

**`draw_line`** — 2026-11-28, `2706.1.17`, #164: drew (-5,8)->(5,8.4) and reported
`model_start`/`model_end` in model space

**`draw_arc`** — 2026-11-28, `2706.1.17`, #164: drew a 90 deg arc of radius 2 centred
(15,3), reporting `model_center`

**`draw_spline`** — 2026-11-28, `2706.1.17`, #164: a four-point `fit_points` spline
through (20,0)..(26,2), with `model_points` reported

**`create_polygon`** — 2026-11-28, `2706.1.17`, #164: added a 6-sided R2 cm polygon at
(-8,3), as six `SketchLine`s

**`draw_circles`** — 2026-11-28, `2706.1.17`, #164: three R0.5 circles at 2 cm spacing
in one deferred solve: `added: 3`, `total_curves: 17`

**`add_constraint`** — 2026-11-28, `2706.1.17`, #164: applied `horizontal` to a sloped
`SketchLine` by index

**`add_constraint`** — 2026-12-28, `2707.1.38`, #292: made sketch point 5 coincident
with curve 0 on a 10x5 rectangle plus a separate line — point 5 moved from
`(20,3)` to `(20,0)` and line 4 moved from `(20,3)->(30,3)` to `(20,0)->(30,0)`,
landing on line 0's extension (its segment spans `(0,0)->(10,0)`); `constraint_count`
0 -> 1, reply `{"sketch": "Sketch1", "constraint_type": "coincident"}` with no
`deltas`. `entity_one` `-1` and `99` refused as `INVALID_INPUT` naming the 7 points;
a coincident call with no `entity_one` was refused naming the 7 points and one with
no `entity_two` naming the 5 curves

**`auto_constrain`** — no passing case: only a refusal is exercised: `NOT_ENTITLED`, `3
: AutoConstrain is not available since user is restricted` (2026-11-28, `2706.1.17`) —
the account, not the call

**`add_dimension`** — 2026-11-28, `2706.1.17`, #164: applied a `distance` of 10 between
two rectangle edges and a `radial` of 2 to a circle, both by index

**`offset_curve`** — 2026-11-28, `2706.1.17`, #164: offset a spline by 1 cm

**`trim_curve`** — 2026-11-28, `2706.1.17`, #164: trimmed a 20 cm line at its crossing,
keeping (0,0)-(10,0)

**`extend_curve`** — 2026-11-28, `2706.1.17`, #164: extended a line past its end

**`project_geometry`** — 2026-11-28, `2706.1.17`, #164: projected a body's 30 edges into
a new sketch: `projected_curves: 30`, linked

</details>

The `draw_*` tools and `create_polygon` take an optional `sketch_name`; without it
the geometry goes into the most recent sketch. Naming it lets you add to an older
sketch without relying on creation order.

The same applies to the profile side of the features: `extrude`, `revolve` and `sweep` take
`sketch_name` for the sketch that holds the profile, so a part whose profiles live in two
sketches need not be built in creation order. `sweep` also names its path sketch, separately.

### Choosing which body a cut touches

An `extrude`, `revolve`, `sweep` or `loft` with `operation` of `cut`, `join` or `intersect`
applies to **every body the profile reaches** unless `target_body` names one. A loft across
the seam between two touching blocks cuts both; on a part with several bodies that is rarely
what was meant. `target_body` sets Fusion's own `participantBodies`, so nothing is copied
or recreated. Left out, the choice stays Fusion's, which is the behaviour without the
parameter. With `join` that is more than a shape change: measured on 2706, a `join` whose
new material crossed the seam merged the *second* body into the target — two bodies became
one — while naming `target_body` left the other body intact.
Naming a body the profile never reaches is not an error: Fusion builds the feature and
changes nothing, so the call reports `ok: true` with `mass_g_delta: 0`. Read the delta,
not the status, when a cut looks like it did nothing. A profile that reaches **no** body
at all is refused instead — `INVALID_INPUT`, where Fusion's own message is
`NO_TARGET_SWEEP_BODY` — because Fusion then has no target to infer.

## Features

| Tool | Use cases | AutodeskFusion version | Description |
| ---- | ---- | ---- | ---- |
| `extrude` | ✅ cut a 15.7 g void from a box<br>✅ extruded a 3x3 rectangle 1 cm three ways — `positive`, `negative` and `symmetric` — each on the side it named (2707.1.23) (#232)<br>✅ cut 0.5 cm deep on the negative side from a 24 cm³ box (2707.1.23) (#232)<br>❌ `direction` `"both"` or `"Negative"` — refused as `INVALID_INPUT`: the value cannot be read, and defaulting it would build on the positive side and answer `ok: true` (2707.1.23) (#232) | 2707.1.23 | Extrude a sketch profile; `direction` (`positive`/`negative`/`symmetric`) picks the side, and `target_body` limits a cut/join/intersect |
| `revolve` | ✅ revolved a 2x4 cm rectangle 360 deg<br>✅ revolved a 2x2 cm rectangle on a z=25 sketch 90 deg about y — `axis_model_start` (0,0,25), `axis_model_end` (0,10,25), `body_count` 24 -> 25 (2707.1.23) (#281)<br>❌ axis out of the sketch plane — refused as `AXIS_OUT_OF_PLANE`: the axis left the profile's sketch plane, so Fusion never saw the call (2706.1.17)<br>❌ `axis_direction_x/y/z` all 0 — refused as `INVALID_INPUT`, "Invalid input: revolve axis direction is zero-length — pass axis_direction_x/y/z" (2707.1.23) (#281)<br>❌ `axis_direction_x/y/z` length overflows (two components near DBL_MAX) — refused as `INVALID_INPUT`, "Invalid input: axis_direction_x/y/z length overflows — scale the direction down", hint "Scale axis_direction_x/y/z down: only the direction matters, not the magnitude." (2707.1.23) (#281) | 2707.1.23 | Revolve about a model-space axis (must be coplanar with the profile); `target_body` limits a cut/join/intersect |
| `sweep` | ✅ swept a circle on xz along a line on xy | 2706.1.17 | Sweep a profile along a path; `target_body` limits a cut/join/intersect |
| `loft` | ✅ lofted a square at z=0 to a circle at z=10 | 2706.1.17 | Loft between two or more profiles; `target_body` limits a cut/join/intersect |
| `fillet` | ✅ filleted the four top edges at r=0.3<br>❌ radius above half an edge — `3 : Fillet1 / Compute Failed // ASM_BL_SETBACK_TOO_LARGE -   The fillet/chamfer could not be created where edges meet at a corner.` — `radius=50` on a 10 cm box, 2706.1.17 (#191) | 2706.1.17 | Round edges: all/top/bottom/vertical, or `edge_indices` / `edge_points` |
| `chamfer` | ✅ chamfered edge 0 at 0.4 | 2706.1.17 | Chamfer edges: same three selectors as `fillet` |
| `shell` | ✅ removed the top face at a 0.25 cm wall<br>✅ removed face 0 by `face_indices` (2707.1.23) (#268)<br>❌ `face_indices` [99] — `INVALID_INPUT` naming the body's 0..10 range and `list_faces` (2707.1.23) (#268)<br>❌ `face_selection` beside `face_indices` — `INVALID_INPUT`, pass one selector (2707.1.23) (#268)<br>❌ `thickness` `10**400` — refused as `INVALID_INPUT`, "thickness is outside the range Fusion can store", rather than an `OverflowError` whose message matches no rule and so classifies `UNKNOWN` (2707.1.23) (#286) | 2707.1.23 | Hollow out a body; `face_selection` (top/bottom) is the face left **open**, or `face_indices` names them from `list_faces` (pass one selector, not both) |
| `mirror` | ✅ mirrored a body across yz | 2706.1.17 | Mirror a body across a plane |
| `create_hole` | ✅ cut a 1 cm hole 3 cm deep into a box's top face | 2706.1.17 | Hole feature on a body face |
| `rectangular_pattern` | ✅ copied a body 2x1 at 8 cm X spacing | 2706.1.17 | Pattern in rows and columns |
| `circular_pattern` | ✅ three copies about z | 2706.1.17 | Pattern around an axis |
| `create_thread` | ✅ cut an M10x1.5 6g thread on a Ø10 mm cylinder's lateral face | 2706.1.17 | Add threads (cosmetic or modeled). **Refuses** a designation that does not match the face - Fusion would resize the body to it (an `M6x1` thread on a 20 mm shaft leaves a 5.88 mm one) - and names the thread that fits; `allow_resize=true` accepts the resize. `thread_class` defaults to 6H internal / 6g external (ISO 965) |
| `draft_faces` | ✅ drafted a body's vertical faces by 2 deg<br>✅ drafted face 2 by `face_indices`, `face_count: 1` (2707.1.23) (#268)<br>❌ `face_indices` [99] — `INVALID_INPUT` naming the body's 0..10 range and `list_faces` (2707.1.23) (#268) | 2707.1.23 | Draft/taper faces for mold release; `face_selection` or `face_indices` from `list_faces` (pass one selector, not both) |
| `split_body` | ✅ split a body across xz | 2706.1.17 | Split a body using a plane |
| `split_face` | ✅ split face 0 with the yz plane<br>✅ split face 0 by `face_indices` (2707.1.23) (#268)<br>❌ `face_indices` [99] — `INVALID_INPUT` naming the body's 0..10 range and `list_faces` (2707.1.23) (#268)<br>❌ `face_indices` [] — `INVALID_INPUT`, "face_indices was empty — name at least one face, or omit it to use the default selection" (2707.1.23) (#268) | 2707.1.23 | Split faces of a body; `face_indices` from `list_faces` names them (default: all faces) |
| `offset_faces` | ✅ pushed a 4x3x2 box's top face 0.2 cm out — `mass_g_delta` 18.84, `body_count_delta` 0 (2707.1.23) (#233)<br>✅ pushed the same face 0.2 cm in — `mass_g_delta` −18.84, volume 21.6 (2707.1.23) (#233)<br>✅ offset every face of that box 0.2 cm out — volume 24.0 → 35.904 (2707.1.23) (#233)<br>✅ a cylinder r=2 h=4 with every face 0.3 cm out — volume 50.265 → 76.448, radially (2707.1.23) (#233)<br>✅ pushed face 0 by `face_indices` — `mass_g_delta` 125.6 (2707.1.23) (#268)<br>❌ `distance` 0 — refused as `INVALID_INPUT` by the shared rule, nothing was built (2707.1.23) (#241)<br>❌ `distance` `10**400` — refused as `INVALID_INPUT`, "Offset distance is outside the range Fusion can store", rather than an `OverflowError`, whose message matches no rule and so classifies `UNKNOWN` (2707.1.23) (#241)<br>❌ `face_indices` [99] — `INVALID_INPUT` naming the body's 0..10 range and `list_faces` (2707.1.23) (#268) | 2707.1.23 | Push/pull faces by a distance; the named body is edited, not copied; `face_selection` or `face_indices` from `list_faces` (pass one selector, not both) |
| `scale_body` | ✅ `Scale1` about (1,2,3) at 1.5x | 2706.1.17 | Scale uniformly or non-uniformly about `anchor_*`. The anchor is a *reference*: it becomes a sketch point in a hidden reference sketch (named in the reply), because Fusion refuses a bare coordinate with `3 : invalid ref point` |
| `suppress_feature` | ✅ suppressed `Hole1` | 2706.1.17 | Suppress a timeline feature |
| `unsuppress_feature` | ✅ restored `Hole1` | 2706.1.17 | Re-enable a suppressed feature |

<details><summary>Record</summary>

**`extrude`** — 2026-11-26, `2706.1.17`, #158: cut a 15.7 g void from a box; a cut whose
profile reached nothing was refused by Fusion (`3 : No target body found to cut or
intersect!`)

**`extrude` direction** — 2026-12-07, `2707.1.23`, #232: a 3x3 rectangle extruded 1 cm
three ways answered `positive` `z` 0.0 → 1.0, `negative` `z` −1.0 → 0.0 and `symmetric`
`z` −0.5 → 0.5, each volume 9.0 and `mass_g_delta` 70.65 — `negative` was `z` −1.0 → 1.0
at volume 18.0 before, because the extent call was retired and its boolean is
`isSymmetric`. `both` and `Negative` were refused `INVALID_INPUT` with no `deltas`, and
a 1x1 cut 0.5 cm deep on the negative side removed 3.925 g from a 24 cm³ box.

**`revolve`** — 2026-11-28, `2706.1.17`, #164: revolved a 2x4 cm rectangle 360 deg about
the vertical model axis at x=10: `body_count` 1 -> 2, `axis_model_start` (10,0,0),
`axis_model_end` (10,10,0)

**`revolve` on a z=25 sketch** — 2026-12-27, `2707.1.23`, #281: on `Sketch20` (a 2x2 cm
rectangle at `origin_x=1` on a plane offset to z=25), `revolve(angle=90,
axis_origin_z=25.0, axis_direction_x=0, axis_direction_y=1)` answered `Revolve3`,
`axis_model_start` [0.0, 0.0, 25.0], `axis_model_end` [0.0, 10.0, 25.0], `deltas`
body_count 24 -> 25, mass_g 1779.52 -> 1878.16

**`revolve` zero-length axis** — 2026-12-27, `2707.1.23`, #281:
`revolve(angle=90, axis_direction_x=0, axis_direction_y=0, axis_direction_z=0)`
answered `INVALID_INPUT`, "Invalid input: revolve axis direction is zero-length — pass
axis_direction_x/y/z", hints "Fusion rejected one of the parameters." and "Check units
(all Fusion API values are in cm), enum values, and that referenced entities still exist."

**`revolve` overflowing axis length** — 2026-12-27, `2707.1.23`, #281:
`revolve(angle=90, axis_direction_x=1.5e308, axis_direction_y=1.5e308)` answered
`INVALID_INPUT`, "Invalid input: axis_direction_x/y/z length overflows — scale the
direction down", hint "Scale axis_direction_x/y/z down: only the direction matters, not
the magnitude."

**`sweep`** — 2026-11-28, `2706.1.17`, #164: swept a circle on xz along a line on xy:
`body_count` 2 -> 3, `Sweep1`

**`loft`** — 2026-11-28, `2706.1.17`, #164: lofted a square at z=0 to a circle at z=10:
`body_count` 3 -> 4, `Loft1`

**`fillet`** — 2026-11-28, `2706.1.17`, #164: filleted the four top edges at r=0.3: mass
625.49 -> 623.14 g

**`chamfer`** — 2026-11-28, `2706.1.17`, #164: chamfered edge 0 at 0.4: mass 628.0 ->
625.49 g

**`shell`** — 2026-11-28, `2706.1.17`, #164: removed the top face at a 0.25 cm wall:
mass 623.14 -> 168.67 g, `faces_removed: 1`

**`shell` face indices** — 2026-12-27, `2707.1.23`, #268: on the 10×8×2 cm box
`Body1` (after the `offset_faces` and `draft_faces` probes), `shell(thickness=0.25,
face_indices=[0])` answered `Shell1`,
`faces_removed: 1`, `mass_g_delta` −1089.49; `face_indices=[99]` answered
`INVALID_INPUT`, "Face index 99 is out of range — body 'Body1' has 11 face(s), so the
valid indices run 0..10; call list_faces for its faces"; `face_selection="top"` beside
`face_indices=[0]` answered "face_selection 'top' cannot be combined with face_indices
— pass one selector, not two".

**`shell` thickness** — 2026-12-27, `2707.1.23`, #286:
`shell(body_name="Body1", thickness=10**400)` answered `INVALID_INPUT`, "thickness is
outside the range Fusion can store", with no `deltas` — nothing was written.
`-10**400` answered the same sentence. Before the rule the value reached
`ValueInput.createByReal` as an `OverflowError` that matched no hints rule (`UNKNOWN`),
while mock answered `ok: true`.

**`mirror`** — 2026-11-28, `2706.1.17`, #164: mirrored a body across yz: `body_count` 5
-> 6

**`create_hole`** — 2026-11-28, `2706.1.17`, #164: cut a 1 cm hole 3 cm deep into a
box's top face: `actual_diameter: 1.0`

**`rectangular_pattern`** — 2026-11-28, `2706.1.17`, #164: copied a body 2x1 at 8 cm X
spacing: `body_count` 2 -> 3, `R-Pattern1`

**`circular_pattern`** — 2026-11-28, `2706.1.17`, #164: three copies about z:
`body_count` 3 -> 5, `C-Pattern1`

**`create_thread`** — 2026-11-28, `2706.1.17`, #164: cut an M10x1.5 6g thread on a Ø10
mm cylinder's lateral face (`is_modeled=true` in the request): `face_diameter_cm` 1.0,
`thread_diameter_cm` 0.9997

**`draft_faces`** — 2026-11-28, `2706.1.17`, #164: drafted a body's vertical faces by 2
deg, `face_count` reported

**`draft_faces` face indices** — 2026-12-27, `2707.1.23`, #268: on `Body1` (after the
`offset_faces` probe), `draft_faces(angle=2, face_indices=[2])` answered `Draft1`,
`face_count: 1`, `mass_g_delta` −0.603; `face_indices=[99]` answered the same
`INVALID_INPUT` range refusal.

**`split_body`** — 2026-11-28, `2706.1.17`, #164: split a body across xz: `body_count` 7
-> 8, `Split1`

**`split_face`** — 2026-11-28, `2706.1.17`, #164: split face 0 with the yz plane:
`SplitFace1`

**`split_face` face indices** — 2026-12-27, `2707.1.23`, #268: on `Body2`,
`split_face(face_indices=[0], splitting_plane="yz")` answered `SplitFace1`, `ok: true`,
and `face_indices=[]` answered `INVALID_INPUT`, "face_indices was empty — name at least
one face, or omit it to use the default selection"; `face_indices=[99]` on the 11-face
`Body1` (after the shell probe) answered the same `INVALID_INPUT` range refusal (0..10).

**`offset_faces` body edit** — 2026-12-07, `2707.1.23`, #233: pushed a 4x3x2 box's top
face 0.2 cm out — `body_count_delta` 0, `mass_g_delta` 18.84, `z` max 1.001 → 1.201,
volume 26.4 — and 0.2 cm in (`mass_g_delta` −18.84, volume 21.6); `face_selection all`
took the same box to 4.4 x 3.4 x 2.4 at +93.4464 g; a cylinder r=2 h=4 with every face
0.3 cm out grew 50.265 → 76.448 cm³ (`pi x 2.3^2 x 4.6`), and `distance` 0 was refused
`3 : Invalid distance input` (before the distance rule; see the next record). Before
this, the call counted a new zero-volume sheet body (#158's record, at `distance` 0),
which was the defect.

**`offset_faces` surface offset** — 2026-11-26, `2706.1.17`, #158: ran with distance 0
and its `deltas` counted the surface body it created

**`offset_faces` distance refusal** — 2026-12-09, `2707.1.23`, #241: `distance` 0 on
a 4x3x2 box's top face answers `INVALID_INPUT`, "Offset distance must be
non-zero: a distance of 0 moves no face", where the add-in used to pass it to
Fusion and report the untyped `3 : Invalid distance input`. The same call against
a body that does not exist answers that sentence rather than `BODY_NOT_FOUND`, so
the judgement runs before the lookup, and `10**400` answers "Offset distance is
outside the range Fusion can store" instead of an `OverflowError`, whose message
matches no rule (`classify` reads it `UNKNOWN`). `+0.2` still builds (`OffsetFaces3`,
`body_count_delta` 0, `mass_g_delta` 18.84) and `-0.2` returns the box to 188.4 g
(`mass_g_delta` −18.84), so among the distances Fusion can store only 0 is refused.

**`offset_faces` face indices** — 2026-12-27, `2707.1.23`, #268: on `Body1`,
`offset_faces(distance=0.2, face_indices=[0])` answered `OffsetFaces1`,
`mass_g_delta` 125.6, the top face's z max 1.001 → 1.201; `face_indices=[99]` after
the shell probe (11-face `Body1`) answered the same `INVALID_INPUT` range refusal
(0..10).

**`scale_body`** — 2026-11-28, `2706.1.17`, #164: `Scale1` about (1,2,3) at 1.5x: mass
502.4 -> 1695.6 g with `reference_sketch` named; the anchor is a sketch point, because a
raw point answers `3 : invalid ref point`

**`suppress_feature`** — 2026-11-28, `2706.1.17`, #164: suppressed `Hole1`: `body_count`
7 -> 6

**`unsuppress_feature`** — 2026-11-28, `2706.1.17`, #164: restored `Hole1`: `body_count`
6 -> 7

</details>

### Choosing edges

`fillet` and `chamfer` accept exactly one selector:

- `edge_selection` — the coarse filter (`all`, `top`, `bottom`, `vertical`). `top`
  and `bottom` take the edges lying in the highest / lowest plane that holds *any*
  edge, and the plane is measured from the edges, not from the body's bounding
  box: on a body whose top is a curved surface (a dome joined onto a plate) the
  extreme carries no edge, and the plate's own edges are what come back. An edge
  counts only when its whole extent lies in that plane — one that merely reaches
  the top does not — and `vertical` means an edge with no extent in x or y,
  which a closed circular edge is not merely because its two vertices are the
  same point.
- `edge_indices` — exact edges, numbered as `list_edges` reports them. Indices are positional
  and move when the body changes, so re-list before relying on them.
- `edge_points` + `edge_tolerance` (cm, default 0.1) — each point snaps to its nearest edge;
  a point too far away, or one equally close to two edges, is refused with the measurement.

Every selector skips **degenerate** edges — the ones Fusion flags with
`isDegenerate`, which have no geometry at all (a cone's apex produces them) and
which no fillet can round. `list_edges` still reports them, so a `count` can exceed
what a selection returns.

## Body Operations

| Tool | Use cases | AutodeskFusion version | Description |
| ---- | ---- | ---- | ---- |
| `move_body` | ✅ moved a body and the root bbox followed, measured (#157)<br>✅ resolved `body_name="Base"` to `body: Body1` and answered `feature_name: Move1`, `translation: [0.1, 0, 0]`, bbox max x 2.001 → 2.101 (#298 — on 2707.1.23) | 2707.1.23 | Translate a body by (x, y, z) |
| `rename_body` | ✅ renamed a body, reporting `old_name` and `new_name` (#157) | 2706.1.17 | Rename a body (searches root and all components) |
| `boolean_operation` | ✅ joined `ParaBox` into `Body1` | 2706.1.17 | Join/cut/intersect two bodies; `keep_tool` keeps the tool |
| `delete_all` | ✅ swept a sketch-only design and reported what it removed | 2706.1.17 | Clear the design |
| `undo` | ✅ stepped a parametric timeline back, `verified: true` (#157) | 2706.1.17 | Step back one timeline feature (verified; see note) |

<details><summary>Record</summary>

**`move_body`** — 2026-11-26, `2706.1.17`, #158: moved a body and the root bbox
followed, measured (#157). 2026-12-06, `2707.1.23`, #298:
`move_body(body_name="Base", x=0.1)` answered `feature_name: Move1`, `body: Body1`,
`translation: [0.1, 0, 0]`, and `deltas` `bbox_after` max x 2.101 (was 2.001) — the body
`Base` holds really moved

**`rename_body`** — 2026-11-26, `2706.1.17`, #158: renamed a body, reporting `old_name`
and `new_name` (#157)

**`boolean_operation`** — 2026-11-28, `2706.1.17`, #164: joined `ParaBox` into `Body1`:
`body_count` 4 -> 3, `Combine1`

**`delete_all`** — 2026-11-26, `2706.1.17`, #158: swept a sketch-only design and
reported what it removed (#157)

**`undo`** — 2026-11-26, `2706.1.17`, #158: stepped a parametric timeline back,
`verified: true` (#157)

</details>

## Timeline

| Tool | Use cases | AutodeskFusion version | Description |
| ---- | ---- | ---- | ---- |
| `get_timeline` | ✅ read a 62-entry timeline at marker 62, and `limit=3` answered `truncated: true` (#205) | 2706.1.17 | Read the timeline: entries, applied state, health, marker |
| `set_timeline_position` | ✅ rolled 62 → 30 → 62, each read back, with `index`, `direction` and `bodies_visible` (#205) | 2706.1.17 | Move the timeline marker to a position or a named feature, verified; `index` is the 0-based entry it now sits after |
| `delete_feature` | ✅ deleted a 5-entry timeline's last entry, `previous_marker_position` 5 → `marker_position` 4 (#205)<br>❌ a mid-history name is refused by policy — `INVALID_INPUT`, naming the entries after it — unless `allow_cascade` (#205) | 2706.1.17 | Delete one timeline feature, refusing a silent cascade unless `allow_cascade`; `index` is the deleted entry's 0-based position |

<details><summary>Record</summary>

**`get_timeline`** — 2026-11-29, `2706.1.17`, #205: read all 62 entries of a design at
marker 62 and again at marker 30, each row carrying its index, name, type, `applied` and
health, with `marker_feature` `Fillet3`; `limit=3` answered `truncated: true` with
`timeline_count: 62`. The health word maps Fusion's six `FeatureHealthStates` ordinals,
read from the binding (0 healthy, 1 warning, 2 error, 3 suppressed, 4 rolled_back,
5 unknown). Behind the marker, health is whatever Fusion reports for that entry, and
three shapes are captured: `healthy` for most entries after a marker move or `undo`;
`rolled_back` (ordinal 4) on `Extrude3` in a 4-entry scratch timeline, where an insert
pushed it behind the marker while the neighbouring sketch read `healthy`; and `unknown`
for this design's five occurrence entries, which have no `healthState` attribute at all.

**`set_timeline_position`** — 2026-11-29, `2706.1.17`, #205: rolled 62 → 30
(`bodies_visible` 5 → 1, mass 1445.2 → 954.5 g, `feature_at_cursor` `Extrude12`) and back
to 62 (`bodies_visible` 5, `Fillet3`), each `moved: true` after the marker was read back;
`bodies_visible` counts occurrence bodies, which the root does not.

**`delete_feature`** — 2026-11-29, `2706.1.17`, #205: deleted the last entry of a 7-entry
scratch timeline (`timeline_count_before` 7, `timeline_count_after` 6,
`also_deleted: []`), and later the last entry of a 5-entry one with the marker at the end
(`previous_marker_position` 5 → `marker_position` 4, `index` 4, `bodies_visible` 1 — the
delete pulls the marker back with the entry). A mid-history name was refused with
`INVALID_INPUT` naming the six entries after it, which is the policy, not a failure.

</details>

## Direct Primitives

| Tool | Use cases | AutodeskFusion version | Description |
| ---- | ---- | ---- | ---- |
| `create_box` | ✅ reported `deltas` body_count 0 -> 1 and 502.4 g | 2706.1.17 | Box (via TemporaryBRepManager, history-less), centred on `center_x`/`center_y`/`center_z`: it spans half its size either side of that point on every axis |
| `create_box_parametric` | ✅ reported `deltas` body_count 0 -> 1 and 62.8 g (#157) | 2706.1.17 | History-based box: sketch rectangle + dimensions + extrude. `length`/`width`/`height` accept numbers (cm) or string expressions referencing User Parameters (e.g. `"boxL"`, `"outer - 2*wall_t"`) |
| `create_cylinder` | ✅ `body_count` 1 -> 2 for R0.5 x 3 cm at (10,0,0) | 2706.1.17 | Cylinder |
| `create_sphere` | ✅ `body_count` 1 -> 2 for R3 at (30,0,0) | 2706.1.17 | Sphere |
| `create_torus` | ✅ `body_count` 2 -> 3 for major 4 / minor 1 at (50,0,0) | 2706.1.17 | Torus |

<details><summary>Record</summary>

**`create_box`** — 2026-11-26, `2706.1.17`, #158: reported `deltas` body_count 0 -> 1
and 502.4 g

**`create_box_parametric`** — 2026-11-26, `2706.1.17`, #158: reported `deltas`
body_count 0 -> 1 and 62.8 g (#157)

**`create_cylinder`** — 2026-11-28, `2706.1.17`, #164: `body_count` 1 -> 2 for R0.5 x 3
cm at (10,0,0)

**`create_sphere`** — 2026-11-28, `2706.1.17`, #164: `body_count` 1 -> 2 for R3 at
(30,0,0)

**`create_torus`** — 2026-11-28, `2706.1.17`, #164: `body_count` 2 -> 3 for major 4 /
minor 1 at (50,0,0)

</details>

## Surface Operations

| Tool | Use cases | AutodeskFusion version | Description |
| ---- | ---- | ---- | ---- |
| `patch_surface` | ✅ created a surface body, body_count +1 (#157) | 2706.1.17 | Create a patch surface from a sketch profile. `continuity` applies to B-Rep edge boundaries and is ignored for sketch curves, which is this tool's only accepted boundary |
| `stitch_surfaces` | ✅ stitched a patch with the surface ruled off its edge | 2706.1.17 | Stitch surface bodies into one |
| `thicken_surface` | ✅ thickened the stitched surface into a solid body (#164)<br>✅ symmetric thicken of a 3×3 patch by 0.2 cm built a 0.2 cm slab — `volume 1.800` over the sheet's `area 9.0`, box centred on the sheet; `positive` and `negative` built the same volume on one side (#219 — on 2707.1.23)<br>❌ `thickness` `10**400` — refused as `INVALID_INPUT`, "thickness is outside the range Fusion can store", rather than an `OverflowError` classified `UNKNOWN` (2707.1.23) (#286) | 2707.1.23 | Thicken a surface into a solid. `thickness` is the solid's: `symmetric` centres it on the sheet, `positive`/`negative` grow it on one side |
| `ruled_surface` | ✅ ruled 1 cm off a patch's edge | 2706.1.17 | Ruled surface from a **free** edge — a sheet body's boundary. A solid's edge is shared by two faces and Fusion refuses it (`invalid free edge`); patch or stitch to a surface body first |
| `trim_surface` | ✅ trimmed one of two sheets the tool crossed and left the other whole (#225)<br>✅ a body tool<br>✅ a component's sheet by `Component/Body` | 2707.1.23 | Trim a surface with a body or a base plane. `body_name` names the target — only its cells may be removed, and a sheet the tool also crosses is left alone; `keep_cells` lists the target's cells that survive, and the reply's `cells` is how many cells the named body was split into. Fusion offers no side to name — a trimmed patch's cells all report a zero centroid — so the indices are the caller's choice. A tool that crosses nothing, misses the named body, or splits the target into one cell is refused, as is a solid body (target or tool), a `tool_name` naming `body_name`, and keeping every cell |

<details><summary>Record</summary>

**`patch_surface`** — 2026-11-26, `2706.1.17`, #158: created a surface body, body_count
+1 (#157)

**`stitch_surfaces`** — 2026-11-28, `2706.1.17`, #164: stitched a patch with the surface
ruled off its edge: `body_count` 2 -> 1

**`thicken_surface`** — 2026-11-28, `2706.1.17`, #164: thickened the stitched surface,
asking for 0.2 cm: `body_count` 1 -> 2 (the volume was not read, so the wall it built is
unrecorded)

**`thicken_surface`** — 2026-12-06, `2707.1.23`, #219: a 3×3 patch, `thickness` 0.2 in
both directions. `symmetric` built a slab `get_scene_info` read as `volume 1.800` over the
sheet's `area 9.0` (a 3×3×0.2 one), centred on the sheet at 5; `positive` answered the
same `volume 1.800` and `mass_g Δ+14.130`, and `negative` the same again. Those are the
deltas' boxes — `z 4.899`–`5.101`, `4.999`–`5.201`, `4.999`–`5.201` — and
`get_bounding_box` answered the geometry for each: `4.900`–`5.100`, `5.000`–`5.200`,
`5.000`–`5.200`. At the schema's floor, `thickness` 0.001 in symmetric mode built
`volume 0.009` — 9.0 × 0.001 — so the quarter does not put that floor out of Fusion's
reach. Before the fix `symmetric` built 0.80 cm of slab — `volume 7.200` — four times the
argument, because Fusion's `isSymmetric` multiplies by four and the handler now hands it
a quarter.

**`thicken_surface` thickness** — 2026-12-27, `2707.1.23`, #286:
`thicken_surface(body_name="Body1", thickness=10**400)` answered `INVALID_INPUT`,
"thickness is outside the range Fusion can store", with no `deltas` — nothing was
written. `-10**400` answered the same sentence. Mock now answers the same sentence
instead of `ok: true`.

**`ruled_surface`** — 2026-11-28, `2706.1.17`, #164: ruled 1 cm off a patch's edge:
`body_count` 1 -> 2

**`trim_surface`** — 2026-11-26, `2706.1.17`, #158: trimmed a surface with a plane and
shrank the bbox (#157)

**`trim_surface`** — 2026-12-06, `2707.1.23`, #225: two 3×3 patches at z 5 and 5.5, the
`yz` plane crossing both, `body_name: "Body1"`, `keep_cells: [0]`: reply `cells: 2`,
`Body1` area 9.0 → 4.5, `Body2` 9.0 → 9.0 (untouched; the same call used to delete it and
report `cells: 1`). A crossing patch body as `tool_name` split `Body1` 9.0 → 4.5 and left
the tool sheet at 6.0. `Component1/Body1` trimmed 9.0 → 4.5 with the root's sheet
untouched. Refusals: a parallel plane `GEOMETRY_UNSUPPORTED` ("Fusion could not compute
this trim's cells: 2 : InternalValidationError : …"), a sheet the plane misses
`GEOMETRY_UNSUPPORTED` naming the bodies it did cross, a tangent plane
`GEOMETRY_UNSUPPORTED` ("one cell"), a solid target and a solid tool `INVALID_INPUT`
("takes a surface target/tool"), `keep_cells: [0, 1]` on a two-cell trim `INVALID_INPUT`
("keeps every cell"), and — from the direct wire, where the schema is not the gate —
`keep_cells: []` ("must name at least one cell"), `keep_cells: "0"` and
`keep_cells: null` ("takes a list of cell indices"), `keep_cells: [-1]` ("counts from
0"), and `tool_name` naming `body_name` ("cannot trim a body with itself") — the same
answer for one body named two ways, `Component1/Body1` with `tool_name: "Body1"`

</details>

## Sheet Metal

| Tool | Use cases | AutodeskFusion version | Description |
| ---- | ---- | ---- | ---- |
| `create_base_flange` | ✅ a base flange from a closed 10×6 cm sketch profile on a fresh design — `BaseFlange1`, `Body1`, `is_sheet_metal: true`, rule `Steel`<br>❌ a sketch with no closed profile — refused `PROFILE_NOT_CLOSED`, "Sketch 'Sketch1' has no closed profile to flange"<br>❌ `profile_index` past the sketch's count — refused `INVALID_INPUT`, "Profile index 1 is out of range for sketch 'Sketch1' (1 profile)" | 2707.1.38 | Create a sheet-metal base flange from a closed sketch profile; Fusion assigns its default sheet-metal rule, so the new body is sheet-metal and `create_flange`, `create_bend`, `flat_pattern` and `unfold` accept it |
| `create_flange` | ✅ a 2 cm, 90 deg edge flange on a sheet-metal body<br>✅ on the `create_base_flange` body `Body1` — `EdgeFlange2`, mass +40.998 g<br>❌ a plain solid body — refused `GEOMETRY_UNSUPPORTED`, "component has no sheet metal rule"; needs a sheet-metal body, made by `create_base_flange` | 2707.1.38 | Create an edge flange. `distance` is the flange length; `bend_radius_override` applies to this flange only |
| `create_bend` | ✅ a 90 deg fold along a sketch line on the bottom face<br>✅ on the `create_base_flange` body `Body1` — `Fold1`, mass +0.277 g<br>❌ a plain solid body — not tried; needs a sheet-metal body, made by `create_base_flange` | 2707.1.38 | Fold along a sketch line. `stationary_face_index` is the face that stays fixed - a wrong one bends the part the wrong way; `line_position` is where the line sits in the flat state |
| `flat_pattern` | ✅ `FlatPattern1` from the largest planar face<br>✅ after `create_flange` on the `create_base_flange` body `Body1` — `FlatPattern1`; the snapshot is unchanged (no-op warning) and `root.flatPattern.flatBody` is the sheet-metal `Body1`<br>❌ a plain solid body — not tried; needs a sheet-metal body, made by `create_base_flange` | 2707.1.38 | Create flat pattern, pinned on the body's largest planar face (its top or bottom) |
| `unfold` | ✅ `Unfold1` over every bend<br>✅ after `create_flange` on the `create_base_flange` body `Body1` — `Unfold1`, mass −0.462 g<br>❌ a plain solid body — not tried; needs a sheet-metal body, made by `create_base_flange` | 2707.1.38 | Unfold specific bends, or every one; pinned on the same largest planar face |

<details><summary>Record</summary>

**`create_base_flange`** — 2026-12-29, `2707.1.38`, #315: a closed 10×6 cm sketch
profile on a fresh design without pre-assigning a rule: `BaseFlange1`, body `Body1`
with `isSheetMetal` true, active rule `Steel`; deltas `body_count 0 → 1`,
`mass_g 0.000 → 117.750`. Refused a sketch with no closed profile as
`PROFILE_NOT_CLOSED` and `profile_index` 1 on a one-profile sketch as `INVALID_INPUT`

**`create_flange`** — 2026-11-28, `2706.1.17`, #164: a 2 cm, 90 deg edge flange on a
sheet-metal body: `EdgeFlange2`

**`create_flange`** — 2026-12-29, `2707.1.38`, #315: on the `create_base_flange` body
`Body1`, `edge_index` 0, `distance` 2: `EdgeFlange2`, `mass_g 117.750 → 158.748`
(+40.998); bbox z min -0.002 → -1.752, x/y max 10.002/6.002 → 10.002/6.502. A plain
solid still refuses `GEOMETRY_UNSUPPORTED` ("component has no sheet metal rule")

**`create_bend`** — 2026-11-28, `2706.1.17`, #164: a 90 deg fold along a sketch line on
the bottom face: `Fold1`, mass +0.46 g; faces 0 and 12 were refused
`FOLD_GENERIC_FEATURE_FAILURE`, so the stationary face has to be the one the line lies
on

**`create_bend`** — 2026-12-29, `2707.1.38`, #315: on the `create_base_flange` body
`Body1`, bottom face 5 (area 60, normal `[0, 0, -1]`) and a line at x=5 in `Sketch2`:
`Fold1`, `mass_g 117.750 → 118.027` (+0.277); bbox z min -0.002 → -4.969

**`flat_pattern`** — 2026-11-28, `2706.1.17`, #164: `FlatPattern1` from the largest
planar face; the first planar face of a 10x10x0.25 cm flange is a 0.37 cm2 side wall,
which Fusion refuses with `a side face may have been selected`

**`flat_pattern`** — 2026-12-29, `2707.1.38`, #315: after `create_flange` on the
`create_base_flange` body `Body1`: `FlatPattern1`; snapshot unchanged (`body_count
1 → 1`, `mass_g 158.748`, bbox identical, no-op warning). `execute_code` read
`root.flatPattern` `FlatPattern1`, its `flatBody` and `foldedBody` both `Body1` (sheet
metal)

**`unfold`** — 2026-11-28, `2706.1.17`, #164: `Unfold1` over every bend: mass 196.71 ->
196.25 g, the flange unfolded

**`unfold`** — 2026-12-29, `2707.1.38`, #315: after `create_flange` on the
`create_base_flange` body `Body1`: `Unfold1`, `mass_g 158.748 → 158.285` (−0.462); bbox
y max 6.502 → 8.067, z min -1.752 → -0.002

</details>

## Construction Geometry

| Tool | Use cases | AutodeskFusion version | Description |
| ---- | ---- | ---- | ---- |
| `create_construction_plane` | ✅ built a plane (`Plane1`, then `Plane2` for `edge_name="Y"`) | 2706.1.17 | Offset, angle, midplane, 3-point, tangent (`body_name` + `face_index`; `angle` + `plane`, or `point_one`) |
| `create_construction_axis` | ✅ `perpendicular_at_point` on face 0 of a box | 2706.1.17 | Two-point, intersection, edge, perpendicular (`face_index` + `point_one`) |
| `create_ucs` | ✅ built `UCS1` at (3,2,1) with 30 deg about z | 2706.1.17 | **(2026+, preview API)** User Coordinate System at a point with optional rotation |

<details><summary>Record</summary>

**`create_construction_plane`** — 2026-11-27, `2706.1.17`, #160: built a plane
(`Plane1`, then `Plane2` for `edge_name="Y"`); refused `edge_name="w"` with the axis
sentence, and a missing angle with `3 : invalid expression` before this PR's rule (#160)

**`create_construction_axis`** — 2026-11-27, `2706.1.17`, #163: `perpendicular_at_point`
on face 0 of a box answered `created: true`, `name: "Axis1"`; `list_faces` reported that
face as `surface_type: "Plane"` before the call, and the axis was read back through
`execute_code` from `rootComponent.constructionAxes` — `get_scene_info` reports bodies,
sketches and counts, and no construction geometry

**`create_ucs`** — 2026-11-28, `2706.1.17`, #164: built `UCS1` at (3,2,1) with 30 deg
about z, reporting the hidden `UCS_UCS1_ref` sketch it anchors on

</details>

### What a `tangent` construction plane takes

Fusion ships two definitions behind the one value, and the arguments decide which runs:

- **`angle` + `plane`, with `body_name` + `face_index`** — `setByTangent(face, angle,
  referencePlane)`. The face must be **cylindrical**; `angle` is in degrees and defaults
  to 0, and `plane` is the reference it is measured from and is required, because an
  angle has no zero without one.

  Two measured constraints. The first is refused here, before Fusion sees the call; the
  second is refused here too, because Fusion's own answer names nothing:

  - a reference plane whose **normal is parallel to the face's axis** is refused —
    `xy` on a Z cylinder fails in Fusion, `yz` and `xz` build, at 0° and at 45°. The
    angle is measured *around* the axis. A face whose axis is oblique is not judged:
    the call goes to Fusion, which answers `FUSION_REFUSED` if it cannot build it.
  - the face must be a **cylinder**. The binding's docstring says "cylindrical or
    conical", and measured on 2706.1.17 a cone is refused whichever reference plane is
    used; the route that works for a cone is `point_one` below.
- **`point_one`, with `body_name` + `face_index`** — `setByTangentAtPoint(face, point)`.
  Any face, and the point need not lie on it.

Passing both is refused from the parameters alone, so real and mock mode answer alike.

## Assembly

| Tool | Use cases | AutodeskFusion version | Description |
| ---- | ---- | ---- | ---- |
| `create_component` | ✅ created `C1` | 2706.1.17 | Create a sub-assembly component |
| `move_component` | ✅ moved the imported 2×1×0.5 cm box 5 cm in X and rotated 90° about Z: `Move1`, bbox [4.5, -1.0]..[5.5, 1.0], persisted across `computeAll()` | 2707.1.23 | Move a component occurrence rigidly — rotate about a world axis through the origin, then translate by x/y/z (cm) — as one parametric Move feature over the bodies of the occurrence and its nested occurrences. `component_name` is an occurrence label or a unique component name; repeated calls compose |
| `add_joint` | ✅ a revolute joint from two Ø10 mm cylindrical faces | 2706.1.17 | Joint between two components |
| `set_joint_value` | ✅ drove `Revolute 1` to 45 deg | 2706.1.17 | Drive a joint and read the value back (angles in deg, slides in cm) |
| `create_as_built_joint` | ✅ a rigid as-built joint between two components | 2706.1.17 | Joint from current positions |
| `create_rigid_group` | ✅ grouped two components | 2706.1.17 | Lock components together |

<details><summary>Record</summary>

**`create_component`** — 2026-11-26, `2706.1.17`, #158: created `C1`; a body added to it
is counted in the snapshot

**`move_component`** — 2026-12-27, `2707.1.23`, #271: imported `import-step-probe.step`
(a 2×1×0.5 cm box at the origin), then
`move_component(component_name="(Unsaved) (1):1", x=5.0, rotation_axis="z",
rotation_angle=90)` answered `feature_name` `Move1`, `component` `(Unsaved) (1)`,
`occurrence` `(Unsaved) (1):1`, `bodies` [`Body1`], `translation` [5.0, 0.0, 0.0],
`bounding_box` min [4.5, -1.0, -0.25] max [5.5, 1.0, 0.25] size [1.0, 2.0, 0.5],
deltas `body_count` 1→1, `mass_g` 7.85→7.85, `bbox_before` [-1.001, -0.501,
-0.251]..[1.001, 0.501, 0.251] → `bbox_after` [4.499, -1.001, -0.251]..[5.501,
1.001, 0.251]. `design.computeAll()` after the call kept the moved box (snapshot
`bbox` [4.499, -1.001, -0.251]..[5.501, 1.001, 0.251]) and the timeline held
`['Group1', 'Move1']`; `get_bounding_box` `Body1` answered the moved box naming
`(Unsaved) (1)`/`(Unsaved) (1):1`; an unknown name answered `NAME_NOT_FOUND`
`Component or occurrence 'Nope' not found`

**`add_joint`** — 2026-11-28, `2706.1.17`, #164: a revolute joint from two Ø10 mm
cylindrical faces: `Revolute 1`, `RevoluteJointMotion`

**`set_joint_value`** — 2026-11-28, `2706.1.17`, #164: drove `Revolute 1` to 45 deg:
`read_back` 0.785398 rad, `applied: true`

**`create_as_built_joint`** — 2026-11-28, `2706.1.17`, #164: a rigid as-built joint
between two components: `Rigid 1`, `kept_current_positions`

**`create_rigid_group`** — 2026-11-28, `2706.1.17`, #164: grouped two components:
`created: true`, `component_count: 2`

</details>

### What `add_joint` reports, and what `axis` means

`axis` (and `second_axis`) name a **model** axis — `x`, `y`, `z` in world terms.
Fusion's `JointDirections` enum names a **joint** axis, and the two frames are not the
same: the joint's axes come from the face's parametric frame, so they move with
`quadrant`. The handler resolves the request against the geometry's own axes and passes
whichever is closest.

For a cylinder whose bore is world Z with `quadrant="middle"` the joint frame is
X = −Y, Y = +Z, Z = −X, so:

| requested | slides along |
| --------- | ------------ |
| `x`       | −X           |
| `y`       | −Y           |
| `z`       | +Z (the bore)|

When the bore lies along a model axis, the chosen member matches the request exactly in
magnitude; the **sign** may not, because no member of that frame points along +X. When the
bore is off-axis (a 45° bore, say) the nearest member is 0.707 off at best — the closest
available, not an exact answer. Read `axis_world` rather than assuming either.

Measured, so worth not retrying: setting `JointInput.isFlipped` does **not** reverse a
slider, and a created joint's motion cannot be edited ("Cannot be edited before rolling
back"), so there is no flip and no probe-then-pick.

Every `add_joint` result carries the measurements behind that:

- `joint_origin` — where the origin landed. For cylinder/cone geometry Fusion puts it on
  the **surface** at the bore's radius (every valid quadrant/height combination was
  measured to), never on the axis, so a revolute joint rotates about a line offset from
  the bore by that radius. A hinge that must lock two halves together wants a joint built
  from the bore axis instead.
- `primary_axis` — the geometry's `primaryAxisVector`, as Fusion reports it. It is not
  always the bore: for the cylinder above the bore is `thirdAxisVector`, and `primary` is
  one of the two perpendicular directions.
- `axis_world` — the model-space vector the motion was given, i.e. what the resolution
  above chose.
- `directions` — every direction vector Fusion reports for the resulting joint,
  keyed by its own attribute names minus `Vector`:
  - `slideDirection` — slider, pin_slot
  - `rotationAxis` — revolute, cylindrical, pin_slot
  - `normalDirection`, `primarySlideDirection`, `secondarySlideDirection` — planar,
    which *does* slide: do not read a missing `slideDirection` as "no slide"
  - `pitchDirection`, `yawDirection`, `rollDirection` — ball

  This is Fusion's own account of the joint that came out. If the two faces' frames
  disagree it is the truth and `axis_world` is the inference.

## Inspection & Analysis

| Tool | Use cases | AutodeskFusion version | Description |
| ---- | ---- | ---- | ---- |
| `measure_distance` | ✅ measured 1.0 cm between two points given as `x,y,z` strings<br>✅ measured `Base/Body1` against `Sopra/Body1` (#212 — on 2707.1.23) | 2707.1.23 | Minimum distance between a body and another body or a point; each entity is a body name (`Component/Body` accepted) or `x,y,z` |
| `measure_angle` | ✅ answered 90.0 deg between face 0 of two boxes | 2706.1.17 | Angle between the first face of two bodies, by body name (`Component/Body` accepted) |
| `get_physical_properties` | ✅ answered mass, volume, area, density and center of mass<br>✅ answered `Base` (its single body) with `component: Base`, volume 8.0 cm³ (#212) | 2707.1.23 | Mass, volume, area, center of mass, and the `component`/`occurrence` the body name resolved to; `body_name` takes `Component/Body` |
| `create_section_analysis` | ✅ `Section1` on xz at offset 2 | 2706.1.17 | Section plane through model |
| `check_interference` | ✅ reported one interference of 32.0 cm3 | 2706.1.17 | Detect collisions between components |
| `compare_meshes` | ✅ compared `block` with `block (1)` | 2706.1.17 | **(2026+)** Deviation statistics between two mesh bodies (min/max/mean/RMS, cm) — e.g. validate against a reference STL |

<details><summary>Record</summary>

**`measure_distance`** — 2026-11-26, `2706.1.17`, #158: measured 1.0 cm between two
points given as `x,y,z` strings

**`measure_distance`** — 2026-12-06, `2707.1.23`, #212: `"Base/Body1"` against
`"Sopra/Body1"` answered `distance 0.0` with both points at the origin — the two
components' bodies overlap there. Before this PR a body inside an occurrence answered
`NAME_NOT_FOUND` from this tool, because it walked the root's bodies only.

**`measure_angle`** — 2026-11-28, `2706.1.17`, #164: answered 90.0 deg between face 0 of
two boxes; a box against a sphere is refused `3 : measurement failed`, so both faces
have to be planar

**`get_physical_properties`** — 2026-11-26, `2706.1.17`, #158: answered mass, volume,
area, density and center of mass. 2026-12-06, `2707.1.23`, #212: `body_name="Base"`, a
component holding exactly one body, resolved to that body and answered volume 8.0 cm³,
mass 0.0628, with `component: Base`

**`create_section_analysis`** — 2026-11-28, `2706.1.17`, #164: `Section1` on xz at
offset 2 through `design.analyses.sectionAnalyses`; a Component has no `analyses` live

**`check_interference`** — 2026-11-28, `2706.1.17`, #164: reported one interference of
32.0 cm3 between two components whose 4 cm boxes overlap by 2 cm

**`compare_meshes`** — 2026-11-28, `2706.1.17`, #164: compared `block` with `block (1)`,
the same STL imported twice: 20 nodes, every deviation 0.0

</details>

## Appearance

| Tool | Use cases | AutodeskFusion version | Description |
| ---- | ---- | ---- | ---- |
| `set_appearance` | ✅ applied `Steel - Satin` to a body | 2706.1.17 | Assign material appearance from library |
| `set_color` | ✅ answered `ok` with identical deltas and no no-op warning<br>✅ resolved `Sopra` to `body: Body1` and answered `appearance: MCP_255_0_0_255` (#298 — on 2707.1.23) | 2707.1.23 | **(2026+)** Assign a flat RGB color (+ opacity) to a body |

<details><summary>Record</summary>

**`set_appearance`** — 2026-11-28, `2706.1.17`, #164: applied `Steel - Satin` to a body:
`applied: true`

**`set_color`** — 2026-11-26, `2706.1.17`, #158: answered `ok` with identical deltas and
no no-op warning (#157). 2026-12-06, `2707.1.23`, #298:
`set_color(body_name="Sopra", red=255, green=0, blue=0)` answered `body: Body1` and
`appearance: MCP_255_0_0_255` — the resolved body, not the echoed argument

</details>

## Parameters

| Tool | Use cases | AutodeskFusion version | Description |
| ---- | ---- | ---- | ---- |
| `get_parameters` | ✅ answered `count: 0` and an empty parameter list | 2706.1.17 | List all user parameters |
| `create_parameter` | ✅ created `plate_width` at 42 mm | 2706.1.17 | Create a new parameter |
| `set_parameter` | ✅ drove `plate_width` 42 -> 55 | 2706.1.17 | Update a parameter value |
| `delete_parameter` | ✅ deleted `plate_width` | 2706.1.17 | Remove a parameter |

<details><summary>Record</summary>

**`get_parameters`** — 2026-11-26, `2706.1.17`, #158: answered `count: 0` and an empty
parameter list

**`create_parameter`** — 2026-11-28, `2706.1.17`, #164: created `plate_width` at 42 mm:
`unit` `mm`, `expression` `42 mm`

**`set_parameter`** — 2026-11-28, `2706.1.17`, #164: drove `plate_width` 42 -> 55:
`expression` `55 mm`, and the body mass followed

**`delete_parameter`** — 2026-11-28, `2706.1.17`, #164: deleted `plate_width`;
`get_parameters` went 1 -> 0

</details>

## Import / Export

| Tool | Use cases | AutodeskFusion version | Description |
| ---- | ---- | ---- | ---- |
| `import_mesh` | ✅ imported `block.stl` twice as mesh bodies | 2706.1.17 | Import STL/OBJ/3MF as mesh body via `MeshBodies.add()`. Unit-aware (`mm`/`cm`/`m`/`in`/`ft`). Returns the mesh name and bounding box |
| `import_step` | ✅ imported a 2×1×0.5 cm box from `import-step-probe.step` as component `(Unsaved) (1)` holding `Body1` (`body_count_delta` 1, `mass_g_delta` 7.850) | 2707.1.23 | Import a STEP file (`.step`/`.stp`) as a component occurrence inside the target component (root by default). Returns the created `component` and `occurrence`, `bodies`, `body_count` and `bounding_box` in cm; a `.step` path given to `import_mesh` is refused naming this tool |
| `export_stl` | ✅ wrote a 10x10x10 cm body to `block.stl`<br>✅ exported `Sopra/Body1` and named the resolved `body: Body1` (#298 — on 2707.1.23) | 2707.1.23 | Export body as STL (supports bodies inside components) |
| `export_step` | ✅ wrote `one.step` (8,941 bytes) for a single-body component<br>✅ exported `Probe/Block` with `body: Block`, `scope: component`, `component: Probe`, `bodies_in_component: 1`; a two-body `Probe` answered `bodies_in_component: 2` and the `note` (#298 — on 2707.1.38) | 2707.1.38 | Export as STEP. Fusion's factory takes a **Component**, not a body (`3 : invlid argument geometry`), so this writes the component that owns the named body and the reply says `scope: component`, names it and counts `bodies_in_component`; a component holding more than one body carries a `note`. Use `export_stl` for one body |
| `export_f3d` | ✅ wrote the design to `design.f3d` | 2706.1.17 | Export design as Fusion archive |
| `export_view_sheet` | ✅ wrote an HTML sheet and the `iso`+`front` PNGs<br>✅ wrote a two-view sheet and left the caller's camera unchanged — `eye`, `target`, `up`, `cameraType` and `isFitView` `False` before and after (#293 — on 2707.1.38) | 2707.1.38 | Export multi-view PNG sheet (iso/front/top/right) for visual inspection, plus a shareable HTML sheet |
| `export` | ✅ `format: stl` exported a body | 2706.1.17 | Unified dispatcher — routes to `export_stl`/`export_step`/`export_f3d` based on explicit `format` or file-extension inference |

<details><summary>Record</summary>

**`import_mesh`** — 2026-11-28, `2706.1.17`, #164: imported `block.stl` twice as mesh
bodies `block` and `block (1)`, each with a bounding box

**`import_step`** — 2026-12-27, `2707.1.23`, #270: imported `import-step-probe.step` (a
2×1×0.5 cm box) into a fresh document — `component` `(Unsaved) (1)`, `occurrence`
`(Unsaved) (1):1`, `bodies` [`Body1`], `bounding_box` min [-1.0, -0.5, -0.25] max
[1.0, 0.5, 0.25] size [2.0, 1.0, 0.5], deltas `body_count` 0→1 and `mass_g`
0.000→7.850. A missing path answered `INVALID_INPUT` `STEP file not found: …`; a text
file named `.step` answered `FUSION_REFUSED` quoting Fusion's `2 :
InternalValidationError : pResult` with import hints; a `.obj` path answered
`INVALID_INPUT` `Not a STEP file: …`; and `import_mesh` on the same `.step` path
answered `INVALID_INPUT` pointing at `import_step`

**`export_stl`** — 2026-11-28, `2706.1.17`, #164: wrote a 10x10x10 cm body to
`block.stl`: `exported: true` with the path echoed. 2026-12-06, `2707.1.23`, #298:
`export_stl(body_name="Sopra/Body1", file_path="…/probe-sopra.stl")` answered
`exported: true` and `body: Body1` — the resolved body, not the qualified argument

**`export_step`** — 2026-11-28, `2706.1.17`, #165: wrote `one.step` (8,941 bytes) for a
single-body component and said so — `scope: component`, `bodies_in_component: 1`; with a
second body it wrote both (14,479 bytes) and carried the note. Fusion's
`createSTEPExportOptions` takes a Component, so the unit is the component that owns the
body, never the body. 2026-12-28, `2707.1.38`, #298:
`export_step(body_name="Probe/Block", file_path="…/issue215-probe-block.step")`
answered `exported: true`, `body: Block`, `scope: component`, `component: Probe`,
`bodies_in_component: 1` (8,922 bytes, header `ISO-10303-21;`); with a second body in
`Probe` it answered `bodies_in_component: 2` and the note `Step exports a component,
not a body: 2 bodies from 'Probe' were written. Isolate the body in its own component
to export one.` (14,433 bytes)

**`export_f3d`** — 2026-11-28, `2706.1.17`, #164: wrote the design to `design.f3d`:
`exported: true`

**`export_view_sheet`** — 2026-11-28, `2706.1.17`, #164: wrote an HTML sheet and the
`iso`+`front` PNGs to the Desktop default: `html_path` returned

**`export_view_sheet`** — 2026-12-28, `2707.1.38`, #293: on `issue-186-probe` with a
10x5x5 box, a two-view sheet (`iso`, `front`) wrote `iso.png` (42,950 bytes),
`front.png` (26,600 bytes), `view_sheet.html` (94,464 bytes) and `manifest.json`; the
camera read through `execute_code` before and after was identical — eye [25.611,
-25.611, 25.611], target [0, 0, 0], up [0, 0, 1], `cameraType` 0 and `isFitView` `False`
— and `get_scene_info`'s eye, target and up_vector matched. A follow-up
`render_view(view="iso", width=320, height=240)` answered `bytes: 9369` and left the
same camera state. `isFitView` assigned `True` reads back `False` in a fresh call on
this build, so the probe shows no regression rather than the restore at work; the
snapshot/restore shape is pinned by the unit test

**`export`** — 2026-11-28, `2706.1.17`, #165: `format: stl` exported a body (`exported:
true`, body and path echoed) and `format: step` wrote the component that owns it
(`scope: component`, `bodies_in_component: 2`, 14,486 bytes), as `export_step` alone
does

</details>

## CAM / Manufacturing

| Tool | Use cases | AutodeskFusion version | Description |
| ---- | ---- | ---- | ---- |
| `cam_create_setup` | ✅ created `Setup1` over a body with relative-box stock offsets | 2706.1.17 | Create a manufacturing setup (milling/turning/cutting); applies stock mode/offsets |
| `cam_create_operation` | ✅ aimed a `face` operation through its `stockContours`<br>✅ aimed `slot` at `pockets` and `trace` at `curves`; both generated `has_toolpath: true`<br>✅ aimed `engrave` at `contours`<br>❌ `engrave` generation — Fusion refused the tool: `Tool (flat end mill) is not supported for the strategy.`<br>❌ no tool selected — `hasError` at `generateToolpath`: `Toolpath requires tool to be selected.` (2706.1.17) | 2707.1.23 | Add a machining operation (Fusion's strategy names only); applies stepdown/feed/speed/coolant, `face_indices` selects geometry for the nine strategies a selection can be applied to, and `tool_diameter` (cm) attaches a flat end mill so the operation can generate — `tool_json` takes a complete tool object instead, and `tool_number` alone reuses one the document library already holds; `checkpoint=True` saves the document first where it can and reports `saved_before` (`checkpoint_skipped` says why not) |
| `cam_generate_toolpath` | ✅ answered `generated: true` for a `face` operation | 2706.1.17 | Generate toolpaths for operations |
| `cam_post_process` | ✅ posted the `face` operation `Face1` | 2706.1.17 | Post-process to G-code — pass a full `.cps` path (cloud-post builds don't ship local posts). `program_number` (default 1001) is what the post reads as its program name: a post that sets `programNameIsInteger` parses it, and the setup's name parsed to `NaN`, failing every post of the setup |
| `cam_list_setups` | ✅ answered `count: 0` on a design with no CAM setups | 2706.1.17 | List all manufacturing setups |
| `cam_list_operations` | ✅ answered the one `Face1` operation | 2706.1.17 | List operations in a setup |
| `cam_get_operation_info` | ✅ answered `is_valid: true` and `has_toolpath: true` | 2706.1.17 | Get operation details (strategy, tool, parameters) |

<details><summary>Record</summary>

**`cam_create_setup`** — 2026-11-27, `2706.1.17`, #159: created `Setup1` over a body
with relative-box stock offsets

**`cam_create_operation`** — 2026-11-27, `2706.1.17`, #159: aimed a `face` operation
through its `stockContours` boundary (`useStockContours` measured `true`), then
generated it

**`cam_create_operation`** — 2026-12-12, `2707.1.23`, #246: aimed `slot` at `pockets` and
`trace` at `curves` with `face_indices=[0]` on a 10×8×2 cm box, attached a Ø6 mm flat
end mill, and both answered `has_toolpath: true` after `cam_generate_toolpath`. `engrave`
took the same selection into `contours` and then answered `Operation 'Engrave1': Tool
(flat end mill) is not supported for the strategy.` at generation. `bore` refused
`face_indices` as `INVALID_INPUT`, naming the nine strategies and carrying its
holes-from-the-model hint

**`cam_generate_toolpath`** — 2026-11-27, `2706.1.17`, #159: answered `generated: true`
for a `face` operation with no face selection

**`cam_post_process`** — 2026-11-28, `2706.1.17`, #165: posted the `face` operation
`Face1` through Fusion's own `fanuc.cps`, producing `1001.nc` whose first line is
`O1001`, and again at `program_number` 2048 (`2048.nc`, `O2048`). The setup's name used
to be passed as the program name, which a post that sets `programNameIsInteger` reads as
`NaN`

**`cam_list_setups`** — 2026-11-26, `2706.1.17`, #158: answered `count: 0` on a design
with no CAM setups

**`cam_list_operations`** — 2026-11-28, `2706.1.17`, #164: answered the one `Face1`
operation with `has_toolpath: true` and `is_valid: true`

**`cam_get_operation_info`** — 2026-11-27, `2706.1.17`, #159: answered `is_valid: true`
and `has_toolpath: true` after generating the aimed operation

</details>

### Which strategies `face_indices` can aim

Nine: `contour2d`, `pocket2d`, `adaptive2d`, `adaptive`, `pocket_clearing`, `face`,
`slot`, `trace` and `engrave`, each with the selection parameter `addon/server/rules.py`
names for it. `bore` is the one advertised strategy that takes no selection this tool can
write to, and `face_indices` is refused for it before an operation is created — real and
mock mode answering one sentence that names the nine, with two hints in place of the
generic pair: why `bore` cannot be aimed, and that nothing was written.

Measured on 2707.1.23, one operation per strategy on a 10×8×2 cm box, reading every
parameter whose value exposes a selection-shaped member: `slot` exposes `pockets`,
`trace` `curves`, `engrave` `contours` — and none of the three exposes a `stockContours`,
so each has exactly one contour parameter and the table names it. `slot` and `trace` were
then proved end to end: the selection written into the named parameter, a flat end mill
attached, `has_toolpath: true` after generating. `engrave` took the same selection and
Fusion refused the **tool**, not the geometry: `Tool (flat end mill) is not supported for
the strategy.` Its `tool_type` choices are flat, ball and bull-nose end mills, and the
flat one is exactly what Fusion refused, so what makes `engrave` accept a tool is
unmeasured; nothing here claims a toolpath.

`bore` was measured the same way: of its 385 parameters the only contour value is
`containmentBoundary`, and a face selection written into that boundary generates `No
machinable faces found` — a boundary is not geometry. The one alternative,
`circularFaces`, is a `CadObjectParameterValue` whose `BaseVector` reads back a copy (an
`append` left it at length 0 and the expression `false`), so it is not writable through
this API. A bore takes its holes from the model, which is what its refusal's hint says.

`face` is measured (2706.1.17), and it has **no selection parameter of its own**: of its
327 parameters, 26 are `CadObjectParameterValue` (view and heights) and the only
`CadContours2dParameterValue` is `stockContours`. That boundary *is* how a face operation
is aimed — a `FaceContourSelection` written into it is accepted (`isValid: true`,
`hasError: false`), and the operation regenerates with `has_toolpath: true`. Fusion
honours it while `useStockContours` is true, which is its measured default; nothing in
this tool sets that flag, and nothing checks it afterwards, so a document that turned it
off would take the selection without acting on it. Without a selection the operation
still generates: it machines the stock's top.

### How `cam_create_operation` gets a tool

Three ways, one at a time:

- **`tool_diameter`** (cm) — the add-in builds a complete flat end mill, Fusion
  registers it in the document tool library itself, and the reply carries
  `diameter_cm`. `tool_length`, `tool_flutes` and `tool_number` shape that tool.
- **`tool_json`** — a complete tool object taken from a Fusion tool library, used
  verbatim. A *partial* object is not refused: measured on 2706.1.17 it **crashed
  Fusion**, taking the document's unsaved state with it, which is why the builder
  emits the whole shape.
- **`tool_number` on its own** — selects a tool the **document tool library already
  holds**, and the reply says `from_library: true` with no `diameter_cm` (the diameter
  is the library's). A number nothing holds is `NAME_NOT_FOUND`, naming the numbers
  that would work — or saying the library is empty, which is what a new document's is
  until an operation registers a tool.

Measured on 2706.1.17: `DocumentToolLibrary` has no by-number lookup, but `count` plus
`item(i)` and each tool's own `tool_number` parameter answer it (number 7 in, 7 out),
and `Operation.tool` takes the result without the library count changing.

## Code Execution

| Tool | Use cases | AutodeskFusion version | Description |
| ---- | ---- | ---- | ---- |
| `execute_code` | ✅ ran a script<br>✅ `design.rootComponent.bRepBodies.count` answered `read_only: true` with no `deltas` and no warning (#213 — on 2707.1.23)<br>✅ the same call with a script that assigns an attribute kept the `deltas` block and the no-op warning<br>✅ a `print`/local-assignment probe answered `read_only: true` and still returned its `output`<br>✅ a keyword callback script `sorted([2, 1], key=abs)` answered `result: [1, 2]` with no `read_only`, keeping the snapshot warning, where the gate used to call it read-only (2707.1.38) (#364, issue #325)<br>❌ a `NameError` in the script — refused as `SCRIPT_ERROR` naming line 1 (2707.1.23) (#244)<br>❌ `bRepBodies.item(999)` inside the script — refused as `FUSION_REFUSED`, `3 : Bad index parameter`, not relabelled (2707.1.23) (#244)<br>❌ `raise SystemExit(3)` in the script — refused as `SCRIPT_ERROR`, `SystemExit: 3`, naming line 1 (2707.1.38) (#365)<br>❌ `argparse` `--help` (`sys.exit` from the module) — refused as `SCRIPT_ERROR` with the termination hint, not escaping `execute_code` (2707.1.38) (#365) | 2707.1.38 | Run arbitrary Python in Fusion (REPL-style); a script that provably cannot write answers `read_only: true` and carries no `deltas`/warning; the judgement is syntactic and fails closed (imports, decorators, class definitions, keyword/star call arguments and calls through shadowed names answer may write); `checkpoint=True` saves the document first where it can and reports `saved_before` (`checkpoint_skipped` says why not) |

<details><summary>Record</summary>

**`execute_code` read-only bypasses** — 2026-12-30, `2707.1.38`, #364 (issue #325):
the keyword callback script `sorted([2, 1], key=abs)` answered `executed: true`,
`result: [1, 2]` and the "nothing changed in the snapshot" warning with **no**
`read_only` key, where the old classifier proved it read-only and skipped the snapshot
entirely. Imports, decorators, class definitions, aliases, calls through bound
names and keyword/star arguments now fail closed the same way, so `deltas` and the
warning stay on.

**`execute_code` terminating scripts** — 2026-12-30, `2707.1.38`, #365 (issue #345):
`raise SystemExit(3)` answered `SCRIPT_ERROR`, "SystemExit: 3", with "The script
raised this at its line 1: raise SystemExit(3)", the seeded namespace and the
may-write hint; `argparse.ArgumentParser().parse_args(['--help'])` (a module calling
`sys.exit`) answered the same kind through `script_termination_refusal` with "The
script cannot exit or interrupt the add-in; return a value instead." and those
hints. A `SystemExit` was not caught by `except Exception` before the change and
unwound Fusion's main-thread custom-event callback instead of answering.

**`execute_code` script errors** — 2026-12-09, `2707.1.23`, #244 (issue #188):
`answer = missing_name + 1` answered `SCRIPT_ERROR`, "NameError: name 'missing_name'
is not defined", with "The script raised this at its line 1: answer = missing_name +
1" and the seeded namespace as hints, where the same call answered `UNKNOWN` with no
hints before the change; `x = 1 / 0` the same with `ZeroDivisionError`. Fusion
refusing from inside the script kept its own kind: `bRepBodies.item(999)` ->
`FUSION_REFUSED`, `3 : Bad index parameter`; `extrudeFeatures.add(None)` ->
`INVALID_INPUT`, `3 : invalid argument input`; and `Point3D.create("a","b","c")` ->
`UNKNOWN`, its overload message matching no rule. Mock runs nothing, so that class is
recorded rather than rehearsed: `MOCK_DIVERGENCES["execute_code_runs_nothing"]`. A script
the gate proves could have written ends with "whatever the script did before it failed
is already done" - `open(...); 1/0` answered it on line 3 - and a read-only probe does
not, because there is nothing to go and look at.

**`execute_code` read-only** — 2026-12-06, `2707.1.23`, #213 (issue #209): the issue's
reproduction,
`design.rootComponent.bRepBodies.count`, answered `executed: true`, `result: 0`,
`read_only: true` — with no `warning` and no `deltas`, where the call that measured the
issue carried both. The same call with
`design.rootComponent.allOccurrences.item(0).bRepBodies.item(0).name = "Body1"` kept the
`deltas` block (`body_count 3 → 3`, `mass_g 164.850 → 164.850`) and the "nothing changed
in the snapshot" warning, because an assignment can write. A probe that assigned a local
name, called `.item()` and `print(...)` answered `read_only: true` and returned `output`
(`1 ['Body1']`). 2026-11-26, `2706.1.17`, #158: ran a script. 2026-11-29,
`2706.1.17`, #157: a no-op script carries the snapshot warning

</details>

## Perception

| Tool | Use cases | AutodeskFusion version | Description |
| ---- | ---- | ---- | ---- |
| `render_view` | ✅ returned a PNG | 2706.1.17 | Capture the active viewport as PNG (optional camera preset: iso/front/top/...). Returns an image block for visual verification |

<details><summary>Record</summary>

**`render_view`** — 2026-11-26, `2706.1.17`, #158: returned a PNG: `bytes`, `width`,
`height`, `image_format`

</details>

## Diagnostics

| Tool | Use cases | autodesk-fusion-mcp version | Description |
| ---- | ---- | ---- | ---- |
| `report_issue` | ✅ filed via `gh` and `GITHUB_TOKEN`, and degraded to the form<br>✅ via `gh`<br>✅ via `GITHUB_TOKEN`<br>✅ neither credential | 0.11.1 | File a GitHub issue from a failure this session recorded: a draft call returns the exact title and body (journal steps, envelope, environment), and only a second call carrying that `draft_id` files it. Uses `gh` then `GH_TOKEN`/`GITHUB_TOKEN`, and degrades to a prefilled form link; personal paths are scrubbed from every field |

<details><summary>Record</summary>

**`report_issue`** — 2026-11-29, `0.11.1`, #191: filed
<https://github.com/shinobi81/autodesk-fusion-mcp/issues/192> via `gh` and
<https://github.com/shinobi81/autodesk-fusion-mcp/issues/193> via `GITHUB_TOKEN` from a
live session whose `fillet(radius=50)` on a 10 cm box was refused on 2706.1.17, and
degraded to the prefilled form with neither credential; `grep` found no home path, user
name or hostname in either body

**`report_issue`** — 2026-11-29, `2706.1.17`, #191: filed issues/192 via gh

**`report_issue`** — 2026-11-29, `2706.1.17`, #191: filed issues/193 through the token,
with gh made invisible

**`report_issue`** — 2026-11-29, `2706.1.17`, #191: answered filed: false with the
prefilled bug_report.yml link

</details>
