# Reading the report

`report.json` has one entry per check under `checks`. Every entry has
`status` (`PASS`, `WARN`, `FAIL`, `not_checked` or `not_run`), `count`,
`locations` (up to 50; `total` is the full number) and `note`. Coordinates are
millimetres, Z up, after the size reading in `units`. The verdict is the worst
status among the checks that ran; `verdict.notChecked` lists the rest and
must be reported with it.

Before anything is checked, vertices that fall in the same `weldTolMm`-sized
grid cell are merged (so exact duplicates always merge; two vertices a hair
apart across a cell boundary may not). STL stores three vertices per triangle,
so no topology check works without this. It happens for the first check too
and is not counted as a repair.

| check id | what it looks at | status rule | repair |
| --- | --- | --- | --- |
| `units` | size of the model against the bed, and whether the size was given | WARN when the size was not given and is under 10 mm or over the bed | none: ask the user |
| `open_edges` | edges that belong to one face only, grouped into loops (holes) | FAIL when any | loops within `holeMaxEdges` and `holeMaxPerimeterRatio` are closed, but only in a piece with at least four faces per hole edge (an open flake is not closed into a double sheet); the rest are flagged |
| `nonmanifold_edges` | edges shared by three or more faces | FAIL when any | none: flagged |
| `shells` | separate connected pieces. Pieces that touch form a group; a group not connected to the largest piece floats | FAIL when any piece floats; WARN when separate pieces are joined to the largest one only by touching or passing through | a floating group smaller than `floaterMaxRatio` of the body's diagonal is removed as a whole; larger groups are flagged; a piece joined to the largest piece is never removed |
| `winding` | closed shells that are inside out; shells whose faces disagree | FAIL for inside-out shells, WARN for disagreement | faces are turned; an inside-out shell inside a solid is a hollow and is kept |
| `degenerate_faces` | zero-area triangles | WARN | removed |
| `duplicate_faces` | repeated triangles | WARN | removed |
| `thin_walls` | **estimate**: rays shot inward from 4000 surface samples, counting entries and exits; a sample is a wall only when the ray leaves through a face pointing the other way | FAIL when 0.5% or more of the wall samples are under the nozzle width, WARN when under the minimum wall. A skin that lies flat in the print pose is judged by layers instead: FAIL under one 0.2 mm layer, WARN under two. `not_checked` when no wall could be measured (a flat sheet) | never: flagged |
| `overhang` | in the best orientation found: the share of the surface steeper than `overhangDeg`, and the places where a part starts in mid-air (nothing under it, at least 1 mm tall before it joins the rest), such as a hanging tail or claw | WARN above 10%, or when any part starts in mid-air (`count`) | none: flagged |
| `bed_fit` | size in that orientation against the bed | WARN when it does not fit | none: flagged |
| `bed_contact` | in the print pose: the area cut 0.1 mm above the bed (`contactMm2`) and how far the model can lean before it tips (`tipDeg`), from its solid centre of mass | WARN when the contact is under 2% of the area the model covers, or under 20 mm2 beneath a taller part, or it tips within 10 degrees; `not_checked` when the mesh is too open | none: flagged |
| `narrow_necks` | **estimate** on a grid of 0.4 mm or coarser: bulky parts joined only through a neck; all joints between the same two parts count together | WARN when a neck is under 15 mm2 and both sides are bulky (`areaMm2` per neck); `not_checked` when the mesh is too open or larger than about 220 x 220 x 250 mm | none: flagged |
| `self_intersection` | not implemented | always `not_checked` | none |
| `part_gaps` | not implemented: gaps between parts that should move or come apart | always `not_checked` | none |
| `print_process` | not covered: material, temperature, shrinkage, first layer, real strength | always `not_checked` | none |

## Things to know before trusting a number

- `thin_walls` is an estimate. It samples; it can miss a thin spot and it can
  misread sharp creases. On a mesh with holes, rays escape and the estimate is
  weaker (the note says so). When face directions are wrong in the file it is
  measured on a copy with directions made consistent (the note says so).
- `shells` calls a piece touching when one of its sampled edges passes through
  another piece, when some of its sampled vertices are inside another piece and
  some are not, or when the gap is within `gapTolMm`. It samples: with many
  pieces each gets fewer samples, and a contact between two small pieces that
  only rest against each other can be missed. `gapMm` is approximate.
- `bed_contact` and `narrow_necks` are rules of thumb; their limits have not been
  compared with real prints. Supports also hold a model, and a neck's real
  strength depends on material, layer direction and load. A thin part with
  nothing bulky on its end (a tail, a spike) is not a neck. Two legs that share
  a load count together.
- `winding` can only tell that a shell is inside out when the shell is closed.
  A shell with holes is not tested (the note says so).
- When face directions are wrong in the file, `overhang` is also measured on
  the corrected copy.
- Every default that was used is listed under `assumptions`. A value under
  `assumptions` was not confirmed by anyone.

## The rebuild step

Only with `--rebuild`. The last steps in `fix-log.json` then include `rebuild`:
`voxelMm` (grid size), `seal` and `sealSource` (`auto` or `user`), `sealMm`
(gaps up to about this width may have closed), `volumeBySealMm3` (solid volume
for each seal 0-6), `closed` (false: the openings were too large and only the
skin was made solid), `baseMm` (set when `--close-base` made a floor; the
distances then leave that part out), `pieces`, `simplified`, and `deviationMm` (distance from
the new surface to the source surface, sampled). `deviationMm` does not show
source details that disappeared; compare the two viewers for that.

## The slicer stage

`slicer/slicer.json` holds what PrusaSlicer reported for two files: `before`
(the file as received, same size reading, same pose) and `after` (the print
file: repaired and turned into its print orientation). Fields: `gcode`
(whether G-code was written), `manifold`, `openEdges`, `parts`, `warnings` and
`errors` in the slicer's own words. Status: FAIL when no G-code was written,
WARN when the slicer warned or called the mesh not manifold, PASS otherwise.
Settings: 0.2 mm layers, the profile's nozzle and bed, everything else at the
program's defaults. When `overhang` is WARN the print file (not `before`) is
sliced with the slicer's automatic supports; `settings.supports` says so. The
slicer itself does not warn about parts that start in mid-air. The two files are in different poses, so layer-dependent
warnings are not directly comparable.

A slicer writing G-code does not mean the print will succeed. Some slicers
write G-code for a mesh with a hole in it.

## Acting on what is flagged

- hole too large to close: close it in a modelling tool or regenerate the model.
- large floating piece: delete it or connect it to the body; the tool will not
  guess which you want. `--rebuild --join MM` ties pieces within MM to the body
  with a round strut (`join` in `fix-log.json`: `gapMm`, `strutMm`).
- little bed contact, or it tips over: a brim or raft in the slicer, a flat base
  (`--rebuild --close-base`) or another pose.
- narrow neck: thicken it in a modelling tool, print larger, or print the parts
  separately.
- too large for this machine: `--simplify N`. The report then describes the copy;
  the assumption line says so. `PRINTGATE_MEMORY_MB` overrides what the tool
  takes as free memory.
- thin wall: thickness is a design decision. Thicken it in a modelling tool,
  print the model larger, or use a smaller nozzle.
- does not fit the bed: print smaller or split the model. Never scale silently.
- overhang: supports will be needed. Say so, and say how many places start in
  mid-air. The print file carries no supports: the user must turn them on in
  their own slicer too. `slicer/after.gcode` was made with them on.
