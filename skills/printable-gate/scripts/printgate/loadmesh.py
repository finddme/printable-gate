"""Read STL / OBJ / GLB into one welded triangle mesh in millimetres, Z up.

Nothing is repaired here. Faces keep their order; coincident vertices are welded
(needed for any topology check, since STL stores three vertices per face).
"""
from pathlib import Path

import numpy as np
import trimesh

from .errors import ModelError
from .profile import DEFAULTS

UNIT_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4}
FORMATS = {".stl", ".obj", ".glb"}
Y_UP_TO_Z_UP = np.array([[1, 0, 0, 0], [0, 0, -1, 0], [0, 1, 0, 0], [0, 0, 0, 1]], dtype=float)


def weld(vertices, faces, tol):
    """Merge vertices that fall in the same tol-sized grid cell. Positions are not averaged."""
    keys = np.round(np.asarray(vertices) / tol).astype(np.int64)
    _, first, inverse = np.unique(keys, axis=0, return_index=True, return_inverse=True)
    return np.asarray(vertices)[first], inverse.ravel()[np.asarray(faces)]


def _combined(path):
    try:
        loaded = trimesh.load(str(path), process=False)
    except Exception as e:
        raise ModelError(f"{path}: cannot read mesh ({e})") from e
    if isinstance(loaded, trimesh.Scene):
        parts = [g for g in loaded.dump(concatenate=False) if isinstance(g, trimesh.Trimesh)]
    else:
        parts = [loaded] if isinstance(loaded, trimesh.Trimesh) else []
    parts = [p for p in parts if len(p.faces)]
    if not parts:
        raise ModelError(f"{path}: no triangles found (a point cloud or an empty file cannot be checked)")
    vertices, faces, offset = [], [], 0
    for p in parts:
        vertices.append(np.asarray(p.vertices, dtype=float))
        faces.append(np.asarray(p.faces, dtype=np.int64) + offset)
        offset += len(p.vertices)
    return np.vstack(vertices), np.vstack(faces)


def load(path, units=None, size_mm=None, weld_tol_mm=DEFAULTS["weldTolMm"]):
    """Return (mesh in mm, units block). units: mm|cm|m|in. size_mm: longest side in mm."""
    path = Path(path)
    if units is not None and size_mm is not None:
        raise ModelError("give either --units or --size-mm, not both")
    if units is not None and units not in UNIT_MM:
        raise ModelError(f"--units: {units!r} is not one of {', '.join(UNIT_MM)}")
    if size_mm is not None and not (np.isfinite(size_mm) and size_mm > 0):
        raise ModelError("--size-mm: must be a positive number")
    if not path.is_file():
        raise ModelError(f"{path}: file not found")
    ext = path.suffix.lower()
    if ext not in FORMATS:
        raise ModelError(f"{path}: unsupported format {ext or '(none)'}; use STL, OBJ or GLB")
    vertices, faces = _combined(path)
    if not np.isfinite(vertices).all():
        raise ModelError(f"{path}: vertex coordinates contain NaN or infinity")
    if ext == ".glb":
        vertices = vertices @ Y_UP_TO_Z_UP[:3, :3].T
    extent = vertices.max(axis=0) - vertices.min(axis=0)
    if extent.max() <= 0:
        raise ModelError(f"{path}: the mesh has no size")

    if size_mm is not None:
        scale, unit, source, size_source = float(size_mm) / float(extent.max()), None, "size-mm", "user"
    elif units is not None:
        scale, unit, source, size_source = UNIT_MM[units], units, "user", None
    elif ext == ".glb":
        scale, unit, source, size_source = UNIT_MM["m"], "m", "file format", None
    else:
        scale, unit, source, size_source = 1.0, "mm", "assumed", None
    vertices = vertices * scale
    raw_vertices = len(vertices)
    vertices, faces = weld(vertices, faces, weld_tol_mm)
    mesh = trimesh.Trimesh(vertices, faces, process=False)
    info = {
        "unit": unit, "source": source, "scale": float(scale),
        "sizeMm": [round(float(v), 4) for v in mesh.extents], "sizeSource": size_source,
        "upAxis": "Y (file format), turned to Z" if ext == ".glb" else "Z (assumed)",
        "userGaveSize": units is not None or size_mm is not None,
        "verticesInFile": int(raw_vertices),
    }
    return mesh, info


def simplify(mesh, faces):
    """(mesh with at most about this many faces, what to tell the user or None when it was small enough)."""
    if faces < 1000:
        raise ModelError("--simplify: must be at least 1000 faces")
    before = len(mesh.faces)
    if before <= faces:
        return mesh, None
    import fast_simplification
    v, f = fast_simplification.simplify(mesh.vertices.astype(np.float32), mesh.faces.astype(np.int32), target_count=int(faces))
    out = trimesh.Trimesh(np.asarray(v, dtype=float), np.asarray(f, dtype=np.int64), process=False)
    return out, (f"mesh: simplified from {before:,} to {len(out.faces):,} faces before the first check (--simplify); "
                 "results describe that copy, and small defects may have changed")


def assumptions(units):
    lines = []
    if units["source"] == "assumed":
        lines.append(f"units: {units['unit']} (assumed)")
    elif units["source"] == "file format":
        lines.append(f"units: {units['unit']} (from the file format; the real size was not confirmed)")
    if units["upAxis"].endswith("(assumed)"):
        lines.append("up axis: Z (assumed)")
    return lines
