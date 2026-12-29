"""Thin-wall ESTIMATE: rays shot straight inward from surface samples.

A sample counts as a wall only when the ray leaves the solid through a face that
points the other way (a real wall has two opposite sides); leaving through a
neighbouring face at a sharp edge is not a wall. Rays that never land are ignored,
so on an open mesh the estimate is weaker. Nothing here is a measurement.
"""
import numpy as np
import trimesh
from .rays import Caster, ENGINE
from .slicer import LAYER_HEIGHT_MM

SAMPLES = 4000
RAY_NUDGE_MM = 1e-3
OPPOSITE_DOT = -0.5      # the far face must point at least this much the other way
FLAG_SHARE = 0.005       # share of wall samples below a limit that sets the status
CLUSTER_MM = 2.0
LYING_COS = 0.9          # a skin this close to level is built from layers, not from lines beside each other
MIN_LAYERS = 2           # a lying skin of fewer layers than this is reported
MAX_LOCATIONS = 50


def measure(mesh, samples=SAMPLES):
    """(points, source face index, thickness) of the samples whose inward ray left the solid.

    Every crossing along the ray is an entry or an exit (by the face's direction). The number
    of solids the ray starts in is exits minus entries over the whole ray; the wall ends at the
    exit that brings that number to zero. So a part pushed into another is not read as a wall,
    and a cavity modelled as its own inside-out shell is. When the count does not work out
    (open or inconsistent mesh) the first opposite-facing hit is used instead.
    """
    empty = np.zeros((0, 3)), np.zeros(0, int), np.zeros(0)
    if len(mesh.faces) == 0 or mesh.area <= 0:
        return empty
    points, face = trimesh.sample.sample_surface(mesh, samples, seed=0)
    normals = mesh.face_normals[face]
    origins, directions = points - normals * RAY_NUDGE_MM, -normals
    hits, ray, tri = Caster(mesh).hits(origins, directions)
    if len(ray) == 0:
        return empty
    dist = np.einsum("ij,ij->i", hits - origins[ray], directions[ray]) + RAY_NUDGE_MM
    facing = np.einsum("ij,ij->i", mesh.face_normals[tri], directions[ray])
    keep = (dist > 2 * RAY_NUDGE_MM) & (tri != face[ray])
    ray, dist, facing = ray[keep], dist[keep], facing[keep]
    order = np.lexsort((dist, ray))
    ray, dist, facing = ray[order], dist[order], facing[order]
    sign = np.where(facing > 0, 1, -1)                      # +1 leaves a solid, -1 enters one
    n = len(points)
    inside = np.bincount(ray, weights=sign, minlength=n)     # solids the ray starts in
    starts = np.searchsorted(ray, np.arange(n))
    running = np.cumsum(sign)
    before = np.concatenate([[0], running])[starts[ray]]     # running total before this ray's first hit
    left = inside[ray] - (running - before)                  # solids still around the ray after this hit
    thickness = np.full(n, np.nan)
    opposite = facing > -OPPOSITE_DOT                         # the far face points away from the near one
    # counted path: the first exit that leaves every solid ends the wall, and only if it faces away
    # (an exit through a neighbouring face at a sharp edge is not a wall)
    ends = np.nonzero((inside[ray] > 0) & (left == 0) & (sign == 1))[0]
    if len(ends):
        _, first = np.unique(ray[ends], return_index=True)
        ends = ends[first]
        ends = ends[opposite[ends]]
        thickness[ray[ends]] = dist[ends]
    # fallback for rays whose count does not work out (open or inconsistent mesh)
    loose = np.nonzero((inside[ray] <= 0) & opposite)[0]
    if len(loose):
        _, first = np.unique(ray[loose], return_index=True)
        thickness[ray[loose[first]]] = dist[loose[first]]
    ok = np.isfinite(thickness)
    return points[ok], face[ok], thickness[ok]


def _limits(mesh, faces, profile, transform):
    """(FAIL limit, WARN limit, lying) per sample. A lying skin is judged by layers, a standing wall by the nozzle."""
    lying = np.zeros(len(faces), bool)
    if transform is not None and len(faces):
        lying = np.abs(mesh.face_normals[faces] @ np.asarray(transform)[2, :3]) > LYING_COS
    return (np.where(lying, LAYER_HEIGHT_MM, profile["nozzleMm"]) - 1e-6,
            np.where(lying, MIN_LAYERS * LAYER_HEIGHT_MM, profile["minWallMm"]) - 1e-6, lying)


def thin_samples(mesh, profile, transform=None, samples=SAMPLES):
    """(points, faces, thickness) of the samples below their WARN limit. Used by the overlay."""
    points, faces, thick = measure(mesh, samples)
    keep = thick < _limits(mesh, faces, profile, transform)[1]
    return points[keep], faces[keep], thick[keep]


def thin_walls(mesh, profile, samples=SAMPLES, open_mesh=False, turned=False, transform=None):
    points, faces, thick = measure(mesh, samples)
    note = "estimate from inward rays at surface samples, not a measurement"
    if open_mesh:
        note += "; mesh is open; rays can escape, so this estimate is less reliable"
    if turned:
        note += "; face directions were wrong in the file, so this was measured on a copy with face directions made consistent"
    base = {"estimated": True, "rayEngine": ENGINE, "samples": int(len(thick)), "minWallMm": profile["minWallMm"],
            "nozzleMm": profile["nozzleMm"]}
    if len(thick) == 0:
        return {"status": "not_checked", "count": 0, "total": 0, "locations": [], "p5Mm": None,
                "shareBelowMin": 0.0, "shareBelowNozzle": 0.0,
                "note": note + "; no wall could be measured", **base}
    fail_at, warn_at, lying = _limits(mesh, faces, profile, transform)
    below_min = float((thick < warn_at).mean())
    below_nozzle = float((thick < fail_at).mean())
    if (lying & (thick < profile["minWallMm"])).any():
        note += (f"; skins that lie flat in the print pose were judged by layers: under {MIN_LAYERS} layers of "
                 f"{LAYER_HEIGHT_MM:g} mm is reported")
    status = "FAIL" if below_nozzle >= FLAG_SHARE else ("WARN" if below_min >= FLAG_SHARE else "PASS")
    locations, seen = [], set()
    if status != "PASS":
        for i in np.argsort(thick, kind="stable"):
            if thick[i] >= warn_at[i]:
                continue
            cell = tuple(np.floor(points[i] / CLUSTER_MM).astype(int))
            if cell in seen:
                continue
            seen.add(cell)
            locations.append({"centerMm": [round(float(v), 3) for v in points[i]],
                              "thicknessMm": round(float(thick[i]), 3)})
    return {"status": status, "count": len(locations), "total": len(locations),
            "locations": locations[:MAX_LOCATIONS], "p5Mm": round(float(np.percentile(thick, 5)), 3),
            "shareBelowMin": round(below_min, 4), "shareBelowNozzle": round(below_nozzle, 4),
            "note": note + ("; count is the number of thin spots (2 mm cells)" if locations else ""), **base}


def analysis_mesh(mesh, checks):
    """The mesh to measure walls on: a copy with face directions unified when the file's are wrong.

    Face order is kept, so face indices mean the same in both.
    """
    if checks["winding"]["status"] == "PASS":
        return mesh
    from .fix import _unify_winding
    return _unify_winding(mesh)[0]


def checks(mesh, profile, open_mesh=False, turned=False, transform=None):
    """mesh: analysis_mesh(...) of the cleaned mesh; transform: 4x4 into the print pose."""
    return {"thin_walls": thin_walls(mesh, profile, open_mesh=open_mesh, turned=turned, transform=transform)}
