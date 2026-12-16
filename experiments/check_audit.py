"""Run in Blender background with Versions/EvacPlan-Rescue/Office-Rescue.blend."""

import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_extension as ep

ep.register()
s = bpy.context.scene
cfg = s.evacplan_simulation
cfg.experiments = 1000
cfg.preview_first = cfg.extended = cfg.layered = True
key = s.as_pointer()
assert bpy.ops.evacplan.audit() == {"FINISHED"}
r = ep.audit.runs[key]
assert len(r["rows"]) == 1000
assert len(r["plan"]["batch"]["table"]) == 13
assert r["before"]["total"] == 13
print("BEFORE", r["before"]["arrivals"], r["shift"], flush=True)
for t in (0.1, 0.5, 1.0, 0.0):
    cfg.playhead = t
assert bpy.ops.evacplan.ignitions() == {"FINISHED"}
print("FIRES", r["fires"], flush=True)
assert len(r["fires"]) == 3
cfg.shift_wall = cfg.widen = True
assert bpy.ops.evacplan.apply_audit() == {"FINISHED"}
copy = bpy.context.scene
assert s != copy and all("Новый выход · ИИ" not in o.name for o in s.objects)
result = ep.audit.runs[copy.as_pointer()]
assert result["after"]["total"] == 13
print("AFTER", result["after"]["arrivals"], result["changes"], flush=True)
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    assert bpy.ops.evacplan.web(filepath=str(root / "Compare.html")) == {"FINISHED"}
    html = (root / "Compare.html").read_text(encoding="utf-8")
    assert "__PAYLOAD__" not in html and "Новый выход" in html
    assert bpy.ops.evacplan.audit_jobs(filepath=str(root / "Batch.json")) == {"FINISHED"}
    batch = root / "Batch"
    ep.audit.ensemble.worker(batch, 1, 2)
    try:
        ep.audit.ensemble.merge(batch)
    except ValueError:
        pass
    else:
        raise AssertionError("Partial batch accepted")
    ep.audit.ensemble.worker(batch, 2, 2)
    assert ep.audit.ensemble.merge(batch) == r["stats"]
    assert bpy.ops.evacplan.audit_merge(filepath=str(batch / "input.json")) == {"FINISHED"}
    ep.reset_scene_preview(bpy.context)
    bpy.ops.scene.new(type="NEW")
    dxf = root / "sample.dxf"
    header = "0\nSECTION\n2\nENTITIES\n"
    body = "".join(
        f"0\nLINE\n8\n{layer}\n10\n{i}\n20\n0\n11\n{i + 1}\n21\n0\n31\n{3 if i == 3 else 0}\n"
        for i, layer in enumerate(["WALL", "DOOR", "WINDOW", "STAIR"])
    )
    dxf.write_text(header + body + "0\nENDSEC\n0\nEOF\n")
    assert bpy.ops.evacplan.dxf(filepath=str(dxf), scale="1") == {"FINISHED"}
    assert bpy.ops.evacplan.recognize() == {"FINISHED"}
    objects = bpy.context.scene.objects
    assert objects["DOOR"].evacplan_marker.auto_door
    assert any(o.evacplan_marker.opening == "WINDOW" for o in objects)
    assert any(o.evacplan_marker.kind == "STAIR" for o in objects)
    pts = {0: Vector((1.5, -0.3, 0)), 1: Vector((1.5, 0.3, 0))}
    edges = {0: [1], 1: [0]}
    gates, doors, _ = ep.advanced.structures(bpy.context, pts, edges, 1)
    assert gates and 1 not in ep.dynamics.smoke_times(edges, pts, [0], 1, gates)
    hist = SimpleNamespace(
        opened={}, fallen={}, debris=set(), debris_time={}, fire={0: 1}, cleared={}
    )
    assert ep.advanced.open_near(hist, doors, gates, pts[0], pts[1], 5, 1)
    assert ep.dynamics.smoke_times(edges, pts, [0], 1, gates)[1] > 5
    blocked = set()
    assert ep.advanced.collapse(hist, {"roof": (3, {0}, -2)}, 4, blocked) and blocked == {0}
print("AUDIT TEST OK")
