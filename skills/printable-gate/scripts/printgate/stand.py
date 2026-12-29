"""Will it stay on the bed, and is a heavy part held by a thin neck? Both are rules of thumb, not a simulation.

The model, in its print pose, is written into a grid column by column: a cell is solid when more surfaces
were entered than left below it. Parts that overlap count once and hollows stay hollow.
"""
import math
from dataclasses import dataclass

import numpy as np
from scipy import ndimage

MAX_CELLS = 10_000_000
FINEST_MM = 0.4
COARSEST_MM = 1.1             # above this a neck is only a few cells wide
LEAK_SHARE = 0.02             # share of columns that never close; above it the mesh is too open to judge
FIRST_LAYER_MM = 0.1          # height of the cut that stands for the first layer
MIN_CONTACT_MM2 = 20.0        # less than this under a part taller than it is wide
MIN_CONTACT_SHARE = 0.02      # of the rectangle the model covers seen from above
TIP_DEG = 10.0                # leaning the model this far tips it over
NECK_MM2 = 15.0               # cross-section below which a neck is reported
NECK_LOAD = 10.0              # both sides must be larger than this many times area ** 1.5
CHUNK = 2_000_000
MAX_LOCATIONS = 50
OPEN = "the mesh is too open to tell inside from outside; judge this after the holes are closed"
RULE = "rule of thumb, not a strength calculation"


@dataclass
class Grid:
    solid: np.ndarray         # (x, y, z) cells
    pitch: float              # mm
    origin: np.ndarray        # centre of cell (0, 0, 0)
    leaks: float              # share of the columns that did not close


def _entry(status, note, locations=(), **extra):
    locations = list(locations)
    return {"status": status, "count": len(locations), "total": len(locations),
            "locations": locations[:MAX_LOCATIONS], "note": note, **extra}


def _r(values):
    return [round(float(v), 3) + 0.0 for v in values]


def solid_grid(mesh):
    size = np.maximum(mesh.extents, 1e-6)
    pitch = max(FINEST_MM, (float(np.prod(size)) / MAX_CELLS) ** (1 / 3))
    while np.prod(np.ceil(size / pitch) + 2) > MAX_CELLS:
        pitch *= 1.02
    shape = (np.ceil(size / pitch) + 2).astype(int)              # one empty cell on every side
    # a hair off the regular grid, so that no column runs exactly along an edge
    origin = mesh.bounds[0] - 0.5 * pitch + pitch * np.array([1.234e-4, 2.718e-4, 0.0])
    tri = (mesh.vertices[mesh.faces] - origin) / pitch
    a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
    twice = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    lo = np.maximum(np.ceil(tri[:, :, :2].min(axis=1)), 0).astype(np.int64)
    hi = np.minimum(np.floor(tri[:, :, :2].max(axis=1)), shape[:2] - 1).astype(np.int64)
    span = np.maximum(hi - lo + 1, 0)
    count = span[:, 0] * span[:, 1]
    use = np.nonzero((count > 0) & (np.abs(twice) > 1e-12))[0]
    steps = np.zeros(int(np.prod(shape)), dtype=np.int16)
    if len(use):
        group = np.cumsum(count[use]) // CHUNK
        for part in np.split(use, np.flatnonzero(np.diff(group)) + 1):
            n = count[part]
            t = np.repeat(part, n)
            k = np.arange(len(t)) - np.repeat(np.cumsum(n) - n, n)
            ix, iy = lo[t, 0] + k // span[t, 1], lo[t, 1] + k % span[t, 1]
            area = twice[t]
            u = ((b[t, 0] - ix) * (c[t, 1] - iy) - (b[t, 1] - iy) * (c[t, 0] - ix)) / area
            v = ((c[t, 0] - ix) * (a[t, 1] - iy) - (c[t, 1] - iy) * (a[t, 0] - ix)) / area
            w = 1 - u - v
            hit = (u >= 0) & (v >= 0) & (w >= 0)
            t, ix, iy = t[hit], ix[hit], iy[hit]
            z = u[hit] * a[t, 2] + v[hit] * b[t, 2] + w[hit] * c[t, 2]
            iz = np.clip(np.ceil(z), 0, shape[2] - 1).astype(np.int64)
            np.add.at(steps, (ix * shape[1] + iy) * shape[2] + iz, np.where(area[hit] > 0, -1, 1).astype(np.int16))
    inside = np.cumsum(steps.reshape(shape), axis=2, dtype=np.int16)
    touched = steps.reshape(shape).any(axis=2)
    bad = inside[:, :, -1] != 0
    solid = inside > 0
    solid[bad] = False
    leaks = float(bad.sum() / max(1, (touched | bad).sum()))
    return Grid(solid, float(pitch), origin, leaks)


def _cut(mesh, z):
    """Where the plane at height z cuts the surface: (segments (n, 2, 2), enclosed area)."""
    tri = mesh.vertices[mesh.faces]
    above = tri[:, :, 2] > z
    tri = tri[above.any(axis=1) & ~above.all(axis=1)]
    if not len(tri):
        return np.zeros((0, 2, 2)), 0.0
    above = tri[:, :, 2] > z
    nxt = np.roll(tri, -1, axis=1)
    crosses = above != np.roll(above, -1, axis=1)
    rise = np.where(crosses, nxt[:, :, 2] - tri[:, :, 2], 1.0)
    s = (z - tri[:, :, 2]) / rise
    at = tri[:, :, :2] + s[:, :, None] * (nxt - tri)[:, :, :2]
    down = crosses & above                                      # each face has one edge going down and one going up
    p = (at * down[:, :, None]).sum(axis=1)
    q = (at * (crosses & ~above)[:, :, None]).sum(axis=1)
    return np.stack([p, q], axis=1), abs(float((p[:, 0] * q[:, 1] - p[:, 1] * q[:, 0]).sum()) / 2)


def bed_contact(mesh, grid):
    """mesh: in its print pose, standing on z = 0."""
    if grid.leaks > LEAK_SHARE or not grid.solid.any():
        return _entry("not_checked", OPEN, contactMm2=None, tipDeg=None)
    from scipy.spatial import ConvexHull, QhullError
    low = float(mesh.bounds[0][2])
    segments, area = _cut(mesh, low + min(FIRST_LAYER_MM, 0.25 * float(mesh.extents[2])))
    points = segments.reshape(-1, 2)
    centre = np.array(ndimage.center_of_mass(grid.solid)) * grid.pitch + grid.origin
    try:
        hull = ConvexHull(points)
        area = min(area, float(hull.volume))                    # parts that overlap must not count twice
        reach = float(-(hull.equations[:, :2] @ centre[:2] + hull.equations[:, 2]).max())
    except (QhullError, ValueError):
        area, reach = 0.0, -1.0
    tip = max(0.0, math.degrees(math.atan2(reach, max(centre[2] - low, 1e-6))))
    share = area / max(float(mesh.extents[0] * mesh.extents[1]), 1e-9)
    why = []
    if share < MIN_CONTACT_SHARE or (area < MIN_CONTACT_MM2 and mesh.extents[2] > 2 * math.sqrt(area)):
        why.append(f"only about {area:.1f} mm2 touches the bed ({share * 100:.1f}% of the area it covers), so it may come loose")
    if reach <= 0:
        why.append("the centre of mass is outside what touches the bed, so it falls over without supports")
    elif tip < TIP_DEG:
        why.append(f"leaning it {tip:.0f} degrees tips it over")
    spot = points.mean(axis=0) if len(points) else centre[:2]
    note = ("; ".join(why) + "; consider a brim or raft, a flat base (--rebuild --close-base) or another pose" if why
            else f"about {area:.0f} mm2 touches the bed; tips over at about {tip:.0f} degrees") + f" ({RULE})"
    return _entry("WARN" if why else "PASS", note, [{"centerMm": _r([*spot, low])}] if why else [],
                  contactMm2=round(area, 1), contactShare=round(share, 4), tipDeg=round(tip, 1), estimated=True)


def _weak(cells, sides, pairs, volume, n, p, origin):
    """Necks between groups of regions. Regions whose joints together are strong enough count as one body."""
    names, inverse = np.unique(pairs, return_inverse=True)
    inverse = inverse.ravel()
    ends = np.column_stack([names // (n + 1), names % (n + 1)])
    patches = []                                                # (pair, area, middle) of each separate joint
    for k in range(len(names)):
        at, side = cells[inverse == k], sides[inverse == k]
        lo = at.min(axis=0)
        box = np.zeros(at.max(axis=0) - lo + 1, bool)
        box[tuple((at - lo).T)] = True
        patch = ndimage.label(box, np.ones((3, 3, 3), bool))[0][tuple((at - lo).T)]
        for j in np.unique(patch):
            mine = patch == j
            middle = (at[mine] + 0.5 * np.abs(side[mine])).mean(axis=0) * p + origin
            patches.append((k, float(np.linalg.norm(side[mine].sum(axis=0))) * p * p, middle))
    group = np.arange(n + 1)
    volume = volume.copy()
    while True:
        joints = {}
        for k, area, middle in patches:
            a, b = sorted(group[ends[k]].tolist())
            if a != b:
                joints.setdefault((a, b), []).append((area, middle))
        strong = [pair for pair, parts in joints.items() if sum(area for area, _ in parts) >= NECK_MM2]
        if not strong:
            break
        for a, b in strong[:1]:                                 # one at a time: joining two can make a third joint strong
            group[group == b] = a
            volume[a] += volume[b]
    found = []
    for (a, b), parts in joints.items():
        area = sum(x for x, _ in parts)
        if area > 0 and min(volume[a], volume[b]) > NECK_LOAD * area ** 1.5:
            found.append({"centerMm": _r(max(parts, key=lambda x: x[0])[1]), "areaMm2": round(area, 1)})
    return found


def narrow_necks(grid):
    """Thin connections between two bulky parts. Locations are in the pose of the grid.

    Cores are the places thicker than a round neck of NECK_MM2. Two cores that the solid joins only through
    thinner places meet in a neck; its cross-section is the net area of the boundary between them (all joints between the two together).
    """
    extra = {"estimated": True, "limitMm2": NECK_MM2}
    if grid.leaks > LEAK_SHARE or not grid.solid.any():
        return _entry("not_checked", OPEN, **extra)
    p = grid.pitch
    if p > COARSEST_MM:
        return _entry("not_checked", "the model is too large to look for necks at a useful detail", **extra)
    from skimage.segmentation import watershed
    depth = ndimage.distance_transform_edt(grid.solid).astype(np.float32)
    width = 2 * math.sqrt(NECK_MM2 / math.pi)
    cube = np.ones((3, 3, 3), bool)
    cores, n = ndimage.label(depth > (width / p + 1) / 2, cube)
    found = []
    if n > 1:
        region = watershed(-depth, cores.astype(np.int32), mask=grid.solid)
        volume = np.bincount(region.ravel(), minlength=n + 1) * p ** 3
        cells, sides, pairs = [], [], []
        for axis in range(3):
            first = [slice(None)] * 3
            second = [slice(None)] * 3
            first[axis], second[axis] = slice(None, -1), slice(1, None)
            a, b = region[tuple(first)], region[tuple(second)]
            at = np.argwhere((a != b) & (a > 0) & (b > 0))
            if not len(at):
                continue
            a, b = a[tuple(at.T)], b[tuple(at.T)]
            side = np.zeros((len(at), 3))
            side[:, axis] = np.where(a < b, 1, -1)
            cells.append(at)
            sides.append(side)
            pairs.append(np.minimum(a, b).astype(np.int64) * (n + 1) + np.maximum(a, b))
        if cells:
            cells, sides, pairs = np.vstack(cells), np.vstack(sides), np.concatenate(pairs)
            found = _weak(cells, sides, pairs, volume, n, p, grid.origin)
    found.sort(key=lambda l: l["areaMm2"])
    note = (f"{len(found)} thin neck{'s' if len(found) > 1 else ''} between bulky parts, under {NECK_MM2:g} mm2; may snap while "
            "printing or when supports come off" if found else f"no bulky part hangs on a neck under {NECK_MM2:g} mm2")
    return _entry("WARN" if found else "PASS", f"{note} (estimate on a {p:.2g} mm grid; {RULE})", found, **extra)


def checks(mesh, transform, turned=False):
    """mesh: as checked; transform: 4x4 into the print pose. Locations come back in the pose of the file."""
    moved = mesh.copy()
    moved.apply_transform(transform)
    grid = solid_grid(moved)
    out = {"bed_contact": bed_contact(moved, grid), "narrow_necks": narrow_necks(grid)}
    back = np.linalg.inv(transform)
    for entry in out.values():
        for loc in entry["locations"]:
            loc["centerMm"] = _r((back @ [*loc["centerMm"], 1.0])[:3])
        if turned and entry["status"] != "not_checked":
            entry["note"] += "; measured on a copy with face directions made consistent"
    return out
