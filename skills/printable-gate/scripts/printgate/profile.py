"""Printer and repair settings. Every default that is used is reported as an assumption."""
import json
import math
from pathlib import Path

from .errors import ModelError

GROUPS = {
    "printer": {"bedMm": [220, 220, 250], "nozzleMm": 0.4, "minWallMm": 0.8, "overhangDeg": 45},
    "repair": {"floaterMaxRatio": 0.05, "holeMaxEdges": 16, "holeMaxPerimeterRatio": 0.05},
    "analysis": {"gapTolMm": 0.05, "weldTolMm": 1e-4},
}
DEFAULTS = {k: v for group in GROUPS.values() for k, v in group.items()}
_GROUP_OF = {k: name for name, group in GROUPS.items() for k in group}


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def load_profile(path=None):
    """Return (profile, assumption lines). path: JSON file with any subset of DEFAULTS' keys."""
    given = {}
    if path is not None:
        try:
            given = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise ModelError(f"{path}: cannot read printer profile ({e})") from e
        if not isinstance(given, dict):
            raise ModelError(f"{path}: printer profile must be a JSON object")
    unknown = sorted(set(given) - set(DEFAULTS))
    if unknown:
        raise ModelError(f"printer profile: unknown key(s) {', '.join(unknown)}; allowed: {', '.join(DEFAULTS)}")
    profile = {**DEFAULTS, **given}
    bed = profile["bedMm"]
    if not (isinstance(bed, list) and len(bed) == 3 and all(_num(v) and v > 0 for v in bed)):
        raise ModelError("printer profile: bedMm must be three positive numbers [x, y, z]")
    for key in DEFAULTS:
        if key == "bedMm":
            continue
        if not (_num(profile[key]) and profile[key] > 0):
            raise ModelError(f"printer profile: {key} must be a positive number")
    if not 0 < profile["overhangDeg"] < 90:
        raise ModelError("printer profile: overhangDeg must be between 0 and 90 (exclusive)")
    assumed = [f"{_GROUP_OF[k]}.{k}: {json.dumps(v)} (default)" for k, v in DEFAULTS.items() if k not in given]
    return profile, assumed
