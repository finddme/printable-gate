"""Optional slicer stage: ask a real slicer (PrusaSlicer's command line) what it makes of a file.

The slicer is an external program; it is never bundled. Without it the stage records not_run.
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

LAYER_HEIGHT_MM = 0.2
TIMEOUT_S = 600
_NOISE = re.compile(r"^\[[0-9: .-]+\]\s*\[0x[0-9a-f]+\]\s*\[trace\]")
_PROGRESS = re.compile(r"^\d+ => ")


def find_slicer():
    """Path of the slicer program, or None. PRINTGATE_SLICER overrides the PATH lookup."""
    forced = os.environ.get("PRINTGATE_SLICER")
    if forced:
        return forced if (os.path.isfile(forced) and os.access(forced, os.X_OK)) or shutil.which(forced) else None
    for name in ("prusa-slicer", "prusa-slicer-console", "PrusaSlicer"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _run(args):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=TIMEOUT_S)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {TIMEOUT_S} s"
    except OSError as e:
        return 127, str(e)


def _clean(text):
    return "\n".join(l for l in text.splitlines() if not _NOISE.match(l))


def version(program):
    _, text = _run([program, "--help"])
    for line in _clean(text).splitlines():
        m = re.match(r"(PrusaSlicer-\S+)", line.strip())
        if m:
            return m.group(1)
    return "unknown"


def parse_info(text):
    out = {}
    names = {"manifold": "manifold", "open_edges": "openEdges", "number_of_parts": "parts", "number_of_facets": "facets"}
    for line in text.splitlines():
        m = re.match(r"\s*(\w+)\s*=\s*(\S+)", line)
        if not m or m.group(1) not in names:
            continue
        key, value = names[m.group(1)], m.group(2)
        out[key] = (value == "yes") if key == "manifold" else int(float(value))
    return out


def parse_messages(text):
    """(warnings, errors) as the slicer worded them."""
    warnings, errors, block = [], [], False
    for line in _clean(text).splitlines():
        line = line.strip()
        if block and line and not _PROGRESS.match(line):     # a warning runs on until the next blank line
            warnings.append(line)
            continue
        block = False
        if not line or _PROGRESS.match(line):
            continue
        low = line.lower()
        if low.startswith("print warning:"):
            warnings.append(line.split(":", 1)[1].strip())
            block = True
        elif "warning" in low:
            warnings.append(line)
        elif low.startswith("what():"):
            errors.append(line.split(":", 1)[1].strip())
        elif low.startswith("no layers were detected") or low.startswith("error") or "exception" in low:
            errors.append(line)
    return warnings, errors


def slice_file(program, stl, out_dir, tag, profile, supports=False):
    """Run --info and --export-gcode on one STL; write <tag>.log (and <tag>.gcode when it slices)."""
    out_dir = Path(out_dir)
    gcode = out_dir / f"{tag}.gcode"
    gcode.unlink(missing_ok=True)          # never count a file left by an earlier run
    bx, by, bz = profile["bedMm"]
    code_i, info_text = _run([program, "--info", str(stl)])
    code_s, slice_text = _run([program, "--export-gcode", "--layer-height", str(LAYER_HEIGHT_MM),
                               "--nozzle-diameter", str(profile["nozzleMm"]),
                               "--bed-shape", f"0x0,{bx:g}x0,{bx:g}x{by:g},0x{by:g}",
                               "--center", f"{bx / 2:g},{by / 2:g}", "--max-print-height", f"{bz:g}",
                               *(["--support-material"] if supports else []),
                               "-o", str(gcode), str(stl)])
    (out_dir / f"{tag}.log").write_text(
        f"$ slicer --info {Path(stl).name}\n{_clean(info_text)}\n\n$ slicer --export-gcode {Path(stl).name}\n"
        f"{_clean(slice_text)}\n", encoding="utf-8")
    warnings, errors = parse_messages(slice_text)
    made = gcode.is_file() and gcode.stat().st_size > 0
    info = parse_info(info_text)
    if not made:
        status = "FAIL"
        if not errors:
            errors = [f"the slicer wrote no G-code (exit code {code_s})"]
    elif warnings or errors or info.get("manifold") is False:
        status = "WARN"
    else:
        status = "PASS"
    return {"status": status, "file": Path(stl).name, "gcode": bool(made), "manifold": info.get("manifold"),
            "openEdges": info.get("openEdges"), "parts": info.get("parts"), "warnings": warnings,
            "errors": errors, "log": f"{tag}.log"}


def toolpath(gcode):
    """Extruding moves per layer: {"layers": [{"z": mm, "paths": [[[x, y], ...], ...]}]}."""
    relative, x, y, z, e = False, None, None, 0.0, 0.0
    layers, current, path = {}, None, None
    for raw in Path(gcode).read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.split(";", 1)[0].strip()
        if not line:
            continue
        word = line.split()[0]
        if word == "M83":
            relative = True
        elif word == "M82":
            relative = False
        elif word == "G92":
            m = re.search(r"E(-?[\d.]+)", line)
            if m:
                e = float(m.group(1))
        if word not in ("G0", "G1"):
            continue
        args = {m.group(1): float(m.group(2)) for m in re.finditer(r"([XYZE])(-?\d*\.?\d+)", line)}
        if "Z" in args:
            z, path = args["Z"], None
        nx, ny = args.get("X", x), args.get("Y", y)
        extruding = False
        if "E" in args:
            extruding = args["E"] > 0 if relative else args["E"] > e + 1e-9
            if not relative:
                e = args["E"]
        moved = ("X" in args or "Y" in args) and nx is not None and ny is not None
        if moved and extruding and x is not None and y is not None:
            if path is None or current != z:
                current = z
                path = [[round(x, 2), round(y, 2)]]
                layers.setdefault(round(z, 3), []).append(path)
            path.append([round(nx, 2), round(ny, 2)])
        elif moved:
            path = None
        x, y = nx, ny
    return {"layers": [{"z": z, "paths": layers[z]} for z in sorted(layers)]}


def needs_supports(out):
    """What the overhang check said about the file that is printed (after the repair when there was one)."""
    for rel in ("fixed/report.json", "report.json"):
        if (Path(out) / rel).exists():
            return json.loads((Path(out) / rel).read_text(encoding="utf-8"))["checks"]["overhang"]["status"] == "WARN"
    return False


def run_stage(out, name, profile):
    """Slice the original (as received) and the print file. Returns the slicer.json content."""
    out = Path(out)
    folder = out / "slicer"
    folder.mkdir(exist_ok=True)
    program = find_slicer()
    if program is None:
        result = {"status": "not_run", "note": "no slicer found (install PrusaSlicer or set PRINTGATE_SLICER)"}
    else:
        shutil.copyfile(out / "mesh" / "original.stl", folder / "before.stl")
        supports = needs_supports(out)
        before = slice_file(program, folder / "before.stl", folder, "before", profile)
        after = slice_file(program, out / "print" / f"{name}.stl", folder, "after", profile, supports)
        after["file"] = f"print/{name}.stl"
        if after["gcode"]:
            (folder / "toolpath.json").write_text(json.dumps(toolpath(folder / "after.gcode")), encoding="utf-8")
        if before["gcode"]:
            (folder / "toolpath-before.json").write_text(json.dumps(toolpath(folder / "before.gcode")), encoding="utf-8")
        result = {"status": after["status"], "slicer": "PrusaSlicer", "version": version(program),
                  "settings": {"layerHeightMm": LAYER_HEIGHT_MM, "nozzleMm": profile["nozzleMm"],
                               "bedMm": profile["bedMm"], "supports": supports, "other": "program defaults"},
                  "note": "before = the file as received (same size reading, same pose); "
                          "after = the repaired file turned into its print orientation"
                          + (", with the slicer's automatic supports on because the overhang check asked for them" if supports else ""),
                  "before": before, "after": after}
    (folder / "slicer.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result
