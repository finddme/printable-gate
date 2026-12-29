"""Optional rebuild: turn a broken skin into one closed solid. This CHANGES THE SHAPE; it only runs when asked.

The surface is written into a voxel grid, everything the outside cannot reach becomes solid, a new
surface is taken from that solid, and its points are pulled back onto the source surface. Holes up to
the seal width close; hidden inner geometry disappears; hollows are filled; details and gaps
narrower than about one voxel are lost or merged. Grooves that are open to the outside stay open.
With base_mm the open underside is closed with a flat floor at the lowest point.
"""
import numpy as np
import trimesh
from scipy import ndimage
from scipy.spatial import cKDTree

from . import checks, memory
from .errors import ModelError
from .rays import FAST, Caster

MAX_CELLS = 40_000_000
BATCH = 1_000_000       # surface samples drawn at a time
MAX_TREE = 2_500_000    # samples kept for measuring distances
MAX_SEAL = 6            # voxels grown on each side of the surface while looking for the outside
LEVEL = 0.42            # a little outside the middle, so that a one-voxel skin keeps the nozzle's width
FLOOR = 3               # voxels; one would be too thin to print where nothing stands on it
SKIN = 1.0              # voxels kept between a thin skin and the new surface, on each side
SPECK = 27              # solid crumbs of fewer voxels than this are dropped
STABLE = 0.9            # the smallest seal that keeps this share of the largest solid is used
MAX_FACES = 500_000     # above this the result is simplified, when that keeps it closed
_SIX = ndimage.generate_binary_structure(3, 1)


def _r(values):
    return [round(float(v), 3) for v in values]


def _solid(surface, seal):
    """Everything the outside cannot reach when gaps up to about 2 * seal voxels are held shut."""
    barrier = ndimage.binary_dilation(surface, _SIX, iterations=seal) if seal else surface
    labels, _ = ndimage.label(~barrier, _SIX)
    outside = labels == labels[0, 0, 0]
    del labels
    if seal:                                        # give back what the barrier took, up to the surface
        outside = ndimage.binary_dilation(outside, _SIX, iterations=seal, mask=~surface)
    return ~outside


def _fill(surface, seal):
    """The solid for one seal. A space is inside when its mouth is narrower than the space itself.

    Widest passages first, the outside and the inside each claim what they can reach; they meet in the
    narrow holes of the skin. A groove, open all the way, goes to the outside and is kept.
    """
    dist = ndimage.distance_transform_cdt(~surface, metric="taxicab").astype(np.int16)
    labels, _ = ndimage.label(dist > seal, _SIX)
    outside = labels == labels[0, 0, 0]
    inside = (labels > 0) & ~outside
    del labels
    for k in range(seal, 0, -1):
        # a space cut off so far first takes the layer next to it, or air from a narrow mouth would wrap round it
        inside |= ndimage.binary_dilation(inside, _SIX, mask=(dist >= k) & ~outside)
        outside = ndimage.binary_dilation(outside, _SIX, iterations=-1, mask=(dist >= k) & ~inside)
        inside |= (dist > k) & ~outside             # still cut off one step narrower: a real pocket
        inside = ndimage.binary_dilation(inside, _SIX, iterations=-1, mask=(dist >= k) & ~outside)
    labels, n = ndimage.label(~outside, _SIX)       # a lump that holds no part of the skin was never in the model
    held = np.zeros(n + 1, bool)
    held[labels[surface]] = True
    return held[labels]


def _close_base(surface, layers):
    """Carry the walls near the lowest point straight down to it and lay a floor across them."""
    out = surface.copy()
    z0 = int(np.flatnonzero(surface.any(axis=(0, 1)))[0])
    low = surface[:, :, z0:z0 + layers]
    walls = low.any(axis=2)
    first = low.argmax(axis=2)
    for k in range(low.shape[2]):
        out[:, :, z0 + k] |= walls & (k <= first)
    pad = MAX_SEAL + 1                              # small breaks in the rim are bridged, then the ring is filled
    floor = ndimage.binary_dilation(np.pad(walls, pad), _SIX[1], iterations=MAX_SEAL)
    floor = ndimage.binary_erosion(ndimage.binary_fill_holes(floor), _SIX[1], iterations=MAX_SEAL)
    out[:, :, z0:z0 + FLOOR] |= floor[pad:-pad, pad:-pad, None]
    return out


def _grid(mesh, p):
    return np.ceil(mesh.extents / p).astype(np.int64) + 2 * (MAX_SEAL + 3) + 1


def default_voxel(mesh, nozzle_mm):
    """The nozzle width, or the finest 0.05 mm step above it whose grid fits in memory."""
    p = float(nozzle_mm)
    while np.prod(_grid(mesh, p), dtype=np.float64) > MAX_CELLS:
        p = round(np.floor(p * 20 + 1e-6) / 20 + 0.05, 2)
    return p


def rebuild(mesh, voxel_mm, seal=None, base_mm=None):
    """Return (closed mesh, what was done). mesh is in mm and is not modified."""
    from skimage.measure import marching_cubes

    p = float(voxel_mm)
    shape = _grid(mesh, p)
    if np.prod(shape, dtype=np.float64) > MAX_CELLS:
        raise ModelError(f"rebuild: a {p:g} mm grid is too large for this model; "
                         f"use --voxel-mm {default_voxel(mesh, p):g} or more")
    short = memory.rebuild_shortage(float(np.prod(shape, dtype=np.float64)), p)
    if short:
        raise ModelError(short)
    origin = mesh.bounds[0] - (MAX_SEAL + 3) * p
    surface = np.zeros(shape, dtype=bool)
    kept, normals = [], []
    count = int(np.clip(mesh.area / p ** 2 * 12, 50_000, 20_000_000))       # dense enough to leave no gap
    for seed in range(-(-count // BATCH)):
        points, faces = trimesh.sample.sample_surface(mesh, min(count, BATCH), seed=seed)
        surface[tuple(np.round((points - origin) / p).astype(int).T)] = True
        every = max(1, -(-count // MAX_TREE))
        kept.append(points[::every])
        normals.append(mesh.face_normals[faces[::every]].astype(np.float32))
    surface[tuple(np.round((mesh.vertices - origin) / p).astype(int).T)] = True
    points, normals = np.vstack(kept), np.vstack(normals)
    del kept
    open_edges = bool(checks.boundary_loops(mesh))
    if base_mm is not None:
        surface = _close_base(surface, max(1, int(round(base_mm / p))))

    sizes = [int(_solid(surface, s).sum()) for s in range(MAX_SEAL + 1)]
    chosen = seal is not None
    if not chosen:
        seal = next(s for s, n in enumerate(sizes) if n >= STABLE * max(sizes))
    solid = _fill(surface, seal)
    # an open skin only fills a little in its corners; a closed one, however thin, has no open edges
    enclosed = int((solid & ~surface).sum())
    closed = not open_edges or enclosed >= 0.5 * int(surface.sum())

    # where the source has a real inside, at least one voxel between its two sides; elsewhere it is a thin skin
    thick = ndimage.binary_dilation(solid & ~surface, np.ones((3, 3, 3), bool), iterations=4)
    field = ndimage.gaussian_filter(solid.astype(np.float32), 0.6)
    labels, _ = ndimage.label(field < LEVEL, _SIX)  # air whose way out closed over would leave a bubble inside
    field[(labels > 0) & (labels != labels[0, 0, 0])] = 1.0
    labels, n = ndimage.label(field >= LEVEL, np.ones((3, 3, 3), bool))
    specks = np.bincount(labels.ravel(), minlength=n + 1) < SPECK
    specks[0] = False
    field[specks[labels]] = 0.0
    del labels
    v, f, _, _ = marching_cubes(field, LEVEL)
    del field, surface
    # pull the new surface back onto the source; around a thin skin it stops SKIN voxels short on each side,
    # otherwise the skin would come out as thin as it went in
    is_thick = thick[tuple(np.round(v).astype(int).T)]
    del thick, solid
    v = v * p + origin
    floor = v[:, 2] < mesh.bounds[0][2] if base_mm is not None else None
    tree = cKDTree(points)
    degree = np.maximum(np.bincount(f.ravel(), minlength=len(v)), 1)

    def around(values):                             # each vertex takes the mean of the faces around it
        total = values[f].sum(axis=1)
        return sum(np.bincount(f[:, k], weights=total, minlength=len(v)) for k in range(3)) / (3 * degree)

    def pulled(v, keep):
        for flatten in (False, True):
            dist, near = tree.query(v, workers=-1)
            move = points[near] - v
            if flatten:                             # onto the source's own plane, so facets come out flat
                n = normals[near]
                along = np.einsum("ij,ij->i", move, n)
                facing = is_thick | (np.abs(along) > 0.7 * dist)    # not round the rim of a skin
                move[facing] = along[facing, None] * n[facing]
                dist = np.where(facing, np.abs(along), dist)
            move *= (1 - keep / np.maximum(dist, 0.1 * p))[:, None]
            move[far] = 0.0
            for axis in range(3):                   # neighbours move together, so the surface does not fold
                move[:, axis] = 0.5 * move[:, axis] + 0.5 * around(move[:, axis])
            v = v + move
        return v

    start = v
    far = tree.query(v, workers=-1)[0] > 1.5 * p    # new floor and closed holes have nothing to follow
    keep = np.where(is_thick, 0.0, SKIN * p)
    for last in (False, False, True):
        for _ in range(12):                         # fades out over a few voxels, so that no ridge marks the change
            keep = np.maximum(keep, around(keep))
        v = pulled(start, keep)
        if last:
            break
        lack = 2 * SKIN * p - _thickness(v, f)      # measured: what is still too thin is held further off
        keep = np.minimum(np.maximum(keep, keep + lack / 2), SKIN * p)
    v = _part(v, start)
    if floor is not None:
        v[floor, 2] = mesh.bounds[0][2]             # flat, so that it stands on the bed
        v[:, 2] = np.maximum(v[:, 2], mesh.bounds[0][2])
    out = trimesh.Trimesh(v, f, process=False)
    if out.volume < 0:
        out.invert()
    out, simplified = _simplify(out)

    pieces = len(trimesh.graph.connected_components(out.face_adjacency, nodes=np.arange(len(out.faces)), min_len=1))
    sample, _ = trimesh.sample.sample_surface(out, 50_000, seed=1)
    if base_mm is not None:                         # the new floor and walls have no source to compare with
        above = sample[:, 2] > mesh.bounds[0][2] + base_mm
        sample = sample[above] if above.any() else sample
    d, _ = tree.query(sample)
    return out, {
        "voxelMm": p, "seal": int(seal), "sealSource": "user" if chosen else "auto",
        "baseMm": base_mm, "sealMm": round(2 * seal * p, 3), "volumeBySealMm3": [round(n * p ** 3) for n in sizes],
        "closed": bool(closed), "pieces": int(pieces),
        "volumeMm3": round(float(out.volume), 1), "simplified": simplified,
        "deviationMm": dict(zip(("p50", "p95", "max"), _r(np.percentile(d, [50, 95, 100])))),
    }


def _thickness(vertices, faces):
    """Distance from each vertex straight inward to the far side; inf where no far side was found.

    Needs the fast ray engine; without it nothing is measured on a mesh of more than a few thousand points.
    """
    out = np.full(len(vertices), np.inf)
    if not FAST and len(vertices) > 5000:
        return out
    mesh = trimesh.Trimesh(vertices, faces, process=False)
    sign = 1.0 if mesh.volume > 0 else -1.0
    inward = -sign * mesh.vertex_normals
    hits, ray, tri = Caster(mesh).hits(vertices + 1e-3 * inward, inward)
    facing = np.einsum("ij,ij->i", sign * mesh.face_normals[tri], inward[ray])
    ok = facing > 0.5
    np.minimum.at(out, ray[ok], np.linalg.norm(hits[ok] - vertices[ray[ok]], axis=1))
    return out


def _partners(vertices, a, b, tip, edges):
    """Pair the faces round one crowded edge so that each pair has the solid between its two faces."""
    low, high = min(a[edges[0]], b[edges[0]]), max(a[edges[0]], b[edges[0]])
    axis = vertices[high] - vertices[low]
    axis = axis / max(np.linalg.norm(axis), 1e-12)
    u = np.cross(axis, np.eye(3)[np.argmin(np.abs(axis))])
    w = np.cross(axis, u)
    arm = vertices[tip[edges]] - vertices[low]
    angle = np.arctan2(arm @ w, arm @ u)
    along = a[edges] == low                         # outward normals: the solid lies on the smaller-angle side
    ring = edges[np.argsort(angle, kind="stable")]
    along = along[np.argsort(angle, kind="stable")]
    first, second, free = [], [], np.ones(len(ring), bool)
    for k in np.flatnonzero(along):
        for step in range(1, len(ring)):
            other = (k - step) % len(ring)
            if free[other] and not along[other]:
                first.append(ring[k])
                second.append(ring[other])
                free[[k, other]] = False
                break
    return np.array(first, int), np.array(second, int)


def _own_middles(v, f, after, i, j):
    """Crowded edges still joined at both ends: each pair of faces (half-edges i, j) gets its own middle point."""
    a, b = f.ravel(), f.ravel()[after]
    ends = [tuple(sorted((int(a[k]), int(b[k])))) for k in i]
    middle, extra = {}, []
    for k, l, e in zip(i, j, ends):
        if ends.count(e) > 1:
            mid = v[list(e)].mean(axis=0)
            tips = v[[a[after[after[k]]], a[after[after[l]]]]].mean(axis=0)
            middle[int(k)] = middle[int(l)] = len(v) + len(extra)
            extra.append(mid + 0.05 * (tips - mid))         # a little to its own side
    if not extra:
        return v, f
    split = sorted({k // 3 for k in middle})
    new = []
    for face in split:
        p, m = [int(x) for x in f[face]], [middle.get(3 * face + s) for s in range(3)]
        while m[0] is None or (m[2] is not None and m[1] is None):      # turn so that the middles come first
            p, m = p[1:] + p[:1], m[1:] + m[:1]
        if m[1] is None:
            new += [[p[0], m[0], p[2]], [m[0], p[1], p[2]]]
        elif m[2] is None:
            new += [[m[0], p[1], m[1]], [p[0], m[0], m[1]], [p[0], m[1], p[2]]]
        else:
            new += [[p[0], m[0], m[2]], [m[0], p[1], m[1]], [m[2], m[1], p[2]], m]
    return np.vstack([v, extra]), np.vstack([np.delete(f, split, axis=0), new])


def _mend(mesh):
    """Take apart places where the surface touches itself: flaps without thickness, edges with four faces,
    points on one spot."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    f = np.asarray(mesh.faces, dtype=np.int64)
    _, group, size = np.unique(np.sort(f, axis=1), axis=0, return_inverse=True, return_counts=True)
    f = f[size[group.ravel()] == 1]                             # two faces on the same points enclose nothing
    n, corners = len(f), 3 * len(f)
    a, b = f.ravel(), np.roll(f, -1, axis=1).ravel()            # half-edge i runs from corner i to the next corner
    after = (np.arange(corners).reshape(n, 3)[:, [1, 2, 0]]).ravel()
    key = np.minimum(a, b) * len(mesh.vertices) + np.maximum(a, b)
    order = np.argsort(key, kind="stable")
    starts = np.flatnonzero(np.r_[True, np.diff(key[order]) != 0])
    size = np.diff(np.r_[starts, corners])
    pair = starts[size == 2]
    i, j = order[pair], order[pair + 1]
    crowded = [_partners(np.asarray(mesh.vertices), a, b, a[after][after], order[s:s + k])
               for s, k in zip(starts[size > 2], size[size > 2])]
    if crowded:
        i, j = np.r_[i, np.concatenate([c[0] for c in crowded])], np.r_[j, np.concatenate([c[1] for c in crowded])]
        i, j = i.astype(np.int64), j.astype(np.int64)
    same = a[i] == a[j]
    rows = np.concatenate([i, after[i]])
    cols = np.concatenate([np.where(same, j, after[j]), np.where(same, after[j], j)])
    _, faces = connected_components(coo_matrix((np.ones(len(rows), bool), (rows, cols)), shape=(corners, corners)))
    _, first = np.unique(faces, return_index=True)
    v, f = np.asarray(mesh.vertices)[a[first]], faces.reshape(n, 3)
    if crowded:
        v, f = _own_middles(v, f, after, i[len(pair):], j[len(pair):])
    size = 3 * np.maximum(np.bincount(f.ravel(), minlength=len(v)), 1)
    around = np.column_stack([sum(np.bincount(f[:, k], weights=v[f, axis].sum(axis=1), minlength=len(v))
                                  for k in range(3)) / size for axis in range(3)])
    return trimesh.Trimesh(_part(v, around, 0.05), f, process=False)    # each copy goes a little to its own side


def _part(points, start, share=0.25):
    """Move points that landed on the same spot part of the way back to where they started."""
    points = points.copy()
    for _ in range(8):
        _, group, size = np.unique(np.round(points, 3), axis=0, return_inverse=True, return_counts=True)
        same = size[group.ravel()] > 1
        if not same.any():
            break
        points[same] += share * (start[same] - points[same])
    return points


def _closed_in_file(mesh):
    """Closed and consistent once written as 32-bit STL and read back with equal points merged."""
    if not (mesh.is_watertight and mesh.is_winding_consistent and mesh.volume > 0):
        return False
    return len(np.unique(np.round(mesh.vertices.astype(np.float32), 4), axis=0)) == len(mesh.vertices)


def _simplify(mesh):
    """About MAX_FACES faces, but only when the result is still closed."""
    if len(mesh.faces) <= MAX_FACES:
        return mesh, False
    import fast_simplification
    limit = int(1.5 * MAX_FACES)
    best = None
    for target, push in ((MAX_FACES, 3), (limit, 3), (limit, 4)):   # the careful setting can stall far above its target
        if target >= len(mesh.faces):
            continue
        v, f = fast_simplification.simplify(mesh.vertices.astype(np.float32), mesh.faces.astype(np.int32),
                                            target_count=target, agg=push)
        out = trimesh.Trimesh(v, f, process=False)
        out.remove_unreferenced_vertices()
        out = _mend(out)
        if _closed_in_file(out) and (best is None or len(out.faces) < len(best.faces)):
            best = out
            if len(best.faces) <= 1.01 * limit:
                break
    return (mesh, False) if best is None else (best, True)
