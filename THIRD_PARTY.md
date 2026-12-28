# Third-party software

printable-gate is MIT licensed. It uses, but does not include, the following.

| software | use | licence |
| --- | --- | --- |
| trimesh | mesh loading, export, ray queries | MIT |
| NumPy, SciPy | arrays, graph components, nearest-neighbour search | BSD-3-Clause |
| NetworkX | graph helpers used by trimesh | BSD-3-Clause |
| Rtree / libspatialindex | spatial index used by trimesh | MIT |
| lxml | 3MF export | BSD-3-Clause |
| scikit-image | marching cubes for `--rebuild` | BSD-3-Clause |
| fast-simplification | fewer faces after `--rebuild` | MIT |
| embreex / Embree (optional) | faster rays for the thin-wall estimate | Apache-2.0 |
| PrusaSlicer (optional, external program) | the slicer stage; started as a separate program, never linked or bundled | AGPL-3.0 |

`skills/printable-gate/assets/viewer/viewer.bundle.js` includes three.js
(MIT, Copyright 2010-2026 three.js authors; https://github.com/mrdoob/three.js/blob/dev/LICENSE).
Its copyright and licence notice is kept at the end of that file.
