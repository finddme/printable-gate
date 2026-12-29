"""overlay.glb: the model plus its defects as separately named nodes.

Nodes (only those that exist): body, open_edges, nonmanifold_edges, floating,
thin_walls, necks, inverted. glTF frame: metres, Y up.
"""
import numpy as np
import trimesh

from . import checks as checks_mod, wall

GREY, RED = [201, 204, 209, 255], [229, 37, 42, 255]
MAX_TUBES = 6000
TUBE_RATIO = 0.004       # tube radius as a share of the model's bounding-box diagonal
Z_UP_MM_TO_GLTF = np.array([[1, 0, 0, 0], [0, 0, 1, 0], [0, -1, 0, 0], [0, 0, 0, 1]], dtype=float) * \
    np.array([[1e-3], [1e-3], [1e-3], [1]])


def _tubes(vertices, edges, radius):
    """One six-sided prism per edge, built in bulk."""
    edges = edges[:MAX_TUBES]
    a, b = vertices[edges[:, 0]], vertices[edges[:, 1]]
    axis = b - a
    length = np.linalg.norm(axis, axis=1)
    keep = length > 1e-9
    a, b, axis = a[keep], b[keep], axis[keep] / length[keep][:, None]
    if len(a) == 0:
        return None
    helper = np.where(np.abs(axis[:, [0]]) < 0.9, [[1.0, 0, 0]], [[0, 1.0, 0]])
    u = np.cross(axis, helper)
    u /= np.linalg.norm(u, axis=1)[:, None]
    w = np.cross(axis, u)
    n = 6
    ang = np.linspace(0, 2 * np.pi, n, endpoint=False)
    ring = (np.cos(ang)[None, :, None] * u[:, None, :] + np.sin(ang)[None, :, None] * w[:, None, :]) * radius
    verts = np.concatenate([a[:, None, :] + ring, b[:, None, :] + ring], axis=1)       # (m, 12, 3)
    i = np.arange(n)
    j = (i + 1) % n
    one = np.vstack([np.column_stack([i, j, i + n]), np.column_stack([j, j + n, i + n])])
    faces = (one[None, :, :] + (np.arange(len(a)) * 2 * n)[:, None, None]).reshape(-1, 3)
    return trimesh.Trimesh(verts.reshape(-1, 3), faces, process=False)


def _sub(mesh, faces):
    m = trimesh.Trimesh(mesh.vertices, mesh.faces[np.asarray(faces, dtype=int)], process=False)
    m.remove_unreferenced_vertices()
    return m


def _faces_around(mesh, necks):
    """The faces round each neck: near its middle, up to about its own width beyond its surface."""
    centres = mesh.triangles_center
    near = np.zeros(len(centres), bool)
    for neck in necks:
        away = np.linalg.norm(centres - neck["centerMm"], axis=1)
        near |= away < max(2 * np.sqrt(neck["areaMm2"] / np.pi), float(away.min()) * 1.2)
    return np.flatnonzero(near)


def defect_meshes(mesh, checks, profile):
    """{node name: Trimesh in mm, Z up} for every defect that has geometry to show."""
    out = {}
    radius = float(np.linalg.norm(mesh.extents)) * TUBE_RATIO
    if checks["open_edges"]["count"]:
        loops = checks_mod.boundary_loops(mesh)
        out["open_edges"] = _tubes(mesh.vertices, np.vstack(loops), radius)
    if checks["nonmanifold_edges"]["count"]:
        edges, counts = checks_mod.edge_use(mesh)
        out["nonmanifold_edges"] = _tubes(mesh.vertices, edges[counts >= 3], radius)
    shells = None
    for node, key, ids in (("floating", "shells", "floatingShells"), ("inverted", "winding", "invertedShells")):
        wanted = checks[key].get(ids) or []
        if wanted:
            shells = shells or checks_mod.shell_labels(mesh)
            out[node] = _sub(mesh, np.concatenate([shells[i] for i in wanted]))
    thin = checks.get("thin_walls")
    if thin and thin["status"] in ("WARN", "FAIL"):
        _, faces, _ = wall.thin_samples(wall.analysis_mesh(mesh, checks), profile, checks["bed_fit"]["transform"])
        if len(faces):
            out["thin_walls"] = _sub(mesh, np.unique(faces))
    necks = checks.get("narrow_necks", {}).get("locations")
    if necks:
        out["necks"] = _sub(mesh, _faces_around(mesh, necks))
    return {k: v for k, v in out.items() if v is not None and len(v.faces)}


def write_overlay(mesh, checks, profile, path):
    """mesh: the cleaned mesh the checks ran on (checks_mod.clean). Returns the node names."""
    scene = trimesh.Scene()
    parts = {"body": mesh.copy(), **defect_meshes(mesh, checks, profile)}
    for name, part in parts.items():
        part = part.copy()
        part.apply_transform(Z_UP_MM_TO_GLTF)
        part.visual = trimesh.visual.ColorVisuals(part, face_colors=np.tile(GREY if name == "body" else RED,
                                                                            (len(part.faces), 1)))
        scene.add_geometry(part, node_name=name, geom_name=name)
    scene.export(str(path), file_type="glb")
    return list(parts)
