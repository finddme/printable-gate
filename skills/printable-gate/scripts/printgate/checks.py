"""Deterministic geometry checks. Each returns {status, count, total, locations, note, ...}."""
import numpy as np
import trimesh
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

MAX_LOCATIONS = 50
PRECISE_SHELLS = 5000  # face direction is classified for this many shells (largest first)
NOT_CHECKED = {               # always listed, so that a PASS does not look like more than it is
    "self_intersection": "this version does not look for faces that cut through each other",
    "part_gaps": "gaps between parts that should move or come apart are not measured; they may fuse",
    "print_process": "nothing here covers material, temperature, shrinkage, first layer adhesion or real strength",
}
ORDER = {"PASS": 0, "WARN": 1, "FAIL": 2}


def _entry(status, count=0, locations=(), note="", **extra):
    locations = list(locations)
    return {"status": status, "count": int(count), "total": len(locations),
            "locations": locations[:MAX_LOCATIONS], "note": note, **extra}


def _r(values, digits=3):
    return [round(float(v), digits) + 0.0 for v in values]   # + 0.0 turns -0.0 into 0.0


# ---- face bookkeeping --------------------------------------------------------

def degenerate_mask(mesh):
    f = mesh.faces
    repeated = (f[:, 0] == f[:, 1]) | (f[:, 1] == f[:, 2]) | (f[:, 0] == f[:, 2])
    return repeated | (mesh.area_faces <= 1e-12)


def duplicate_mask(mesh):
    """True for every repeat of an earlier face (same three vertices, any order)."""
    key = np.sort(mesh.faces, axis=1)
    _, first = np.unique(key, axis=0, return_index=True)
    mask = np.ones(len(key), bool)
    mask[first] = False
    return mask


def clean(mesh):
    """The mesh without degenerate and duplicate faces: the basis of every topology check."""
    keep = ~(degenerate_mask(mesh) | duplicate_mask(mesh))
    out = trimesh.Trimesh(mesh.vertices, mesh.faces[keep], process=False)
    out.remove_unreferenced_vertices()
    return out


def edge_use(mesh):
    """(unique undirected edges (n, 2), number of faces using each)."""
    f = mesh.faces
    edges = np.sort(np.vstack([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]), axis=1)
    return np.unique(edges, axis=0, return_counts=True)


def boundary_loops(mesh):
    """Open boundaries as a list of (n, 2) vertex-index edge arrays, one per connected loop."""
    edges, counts = edge_use(mesh)
    open_edges = edges[counts == 1]
    if len(open_edges) == 0:
        return []
    n = len(mesh.vertices)
    graph = coo_matrix((np.ones(len(open_edges)), (open_edges[:, 0], open_edges[:, 1])), shape=(n, n))
    _, labels = connected_components(graph, directed=False)
    groups = labels[open_edges[:, 0]]
    return [open_edges[groups == g] for g in np.unique(groups)]


def shell_labels(mesh):
    """Face-index arrays of the connected shells (faces joined by a shared edge), largest area first."""
    groups = trimesh.graph.connected_components(mesh.face_adjacency, nodes=np.arange(len(mesh.faces)), min_len=1)
    area = mesh.area_faces
    return sorted((np.asarray(g) for g in groups), key=lambda g: -float(area[g].sum()))


# ---- checks ------------------------------------------------------------------

def check_units(mesh, profile, units):
    size = np.sort(mesh.extents)
    bed = np.sort(np.asarray(profile["bedMm"], dtype=float))
    odd = size[-1] < 10 or bool((size > bed + 1e-6).any())
    if units.get("userGaveSize") or not odd:
        return _entry("PASS", sizeMm=_r(mesh.extents), note="")
    return _entry("WARN", sizeMm=_r(mesh.extents),
                  note="the size was not given and looks unlikely for a print; confirm the real size "
                       "(--units or --size-mm). Wall, bed and slicer results depend on it")


def check_open_edges(mesh):
    loops = boundary_loops(mesh)
    v = mesh.vertices
    locations = []
    for loop in loops:
        length = np.linalg.norm(v[loop[:, 0]] - v[loop[:, 1]], axis=1)
        locations.append({"centerMm": _r(v[np.unique(loop)].mean(axis=0)), "edges": int(len(loop)),
                          "perimeterMm": round(float(length.sum()), 3)})
    locations.sort(key=lambda l: -l["perimeterMm"])
    edges = sum(l["edges"] for l in locations)
    return _entry("FAIL" if loops else "PASS", len(loops), locations, edges=int(edges),
                  note="count is the number of open boundary loops" if loops else "")


def check_nonmanifold(mesh):
    edges, counts = edge_use(mesh)
    bad = edges[counts >= 3]
    v = mesh.vertices
    locations = [{"centerMm": _r((v[a] + v[b]) / 2), "vertices": [int(a), int(b)]} for a, b in bad]
    return _entry("FAIL" if len(bad) else "PASS", len(bad), locations,
                  note="edges shared by three or more faces" if len(bad) else "")


def _take(index, limit):
    """At most `limit` entries of an index array, evenly spread."""
    if len(index) <= limit:
        return index
    return index[np.linspace(0, len(index) - 1, int(limit)).astype(int)]


_SKEW = np.array([0.5774, 0.2113, 0.7887]) / np.linalg.norm([0.5774, 0.2113, 0.7887])


def check_shells(mesh, profile):
    """Separate pieces, and for each piece other than the largest: floating, touching or enclosed.

    Built to stay cheap with thousands of pieces: one ray caster for the whole mesh and one
    batch of rays. A piece touches or overlaps another when one of its edges passes through
    another piece's surface, when some of its vertices are inside another piece and some are
    not, or when the gap is within gapTolMm. It is enclosed when all sampled vertices are
    inside another piece. Otherwise it floats.
    """
    shells = shell_labels(mesh)
    if len(shells) <= 1:
        return _entry("PASS", 0, shells=len(shells), touching=0, enclosed=0, floatingShells=[], floatingClusters=[])
    from .rays import Caster, FAST
    V, F = mesh.vertices, mesh.faces
    n = len(shells) - 1
    face_shell = np.empty(len(F), dtype=int)
    for i, faces in enumerate(shells):
        face_shell[faces] = i
    budget = 400_000 if FAST else 20_000
    per_face = int(np.clip(budget * 0.8 / 3 / n, 4, 300))
    per_point = int(np.clip(budget * 0.2 / n, 3, 60))
    per_gap = int(np.clip(100_000 / n, 20, 2000))

    e_org, e_dir, e_len, e_shell, i_org, i_shell, g_pts, g_shell, verts = [], [], [], [], [], [], [], [], {}
    for i, faces in enumerate(shells[1:], start=1):
        vi = np.unique(F[faces])
        verts[i] = vi
        f = F[_take(faces, per_face)]
        a = V[np.concatenate([f[:, 0], f[:, 1], f[:, 2]])]
        b = V[np.concatenate([f[:, 1], f[:, 2], f[:, 0]])]
        length = np.linalg.norm(b - a, axis=1)
        ok = length > 1e-9
        e_org.append(a[ok]), e_dir.append((b - a)[ok] / length[ok][:, None]), e_len.append(length[ok])
        e_shell.append(np.full(int(ok.sum()), i))
        pts = V[_take(vi, per_point)]
        i_org.append(pts), i_shell.append(np.full(len(pts), i))
        gp = V[_take(vi, per_gap)]
        g_pts.append(gp), g_shell.append(np.full(len(gp), i))
    e_org, e_dir, e_len, e_shell = np.vstack(e_org), np.vstack(e_dir), np.concatenate(e_len), np.concatenate(e_shell)
    i_org, i_shell = np.vstack(i_org), np.concatenate(i_shell)
    ne = len(e_org)
    origins = np.vstack([e_org, i_org])
    directions = np.vstack([e_dir, np.tile(_SKEW, (len(i_org), 1))])
    ray_shell = np.concatenate([e_shell, i_shell])
    hit, ray, tri = Caster(mesh).hits(origins, directions)
    foreign = face_shell[tri] != ray_shell[ray]
    hit, ray, tri = hit[foreign], ray[foreign], tri[foreign]
    dist = np.einsum("ij,ij->i", hit - origins[ray], directions[ray])
    # edges that pass through another piece's surface
    is_edge = ray < ne
    eps = np.maximum(1e-6, 1e-4 * e_len[ray[is_edge]])
    through = (dist[is_edge] > eps) & (dist[is_edge] < e_len[ray[is_edge]] - eps)
    pairs = {(int(a), int(b)) for a, b in np.unique(
        np.column_stack([ray_shell[ray[is_edge][through]], face_shell[tri[is_edge][through]]]), axis=0)}
    # sampled vertices inside another piece: exits minus entries along one ray is not zero
    sign = np.where(np.einsum("ij,j->i", mesh.face_normals[tri[~is_edge]], _SKEW) > 0, 1, -1)
    winding = np.bincount(ray[~is_edge] - ne, weights=sign, minlength=len(i_org))
    inside_points = np.bincount(i_shell, weights=(np.abs(winding) > 0.5), minlength=len(shells))
    total_points = np.bincount(i_shell, minlength=len(shells))

    # gap: to the largest piece through a dense point sample (exact where it is close), and to the
    # other pieces vertex to vertex
    g_pts, g_shell = np.vstack(g_pts), np.concatenate(g_shell)
    body = trimesh.Trimesh(V, F[shells[0]], process=False)
    body.remove_unreferenced_vertices()
    count = int(np.clip(4 * len(body.faces), 20_000, 200_000))
    samples, _ = trimesh.sample.sample_surface(body, count, seed=0)
    spacing = float(np.sqrt(body.area / count)) if body.area > 0 else 0.0
    d_body, _ = cKDTree(np.vstack([samples, body.vertices[_take(np.arange(len(body.vertices)), 200_000)]])).query(g_pts)
    near = np.nonzero(d_body < 3 * spacing + profile["gapTolMm"])[0]
    near = near[np.argsort(d_body[near])][:20_000]
    if len(near):
        _, exact, _ = trimesh.proximity.closest_point(body, g_pts[near])
        d_body[near] = exact
    gap = np.full(len(shells), np.inf)
    np.minimum.at(gap, g_shell, d_body)
    tol = profile["gapTolMm"]
    pairs |= {(int(i), 0) for i in np.unique(g_shell[d_body <= tol])}
    small_index = np.concatenate([verts[i] for i in range(1, len(shells))])
    if n > 1:
        small_shell = np.concatenate([np.full(len(verts[i]), i) for i in range(1, len(shells))])
        k = int(min(8, len(small_index)))
        d_small, j = cKDTree(V[small_index]).query(g_pts, k=k)
        d_small, j = d_small.reshape(len(g_pts), -1), j.reshape(len(g_pts), -1)
        other = small_shell[np.minimum(j, len(small_index) - 1)] != g_shell[:, None]
        masked = np.where(other & np.isfinite(d_small), d_small, np.inf)
        nearest_other = masked.min(axis=1)
        np.minimum.at(gap, g_shell, nearest_other)
        close = np.nonzero(nearest_other <= tol)[0]
        partner = small_shell[np.minimum(j[close, masked[close].argmin(axis=1)], len(small_index) - 1)]
        pairs |= {(int(a), int(b)) for a, b in zip(g_shell[close], partner)}

    # pieces that touch form groups; a group that does not include the largest piece floats as a whole
    group = list(range(len(shells)))

    def find(i):
        while group[i] != i:
            group[i] = group[group[i]]
            i = group[i]
        return i

    for a, b in pairs:
        group[find(a)] = find(b)
    main = find(0)
    paired = {a for pair in pairs for a in pair}
    body_diag = float(np.linalg.norm(np.ptp(body.vertices, axis=0)))
    floating, touching, enclosed = [], 0, 0
    for i, faces in enumerate(shells[1:], start=1):
        some_in, all_in = inside_points[i] > 0, inside_points[i] == total_points[i]
        if find(i) == main or (some_in and not all_in and i not in paired):
            touching += 1     # joined to the largest piece, or partly inside a piece that could not be named
        elif all_in:
            enclosed += 1
        else:
            pts = V[verts[i]]
            size = np.ptp(pts, axis=0)
            floating.append({"centerMm": _r((pts.max(axis=0) + pts.min(axis=0)) / 2), "sizeMm": _r(size),
                             "faces": int(len(faces)), "gapMm": round(float(gap[i]), 3),
                             "ratio": round(float(np.linalg.norm(size)) / body_diag, 4) if body_diag else None,
                             "shell": i, "cluster": int(find(i))})
    floating.sort(key=lambda l: -l["faces"])
    status = "FAIL" if floating else ("WARN" if touching else "PASS")
    note = []
    if floating:
        groups = len({l["cluster"] for l in floating})
        note.append("count is the number of pieces not connected to the largest piece, directly or through other "
                    f"pieces ({groups} separate group(s)); gapMm is to the nearest other piece (sampled, so approximate)")
    if touching:
        note.append(f"{touching} separate piece(s) touch or pass through the largest piece or a piece joined to it, "
                    "or are partly inside another piece; a slicer may or may not join them")
    if enclosed:
        note.append(f"{enclosed} piece(s) lie wholly inside another piece (a hollow, or hidden inner geometry)")
    return _entry(status, len(floating), floating, "; ".join(note), shells=len(shells), touching=touching,
                  enclosed=enclosed, floatingShells=[l["shell"] for l in floating],
                  floatingClusters=[l["cluster"] for l in floating])


def shell_roles(mesh, shells=None):
    """One of solid / cavity / inverted / inconsistent / open for each shell (same order as shell_labels).

    cavity: a closed inside-out shell that sits inside a closed, correctly facing one (a hollow).
    inverted: a closed inside-out shell that does not.
    """
    shells = shell_labels(mesh) if shells is None else shells
    subs, roles = [], []
    for faces in shells[:PRECISE_SHELLS + 1]:
        sub = trimesh.Trimesh(mesh.vertices, mesh.faces[faces], process=False)
        subs.append(sub)
        if not sub.is_winding_consistent:
            roles.append("inconsistent")
        elif not sub.is_watertight:
            roles.append("open")
        else:
            roles.append("solid" if sub.volume >= 0 else "inverted")
    solids = [i for i, r in enumerate(roles) if r == "solid"]
    for i, role in enumerate(roles):
        if role != "inverted":
            continue
        point = subs[i].vertices[np.unique(subs[i].faces)][:1]
        lo, hi = subs[i].bounds
        for j in solids:
            if (subs[j].bounds[0] <= lo).all() and (subs[j].bounds[1] >= hi).all():
                try:
                    if bool(subs[j].contains(point)[0]):
                        roles[i] = "cavity"
                        break
                except Exception:
                    pass
    return roles + ["unclassified"] * (len(shells) - len(roles))


def check_winding(mesh):
    shells = shell_labels(mesh)
    roles = shell_roles(mesh, shells)
    inverted = []
    for i, (faces, role) in enumerate(zip(shells, roles)):
        if role == "inverted":
            pts = mesh.vertices[np.unique(mesh.faces[faces])]
            inverted.append({"centerMm": _r(pts.mean(axis=0)), "faces": int(len(faces)), "shell": i})
    inconsistent, cavities = roles.count("inconsistent"), roles.count("cavity")
    status = "FAIL" if inverted else ("WARN" if inconsistent else "PASS")
    note = []
    if inverted:
        note.append("count is the number of closed shells that are inside out")
    if inconsistent:
        note.append(f"{inconsistent} shell(s) have faces that disagree on which side is out")
    if cavities:
        note.append(f"{cavities} inside-out shell(s) sit inside another shell and were read as hollows")
    if "unclassified" in roles:
        note.append(f"{roles.count('unclassified')} small shell(s) were not classified")
    if "open" in roles:
        note.append("shells with holes cannot be tested for being inside out")
    return _entry(status, len(inverted), inverted, "; ".join(note), inconsistent=inconsistent, cavities=cavities,
                  invertedShells=[l["shell"] for l in inverted])


def _face_locations(mesh, mask):
    idx = np.nonzero(mask)[0]
    centers = mesh.vertices[mesh.faces[idx]].mean(axis=1)
    return [{"centerMm": _r(c), "face": int(i)} for i, c in zip(idx, centers)]


def run_checks(mesh, profile, units):
    """All checks of one mesh (mm). mesh: as loaded (welded, nothing removed)."""
    topo = clean(mesh)
    deg, dup = degenerate_mask(mesh), duplicate_mask(mesh) & ~degenerate_mask(mesh)
    checks = {
        "units": check_units(mesh, profile, units),
        "open_edges": check_open_edges(topo),
        "nonmanifold_edges": check_nonmanifold(topo),
        "shells": check_shells(topo, profile),
        "winding": check_winding(topo),
        "degenerate_faces": _entry("WARN" if deg.any() else "PASS", deg.sum(), _face_locations(mesh, deg),
                                   "zero-area faces; ignored by the other checks" if deg.any() else ""),
        "duplicate_faces": _entry("WARN" if dup.any() else "PASS", dup.sum(), _face_locations(mesh, dup),
                                  "repeated faces; ignored by the other checks" if dup.any() else ""),
    }
    from . import wall, orient, stand   # late: they build on this module
    turned = checks["winding"]["status"] != "PASS"
    measured = wall.analysis_mesh(topo, checks)
    posed = orient.checks(measured, profile, turned=turned)
    transform = np.array(posed["bed_fit"]["transform"])
    checks.update(wall.checks(measured, profile, open_mesh=checks["open_edges"]["status"] == "FAIL", turned=turned,
                              transform=transform))
    checks.update(posed)
    checks.update(stand.checks(measured, transform, turned=turned))
    for key, note in NOT_CHECKED.items():
        checks[key] = _entry("not_checked", note=note)
    return checks


def overall(checks):
    ran = [c["status"] for c in checks.values() if c["status"] in ORDER]
    status = max(ran, key=ORDER.get) if ran else "PASS"
    return {"status": status,
            "notChecked": [k for k, c in checks.items() if c["status"] not in ORDER]}
