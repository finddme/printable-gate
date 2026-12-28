"""Print orientation, overhang and bed fit (adapted from sketch-to-cad's print check)."""
import math

import numpy as np
import trimesh

CANDIDATES = 6
CONTACT_TOL_MM = 1e-3
TIE_TOL = 1e-6
OVERHANG_WARN_RATIO = 0.1
AIR_START_MIN_MM = 1.0        # a part that joins supported material sooner than this is a bump, not a start
ON_BED_MM = 0.3
MAX_LOCATIONS = 50
RZ90 = np.array([[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]])


def _pose(mesh, rotation, overhang_deg):
    """(4x4 onto z = 0, overhang area, bed-contact area, extents) for one rotation, without copying the mesh."""
    v = mesh.vertices @ rotation.T
    nz = mesh.face_normals @ rotation[2]
    lo, hi = v.min(axis=0), v.max(axis=0)
    top = v[:, 2][mesh.faces].max(axis=1)
    on_bed = top <= lo[2] + CONTACT_TOL_MM
    area = mesh.area_faces
    steep = nz < -math.sin(math.radians(overhang_deg))
    t = np.eye(4)
    t[:3, :3] = rotation
    t[:3, 3] = -lo
    return t, float(area[steep & ~on_bed].sum()), float(area[(nz < -0.999) & on_bed].sum()), hi - lo


def overhang_ratio(mesh, overhang_deg):
    total = float(mesh.area)
    return _pose(mesh, np.eye(3), overhang_deg)[1] / total if total > 0 else 0.0


def air_starts(mesh):
    """Places where a part begins with nothing under it, in this pose: [{"centerMm", "heightMm"}], tallest first.

    Going up from the bed, every local low point of the surface starts a new part.
    It counts when the solid is above it (not the floor of a pit or hollow), it is
    off the bed, and it rises at least AIR_START_MIN_MM before it meets another part.
    """
    v, z = mesh.vertices, mesh.vertices[:, 2]
    if not len(v) or not len(mesh.faces):
        return []
    rank = np.empty(len(v), dtype=np.int64)
    rank[np.argsort(z, kind="stable")] = np.arange(len(v))
    height = np.sort(z, kind="stable")
    edges = np.sort(rank[mesh.edges_unique], axis=1)
    edges = edges[np.argsort(edges[:, 1], kind="stable")]
    parent = list(range(len(v)))                 # the root of a part is its lowest vertex

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    top = {}                                     # low point -> height where it met a lower part
    for lo, hi in edges.tolist():
        a, b = root(lo), root(hi)
        if a != b:
            a, b = min(a, b), max(a, b)
            parent[b] = a
            if b != hi:
                top[b] = float(height[hi])
    used = np.zeros(len(v), dtype=bool)
    used[edges.ravel()] = True
    crest = {}
    for i in np.nonzero(used)[0].tolist():       # parts that never meet another one: up to their highest vertex
        crest[root(i)] = float(height[i])
    top.update(crest)
    vertex = np.empty(len(v), dtype=np.int64)
    vertex[rank] = np.arange(len(v))
    down = mesh.vertex_normals[:, 2] < 0
    out = [{"centerMm": [round(float(c), 3) for c in v[vertex[i]]], "heightMm": round(t - float(height[i]), 3)}
           for i, t in top.items()
           if t - height[i] >= AIR_START_MIN_MM and height[i] - height[0] > ON_BED_MM and down[vertex[i]]]
    return sorted(out, key=lambda s: -s["heightMm"])


def fits(extents, bed_mm):
    return bool(all(e <= b + TIE_TOL for e, b in zip(extents, bed_mm)))


def best_orientation(mesh, overhang_deg, bed_mm=None):
    """4x4 matrix putting the mesh on z = 0 with the least overhang area.

    Candidates: the as-given pose, plus each of the six largest convex-hull face
    directions turned down, each also turned 90 degrees about Z. Poses that fit
    the bed win over ones that do not; ties go to the larger bed contact.
    """
    rotations = [np.eye(3)]
    try:
        hull = mesh.convex_hull
        keys, inverse = np.unique(np.round(hull.face_normals, 3), axis=0, return_inverse=True)
        areas = np.bincount(inverse.ravel(), weights=hull.area_faces)
        for i in np.argsort(-areas)[:CANDIDATES]:
            normal = keys[i] / np.linalg.norm(keys[i])
            down = trimesh.geometry.align_vectors(normal, [0, 0, -1])[:3, :3]
            rotations += [down, RZ90 @ down]
    except Exception:
        pass   # a flat or degenerate mesh has no hull; keep the pose as given
    best = None
    scored = [_pose(mesh, r, overhang_deg) for r in rotations]
    pool = [c for c in scored if bed_mm is None or fits(c[3], bed_mm)] or scored
    for c in pool:
        if best is None or c[1] < best[1] - TIE_TOL or (abs(c[1] - best[1]) <= TIE_TOL and c[2] > best[2]):
            best = c
    return best[0]


def oriented(mesh, profile):
    if profile.get("keepPose"):        # a base was made for it to stand on
        t = _pose(mesh, np.eye(3), profile["overhangDeg"])[0]
    else:
        t = best_orientation(mesh, profile["overhangDeg"], profile["bedMm"])
    moved = mesh.copy()
    moved.apply_transform(t)
    return moved, t


def checks(mesh, profile, turned=False):
    moved, t = oriented(mesh, profile)
    ratio = overhang_ratio(moved, profile["overhangDeg"])
    pose = "standing on its closed base" if profile.get("keepPose") else "in the best orientation found"
    starts = air_starts(moved)
    back = np.linalg.inv(t)                      # locations are given in the pose of the checked file, like every other check
    places = [{**s, "centerMm": [round(float(c), 3) for c in (back @ [*s["centerMm"], 1.0])[:3]]} for s in starts]
    supports = bool(starts) or ratio > OVERHANG_WARN_RATIO
    why = f"{ratio * 100:.0f}% of the surface overhangs past {profile['overhangDeg']} degrees {pose}" if ratio > OVERHANG_WARN_RATIO else ""
    if starts:
        why += ("; " if why else "") + f"{len(starts)} place{'s' if len(starts) > 1 else ''} start{'' if len(starts) > 1 else 's'} in mid-air {pose}"
    size = [round(float(e), 3) for e in moved.extents]
    ok = fits(moved.extents, profile["bedMm"])
    transform = [[round(float(v), 6) for v in row] for row in t]
    return {
        "overhang": {"status": "WARN" if supports else "PASS", "count": len(starts), "total": len(starts),
                     "locations": places[:MAX_LOCATIONS], "ratio": round(ratio, 4),
                     "ratioAsGiven": round(overhang_ratio(mesh, profile["overhangDeg"]), 4),
                     "note": (f"{why}; supports will be needed" if supports
                              else f"no part starts in mid-air and little overhang, {pose}")
                             + ("; measured on a copy with face directions made consistent" if turned else "")},
        "bed_fit": {"status": "PASS" if ok else "WARN", "count": 0, "total": 0, "locations": [],
                    "sizeMm": size, "transform": transform,
                    "note": "" if ok else f"{' x '.join(f'{s:g}' for s in size)} mm does not fit the "
                                          f"{' x '.join(f'{b:g}' for b in profile['bedMm'])} mm bed"},
    }
