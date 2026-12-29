---
name: printable-gate
description: Check a 3D mesh (STL, OBJ, GLB), such as one made by an AI 3D generator, before 3D printing. Finds holes, floating pieces, inside-out faces, thin walls, narrow necks and poor bed contact, marks them in a 3D viewer, repairs only what is safe, checks again and records what a real slicer says. Use when a user wants to print a mesh they did not model themselves.
---

# printable-gate

You take one mesh file and tell the user what stands between it and a print:
what was found, what was changed, what was left alone, what was assumed and
what was not checked. The scripts do the geometry; you do the asking and the
reporting. Talk to the user in the user's language.

## Hard rules

1. **Never call a model printable.** The strongest thing you may say is what
   `summary.md` states, for example "sliced without warnings in PrusaSlicer
   2.5.0 at 0.2 mm layers; no geometric check failed; not checked:
   self_intersection, part_gaps, print_process". If the slicer did not run, say so.
2. **Ask for the real size** when it is unknown. STL and OBJ carry no units and
   AI generators often export a model about one unit across. Wall, bed and
   slicer results all depend on size. If the user cannot say, use a default
   and report it as an assumption.
3. **Report every FAIL, WARN, assumption and "not checked" item**, not only
   the good news. Thin-wall and neck numbers are estimates and bed contact is a
   rule of thumb; say so.
4. **The repair is conservative and you do not go beyond it.** It never
   thickens a wall, scales, remeshes or joins pieces. For what is only
   flagged, pass on the suggestion and let the user decide. The one exception
   is `--rebuild`, which changes the shape: use it only when the user agreed.
5. **Tell the user what the repair removed or filled** (floating pieces,
   holes) before they rely on the repaired file. Use `fix --plan` first when
   the user wants to approve changes beforehand.
6. **Write outputs in the user's working directory**, never inside the skill
   folder. The input file is never modified.

## Setup

Python 3.10+ and `pip install -r requirements.txt` (in a virtual environment).
Optional: `pip install embreex` makes the thin-wall estimate much faster on
large meshes. Optional: PrusaSlicer on the PATH (or `PRINTGATE_SLICER` set to
the program) enables the slicer stage; without it that stage records
`not_run`.

## Questions to ask first

Gather them into one message:

- How large should the model be? (`--size-mm N` reads the longest side as N
  mm; `--units mm|cm|m|in` reads the file's numbers in that unit.)
- Which printer? Bed size and nozzle. Defaults: 220 x 220 x 250 mm, 0.4 mm
  nozzle, 0.8 mm minimum wall, 45 degree overhang limit.

Put printer answers in a JSON file and pass `--printer printer.json`:

```json
{ "bedMm": [180, 180, 180], "nozzleMm": 0.6, "minWallMm": 1.2 }
```

## Commands

```
python scripts/run.py all MODEL --out OUT [--size-mm N | --units U] [--printer printer.json] [--simplify N] [--skip STEP ...]
```

`all` runs the stages in order. Each can also be run alone:

| command | what it does |
| --- | --- |
| `check MODEL --out OUT` | checks the file as received; writes `report.json`, `report.md`, `overlay.glb`, `viewer.html` |
| `fix OUT [--plan] [--skip STEP ...]` | conservative repair, then the same checks again; writes `fixed/`, `fix-log.json`, `compare.md`. `--plan` only lists what would change |
| `fix OUT --rebuild [--voxel-mm N] [--seal 0-6] [--close-base [MM]] [--join MM]` | the repair, then a rebuild as one closed solid (see below) |
| `print OUT` | turns the repaired mesh into the best print orientation found; writes `print/<name>.stl` and `.3mf` |
| `slice OUT` | runs the slicer on the file as received and on the print file (with supports when the overhang check asks for them); writes `slicer/` and `summary.md` |
| `view OUT` | rebuilds `viewer.html` |

Repair steps, in this order: `drop_faces`, `remove_floaters`, `unify_winding`,
`fill_holes`. `drop_faces` cannot be skipped. Coincident vertices are merged
when the file is read, for the first check as well; that is not a repair and
must not be reported as one.

## Rebuild: when the repair is not enough

Some generated meshes are a leaky skin with hundreds of holes; closing holes
one by one does not help. `--rebuild` (on `fix` or `all`) makes a new closed
solid from the surface. It fills hollows and hidden inner geometry,
thickens parts thinner than about two grid steps, drops colours, and may merge gaps narrower than the seal. So:

1. Run without it first. Offer it when holes or non-manifold edges remain, say
   what it does to the shape, and wait for a yes.
2. Run `all` with `--rebuild` into a new output folder.
3. Look at `fixed/viewer.html` next to the original, not only at the verdict.
   Then adjust and run again if needed:
   - a hollow part or a thin skin is left: raise `--seal` (the log's
     `volumeBySealMm3` shows how much solid each value 0-6 gives; a jump means
     something got closed);
   - the underside is open (a base or rock with no floor): add `--close-base`.
     It lays a flat floor at the lowest point, carries walls that end within
     MM (default 5) of it down to it, and keeps the model standing on it in the
     print file. It takes +Z as up, so check in the viewer that the model
     stands upright first;
   - fingers, strands or a mouth have merged: lower `--seal` or `--voxel-mm`;
   - thin parts are still flagged: suggest a larger print;
   - a loose piece is left (`shells` FAIL): look at it in the viewer and ask the
     user, giving its size and gap. A limb with a small gap: `--join MM` ties it on
     with a round strut that was not in the model. A stray lump: remove it by
     raising `floaterMaxRatio` in the printer file above its `ratio`. A wide gap or
     a limb in the wrong place: regenerate the model. Never choose for the user.
4. Expect one to three minutes and up to about 3.5 GB of memory for a 150 mm model.
5. Report the "Rebuilt" sentence from `summary.md` with its distances.

Exit codes: `0` nothing failed, `2` a FAIL remains, `1` the command could not
run (bad arguments included).

Large meshes: about 400,000 faces checks in well under a minute with
`embreex` and needs roughly 2 GB of memory. Millions of faces need several
times that; when a mesh probably does not fit, the command stops before it starts and
names a number for `--simplify N`, which works on a copy with fewer faces. Ask
the user first: small details and small defects may change.

## Reporting back

Read `OUT/summary.md` (or `report.md` after `check` alone) and tell the user:

1. the final verdict and the statement under it, word for word in meaning;
2. what was changed (`Changed`);
3. what was only flagged, with the suggestion (`Flagged, not changed`);
4. every assumption and every "not checked" item;
5. where to look: `OUT/viewer.html` (as received) and `OUT/fixed/viewer.html`
   (after repair) show defects in red.

`references/report.md` explains every check and how to act on it.

## Scope

In: one triangle mesh for FDM printing. Out: self-intersection detection,
gaps between moving parts, real strength,
resin (SLA) rules, multi-material, slicer profile tuning, and any change
of shape other than `--rebuild`. Say so when asked for these; do not improvise them.
