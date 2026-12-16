"""Blender background, --factory-startup --python-exit-code 1 --python experiments/check_engineering.py"""

import math
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import bpy
from mathutils import Vector

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
import blender_extension as ep

ep.register()
from blender_extension import risk_times, engineering


def route(x, y, z, seconds):
    pt = Vector((x, y, z))
    return ([pt, pt], [0.0, seconds], 1.0, 0.0, 1.7, "x", "door", 1)


# Strict inequality, independent floors, a lone stopped person, simultaneous cells.
line = [route(0.5, 0.2, 0, 9) for _ in range(5)]
assert risk_times.congestion(line + [route(0.5, 0.2, 3, 7)], 1, 0.1) == {0.0: 0.0, 3.0: 0.0}
assert risk_times.congestion(line + [route(0.2, 0.2, 0, 4)], 1, 0.1)[0] == 4.0
line2 = [route(2.5, 0.1, 0, 3) for _ in range(6)]
assert risk_times.congestion(line + line2 + [route(0.2, 0.2, 0, 4)], 1, 0.1)[0] == 4.0
r = route(0.5, 0.2, 0, 4)
r[0][-1] = Vector((1.5, 0.2, 0))
assert risk_times.congestion(line + [r], 1, 0.1)[0] == 2.0

# Independent routes and a short series without blockage.
graph = {0: [1, 2], 1: [0], 2: [0]}
fld = SimpleNamespace(
    times=[0, 10],
    samples=[(20, 30), (120, 10)],
    columns=[{"TEMPERATURE": 0}, {"VISIBILITY": 1}],
    owners={1: 0, 2: 1},
)


def loss():
    return risk_times.loss_time(graph, {0}, {1, 2}, set(), fld, 15)[0]


assert loss() == 7.5
fld.samples[-1] = (120, 25)
assert loss() is None
fld.columns[1] = {"CO": 1}
fld.samples = [(20, 0), (120, 0.00116)]
assert loss() == 10
fld.times = [0, 2, 4, 6]
fld.samples = [(20, 0), (80, 0), (20, 0), (20, 0.002)]
assert loss() is None
# Different probe offsets must not be added as whole doses.
field = ep.fds_motion.Field(
    ([], [0, 2, 4], [(0.0, 0.5), (0.1, 0.8), (0.2, 1.2)]),
    {0: {"FED": 0}, 1: {"FED": 1}},
    {0: 0, 1: 1},
    60,
    2,
)
series = engineering.exposure(field, {tuple(p): i for i, p in enumerate(r[0])}, r, 0, 8)
assert math.isclose(series[1][-1], 0.5) and series[2][-1] == 4.0
assert math.isclose(engineering.sample(series, 3)[0], 0.3)
assert math.isclose(engineering.sample(series, 9)[0], 0.5)

demo = root / "Versions/EvacPlan-Auto-Office"
bpy.ops.wm.open_mainfile(filepath=str(demo / "Auto-Office.blend"))
scene = bpy.context.scene
key = scene.as_pointer()
assert scene.evacplan_simulation.crowd_physics
# This numerical reference was recorded with cardinal grid routes.
scene.evacplan_simulation.theta = False
assert bpy.ops.evacplan.load_devices(filepath=str(demo / "evacplan_devc.csv")) == {"FINISHED"}
summary = ep._walk_summaries[key]
case = scene.ep_cases[0]
assert case.automatic and 2 < case.block < 2.1 and 5 < case.groups[0].jam < 5.3
assert len(summary.fed) == 22 and summary.reached == 18 and summary.rset is None
assert len(summary.stairs) == 4 and summary.completion[6.4] is None
assert any("6.4 м" in msg and warn for msg, warn in ep.bim.checks(scene))
assert any(x[-1] > ep.risk.LIMIT for x in ep.risk.rows(scene))
with tempfile.TemporaryDirectory() as d:
    for cmd, file in [
        (bpy.ops.evacplan.engineering_csv, "sim"),
        (bpy.ops.evacplan.risk_export, "risk"),
    ]:
        p = Path(d) / (file + ".csv")
        assert cmd(filepath=str(p)) == {"FINISHED"}
        assert p.stat().st_size > 100
    ep.reset_scene_preview(bpy.context)
    for o in scene.objects:
        if o.evacplan_marker.kind == "STAIR":
            o.evacplan_marker.exit_blocked = False
    assert bpy.ops.evacplan.walk() == {"FINISHED"}
    assert not case.block and ep._walk_summaries[key].block is None
    try:
        list(ep.risk.rows(scene))
    except ValueError:
        pass
    else:
        raise AssertionError("Must not reuse old ASET")
    ep.reset_scene_preview(bpy.context)

folder = demo / "Ventilation"
bpy.ops.wm.open_mainfile(filepath=str(folder / "Ventilation.blend"))
scene = bpy.context.scene
key = scene.as_pointer()
assert bpy.ops.evacplan.load_devices(filepath=str(folder / "evacplan_devc.csv")) == {"FINISHED"}
summary = ep._walk_summaries[key]
assert summary.reached == 2 and summary.rset > 7
assert all(abs(d[2][-1] - 7) < 0.001 for d in summary.fed.values())
assert max(d[1][-1] for d in summary.fed.values()) > 0
with (folder / "base_devc.csv").open() as f:
    labels, t, samples = ep.review.read_devices(f)
assert samples[-1][0] > ep.review.devices[key][2][-1][0] + 10
assert "RAMP_Q" in (folder / "evacplan.fds").read_text()
assert "SURF_ID6" in (folder / "evacplan.fds").read_text()
if "--ifc" in sys.argv:
    assert bpy.ops.evacplan.import_ifc(filepath=str(demo / "test.ifc")) == {"FINISHED"}
    objects = [o for o in scene.objects if "IFC GlobalId" in o]
    assert len(objects) == 21 and len({o["IFC level"] for o in objects}) == 3
    assert sum(o.evacplan_marker.opening == "DOOR" for o in objects) == 3
print("Engineering checks passed")
