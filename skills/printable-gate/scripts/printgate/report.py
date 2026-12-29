"""report.json / report.md and the manifest of an output folder."""
import json
from pathlib import Path

import trimesh

from . import __version__
from .checks import overall
from .errors import ModelError

TITLES = {
    "units": "Size and units", "open_edges": "Open edges (holes)", "nonmanifold_edges": "Non-manifold edges",
    "shells": "Separate shells (floating pieces)", "winding": "Face direction",
    "degenerate_faces": "Degenerate faces", "duplicate_faces": "Duplicate faces",
    "thin_walls": "Thin walls (estimate)", "overhang": "Overhang", "bed_fit": "Bed fit",
    "bed_contact": "Bed contact and tipping", "narrow_necks": "Narrow necks (estimate)",
    "self_intersection": "Self-intersection", "part_gaps": "Gaps between parts",
    "print_process": "Material and printing", "slicer": "Slicer",
}


def build_report(name, source, mesh, units, profile, assumptions, checks):
    return {
        "name": name, "source": source, "tool": f"printable-gate {__version__}",
        "units": {k: v for k, v in units.items() if k not in ("userGaveSize", "verticesInFile")},
        "assumptions": assumptions,
        "profile": profile,
        "mesh": {"vertices": int(len(mesh.vertices)), "faces": int(len(mesh.faces)),
                 "verticesInFile": int(units.get("verticesInFile", len(mesh.vertices))),
                 "weldTolMm": profile["weldTolMm"]},
        "checks": checks,
        "verdict": overall(checks),
    }


def _loc(loc):
    bits = [f"at ({', '.join(f'{v:g}' for v in loc['centerMm'])}) mm"]
    for key, label in (("edges", "edges"), ("perimeterMm", "perimeter mm"), ("sizeMm", "size mm"), ("heightMm", "height mm"),
                       ("gapMm", "gap mm"), ("thicknessMm", "thickness mm"), ("areaMm2", "cross-section mm2"), ("faces", "faces")):
        if key in loc:
            value = loc[key]
            bits.append(f"{label} {' x '.join(f'{v:g}' for v in value) if isinstance(value, list) else f'{value:g}'}")
    return ", ".join(bits)


def markdown(report, limit=5):
    v = report["verdict"]
    head = v["status"] + (f" — not checked: {', '.join(v['notChecked'])}" if v["notChecked"] else "")
    lines = [f"# Print check — {report['name']}", "", f"**Verdict: {head}**", "",
             f"Source `{report['source']}` · {report['mesh']['faces']} faces · "
             f"size {' x '.join(f'{s:g}' for s in report['units']['sizeMm'])} mm", "",
             "## Assumptions", ""]
    lines += [f"- {a}" for a in report["assumptions"]] or ["- none"]
    lines += ["", "## Checks", "", "| check | status | count | note |", "| --- | --- | --- | --- |"]
    for key, c in report["checks"].items():
        lines.append(f"| {TITLES.get(key, key)} (`{key}`) | {c['status']} | {c['count']} | {c.get('note', '')} |")
    for key, c in report["checks"].items():
        if not c.get("locations"):
            continue
        lines += ["", f"### {TITLES.get(key, key)}", ""]
        lines += [f"- {_loc(l)}" for l in c["locations"][:limit]]
        if c["total"] > limit:
            lines.append(f"- ... {c['total'] - limit} more in report.json")
    return "\n".join(lines) + "\n"


def write_report(out, report):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (out / "report.md").write_text(markdown(report), encoding="utf-8")


def load_manifest(out):
    try:
        return json.loads((Path(out) / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ModelError(f"{out}: not a printable-gate output folder (run `check` first)") from e


def write_manifest(out, manifest):
    manifest["tool"] = {"printable-gate": __version__, "trimesh": trimesh.__version__}
    (Path(out) / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def rebuild_note(log):
    """One sentence about the rebuild, or None when the model was only repaired."""
    info = next((s["items"][0] for s in log if s["step"] == "rebuild"), None)
    if info is None:
        return None
    d = info["deviationMm"]
    text = (f"Rebuilt as a new solid on a {info['voxelMm']:g} mm grid; the shape changed. New surface to source surface: "
            f"median {d['p50']:g} mm, 95% within {d['p95']:g} mm, largest {d['max']:g} mm (sampled). Hollows and hidden "
            f"inner geometry were filled, gaps up to about {max(info['sealMm'], info['voxelMm']):g} mm may have "
            f"closed, and colours are gone. Parts thinner than about {2 * info['voxelMm']:g} mm were thickened towards that.")
    if info.get("baseMm"):
        text += (f" The open underside was closed with a flat floor; walls that ended within {info['baseMm']:g} mm of the "
                 f"lowest point were carried down to it, and the print file stands on it.")
    joined = next((s["items"] for s in log if s["step"] == "join"), [])
    if joined:
        text += (f" {len(joined)} loose piece(s) were tied to the model with a round strut that was not in the source "
                 f"(gaps of {', '.join(format(j["gapMm"], 'g') for j in joined[:5])} mm).")
    if not info["closed"]:
        text += " No enclosed inside was found: the openings are too large to seal, so only the skin was made solid."
    return text


def build_compare(before, after, log):
    from .fix import SUGGESTIONS
    rows, flagged = [], []
    for key, b in before["checks"].items():
        a = after["checks"].get(key, {"status": "not_run", "count": 0})
        rows.append({"check": key, "before": {"status": b["status"], "count": b["count"]},
                     "after": {"status": a["status"], "count": a["count"]}})
        if a["status"] in ("WARN", "FAIL"):
            flagged.append({"check": key, "status": a["status"], "count": a["count"],
                            "suggestion": SUGGESTIONS.get(key, "not changed")})
    return {"name": before["name"],
            "verdict": {"before": before["verdict"], "after": after["verdict"]},
            "checks": rows,
            "changed": [{"step": s["step"], "action": s["action"], "count": s["count"]} for s in log if s["count"]],
            "loadNote": (f"{before['mesh']['verticesInFile'] - before['mesh']['vertices']} coincident vertices were "
                         f"merged when the file was read (for the first check too; not a repair)"),
            "rebuild": rebuild_note(log),
            "flaggedOnly": flagged,
            "assumptions": after["assumptions"]}


def compare_markdown(c):
    lines = [f"# Before / after — {c['name']}", "",
             f"**{c['verdict']['before']['status']} -> {c['verdict']['after']['status']}**", "",
             "| check | before | after |", "| --- | --- | --- |"]
    for r in c["checks"]:
        lines.append(f"| {TITLES.get(r['check'], r['check'])} | {r['before']['status']} ({r['before']['count']}) "
                     f"| {r['after']['status']} ({r['after']['count']}) |")
    lines += ["", "## Changed", ""]
    lines += [f"- {s['step']}: {s['action']} x {s['count']}" for s in c["changed"]] or ["- nothing"]
    lines += ["", c["rebuild"]] if c.get("rebuild") else []
    lines += ["", "## Flagged, not changed", ""]
    lines += [f"- {TITLES.get(f['check'], f['check'])} ({f['status']}, {f['count']}): {f['suggestion']}"
              for f in c["flaggedOnly"]] or ["- nothing"]
    lines += ["", "## Assumptions still in force", ""] + ([f"- {a}" for a in c["assumptions"]] or ["- none"])
    return "\n".join(lines) + "\n"


def write_compare(out, before, after, log):
    c = build_compare(before, after, log)
    (Path(out) / "compare.json").write_text(json.dumps(c, indent=2) + "\n", encoding="utf-8")
    (Path(out) / "compare.md").write_text(compare_markdown(c), encoding="utf-8")
    return c


def build_summary(out):
    """One page for the person: what was found, changed, left alone, assumed and not checked."""
    out = Path(out)
    read = lambda rel: json.loads((out / rel).read_text(encoding="utf-8")) if (out / rel).exists() else None
    before, after, compare, slicer = read("report.json"), read("fixed/report.json"), read("compare.json"), read("slicer/slicer.json")
    last = after or before
    order = {"PASS": 0, "WARN": 1, "FAIL": 2}
    s_before = (slicer or {}).get("before", {}).get("status", "not_run") if slicer else "not_run"
    s_after = (slicer or {}).get("status", "not_run")
    final = max([last["verdict"]["status"]] + ([s_after] if s_after in order else []), key=order.get)
    not_checked = list(last["verdict"]["notChecked"]) + ([] if s_after in order else ["slicer"])
    if s_after in order:
        how = (f"{slicer['version']}, layer {slicer['settings']['layerHeightMm']} mm, "
               f"nozzle {slicer['settings']['nozzleMm']} mm, "
               f"bed {' x '.join(f'{b:g}' for b in slicer['settings']['bedMm'])} mm, "
               f"{'supports on, ' if slicer['settings'].get('supports') else ''}other settings at program defaults")
        if s_after == "PASS":
            statement = f"Sliced without warnings in {how}."
        elif s_after == "WARN":
            statement = (f"Sliced with warnings in {how}: " + "; ".join(
                slicer["after"]["warnings"] + slicer["after"]["errors"] or ["mesh reported as not manifold"])).rstrip(".") + "."
        else:
            statement = (f"Did not slice in {how}: " + "; ".join(slicer["after"]["errors"])).rstrip(".") + "."
    else:
        statement = "The slicer was not run, so nothing is known about how this file slices."
    geo = last["verdict"]["status"]
    statement += {"PASS": " No geometric check failed or warned.", "WARN": " Geometric checks left warnings.",
                  "FAIL": " At least one geometric check still fails."}[geo]
    statement += f" Not checked: {', '.join(not_checked)}." if not_checked else ""
    return {"name": before["name"],
            "verdict": {"before": before["verdict"]["status"], "after": after["verdict"]["status"] if after else None,
                        "slicerBefore": s_before, "slicerAfter": s_after, "final": final},
            "statement": statement, "notChecked": not_checked, "assumptions": last["assumptions"],
            "changed": compare["changed"] if compare else [],
            "rebuild": compare.get("rebuild") if compare else None,
            "flaggedOnly": compare["flaggedOnly"] if compare else [],
            "slicer": slicer}


def write_summary(out):
    s = build_summary(out)
    v = s["verdict"]
    lines = [f"# Summary — {s['name']}", "", f"**Final: {v['final']}**", "", s["statement"], "",
             "| stage | result |", "| --- | --- |",
             f"| check (as received) | {v['before']} |", f"| check (after repair) | {v['after'] or 'not run'} |",
             f"| slicer (as received) | {v['slicerBefore']} |", f"| slicer (print file) | {v['slicerAfter']} |",
             "", "## Changed", ""]
    lines += [f"- {c['step']}: {c['action']} x {c['count']}" for c in s["changed"]] or ["- nothing"]
    lines += ["", s["rebuild"]] if s["rebuild"] else []
    lines += ["", "## Flagged, not changed", ""]
    lines += [f"- {TITLES.get(f['check'], f['check'])} ({f['status']}, {f['count']}): {f['suggestion']}"
              for f in s["flaggedOnly"]] or ["- nothing"]
    if s["slicer"] and s["slicer"].get("before"):
        for tag in ("before", "after"):
            part = s["slicer"][tag]
            lines += ["", f"## Slicer, {'as received' if tag == 'before' else 'print file'}", "",
                      f"- G-code written: {'yes' if part['gcode'] else 'no'}",
                      f"- manifold: {part['manifold']}, open edges: {part['openEdges']}, parts: {part['parts']}"]
            lines += [f"- warning: {w}" for w in part["warnings"]] + [f"- error: {e}" for e in part["errors"]]
    elif v["slicerAfter"] == "not_run":
        lines += ["", "## Slicer", "", "- The slicer was not run."]
    lines += ["", "## Assumptions", ""] + ([f"- {a}" for a in s["assumptions"]] or ["- none"])
    lines += ["", "## Not checked", ""] + ([f"- {n}" for n in s["notChecked"]] or ["- nothing"])
    (Path(out) / "summary.json").write_text(json.dumps(s, indent=2) + "\n", encoding="utf-8")
    (Path(out) / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return s
