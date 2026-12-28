"""viewer.html: one self-contained page (inlined three.js bundle + overlay GLB). No network.

Data block <script type="application/json" id="printgate-data">:
  {"name", "verdict": {"status", "notChecked"}, "sizeMm": [x, y, z],
   "checks": {id: {"title", "status", "count"}}, "nodes": [node names], "assumptions": [...],
   "glbBase64": str}
URL flags for screen capture: ?clean=1 hides the panel, ?spin=1 turns the model,
?hide=defects shows the body alone. window.printgate = {ready, setAngle(deg), show(node, on)}.
"""
import base64
import json
from pathlib import Path

from .errors import ModelError
from .report import TITLES

ASSETS = Path(__file__).resolve().parents[2] / "assets" / "viewer"


def write_viewer(folder, nodes=None):
    folder = Path(folder)
    try:
        report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
        glb = (folder / "overlay.glb").read_bytes()
    except OSError as e:
        raise ModelError(f"{folder}: report.json and overlay.glb are needed for the viewer ({e})") from e
    if nodes is None:
        import trimesh
        nodes = list(trimesh.load(folder / "overlay.glb", process=False).geometry)
    data = {
        "name": report["name"], "verdict": report["verdict"], "sizeMm": report["units"]["sizeMm"],
        "assumptions": report["assumptions"],
        "checks": {k: {"title": TITLES.get(k, k), "status": c["status"], "count": c["count"]}
                   for k, c in report["checks"].items()},
        "nodes": nodes, "glbBase64": base64.b64encode(glb).decode("ascii"),
    }
    template = (ASSETS / "template.html").read_text(encoding="utf-8")
    bundle = (ASSETS / "viewer.bundle.js").read_text(encoding="utf-8").replace("</script", "<\\/script")
    payload = json.dumps(data).replace("</", "<\\/")
    html = template.replace("__TITLE__", report["name"].replace("<", "").replace("&", ""))
    html = html.replace("/*__DATA__*/", payload, 1).replace("/*__BUNDLE__*/", bundle, 1)
    (folder / "viewer.html").write_text(html, encoding="utf-8")
