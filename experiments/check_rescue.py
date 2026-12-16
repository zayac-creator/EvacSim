"""Blender background test with Versions/EvacPlan-Rescue/Office-Rescue.blend."""

import sys
import tempfile
from pathlib import Path
import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_extension as ep

ep.register()
s = bpy.context.scene
k = s.as_pointer()
cfg = s.evacplan_simulation
# The rescue fixture needs the original smoke-filled, enclosed stair scenario.
cfg.outdoor_enabled = False
assert cfg.rescue_people
assert bpy.ops.evacplan.walk() == {"FINISHED"}
summary = ep._walk_summaries[k]
assert summary.reached == summary.total == 13
assert len(summary.carries) == 2 and len({j.person for j in summary.carries}) == 2
paths = {r[-3]: r for r in ep._walkthroughs[k][1]}
for job in summary.carries:
    victim, carrier = paths[job.person], paths[job.helper]
    assert job.delivered and victim[-2] == carrier[-2] and victim[-2]
    assert summary.breathing[job.person].down <= job.start <= job.lift < job.pickup < job.end
    assert summary.arrived_at(job.end + 0.01) - summary.arrived_at(job.end - 0.01) == 2
    for route in (victim, carrier):
        assert all(y > x for x, y in zip(route[1], route[1][1:]))
        assert abs(route[3] + route[1][-1] / route[2] - job.end) < 1e-5
    for i in range(1, 10):
        t = job.pickup + (job.end - job.pickup) * i / 10
        assert (ep.route_pose(victim, t)[0] - ep.route_pose(carrier, t)[0]).length < 1e-4
    for t, raised in (
        (job.lift - 0.1, False),
        (job.pickup + 0.2, True),
        (job.end + 1.1, False),
        (job.lift - 0.1, False),
    ):
        assert bpy.ops.evacplan.observe(mode="SMOKE_EVENT", second=t) == {"FINISHED"}
        assert (max(v.co.z for v in s.objects[job.person].data.vertices) > 0.5) == raised
with tempfile.TemporaryDirectory() as folder:
    file = Path(folder) / "rescue.csv"
    assert bpy.ops.evacplan.engineering_csv(filepath=str(file)) == {"FINISHED"}
    assert file.read_text(encoding="utf-8-sig").count("В безопасной зоне") == 2
ep.reset_scene_preview(bpy.context)
cfg.rescue_people = False
assert bpy.ops.evacplan.walk() == {"FINISHED"}
assert ep._walk_summaries[k].reached == 11 and not ep._walk_summaries[k].carries
ep.reset_scene_preview(bpy.context)

# The casualty collapses during a reaction delay. Controlled FED at a second
# probe also lets us interrupt a carry and test replacement by a third person.
s = bpy.data.scenes.new("Rescue")
bpy.context.window.scene = s
k = s.as_pointer()
cfg = s.evacplan_simulation
cfg.detailed = False
cfg.automatic_stairs = False
cfg.fed_limit = 1.0
bpy.ops.mesh.primitive_cube_add(size=1, location=(3, 0, -0.1))
bpy.context.object.dimensions = (8, 4, 0.2)
floor_obj = bpy.context.object


def add(kind, x, name, delay=0):
    s.cursor.location = (x, 0.25, 0)
    bpy.ops.evacplan.add_marker(kind=kind)
    o = bpy.context.active_object
    o.name = name
    o.evacplan_marker.walking_speed = 1.0
    o.evacplan_marker.reaction_delay = delay
    return o


victim = add("PERSON", 0.25, "Patient", 15)
helper = add("PERSON", 1.75, "Helper", 2)
zone = add("SAFE_ZONE", 5.75, "Zone")
door = add("EXIT", 5.25, "Door")
s.cursor.location = (0, 0, 0)
bpy.context.view_layer.update()


def dosetest(extra=0):
    with tempfile.TemporaryDirectory() as folder:
        src = Path(folder) / "test.fds"
        csv = Path(folder) / "test_devc.csv"
        src.write_text(
            "&DEVC ID='A', XYZ=.25,.25,1.5, QUANTITY='FED' /\n&DEVC ID='B', XYZ=1.75,.25,1.5, QUANTITY='FED' /\n&DEVC ID='C', XYZ=4.75,.25,1.5, QUANTITY='FED' /\n"
        )
        csv.write_text(
            "s,1,1,1\nTime,A,B,C\n0,0,0,0\n1,1.2,0,0\n6,1.2,0,0\n7,1.2,"
            + str(extra)
            + ",0\n30,1.2,"
            + str(extra)
            + ",0\n"
        )
        assert bpy.ops.evacplan.load_devices(filepath=str(csv)) == {"FINISHED"}
        assert bpy.ops.evacplan.walk() == {"FINISHED"}
        h = ep._walk_summaries[k]
        h.helper_path = next(r[0] for r in ep._walkthroughs[k][1] if r[-3] == "Helper")
        print(h.reached, h.total, h.carries, [(n, b.down) for n, b in h.breathing.items()])
        ep.reset_scene_preview(bpy.context)
        return h


h = dosetest()
assert h.reached == 2 and h.carries[0].delivered
assert h.carries[0].end < victim.evacplan_marker.reaction_delay
h = dosetest(1.3)
assert h.reached == 0 and not h.carries[0].delivered
assert h.carries[0].end == h.breathing["Helper"].down

# Door at y=.25 is 0.90 m wide, second door at y=3.25 is 2.00 m wide.
floor_obj.dimensions = (8, 10, 0.2)


def wall(lo, hi):
    bpy.ops.mesh.primitive_cube_add(size=1, location=(3, (lo + hi) / 2, 1.2))
    obj = bpy.context.object
    obj.dimensions = (0.15, hi - lo, 2.4)
    return obj


panels = [wall(-6, -0.2), wall(0.7, 2.25), wall(4.25, 6)]
for cfg.theta in (True, False):
    bpy.context.view_layer.update()
    h = dosetest()
    assert h.reached == 2 and 1.37 < h.carries[0].width < 1.40
    assert max(p.y for p in h.helper_path) > 3
    plug = wall(2.25, 4.25)
    bpy.context.view_layer.update()
    h = dosetest()
    assert h.reached == 1 and not h.carries and max(p.y for p in h.helper_path) < 1
    # Smaller pair fits the short door. Increasing only the helper blocks it again.
    helper.scale = victim.scale = (1, 1, 1)
    bpy.context.view_layer.update()
    h = dosetest()
    assert h.reached == 2 and h.carries[0].width < 0.90 and max(p.y for p in h.helper_path) < 1
    helper.scale = (1.7,) * 3
    bpy.context.view_layer.update()
    assert dosetest().reached == 1
    victim.scale = (1.7,) * 3
    plug.hide_set(True)
for panel in panels:
    panel.hide_set(True)
cfg.theta = True
floor_obj.dimensions = (8, 4, 0.2)
print("Carry clearance and alternate door checks passed")
other = add("PERSON", 4.25, "Other", 8)
bpy.context.view_layer.update()
h = dosetest(1.3)
assert len(h.carries) == 2 and h.carries[-1].delivered and h.carries[-1].person == "Patient"
assert h.carries[0].end < h.carries[1].start
bpy.ops.mesh.primitive_cube_add(size=1, location=(1, 0, 1.2))
bpy.context.object.dimensions = (0.15, 5, 2.4)
bpy.context.view_layer.update()
h = dosetest()
assert h.reached == 2 and not h.carries
print("Rescue, synchronized paths, playback, fall, handoff and wall checks passed")
