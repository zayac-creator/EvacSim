"""Blender background test with Versions/EvacPlan-Theta/Office-Theta.blend."""

import sys
import tempfile
from pathlib import Path
import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_extension as ep

ep.register()
scene = bpy.context.scene
cfg = scene.evacplan_simulation
# Model enclosed stairs for dose and posture checks. Open air is tested in check_street.
cfg.outdoor_enabled = False
key = scene.as_pointer()
cfg.smoke_response = True
cfg.smoke_load = 2.0
name = "Сотрудник 3.1"
person = scene.objects[name]
original = person.data
assert bpy.ops.evacplan.walk() == {"FINISHED"}
summary = ep._walk_summaries[key]
track = summary.breathing[name]
assert summary.reached == 11 and summary.total == 13 and summary.rset is None
assert len(summary.breathing) == 13
assert sorted(track.values) == track.values and track.values[-1] == 100
assert summary.breathing["Сотрудник 1.1"].values[-1] == 0
assert not track.measured and track.down and [m for t, m in track.changes] == [0, 1, 2, 3]
route = next(r for r in ep._walkthroughs[key][1] if r[-3] == name)
assert not route[-2] and abs(route[3] + route[1][-1] / route[2] - track.down) < 0.0001
assert ep.route_pose(route, track.down + 10)[0] == ep.route_pose(route, track.down + 1)[0]
heights = []
for t, m in track.changes + [track.changes[0]]:
    assert bpy.ops.evacplan.observe(mode="SMOKE_EVENT", second=t + 1) == {"FINISHED"}
    assert track.sample(ep.preview_elapsed(key))[0] == m
    heights.append(max(v.co.z for v in person.data.vertices))
assert heights[0] > heights[1] > heights[2] > heights[3] and heights[3] < 0.22
assert heights[-1] == heights[0]
print("Office response", track.down, heights)
with tempfile.TemporaryDirectory() as folder:
    output = Path(folder) / "doses.csv"
    assert bpy.ops.evacplan.engineering_csv(filepath=str(output)) == {"FINISHED"}
    report = output.read_text(encoding="utf-8-sig")
    assert name in report and "Без сознания" in report and "Учебные баллы" in report
ep.reset_scene_preview(bpy.context)
assert person.data == original

# A controlled FED series with a non-zero baseline. A visibility change alone
# must not inject an extra synthetic dose into the measured history.
scene = bpy.data.scenes.new("FED threshold")
bpy.context.window.scene = scene
key = scene.as_pointer()
cfg = scene.evacplan_simulation
cfg.detailed = False
cfg.automatic_stairs = False
cfg.smoke_load = 50
cfg.fed_limit = 0.5
bpy.ops.mesh.primitive_cube_add(size=1, location=(1, 0, -0.1))
bpy.context.object.dimensions = (4, 3, 0.2)
for kind, x in (("PERSON", 0.25), ("EXIT", 2.25)):
    scene.cursor.location = (x, 0.25, 0)
    bpy.ops.evacplan.add_marker(kind=kind)
    if kind == "PERSON":
        person = bpy.context.active_object
        person.evacplan_marker.walking_speed = 1.0
        person.evacplan_marker.reaction_delay = 3.0
scene.cursor.location = (0, 0, 0)
bpy.context.view_layer.update()
with tempfile.TemporaryDirectory() as folder:
    src = Path(folder) / "test.fds"
    csv = Path(folder) / "test_devc.csv"
    src.write_text(
        "&DEVC ID='dose', XYZ=.25,.25,1.5, QUANTITY='FED' /\n&DEVC ID='vis', XYZ=.25,.25,1.5, QUANTITY='VISIBILITY' /\n"
    )
    csv.write_text("s,1,m\nTime,dose,vis\n0,2,3\n1,2.4,3\n2,2.8,3\n4,3.6,3\n")
    assert bpy.ops.evacplan.load_devices(filepath=str(csv)) == {"FINISHED"}
    for delay in (3.0, 0.0):
        person.evacplan_marker.reaction_delay = delay
        assert bpy.ops.evacplan.walk() == {"FINISHED"}
        summary = ep._walk_summaries[key]
        b = summary.breathing[person.name]
        assert b.measured and abs(b.down - 1.25) < 1e-5 and summary.reached == 0
        assert abs(b.sample(0.5)[1] - 0.2) < 1e-6
        path = ep._walkthroughs[key][1][0][0]
        if delay:
            assert len(path) == 1
        else:
            assert 0.25 < path[-1].x < 2.25
        ep.reset_scene_preview(bpy.context)
    cfg.smoke_response = False
    assert bpy.ops.evacplan.walk() == {"FINISHED"}
    assert ep._walk_summaries[key].reached == 1 and not ep._walk_summaries[key].breathing
print("Smoke response, poses, rewind, CSV, pre-movement and mid-step FED checks passed")
