"""One ray caster per mesh: embree when installed (pip install embreex), else trimesh's own."""
import numpy as np
from trimesh.ray.ray_triangle import RayMeshIntersector

try:
    from trimesh.ray.ray_pyembree import RayMeshIntersector as _Embree
except Exception:   # not installed, or no build for this machine
    _Embree = None

FAST = _Embree is not None
ENGINE = "embree" if FAST else "trimesh built-in"
_CHUNK = 100_000 if FAST else 500   # rays per call; bounds memory


class Caster:
    def __init__(self, mesh):
        self._caster = (_Embree if FAST else RayMeshIntersector)(mesh)

    def hits(self, origins, directions):
        """Every crossing of every ray: (points (n, 3), ray index (n,), face index (n,))."""
        points, rays, faces = [np.zeros((0, 3))], [np.zeros(0, int)], [np.zeros(0, int)]
        for start in range(0, len(origins), _CHUNK):
            p, r, f = self._caster.intersects_location(origins[start:start + _CHUNK],
                                                       directions[start:start + _CHUNK], multiple_hits=True)
            if len(r):
                points.append(np.asarray(p).reshape(-1, 3))
                rays.append(np.asarray(r) + start)
                faces.append(np.asarray(f))
        return np.vstack(points), np.concatenate(rays).astype(int), np.concatenate(faces).astype(int)
