"""Conservative repair. Fixed order, everything logged, nothing that changes the body's shape.

Steps: drop_faces, remove_floaters, unify_winding, fill_holes. (Coincident vertices are merged
when the file is read, for the first check as well, so that is not a repair step.)
Never done by these steps: thickening walls, scaling, remeshing, joining shells.
apply_rebuild is separate, changes the shape and only runs when the user asked for it.
"""
import numpy as np
import trimesh

from . import checks as checks_mod

STEPS = ("drop_faces", "remove_floaters", "unify_winding", "fill_holes")
STRUT_MM = 5.0                 # wider than the narrowest neck the check accepts
REQUIRED = ("drop_faces",)     # the later steps work on the mesh without degenerate and duplicate faces
HOLE_PIECE_FACES = 4           # a hole is closed only when its piece has this many faces per hole edge
SUGGESTIONS = {
    "units": "confirm the real size and run again with --units or --size-mm",
    "open_edges": "hole too large to close safely; not changed. Close it in a modelling tool or regenerate the model",
    "nonmanifold_edges": "not changed. Faces share an edge three ways; remodel that junction",
    "shells": "not changed. A small gap can be bridged with a strut (--rebuild --join MM); otherwise remove the piece or "
              "connect it in a modelling tool, or regenerate the model",
    "winding": "not changed. Faces disagree on which side is out and could not be made consistent",
    "degenerate_faces": "not changed",
    "duplicate_faces": "not changed",
    "thin_walls": "not changed. Thickness is a design decision: thicken the wall in a modelling tool, print larger, "
                  "or use a smaller nozzle",
    "overhang": "not changed. Supports will be needed, or redesign the overhanging area",
    "bed_contact": "not changed. Use a brim or raft, give it a flat base (--rebuild --close-base), or choose another pose",
    "narrow_necks": "not changed. Thicken the neck in a modelling tool, print larger, or print the parts separately",
    "bed_fit": "not changed. Print smaller, split the model, or use a larger printer",
}


def _r(values):
    return [round(float(v), 3) for v in values]


def _mesh(vertices, faces):
    return trimesh.Trimesh(np.asarray(vertices), np.asarray(faces, dtype=np.int64), process=False)


def _drop_faces(mesh):
    deg = checks_mod.degenerate_mask(mesh)
    dup = checks_mod.duplicate_mask(mesh) & ~deg
    keep = ~(deg | dup)
    return _mesh(mesh.vertices, mesh.faces[keep]), {
        "action": "drop", "count": int((~keep).sum()),
        "items": [{"degenerate": int(deg.sum()), "duplicate": int(dup.sum())}], "flagged": []}


def _remove_floaters(mesh, profile):
    entry = checks_mod.check_shells(mesh, profile)
    if not entry["floatingShells"]:
        return mesh, {"action": "remove", "count": 0, "items": [], "flagged": []}
    shells = checks_mod.shell_labels(mesh)
    limit = profile["floaterMaxRatio"]
    body = mesh.vertices[np.unique(mesh.faces[shells[0]])]
    body_diag = float(np.linalg.norm(np.ptp(body, axis=0)))
    groups = {}
    for shell, cluster in zip(entry["floatingShells"], entry["floatingClusters"]):
        groups.setdefault(cluster, []).append(shell)
    drop = np.zeros(len(mesh.faces), bool)
    removed, flagged = [], []
    for members in groups.values():           # pieces that touch each other go or stay together
        faces = np.concatenate([shells[i] for i in members])
        pts = mesh.vertices[np.unique(mesh.faces[faces])]
        size = np.ptp(pts, axis=0)
        ratio = float(np.linalg.norm(size)) / body_diag if body_diag else 1.0
        item = {"centerMm": _r((pts.max(axis=0) + pts.min(axis=0)) / 2), "sizeMm": _r(size),
                "faces": int(len(faces)), "pieces": len(members), "ratio": round(ratio, 4)}
        if ratio < limit:
            drop[faces] = True
            removed.append(item)
        else:
            flagged.append({**item, "reason": f"larger than {limit:g} of the body's diagonal; left in place"})
    count = sum(i["pieces"] for i in removed)
    out = _mesh(mesh.vertices, mesh.faces[~drop])
    out.remove_unreferenced_vertices()
    return out, {"action": "remove", "count": count, "items": removed, "flagged": flagged}


def _unify_winding(mesh):
    before = mesh.faces.copy()
    out = _mesh(mesh.vertices, mesh.faces)
    try:
        if not out.is_winding_consistent:      # needs several times the memory of everything else
            trimesh.repair.fix_winding(out)
    except Exception:
        out = _mesh(mesh.vertices, before)
    faces = np.asarray(out.faces).copy()
    out = _mesh(mesh.vertices, faces)
    inverted = 0
    shells = checks_mod.shell_labels(out)
    for shell, role in zip(shells, checks_mod.shell_roles(out, shells)):
        if role == "inverted":            # a cavity (inside-out shell inside a solid) is left as it is
            faces[shell] = faces[shell][:, ::-1]
            inverted += 1
    out = _mesh(mesh.vertices, faces)
    flipped = int((faces != before).any(axis=1).sum())
    return out, {"action": "flip", "count": flipped, "items": [{"shellsTurnedInsideOut": inverted}] if flipped else [],
                 "flagged": []}


def _fill_holes(mesh, profile):
    loops = checks_mod.boundary_loops(mesh)
    if not loops:
        return mesh, {"action": "fill", "count": 0, "items": [], "flagged": []}
    shells = checks_mod.shell_labels(mesh)
    body = mesh.vertices[np.unique(mesh.faces[shells[0]])]
    max_perimeter = profile["holeMaxPerimeterRatio"] * float(np.linalg.norm(np.ptp(body, axis=0)))
    vertex_faces = np.zeros(len(mesh.vertices), dtype=int)     # faces in the piece each vertex belongs to
    for faces in shells:
        vertex_faces[np.unique(mesh.faces[faces])] = len(faces)
    # direction of each boundary edge inside the face that owns it
    f = mesh.faces
    directed = np.vstack([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    owner = {(min(a, b), max(a, b)): (a, b) for a, b in directed.tolist()}
    vertices, new_faces = [mesh.vertices], []
    n = len(mesh.vertices)
    filled, flagged = [], []
    for loop in loops:
        pts = mesh.vertices[np.unique(loop)]
        perimeter = float(np.linalg.norm(mesh.vertices[loop[:, 0]] - mesh.vertices[loop[:, 1]], axis=1).sum())
        item = {"centerMm": _r(pts.mean(axis=0)), "edges": int(len(loop)), "perimeterMm": round(perimeter, 3)}
        simple = bool((np.bincount(loop.ravel())[np.unique(loop)] == 2).all())
        if not simple:
            flagged.append({**item, "reason": "the boundary is not a single simple loop; left open"})
        elif vertex_faces[loop[0, 0]] < HOLE_PIECE_FACES * len(loop):
            flagged.append({**item, "reason": "the hole is most of its piece (an open flake, not a hole in a "
                                              "solid); left open"})
        elif len(loop) > profile["holeMaxEdges"] or perimeter > max_perimeter:
            flagged.append({**item, "reason": f"larger than the limit ({profile['holeMaxEdges']} edges, "
                                              f"{max_perimeter:.2f} mm perimeter); left open"})
        else:
            dirs = [owner[(min(a, b), max(a, b))] for a, b in loop.tolist()]
            if len(loop) == 3:
                a, b = dirs[0]
                c = next(v for v in np.unique(loop) if v not in (a, b))
                new_faces.append([b, a, int(c)])
            else:
                vertices.append(pts.mean(axis=0)[None, :])
                new_faces += [[b, a, n] for a, b in dirs]
                n += 1
            filled.append(item)
    if not new_faces:
        return mesh, {"action": "fill", "count": 0, "items": [], "flagged": flagged}
    out = _mesh(np.vstack(vertices), np.vstack([mesh.faces, np.asarray(new_faces, dtype=np.int64)]))
    return out, {"action": "fill", "count": len(filled), "items": filled, "flagged": flagged}


def apply_fix(mesh, profile, skip=()):
    """Return (repaired mesh, log steps). mesh: as loaded (already welded); it is not modified."""
    unknown = sorted(set(skip) - set(STEPS))
    if unknown:
        from .errors import ModelError
        raise ModelError(f"--skip: unknown step(s) {', '.join(unknown)}; steps are {', '.join(STEPS)}")
    held = sorted(set(skip) & set(REQUIRED))
    if held:
        from .errors import ModelError
        raise ModelError(f"--skip: {', '.join(held)} cannot be skipped; the later steps need it")
    current = _mesh(mesh.vertices.copy(), mesh.faces.copy())
    log = []
    runners = {"drop_faces": lambda m: _drop_faces(m), "remove_floaters": lambda m: _remove_floaters(m, profile),
               "unify_winding": lambda m: _unify_winding(m), "fill_holes": lambda m: _fill_holes(m, profile)}
    for name in STEPS:
        if name in skip:
            log.append({"step": name, "action": "skipped", "count": 0, "items": [], "flagged": []})
            continue
        faces_before = len(current.faces)
        current, entry = runners[name](current)
        log.append({"step": name, **entry, "facesBefore": faces_before, "facesAfter": int(len(current.faces))})
    if "fill_holes" not in skip and log[-1]["count"]:
        current, again = _unify_winding(current)   # make the new faces agree with their neighbours
        log[-1]["windingRecheckFlipped"] = again["count"]
    return current, log


def _join(mesh, profile, max_gap, voxel_mm):
    """Tie loose pieces to the body with a round strut where the gap is at most max_gap mm, nearest first."""
    from scipy.spatial import cKDTree
    entry = checks_mod.check_shells(checks_mod.clean(mesh), profile)
    shells = checks_mod.shell_labels(checks_mod.clean(mesh))
    base = checks_mod.clean(mesh)
    loose = {}
    for shell, cluster in zip(entry["floatingShells"], entry["floatingClusters"]):
        loose.setdefault(cluster, []).append(shell)

    def points(ids):
        part = _mesh(base.vertices, base.faces[np.concatenate([shells[i] for i in ids])])
        part.remove_unreferenced_vertices()
        dots, _ = trimesh.sample.sample_surface(part, 20_000, seed=0)
        return np.vstack([dots, part.vertices])

    floating = set(entry["floatingShells"])
    body = points([i for i in range(len(shells)) if i not in floating])
    pieces = {k: points(ids) for k, ids in loose.items()}
    struts, items, flagged = [], [], []
    while pieces:
        tree = cKDTree(body)
        best = {k: tree.query(p) for k, p in pieces.items()}
        key = min(best, key=lambda k: best[k][0].min())
        dist, near = best[key]
        i = int(dist.argmin())
        start, end, gap = body[near[i]], pieces[key][i], float(dist[i])
        size = np.ptp(pieces[key], axis=0)
        item = {"centerMm": _r((start + end) / 2), "gapMm": round(gap, 3), "sizeMm": _r(size)}
        if gap > max_gap:
            flagged += [{**item, "reason": f"the gap is over {max_gap:g} mm; not joined"}]
            del pieces[key]
            continue
        radius = max(STRUT_MM / 2 if size.min() > 2 * STRUT_MM else size.min() / 4, 1.5 * voxel_mm)
        way = (end - start) / gap if gap > 1e-6 else np.array([0.0, 0.0, 1.0])
        strut = trimesh.creation.cylinder(radius=radius, segment=[start - way * radius, end + way * radius], sections=24)
        struts.append(strut)
        items.append({**item, "strutMm": round(2 * radius, 3)})
        body = np.vstack([body, pieces.pop(key)])
    out = trimesh.util.concatenate([_mesh(mesh.vertices, mesh.faces), *struts]) if struts else mesh
    return _mesh(out.vertices, out.faces), {"step": "join", "action": "strut", "count": len(items), "items": items,
                                            "flagged": flagged, "facesBefore": len(mesh.faces), "facesAfter": len(out.faces)}


def apply_rebuild(mesh, profile, voxel_mm, skip=(), seal=None, base_mm=None, join_mm=None):
    """Rebuild as one closed solid (see rebuild.py). Returns (mesh, log steps)."""
    from .rebuild import rebuild
    joined = []
    if join_mm is not None:
        mesh, step = _join(mesh, profile, join_mm, voxel_mm)
        joined = [step]
    before = len(mesh.faces)
    out, info = rebuild(mesh, voxel_mm, seal, base_mm)
    log = joined + [{"step": "rebuild", "action": "rebuild", "count": 1, "items": [info], "flagged": [],
            "facesBefore": before, "facesAfter": int(len(out.faces))}]
    if "remove_floaters" not in skip:           # specks that only separate once the inside is gone
        n = len(out.faces)
        out, entry = _remove_floaters(out, profile)
        if entry["count"] or entry["flagged"]:
            log.append({"step": "remove_floaters", **entry, "facesBefore": n, "facesAfter": int(len(out.faces))})
    return out, log
