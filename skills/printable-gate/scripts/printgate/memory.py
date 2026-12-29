"""Say so before a mesh is too large for the machine, instead of being killed half way."""
import math
import os
from pathlib import Path

BASE_MB = 400
MB_PER_100K_FACES = 300       # measured peak of check and repair, rounded up
REBUILD_BYTES_PER_CELL = 80   # measured: 0.85 GB for 8 million cells, about 3.5 GB for 40 million


def available_mb():
    """Free memory in MB, also inside a container with a limit; None when it cannot be told."""
    given = os.environ.get("PRINTGATE_MEMORY_MB")
    if given:
        return float(given)
    free = []
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                free.append(int(line.split()[1]) / 1024)
        group = Path("/sys/fs/cgroup")
        limit = (group / "memory.max").read_text().strip()
        if limit != "max":
            free.append((int(limit) - int((group / "memory.current").read_text())) / 1024 ** 2)
    except (OSError, ValueError):
        pass
    return min(free) if free else None


def needed_mb(faces):
    return BASE_MB + faces / 100_000 * MB_PER_100K_FACES


def shortage(faces):
    """A message when the mesh probably does not fit, else None."""
    free, need = available_mb(), needed_mb(faces)
    if free is None or need <= free:
        return None
    fit = int(max(0, free * 0.9 - BASE_MB) / MB_PER_100K_FACES * 100_000) // 50_000 * 50_000
    fit = min(fit, 500_000)
    way = (f"check a simplified copy with --simplify {fit}" if fit >= 50_000 else "free some memory, or check a smaller copy with --simplify N")
    return (f"{faces:,} faces need about {need / 1000:.1f} GB of memory and {free / 1000:.1f} GB is free; {way}")


def rebuild_shortage(cells, voxel_mm):
    """The same for the rebuild, whose need depends on its grid."""
    free, need = available_mb(), BASE_MB + cells * REBUILD_BYTES_PER_CELL / 1e6
    if free is None or need <= free:
        return None
    room = max(free * 0.9 - BASE_MB, 100) * 1e6 / REBUILD_BYTES_PER_CELL
    coarser = math.ceil(voxel_mm * (cells / room) ** (1 / 3) * 20) / 20
    return (f"rebuild: a {voxel_mm:g} mm grid needs about {need / 1000:.1f} GB of memory and {free / 1000:.1f} GB is free; "
            f"free some memory or use --voxel-mm {coarser:g} (coarser: less detail)")
