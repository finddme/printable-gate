<p align="center">
  <img src="docs/images/hero.jpg" alt="One dragon split down the middle: on the left it looks finished, on the right it is see-through and covered in red defect marks. Text: Pretty isn't printable." width="100%">
</p>

# printable-gate

**Pretty isn't printable.** A mesh from an AI 3D generator can look finished and
still have holes, pieces floating in space, inside-out faces and walls thinner
than a nozzle. printable-gate is an AI agent skill that checks a mesh before
you print it, and is honest about what it did:

1. **Check**: finds the problems and marks them in red in a 3D viewer.
2. **Fix**: repairs only what is safe to repair, and logs every change.
   For a mesh that is beyond repair, `--rebuild` makes a new closed solid from
   its surface. That changes the shape, so it only runs when asked, and the
   report says by how much.
3. **Check again**: the same checks on the repaired file, before and after side by side.
4. **Slice**: asks a real slicer (PrusaSlicer) what it makes of the file.

The repair never thickens a wall or scales the model, and no size is guessed
without saying so. What it will not fix it flags; what it assumed it lists; what it did not
check it names.

## See it on a dragon

One AI image, one AI 3D model. It looks finished. This is what the check found:

![Four views of the dragon with defects in red: 582 holes, 198 loose pieces, 3,191 thin spots (an estimate from sampled rays), and a cut that shows only an empty shell](docs/images/defects.jpg)

The safe repair was not enough: it still failed. So it was rebuilt as a closed
solid (`--rebuild --close-base`), checked again and sliced. The new surface is
typically 0.1 mm from the original (median; 1.6 mm at the worst sampled point).

![The dragon cut in half as an empty shell, cut in half after the rebuild as a closed solid, and sliced with supports in amber](docs/images/rebuild.jpg)

The same report, before and after. It ends at WARN, not PASS, because the wings
overhang and need supports, and the tool says so:

<p align="center">
  <img src="docs/images/report.jpg" alt="Report before: FAIL, with 582 holes, 3,903 non-manifold edges, 198 separate shells, 290 inside-out shells and 3,191 thin-wall samples. Report after: WARN, every check passes except overhang, 23; self-intersection is not checked." width="720">
</p>

<p align="center">
  <img src="docs/images/slicing.gif" alt="The slicer's layers build the dragon and its supports from the bottom up, then the supports disappear" width="432"><br>
  <sub>The slicer's own toolpath: 622 layers, about 16 h 51 min by its estimate. Sliced, not yet printed.</sub>
</p>

## What it checks

| check | result |
| --- | --- |
| open edges (holes) | FAIL, with each hole's position and size |
| floating pieces | FAIL, with the gap to the nearest piece |
| inside-out shells | FAIL |
| non-manifold edges | FAIL |
| thin walls | FAIL / WARN, **estimate** from sampled rays; a skin that lies flat is judged by layers |
| degenerate and duplicate faces | WARN |
| overhang, parts that start in mid-air | WARN: supports needed, and the slicer runs with them on |
| bed fit | WARN |
| bed contact and tipping | WARN when little touches the bed or it tips over easily (rule of thumb) |
| narrow necks | WARN when a bulky part hangs on a thin neck, **estimate** (not a strength calculation) |
| size and units | WARN when the size was never given and looks unlikely |
| self-intersection, gaps between moving parts, material and print settings | not checked (every report says so) |

## Install

As a Claude Code plugin:

```
/plugin marketplace add finddme/printable-gate
/plugin install printable-gate@printable-gate-marketplace
```

Or copy `skills/printable-gate/` into your agent's skills folder. Then install
the Python packages (the agent usually does this itself):

```bash
cd skills/printable-gate
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
pip install embreex        # optional: faster thin-wall estimate
```

The slicer stage needs [PrusaSlicer](https://github.com/prusa3d/PrusaSlicer)
on the PATH (or `PRINTGATE_SLICER=/path/to/prusa-slicer`). Without it the
stage records `not_run` and everything else still works.

## Use

Ask your agent: *"Check headset.glb for 3D printing; it should be 190 mm wide."*
Or run it yourself:

```bash
python skills/printable-gate/scripts/run.py all headset.glb --out ~/prints/headset --size-mm 190
```

```
~/prints/headset/
  summary.md            final verdict, what changed, what was only flagged, assumptions
  report.md  report.json     the file as received
  viewer.html           3D view, defects in red (one file, works offline)
  fix-log.json  compare.md   every repair step; before -> after counts
  fixed/                the repaired mesh with its own report and viewer
  print/                the repaired mesh in its print orientation (STL, 3MF)
  slicer/               the slicer's own words, G-code, layer paths
```

Stages can be run one at a time: `check`, `fix` (`--plan` lists the changes
without making them; `--rebuild` adds the rebuild, `--join MM` ties loose pieces to it with a strut), `print`, `slice`, `view`. Exit code `2` means a FAIL
remains.

## Limits

- The thin-wall result is an estimate from 4000 sampled rays, not a measurement.
- Self-intersecting faces are not detected.
- Bed contact and narrow necks are rules of thumb. They have not been compared
  with real prints yet.
- Rules are for FDM printing. No resin or multi-material rules.
- Repair is deliberately small: drop degenerate and duplicate faces, remove
  small floating pieces, turn inside-out faces, close small holes. Large holes,
  large floating pieces, pieces that pass through each other and thin walls
  are flagged, not changed.
- `--rebuild` fills hollows, thickens very thin parts to about two grid steps,
  drops colours and loses detail finer than its grid
  (`--voxel-mm`, by default the nozzle width). It cannot close a
  large opening, except an open underside with `--close-base`. A 150 mm model
  took one to three minutes and up to about 3.5 GB of memory.
- Inside-out faces are only detected on closed shells.
- Tested up to about 400,000 faces (well under a minute, about 2 GB of memory
  with `embreex`). When a mesh probably does not fit in memory the tool stops
  first and says so; `--simplify N` checks a copy with fewer faces.
- A slicer writing G-code is not a promise that the print succeeds. The tool
  reports what the slicer said and never calls a model "printable".

## Licence

MIT. Third-party software: [THIRD_PARTY.md](THIRD_PARTY.md).
