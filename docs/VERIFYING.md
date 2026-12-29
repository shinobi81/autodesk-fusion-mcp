# Verifying a mutation

Every mutating tool answers `ok: true` and a `deltas` block, except in two cases: the
snapshot could not be read at all (no `deltas`, and none is invented), or an
`execute_code` script that provably cannot write (`read_only: true`, with neither).
That is a claim that *something* happened; it is not a claim that the right thing
happened. This page is the check to run after each family of mutations: what to call,
what "correct" looks like, and which field of the reply settles it.

The deltas contract itself — the snapshot's three measures, the
`nothing changed in the snapshot` warning and the commands exempt from it — belongs
to `AGENTS.md`, *Response shape*; the field-level reading every row below depends on
is restated once here, and the contract itself is linked, not copied. `docs/TOOLS.md`
names the thirteen commands whose snapshot cannot answer, each with its reason recorded
in `addon/server/mutation_commands.py`; those rows below say `no` in the
`Deltas can judge?` column and name a measurement instead.

Three facts about the reply that every row here assumes, each measured on **2707.1.23**:

- **`mass_g_*` is the whole design's mass, not the body's.** A body scaled ×2 moved the
  design's mass by 212.214 g — seven times the body's own 30.3 g, because the body
  *became* eight times as heavy, not eight times heavier than before. `mass_g_delta` is
  a root snapshot; read `get_physical_properties` when the body's own figure matters.
  "The whole design" means every body a **component** holds too, counted once: on
  2707.1.23 (#222) a 47.100 g root body beside a 188.400 g body inside a component read
  235.500 g, and creating a 7.850 g body in that component moved it by 7.850. Nothing
  in the reply is per component — summing `get_physical_properties` over the bodies is
  what reconciles with the snapshot, and until #222 the snapshot added each
  component's mass a second time (a 196.250 g design read 400.350 g once nested).
- **`get_physical_properties` answers in kilograms**, `volume` in cm³, `area` in cm² and
  `density` in kg/cm³ (steel reads `0.00785`). The new-body example below moves the
  design by `188.400` g and the body reads `mass: 0.1884` — the same 188.4, a thousand
  times smaller. Compare across the two only after multiplying by 1000.
- **`mass_g_delta: null` is not zero.** It means a side could not be read; a `0.000`
  means it was read and did not move.

All lengths are centimetres, all of it Fusion **2707.1.23**. Eight families are from one
document, `verify-guide`; six were re-probed later in a second one, `verify-checks`, so
each of those examples could print the check it names — their blocks open with the
document's name. The families are in reading order, not probe order, so a section that
opens on the previous section's mass is continuing that probe chain rather than
repeating it. A block quotes the reply's figures, with `…` where a field is dropped, and
a comment where a probe ran in between.

## Family: new body

A fresh solid appears: the body count rises by one, and so does the design's mass.

| Command | Deltas can judge? | Check to run | Correct looks like | Reply to read |
| --- | --- | --- | --- | --- |
| `extrude` (operation=new_body) | yes | `get_physical_properties`, `get_scene_info` | one more body, mass up by profile × height × density | `body_count_delta` 1, `mass_g_delta` > 0 |
| `revolve` (operation=new_body) | yes | `get_physical_properties` | mass matches the revolved volume | `mass_g_delta` > 0 |
| `sweep` (operation=new_body) | yes | `get_physical_properties` | mass matches profile × path length | `mass_g_delta` > 0 |
| `loft` (operation=new_body) | yes | `get_physical_properties` | mass between the two section volumes | `mass_g_delta` > 0 |
| `mirror` | yes | `get_scene_info`, `get_bounding_box` | the copy sits reflected, box grows | `body_count_delta` > 0 |
| `create_box` | yes | `get_physical_properties` | volume equals l×w×h exactly | `body_count_delta` 1 |
| `create_box_parametric` | yes | `get_timeline` | a sketch and an extrude join the timeline | `body_count_delta` 1, `timeline_count` up |
| `create_cylinder` | yes | `get_physical_properties` | volume equals πr²h | `body_count_delta` 1 |
| `create_sphere` | yes | `get_physical_properties` | volume equals 4/3πr³ | `body_count_delta` 1 |
| `create_torus` | yes | `get_physical_properties` | volume equals 2π²Rr² | `body_count_delta` 1 |
| `import_step` | yes | `get_bounding_box`, `get_scene_info` | one more component occurrence holding the file's bodies, box in cm | `body_count_delta` = bodies in the file, `bounding_box` in the reply |

The three rows above name `operation=new_body` because `revolve`, `sweep` and `loft`
take the same `cut`/`join`/`intersect` argument `extrude` does: a `cut` of one of them
reads like the cut family (mass falls, count unchanged) and an `intersect` like the
intersect family. `AGENTS.md` records the rest — such an operation touches every body
the profile reaches unless `target_body` names one.

### Worked example — extrude a 4×3 rectangle 2 cm

```text
Fusion 2707.1.23
extrude OK  height: 2  operation: new_body
  deltas: body_count 0 → 1 (Δ+1)
          mass_g 0.000 → 188.400 (Δ+188.400)
          bbox_after max: [4.001, 3.001, 2.001]
get_physical_properties Body1 → mass 0.1884  volume 24.0  area 52.0  density 0.00785  …
```

4 × 3 × 2 = 24 cm³, and 24 × 7.85 = 188.4 g — the delta and the body agree once the
kilogram figure is multiplied by 1000.

## Family: cut

Material leaves a body. The body count does not rise, and the box often does not
move: **mass is the measure that answers**.

| Command | Deltas can judge? | Check to run | Correct looks like | Reply to read |
| --- | --- | --- | --- | --- |
| `extrude` (operation=cut) | yes | `get_physical_properties` | mass down by the removed volume | `mass_g_delta` < 0 |
| `create_hole` | yes | `get_physical_properties` | mass down by the drilled cylinder | `mass_g_delta` < 0, `body_count_delta` 0 |
| `boolean_operation` (operation=cut) | yes | `get_physical_properties` | tool consumed, mass down | `mass_g_delta` < 0; count −1 only with `keep_tool` false |

A cut inside a body leaves the bounding box identical, so `body_count_delta: 0` and an
unchanged box are the *expected* reading here, not a no-op. With `keep_tool=True` the
count does not drop either even when the cut worked, so `mass_g_delta` is the only
measure that answers in every form of this family.

`check_interference` is deliberately not the check here: it takes component names and
refuses with `GEOMETRY_UNSUPPORTED` ("Need at least 2 components with bodies") unless
the named components supply two or more bodies between them — and a root-only design
names none, so it always refuses.

### Worked example — a 1×1×2 box cut through a 4×3×2 one

```text
Fusion 2707.1.23  (document verify-checks)
boolean_operation OK  operation: cut  target: Body4  tool: Body5  keep_tool: False
  deltas: body_count 6 → 5 (Δ-1)
          mass_g 490.669 → 459.269 (Δ-31.400)
          bbox_before == bbox_after
get_physical_properties Body4 → mass 0.1727  volume 22.0  area 58.0  …
```

The body reads 22 cm³ — 24 for the box, less the 2 the tool took — while the box did not
move at all. The design's delta is twice the removed volume (31.400 g against the
15.700 g of steel in the tool) because the tool body leaves the design as well as the
material it removed.

## Family: join

A body grows by another's volume. The tool is consumed, so the count usually *drops*.
The design's mass does not move when the tool was already counted — and falls by the
overlap when the two bodies overlapped, which is the case the example below measures.

| Command | Deltas can judge? | Check to run | Correct looks like | Reply to read |
| --- | --- | --- | --- | --- |
| `extrude` (operation=join) | yes | `get_physical_properties` | mass up, `body_count_delta` 0 | `mass_g_delta` > 0 |
| `revolve` (operation=join) | yes | `get_physical_properties` | mass up by the revolved volume | `mass_g_delta` > 0 |
| `sweep` (operation=join) | yes | `get_physical_properties` | mass up by the swept volume | `mass_g_delta` > 0 |
| `loft` (operation=join) | yes | `get_physical_properties` | mass up between the sections | `mass_g_delta` > 0 |
| `boolean_operation` (operation=join) | yes | `get_scene_info`, `get_physical_properties` | one body where there were two; mass unchanged, or down by the overlap | `body_count_delta` −1, `mass_g_delta` ≤ 0.000 |

The four profile joins above grow the design by the profile's own volume, less whatever
of it already lay inside the target — the same overlap caveat the boolean row carries,
measured only for `boolean_operation`.

### Worked example — a 2×2×2 box joined into a shelled body, overlapping it

```text
Fusion 2707.1.23  (document verify-checks)
boolean_operation OK  operation: join  target: Body1  tool: Body3  keep_tool: False
  deltas: body_count 7 → 6 (Δ-1)
          mass_g 499.236 → 490.669 (Δ-8.567)
get_physical_properties Body1 → mass 0.107601  volume 13.707  …
```

The mass **fell**, which looks wrong and is not: both bodies were already counted in
full before the join, and 8.567 g of them overlapped, so the union removes that double
count. A tool that only touches the target leaves the mass exactly where it was; the
count is the measure that answers either way, and `keep_tool: True` reverses it.

## Family: intersect

Only the shared volume survives: the tool goes, and any part of the target outside the
overlap goes with it.

| Command | Deltas can judge? | Check to run | Correct looks like | Reply to read |
| --- | --- | --- | --- | --- |
| `extrude` (operation=intersect) | yes | `get_physical_properties` | mass is the overlap only | `mass_g_delta` < 0 |
| `boolean_operation` (operation=intersect) | yes | `get_physical_properties`, `get_bounding_box` | one body, box shrinks to the overlap | `body_count_delta` −1, `mass_g_delta` < 0 |

### Worked example — two 2×2×2 boxes offset 0.7 cm

```text
Fusion 2707.1.23  (document verify-checks)
boolean_operation OK  operation: intersect  target: Body6  tool: Body7  keep_tool: False
  deltas: body_count 5 → 4 (Δ-1)
          mass_g 459.269 → 374.489 (Δ-84.780)
          bbox_after max x: 15.702 → 15.002
get_physical_properties Body6 → mass 0.04082  volume 5.2  area 18.4  …
```

The delta is not the overlap: it is the tool's whole mass (62.800 g) plus the target's
share outside the overlap (21.980 g). The overlap is 1.3 × 2 × 2 = 5.2 cm³ = 40.820 g,
which is exactly what the surviving body reads.

## Family: fillet / chamfer

A rounding replaces an edge with a face. Mass falls — unless the edge is concave, where
it rises — and the box almost never moves.

| Command | Deltas can judge? | Check to run | Correct looks like | Reply to read |
| --- | --- | --- | --- | --- |
| `fillet` | yes | `get_physical_properties`, `list_edges` | mass down on a convex edge; one edge becomes two arcs and two lines | `mass_g_delta` < 0, `list_edges` `count` up |
| `chamfer` | yes | `get_physical_properties`, `list_edges` | mass down; the edge is a flat face | `mass_g_delta` < 0, `list_edges` `count` up |

Edge indices are positional. **A fillet on one edge took `list_edges` from 12 edges to
15** (measured), so re-run `list_edges` before the chamfer that follows it — an index
kept from before the fillet names a different edge, or none.

### Worked example — every edge of a box filleted, then of another chamfered

```text
Fusion 2707.1.23  (document verify-checks)
create_box OK              deltas: body_count 0 → 1, mass_g 0.000 → 188.400
fillet OK  radius: 0.3  edges_count: 12
  deltas: mass_g 188.400 → 183.226 (Δ-5.174), body_count 1 → 1
get_physical_properties Body1 → mass 0.183226  volume 23.34  area 47.26  …
…  (the intersect above ran in between and left this body alone: it is the 22.0 cm³
one the cut leaves)
chamfer OK  distance: 0.3  edges_count: 24
  deltas: mass_g 374.489 → 361.772 (Δ-12.717), body_count 4 → 4
get_physical_properties Body4 → mass 0.159983  volume 20.38  …
list_edges Body4   count: 24 → 96  (each chamfered edge became four)
```

## Family: shell

A wall is built inward from the surfaces. The count does not move, the box does not
move, and the mass falls by roughly the wall volume — this is the family where reading
only the count or the box would call a large change a no-op.

| Command | Deltas can judge? | Check to run | Correct looks like | Reply to read |
| --- | --- | --- | --- | --- |
| `shell` | yes | `get_physical_properties` | mass down, count and box unchanged | `mass_g_delta` < 0, `faces_removed` ≥ 1 |

### Worked example — 0.2 cm shell through the top face

```text
Fusion 2707.1.23  (document verify-checks)
shell OK  thickness: 0.2  faces_removed: 1
  deltas: body_count 1 → 1 (Δ+0)
          mass_g 183.226 → 53.368 (Δ-129.858)
          bbox_before == bbox_after
get_physical_properties Body1 → mass 0.053368  volume 6.798  area 70.47  …
```

A 70% mass loss with both other measures identical: the warning did not fire, because
mass is one of the three it reads.

## Family: pattern

Copies of a body or a feature: the count and the mass multiply by the instance count,
and the box grows to hold them.

| Command | Deltas can judge? | Check to run | Correct looks like | Reply to read |
| --- | --- | --- | --- | --- |
| `rectangular_pattern` | yes | `get_scene_info`, `get_bounding_box` | count × instances, mass × instances | `body_count_delta` = instances − 1 |
| `circular_pattern` | yes | `get_scene_info`, `get_bounding_box` | copies on the arc, box grows by the radius | `body_count_delta` = instances − 1 |

### Worked example — two columns, 5 cm apart

```text
Fusion 2707.1.23  (document verify-checks)
rectangular_pattern OK  x_count: 2  y_count: 1
  deltas: body_count 1 → 2 (Δ+1)
          mass_g 53.368 → 106.736 (Δ+53.368)
          bbox_after max x: 2.001 → 7.002   (0.002 past a 7.000 geometry: the design's
                                            box does not pad by a constant - see the
                                            surface family's note)
get_scene_info → bodies_count 2, each volume 6.798  area 70.47  …
```

## Family: thread

A thread feature is cosmetic by default and adds no mass — but Fusion *resizes the body*
to the thread's diameter when the two disagree, and that resize does move the snapshot.

| Command | Deltas can judge? | Check to run | Correct looks like | Reply to read |
| --- | --- | --- | --- | --- |
| `create_thread` | no | `get_physical_properties` | a matching designation leaves mass identical; a resized one moves it; `is_modeled=True` cuts | `get_physical_properties` mass, `mass_g_delta` 0.000 |

`face_diameter_cm` and `thread_diameter_cm` are measured on the face *before* the
feature runs, so they say what was asked, not what happened — the mass is the
measurement. Equal diameters and `mass_g_delta: 0.000` mean a cosmetic thread on an
untouched body; unequal diameters mean the body itself shrank, and the delta is the
resize, not the thread. The tool allows a band of
`|face − thread| ≤ max(0.02 × thread, 0.012)` cm; inside it Fusion sizes the body to
the thread, and the first probe below is inside it. A designation further out is
refused unless `allow_resize=True`.

`is_modeled=True` is the exception this row cannot cover: a modelled thread cuts
material, so read it like the cut family — mass must fall.

### Worked example — M10x1.5 on a 1.0 cm face, then on a 0.985 cm face

```text
Fusion 2707.1.23
create_thread OK  face_diameter_cm: 1.0    thread_diameter_cm: 0.985
  deltas: mass_g 122.775 → 122.408 (Δ-0.367)   ← the body was resized
…  (a second cylinder was created for the next probe: +11.963 g)
create_thread OK  face_diameter_cm: 0.985  thread_diameter_cm: 0.985
  deltas: mass_g 134.371 → 134.371 (Δ+0.000)   ← cosmetic, nothing moved
```

Neither reply carried the `nothing changed` warning — `create_thread` is exempt — which
is why the mass, not the warning, is the thing to read.

## Family: topology

Body and face structure changes - a split adds bodies, a face split adds faces, a draft
moves material without moving the box, and an offset moves the box itself, along its face
normals.

| Command | Deltas can judge? | Check to run | Correct looks like | Reply to read |
| --- | --- | --- | --- | --- |
| `split_body` | yes | `get_scene_info`, `get_physical_properties` | one more body, mass unchanged | `body_count_delta` 1, `mass_g_delta` 0.000 |
| `split_face` | no | `list_faces` | more faces on the same body | `list_faces` `count` |
| `offset_faces` | yes | `get_physical_properties`, `get_bounding_box` | the named body's mass moves and its count does not; the box grows or shrinks by the offset | `mass_g_delta`, `body_count_delta` |
| `draft_faces` | yes | `get_physical_properties` | mass down or up by the drafted wedge | `mass_g_delta` |

Two measured behaviours in this family, one of them a trap:

- **`split_body` needs a plane that passes *through* the body.** A body sitting on the
  origin's corner has every base plane coplanar with one of its faces, so all three
  are refused as `FUSION_REFUSED`:

  ```text
  3 : Split1 / Compute Failed // SPLIT_TARGET_TOOL_NOT_INTERSECT - No intersection
  between target(s) and split tool.
  ```

  A body straddling the origin splits.
- **`offset_faces` edits the body it names.** It calls `Offset Faces`
  (`offsetFacesFeatures`), which takes the faces and a distance and no operation at all:
  a box's top face pushed 0.2 cm out reads `body_count_delta` 0, `mass_g_delta` 18.84
  and a `z` max of 1.001 → 1.201. Until #233 it called the *surface* offset with
  `NewBodyFeatureOperation`, whose only supported operations build a body, so the reading
  was a zero-volume sheet beside an untouched solid (`body_count_delta` 1,
  `mass_g_delta` 0.000) — a defect the guide had documented as though it were the rule.
  A curved face moves along its normal, so a cylinder grows radially; a translation would
  leave its volume alone, which is how this differs from `move_body`. A `distance` of 0
  is Fusion's own refusal (`3 : Invalid distance input`), not a no-op.

### Worked example — a 2×2×2 box straddling the origin

```text
Fusion 2707.1.23
split_body OK  splitting_plane: xy
  deltas: body_count 5 → 6 (Δ+1), mass_g 197.171 → 197.171 (Δ+0.000)
split_face OK  feature_name: SplitFace1
  deltas: body_count 6 → 6, mass_g 197.171 → 197.171    (exempt: no warning either way)
list_faces Body5 → count 10 (a half-box reads 10 after its face split)  …
draft_faces OK  angle: 2  face_count: 4
  deltas: mass_g 197.171 → 196.087 (Δ-1.084), body_count 7 → 7  ← body 7 is the sheet
```

The transcript above is #181's, taken before #233: its `offset_faces` line printed
`body_count 6 → 7 (Δ+1)` with the mass unchanged, which is the sheet body this call used
to make — that line is left out above because it would read as the expected answer, and
the `draft_faces` line's `body_count 7 → 7` counts that sheet. The call now edits the
body, and the family bullet above carries the measured `deltas`.

## Family: transform

Geometry moves or scales. Both are invisible to the design's mass when the move is
inside the union box, and `move_body` is exempt for exactly that reason.

| Command | Deltas can judge? | Check to run | Correct looks like | Reply to read |
| --- | --- | --- | --- | --- |
| `move_body` | no | `get_bounding_box` | the box's centre moves by the vector, size unchanged | `min`/`max`/`center` |
| `move_component` | no | `get_bounding_box`, `get_scene_info` | the occurrence's bodies move by the vector; a rotation changes the box's dimensions too | `bounding_box`, `feature_name` (a `MoveN` timeline entry) |
| `scale_body` | yes | `get_bounding_box`, `get_physical_properties` | box scales about the anchor, mass scales cubically | `size` × factor, `mass_g_delta` > 0 |

### Worked example — move 3 cm, then scale ×2 about the origin

```text
Fusion 2707.1.23
move_body OK  translation: [0, 3, 0]
  get_bounding_box   center: [20.0, 0.0, 0.5] → [20.0, 3.0, 0.5]  …
                     size:   [2.0, 2.0, 1.0]  (unchanged)
scale_body OK  scale: 2  anchor: [0, 0, 0]
  deltas: mass_g 196.087 → 408.301 (Δ+212.214)
          bbox_after max: [21.002, 4.002, 2.002] → [42.002, 8.002, 2.002]
```

The scale's delta is design-wide: a body that *becomes* eight times as heavy adds seven
times its own mass to the design, and 212.214 g ÷ 7 is the 30.3 g the body weighed.
`mass_g_delta` answers for the design, so read `get_physical_properties` for the body.
`move_body`'s delta showed the union box growing — and would have shown nothing at all
had the body moved inside another's extents.

**`move_component` example** — rotate 90° about Z, then move 5 cm in X

```text
Fusion 2707.1.23
import_step import-step-probe.step → occurrence (Unsaved) (1):1, bbox [-1,-0.5,-0.25]..[1,0.5,0.25]
move_component (component_name="(Unsaved) (1):1", x=5.0, rotation_axis="z", rotation_angle=90)
  OK  feature_name: Move1
  deltas: body_count 1 → 1   mass_g 7.85 → 7.85
          bbox_after min [4.499, -1.001, -0.251] max [5.501, 1.001, 0.251]
  reply bounding_box min [4.5, -1.0, -0.25] max [5.5, 1.0, 0.25] size [1.0, 2.0, 0.5]
design.computeAll()  → snapshot bbox stayed [4.499, -1.001, -0.251]..[5.501, 1.001, 0.251]
  timeline: ['Group1', 'Move1']
```

`move_component` is in `NO_OP_EXEMPT` for the reason the row says: the count and mass do
not move, and the union box can stay put if the component moves inside another body's
extents. The reply's `bounding_box` and the `MoveN` timeline entry are the evidence.
The measurement behind the implementation: `Occurrence.transform2` /
`Component.transformOccurrences` are reset to identity by `design.computeAll()` and by
adding a feature, and `MoveFeatures` refuses an `Occurrence` input — a Move feature over
the occurrence's bodies is the persistent route, and the timeline records it.

## Family: surface

Sheet bodies have area and no volume, so the mass cannot see them; the count, the box
and `list_faces` can. Thickening is where a surface becomes solid mass.

| Command | Deltas can judge? | Check to run | Correct looks like | Reply to read |
| --- | --- | --- | --- | --- |
| `patch_surface` | yes | `get_scene_info` | one more body, `volume` 0 and `area` > 0 | `body_count_delta` 1 |
| `stitch_surfaces` | yes | `get_scene_info` | two sheets become one | `body_count_delta` −1 |
| `ruled_surface` | yes | `get_scene_info` | one more sheet body | `body_count_delta` 1 |
| `thicken_surface` | yes | `get_scene_info`, `get_physical_properties` | a solid appears whose `volume` is the sheet's `area` × the thickness asked for, exact for a planar sheet — `symmetric` centres it on the sheet, `positive`/`negative` grow it on one side | `volume` on the new body; its `area` is the solid's, not the sheet's |
| `trim_surface` | yes | `get_scene_info`, `list_faces` | a smaller sheet: `area` falls, count and mass do not, and any other sheet the tool crossed keeps its `area` | `area` on the sheet |

`trim_surface` is the one row in this family whose `yes` needs explaining. Keeping a
single cell leaves count, mass and box identical — #218's probe did exactly that and
carried the `nothing changed` warning — while a trim that removes a cell usually shrinks
the box. `cells` and `kept_cells` count the **named body's** cells, read from the input
before the feature is added: the input also lists every other sheet the tool crosses, and
only the named body's cells may be selected for removal. The sheet's `area` is the
measurement, and the other sheets' areas are what says the call stayed inside the body it
named.

A tool that crosses nothing, misses the named body, or touches it without splitting it
is refused — `GEOMETRY_UNSUPPORTED` — rather than answered with a count, so a `cells` pair
in a reply is a trim that ran on that body.

**Trim, on two fresh sheets — one plane crossing both.** Two 3×3 patches on `xy` at
`z_offset` 5 and 5.5, each drawn from `origin_x` −1.5 so the `yz` plane crosses both.

```text
Fusion 2707.1.23
trim_surface  body_name Body1  keep_cells [0]  tool_plane "yz"
  reply       ok: true, cells 2, kept_cells [0]
  scene       Body1 area 9.0 -> 4.5, Body2 area 9.0  (untouched)
trim_surface  body_name Body3  keep_cells [0]  tool_plane "yz"   (a sheet at x 5)
  reply       GEOMETRY_UNSUPPORTED: the trim tool does not cross 'Body3';
              this one crosses Body1, Body2
trim_surface  body_name Body1  keep_cells [0, 1]  tool_plane "yz"
  reply       INVALID_INPUT: keep_cells [0, 1] keeps every cell of 'Body1',
              so the trim would remove nothing
```

Before #225 that first call removed three of the input's four cells — half of `Body1` and
all of `Body2`, a body the caller never named — and reported `cells: 1` for a two-cell
trim.

### Worked example — patch, thicken in both directions, rule, stitch

A fresh document; `create_sketch` on xy at `z_offset` 5, then `draw_rectangle` 3×3.

```text
Fusion 2707.1.23
patch_surface OK      deltas: body_count 0 → 1 (Δ+1), mass_g Δ+0.000
  get_scene_info      the sheet: volume 0.0  area 9.0
thicken_surface OK    thickness: 0.2  direction: symmetric
  deltas: body_count 1 → 2 (Δ+1), mass_g 0.000 → 14.130 (Δ+14.130)
  bbox:   z 4.999–5.001 → 4.899–5.101
  get_scene_info      the new body: volume 1.800  area 20.4
ruled_surface OK      deltas: body_count 2 → 3 (Δ+1), mass_g Δ+0.000
stitch_surfaces OK    deltas: body_count 3 → 2 (Δ-1), mass_g Δ+0.000
```

`volume 1.800` over the sheet's `area 9.0` is a 3×3×0.2 slab, and the box grew 0.1 on
each side of the sheet, so the wall is centred there. Read the volume, not the thickness
you asked for. The same patch with `direction: positive`, on its own fresh document, gave
the identical `volume 1.800` and `mass_g Δ+14.130` in a box from `z 4.999` to `5.201`:
one side, and the same wall (`negative` answered the same, in the same box).

That equality is the fix and not Fusion's arithmetic. `isSymmetric` builds **four** times
the thickness it is handed — measured on 2707.1.23 at 0.2 → 0.80, 0.33 → 1.32 and
0.05 → 0.20 on the planar patch, linear in the argument, and on a ruled cylinder sheet at
0.2 → 0.80 by its volume over its own area. One-sided on the planar patch built exactly
the argument. So `thicken_surface` hands Fusion a quarter of it in symmetric mode (#219).
Before that, the same call answered `volume 7.200` on a solid whose own `area` was
`27.6`: four times the wall asked for.

A deltas box is the **design's**, read from the root, and it reads past the geometry: in
a one-body design, 0.001 cm on each side. This 0.200 cm wall reads `4.899–5.101` there,
the extruded 4×3×2 one `max [4.001, 3.001, 2.001]`, and a 4×3×2 `create_box`
`max [2.001, 1.501, 1.001]`. `get_bounding_box` answers the geometry itself: `4.900–5.100`,
`max [4.0, 3.0, 2.0]` and `max [2.0, 1.5, 1.0]` for those three, measured on 2707.1.23.
It is not a fixed figure once the design holds several bodies either — the pattern above
took the box's `max x` from `2.001` to `7.002` — so read the volume, not the box.

## Family: sheet metal

A flange folds a wall of a sheet-metal body; a flat pattern and an unfold read that fold
back. `create_base_flange` makes a sheet-metal body from a closed sketch profile and
Fusion assigns its default rule; the other four need a body Fusion recognises as sheet
metal.

| Command | Deltas can judge? | Check to run | Correct looks like | Reply to read |
| --- | --- | --- | --- | --- |
| `create_base_flange` | yes | `get_scene_info`, `get_physical_properties` | a new sheet-metal body from the closed profile — count +1, mass > 0 | `body_count_delta` 1 |
| `create_flange` | yes | `get_physical_properties`, `get_bounding_box` | a new wall folded at the edge; mass and box grow (`+40.998 g` on a 10×6×0.25 plate) | `mass_g_delta` > 0 |
| `create_bend` | yes | `get_physical_properties`, `get_bounding_box` | the flat body folds about the bend line; mass moves (`+0.277 g` measured) and the box changes | `feature_name` (`Fold1`), `mass_g_delta` |
| `flat_pattern` | yes | `execute_code` | `root.flatPattern` is `FlatPattern1` with a sheet-metal `flatBody`; the snapshot is unchanged and the reply carries the nothing-changed warning | `feature_name` |
| `unfold` | yes | `get_physical_properties`, `get_bounding_box` | the bend is unfolded; mass moves (`−0.462 g` measured) and the box grows | `feature_name` (`Unfold1`), `mass_g_delta` |

**The prerequisite was the missing route.** Before `create_base_flange`, no dedicated
tool in this server created or converted a sheet-metal body: `create_flange` refused a
plain solid as
`GEOMETRY_UNSUPPORTED` ("component has no sheet metal rule") and, once a rule was
assigned, as `FUSION_REFUSED` ("edge is not suitable for a sheet metal flange"), on a
1 cm solid and on a 0.2 cm plate alike. `create_base_flange` now builds one from a
closed sketch profile and Fusion creates and assigns its default sheet-metal rule; the
four commands were measured on the body it produced on `2707.1.38`.

### Worked example — base flange, flange, bend, flat pattern, unfold

```text
Fusion 2707.1.38, add-in loaded from #315
create_sketch xy; draw_rectangle width=10 height=6
create_base_flange sketch_name=Sketch1 profile_index=0
  OK BaseFlange1  body Body1  is_sheet_metal True  sheet_metal_rule Steel
  deltas: body_count 0 → 1 (Δ+1)  mass_g 0.000 → 117.750 (Δ+117.750)
          bbox_after min [-0.002, -0.002, -0.002] max [10.002, 6.002, 0.252]
create_flange body_name=Body1 edge_index=0 distance=2
  OK EdgeFlange2  distance 2  angle 90
  deltas: body_count 1 → 1  mass_g 117.750 → 158.748 (Δ+40.998)
          bbox_after min [-0.002, -0.002, -1.752] max [10.002, 6.502, 0.252]

# fresh document; create_base_flange as above, then Sketch2 line (5,-1) → (5,7);
# Body1 bottom face index 5
create_bend body_name=Body1 stationary_face_index=5 bend_line_sketch=Sketch2 angle=90
  OK Fold1  angle 90  line_position center
  deltas: body_count 1 → 1  mass_g 117.750 → 118.027 (Δ+0.277)
          bbox_after min [-0.002, -1.002, -4.969] max [10.001, 7.002, 0.252]

# fresh document; create_base_flange then create_flange as above, then:
flat_pattern body_name=Body1
  OK FlatPattern1  (snapshot unchanged: body_count 1 → 1, mass_g 158.748, bbox identical;
                    warning: nothing changed in the snapshot)
  execute_code: root.flatPattern FlatPattern1; flatBody Body1 (isSheetMetal true);
                foldedBody Body1; root.bRepBodies ['Body1']

# fresh document; create_base_flange then create_flange as above, then:
unfold body_name=Body1
  OK Unfold1
  deltas: body_count 1 → 1  mass_g 158.748 → 158.285 (Δ-0.462)
          bbox_after min [-0.002, -0.002, -0.002] max [10.002, 8.067, 0.252]
```

`design.designSheetMetalRules.count` raised `FUSION_REFUSED` (`InternalValidationError :
smDataRoot`) on a fresh design before a rule was assigned; after the base flange Fusion
had created the design rule `Steel` (thickness 0.25 cm, bend radius 0.25 cm).
`flat_pattern` adds no root body, so the snapshot cannot see it and the no-op warning
is the honest signal; read `root.flatPattern.flatBody` through `execute_code` instead.
The deltas box is the root's `boundingBox`, which includes the sketches: the bend
example's `y` range `-1.002..7.002` is the Sketch2 line `(5,-1)→(5,7)` as well as the
folded body.

## Family: timeline state

Nothing about the geometry changes directly: a timeline entry is suppressed, deleted,
rolled or undone. The reply is the evidence, and for most of these the deltas are not.

| Command | Deltas can judge? | Check to run | Correct looks like | Reply to read |
| --- | --- | --- | --- | --- |
| `suppress_feature` | no | `get_timeline` | the entry reads `is_suppressed: true` | `get_timeline` `is_suppressed` |
| `unsuppress_feature` | no | `get_timeline` | the entry reads `is_suppressed: false` | `get_timeline` `is_suppressed` |
| `delete_feature` | no | `get_timeline` | the entry is gone, the count falls | `also_deleted`, `timeline_count_after` |
| `set_timeline_position` | yes | `get_timeline` | the marker moves, later entries read `applied: false` | `marker_position` |
| `undo` | no | `get_timeline` | the marker steps back one, the entry stays | `undone`, `verified` |

Deltas move here for reasons the command does not name — a suppressed fillet took the
design's mass *down* by 0.039 g because its dependents recomputed — so read the
timeline, not the numbers.

### Worked example — suppress, unsuppress, delete, roll, undo

```text
Fusion 2707.1.23
suppress_feature   {"suppressed": True, "feature": "Fillet1"}
  deltas: mass_g 483.661 → 483.622 (Δ-0.039)   ← dependents, not the fillet
get_timeline       Fillet1: is_suppressed: true, health: "suppressed"  …
unsuppress_feature deltas: mass_g 483.622 → 483.661 (Δ+0.039)
delete_feature     Base Feature4: also_deleted: []
  timeline_count_before: 26 → timeline_count_after: 25
  previous_marker_position: 26 → marker_position: 25
set_timeline_position "Split1"
  previous_marker_position: 25 → marker_position: 12 (direction: back), bodies_visible: 6
undo               {undone: true, verified: true, marker_before: 12 → marker_position: 11}
```

`undo`'s reply carries its own note: the step-back leaves the feature in the timeline
as `applied: false, is_suppressed: false, health: healthy`, so a reader must not take the
marker's doing for the entry's own flag.

## Family: parametric, cosmetic, scripted

Changes that the three snapshot measures cannot see at all, or can see only because the
design regenerated.

| Command | Deltas can judge? | Check to run | Correct looks like | Reply to read |
| --- | --- | --- | --- | --- |
| `set_parameter` | no | `get_parameters` | the parameter reads the new value | `value`, `expression` |
| `set_color` | no | `render_view` | the body is the colour asked for | the appearance name |
| `create_ucs` | no | `get_scene_info` | the reference sketch appears, hidden | `reference_sketch` |
| `auto_constrain` | no | `execute_code` | the sketch's constraint count rises | the count `execute_code` returns |
| `execute_code` | yes | `get_physical_properties`, `get_scene_info` | whatever the script did | `read_only`, then whatever it touched |
| `delete_all` | no | `get_scene_info` | nothing left: no bodies, no timeline | `remaining`, `deleted` |

`execute_code` is `yes` because the script judge decides it: a script proven read-only
answers `read_only: true` and carries neither `deltas` nor the warning, while a write
carries both. The judgement is syntactic — `dir(app)` is not in the read-only set, so a
harmless introspection carried the warning too.

`auto_constrain` cannot be checked on every account: it refused here with `NOT_ENTITLED`
("AutoConstrain is not available since user is restricted"), an entitlement gate the
caller cannot retry past.

### Worked example — parameter, colour, UCS, script, delete

```text
Fusion 2707.1.23
set_parameter plate_t 0.2 → 0.3   deltas: identical, no warning (exempt)
get_parameters    plate_t: value 0.3, expression "0.3 cm"
set_color Body1   appearance: "MCP_30_120_200_255"   deltas: identical (exempt)
create_ucs        name: probe_ucs, reference_sketch: UCS_probe_ucs_ref
auto_constrain ERROR NOT_ENTITLED  3 : AutoConstrain is not available since user is restricted
execute_code (write)   result "probe_rename"
  warning: nothing changed in the snapshot: …  + deltas
execute_code ("app.version")   result "2707.1.23"   read_only: true, no deltas
delete_all        deleted {timeline: 35, …}, remaining all 0
  deltas: body_count 6 → 0 (Δ-6), mass_g 234.066 → 0.000, bbox_after: null
```
