"""Run in Blender background with either Office-A.blend or Office-B.blend."""

import sys
import tempfile
from pathlib import Path
from math import isclose
import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_extension as ep

ep.register()
s = bpy.context.scene
k = s.as_pointer()
p = ep.risk.probability
assert p(60, 20, 100, 360) == 0.999
assert p(60, 40, 100, 0) == 0.4995
assert p(80, 10, 100, 0) == 0
assert p(20, 10, 100, 360.1) == 0
rows = list(ep.risk.rows(s))
assert len(rows) == 6
assert isclose(max(x[-1] for x in rows[:3]), 1.728e-7, rel_tol=1e-6)
assert isclose(max(x[-1] for x in rows), 1.728e-4, rel_tol=1e-6)
folder = Path(bpy.data.filepath).parent
a = (folder / "evacplan_devc.csv").exists()
if a:
    assert bpy.ops.evacplan.load_devices(filepath=str(folder / "evacplan_devc.csv")) == {"FINISHED"}
    assert ep._building_fires[k][0][0].fds
else:
    assert bpy.ops.evacplan.walk() == {"FINISHED"}
    assert ep._rescue_events[k]
print("Reached", ep._walk_summaries[k].reached)
assert ep._walk_summaries[k].reached == (13 if a else 9)
with tempfile.TemporaryDirectory() as d:
    file = Path(d) / "risk.csv"
    assert bpy.ops.evacplan.risk_export(filepath=str(file)) == {"FINISHED"}
    assert len(file.read_text(encoding="utf-8-sig").splitlines()) == 9
assert bpy.ops.evacplan.risk_edit(action="RUN") == {"FINISHED"}
assert len(s.ep_cases[-1].groups) == 3
try:
    list(ep.risk.rows(s))
except ValueError:
    pass
else:
    raise AssertionError("Missing inputs")
g = s.ep_cases[-1].groups[0]
g.mode = "TABLE"
assert ep.risk.start_time(g) == 180
g.mode = "ALARM"
g.threshold = 200
g.inertia = g.notice = 0
assert ep.risk.start_time(g) == 180
g.origin = True
g.area = 100
assert ep.risk.start_time(g) == 6
assert bpy.ops.evacplan.risk_edit(action="DELETE") == {"FINISHED"}
assert len(s.ep_cases) == 2
print("Risk tests OK")
