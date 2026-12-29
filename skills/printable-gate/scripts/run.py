#!/usr/bin/env python3
"""printable-gate command line. See SKILL.md for how an agent should use it."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from printgate import checks as checks_mod, loadmesh, profile as profile_mod, report  # noqa: E402
from printgate.errors import ModelError  # noqa: E402


def _name(path):
    return Path(path).stem or "model"


def run_check(mesh, units, prof, assumed, name, source, folder):
    """Check one mesh and write its report (and overlay/viewer when available) into folder."""
    result = checks_mod.run_checks(mesh, prof, units)
    rep = report.build_report(name, source, mesh, units, prof, loadmesh.assumptions(units) + assumed, result)
    report.write_report(folder, rep)
    from printgate import overlay, viewer
    nodes = overlay.write_overlay(checks_mod.clean(mesh), result, prof, Path(folder) / "overlay.glb")
    viewer.write_viewer(folder, nodes)
    return rep


def cmd_check(a):
    out = Path(a.out)
    if out.exists():
        raise ModelError(f"{out}: already exists; choose a new output folder")
    prof, assumed = profile_mod.load_profile(a.printer)
    mesh, units = loadmesh.load(a.model, a.units, a.size_mm, prof["weldTolMm"])
    if a.simplify is not None:
        mesh, note = loadmesh.simplify(mesh, a.simplify)
        assumed = assumed + ([note] if note else [])
    from printgate import memory
    short = memory.shortage(len(mesh.faces))
    if short:
        raise ModelError(f"{a.model}: {short}")
    if len(checks_mod.clean(mesh).faces) == 0:
        raise ModelError(f"{a.model}: every triangle has zero area; there is nothing to check")
    out.mkdir(parents=True)
    try:
        (out / "mesh").mkdir()
        mesh.export(out / "mesh" / "original.stl")
        name = _name(a.model)
        rep = run_check(mesh, units, prof, assumed, name, Path(a.model).name, out)
        (out / "mesh" / "units.json").write_text(json.dumps(units, indent=2) + "\n", encoding="utf-8")
        manifest = {"name": name, "source": str(a.model),
                    "args": {"units": a.units, "sizeMm": a.size_mm, "printer": a.printer, "simplify": a.simplify},
                    "profile": prof, "profileAssumptions": assumed,
                    "stages": {"check": "ok"}, "verdicts": {"check": rep["verdict"]["status"]}}
        report.write_manifest(out, manifest)
    except BaseException:
        import shutil
        shutil.rmtree(out, ignore_errors=True)
        raise
    print(f"{rep['verdict']['status']}: {out / 'report.md'}")
    return 2 if rep["verdict"]["status"] == "FAIL" else 0


def _stage(out, need="check"):
    out = Path(out)
    manifest = report.load_manifest(out)
    if manifest.get("stages", {}).get(need) != "ok":
        raise ModelError(f"{out}: run `{need}` first")
    return out, manifest


def _load_stage_mesh(out, rel, manifest):
    """Read a mesh this tool wrote earlier (already in mm)."""
    mesh, _ = loadmesh.load(out / rel, units="mm", weld_tol_mm=manifest["profile"]["weldTolMm"])
    return mesh


def cmd_print(a):
    from printgate import orient
    out, manifest = _stage(a.out)
    name = manifest["name"]
    rel = f"fixed/{name}.stl" if (out / "fixed" / f"{name}.stl").exists() else "mesh/original.stl"
    mesh = checks_mod.clean(_load_stage_mesh(out, rel, manifest))
    prof = manifest["profile"]
    moved, t = orient.oriented(mesh, prof)
    folder = out / "print"
    folder.mkdir(exist_ok=True)
    moved.export(folder / f"{name}.stl")
    moved.export(folder / f"{name}.3mf")
    info = {"source": rel, "transform": [[round(float(v), 6) for v in row] for row in t],
            "sizeMm": [round(float(e), 3) for e in moved.extents],
            "overhangAreaRatio": round(orient.overhang_ratio(moved, prof["overhangDeg"]), 4),
            "fitsBed": orient.fits(moved.extents, prof["bedMm"]),
            "note": "rotated and moved onto z = 0 only; the shape is the same as the source"}
    (folder / "print.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    manifest["stages"]["print"] = "ok"
    report.write_manifest(out, manifest)
    print(f"print files: {folder}")
    return 0


def _check_rebuild_args(a):
    if a.voxel_mm is not None and not a.rebuild:
        raise ModelError("--voxel-mm only applies together with --rebuild")
    if a.voxel_mm is not None and not 0 < a.voxel_mm < float("inf"):
        raise ModelError("--voxel-mm: must be a positive number")
    if a.seal is not None and not a.rebuild:
        raise ModelError("--seal only applies together with --rebuild")
    if a.seal is not None and not 0 <= a.seal <= 6:
        raise ModelError("--seal: must be 0 to 6")
    if a.close_base is not None and not a.rebuild:
        raise ModelError("--close-base only applies together with --rebuild")
    if a.close_base is not None and not 0 < a.close_base < float("inf"):
        raise ModelError("--close-base: must be a positive number of mm")
    if a.join is not None and not a.rebuild:
        raise ModelError("--join only applies together with --rebuild")
    if a.join is not None and not 0 < a.join < float("inf"):
        raise ModelError("--join: must be a positive number of mm")


def cmd_fix(a):
    from printgate import fix
    _check_rebuild_args(a)
    out, manifest = _stage(a.out)
    name, prof = manifest["name"], manifest["profile"]
    if (out / "fixed").exists() and not a.plan:
        raise ModelError(f"{out / 'fixed'}: already exists; this folder was already repaired")
    units = json.loads((out / "mesh" / "units.json").read_text(encoding="utf-8"))
    mesh = _load_stage_mesh(out, "mesh/original.stl", manifest)
    fixed, log = fix.apply_fix(mesh, prof, tuple(a.skip or ()))
    voxel, assumed = a.voxel_mm, list(manifest["profileAssumptions"])
    if a.rebuild and voxel is None:
        from printgate.rebuild import default_voxel
        voxel = default_voxel(fixed, prof["nozzleMm"])
        why = "the nozzle width" if voxel == prof["nozzleMm"] else "the finest grid that fits in memory"
        assumed.append(f"rebuild.voxelMm: {voxel:g} (default: {why})")
    if a.rebuild and a.plan:
        log.append({"step": "rebuild", "action": "rebuild", "count": 1, "items": [{"voxelMm": voxel, "baseMm": a.close_base, "joinMm": a.join}], "flagged": []})
    elif a.rebuild:
        fixed, steps = fix.apply_rebuild(fixed, prof, voxel, tuple(a.skip or ()), a.seal, a.close_base, a.join)
        log += steps
        if a.close_base is not None:
            prof = {**prof, "keepPose": True}
    if a.plan:
        print(json.dumps({"plan": log}, indent=2))
        return 0
    folder = out / "fixed"
    folder.mkdir()
    try:
        fixed.export(folder / f"{name}.stl")
        again = _load_stage_mesh(out, f"fixed/{name}.stl", manifest)   # check the file that was written
        after = run_check(again, {**units, "sizeMm": [round(float(v), 4) for v in again.extents]}, prof,
                          assumed, name, f"fixed/{name}.stl", folder)
        (out / "fix-log.json").write_text(json.dumps({"steps": log}, indent=2) + "\n", encoding="utf-8")
        before = json.loads((out / "report.json").read_text(encoding="utf-8"))
        report.write_compare(out, before, after, log)
    except BaseException:
        import shutil
        shutil.rmtree(folder, ignore_errors=True)
        raise
    manifest["stages"]["fix"] = "ok"
    manifest["profile"] = prof
    manifest["verdicts"]["fix"] = after["verdict"]["status"]
    report.write_manifest(out, manifest)
    print(f"{before['verdict']['status']} -> {after['verdict']['status']}: {out / 'compare.md'}")
    return 2 if after["verdict"]["status"] == "FAIL" else 0


def cmd_slice(a):
    from printgate import slicer
    out, manifest = _stage(a.out)
    name = manifest["name"]
    if not (out / "print" / f"{name}.stl").exists():
        raise ModelError(f"{out}: run `print` first (the slicer judges the print file)")
    result = slicer.run_stage(out, name, manifest["profile"])
    manifest["stages"]["slice"] = "ok" if result["status"] != "not_run" else "not_run"
    manifest["verdicts"]["slice"] = result["status"]
    report.write_manifest(out, manifest)
    summary = report.write_summary(out)
    print(f"slicer {result['status']}: {out / 'summary.md'}")
    return 2 if summary["verdict"]["final"] == "FAIL" else 0


def cmd_all(a):
    _check_rebuild_args(a)
    cmd_check(a)
    step = argparse.Namespace(out=a.out, plan=False, skip=a.skip, rebuild=a.rebuild, voxel_mm=a.voxel_mm, seal=a.seal,
                              close_base=a.close_base, join=a.join)
    cmd_fix(step)
    cmd_print(step)
    return cmd_slice(step)


def cmd_view(a):
    from printgate import viewer
    out, manifest = _stage(a.out)
    for folder in (out, out / "fixed"):
        if (folder / "overlay.glb").exists():
            viewer.write_viewer(folder)
            print(folder / "viewer.html")
    return 0


def _input_args(c):
    c.add_argument("model")
    c.add_argument("--out", required=True)
    size = c.add_mutually_exclusive_group()
    size.add_argument("--units", choices=sorted(loadmesh.UNIT_MM))
    size.add_argument("--size-mm", type=float, dest="size_mm", help="read the longest side as this many mm")
    c.add_argument("--simplify", type=int, metavar="FACES",
                   help="work on a copy with at most this many faces (for meshes too large for this machine)")
    c.add_argument("--printer", help="JSON file overriding printer/repair defaults")


def _repair_args(c):
    c.add_argument("--skip", nargs="+", metavar="STEP", help="repair steps to leave out")
    c.add_argument("--rebuild", action="store_true",
                   help="after the repair, rebuild the model as one closed solid (changes the shape)")
    c.add_argument("--voxel-mm", type=float, dest="voxel_mm", help="rebuild grid size; default: the nozzle width")
    c.add_argument("--seal", type=int, help="how hard to hold gaps shut while rebuilding, 0 to 6; default: automatic")
    c.add_argument("--close-base", type=float, nargs="?", const=5.0, dest="close_base", metavar="MM",
                   help="with --rebuild: close an open underside with a flat floor; walls ending within MM of the "
                        "lowest point (default 5) are carried down to it")
    c.add_argument("--join", type=float, metavar="MM",
                   help="with --rebuild: tie loose pieces to the body with a round strut when the gap is at most MM")


class _Parser(argparse.ArgumentParser):
    def error(self, message):          # exit 2 is reserved for "a FAIL remains"
        self.print_usage(sys.stderr)
        self.exit(1, f"error: {message}\n")


def build_parser():
    p = _Parser(prog="run.py", description="Check a mesh before 3D printing.")
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check", help="check a mesh and write a report")
    _input_args(c)
    c.set_defaults(func=cmd_check)
    c = sub.add_parser("all", help="check, repair, check again, orient, slice")
    _input_args(c)
    _repair_args(c)
    c.set_defaults(func=cmd_all)
    c = sub.add_parser("slice", help="ask the slicer about the file as received and the print file")
    c.add_argument("out")
    c.set_defaults(func=cmd_slice)
    c = sub.add_parser("fix", help="conservative repair, then check again")
    c.add_argument("out")
    c.add_argument("--plan", action="store_true", help="show what would change; write nothing")
    _repair_args(c)
    c.set_defaults(func=cmd_fix)
    c = sub.add_parser("print", help="write the print files in the best orientation found")
    c.add_argument("out")
    c.set_defaults(func=cmd_print)
    c = sub.add_parser("view", help="rewrite viewer.html from the report and overlay")
    c.add_argument("out")
    c.set_defaults(func=cmd_view)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ModelError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except Exception as e:             # a bug or an input nobody planned for: one line, not a traceback
        print(f"error: unexpected {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
