"""Blender -b --factory-startup --python-exit-code 1 --python experiments/check_fds_motion.py"""

import sys
import tempfile
from pathlib import Path

import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_extension as ep

ep.register()
scene = bpy.data.scenes.new("FDS motion test")
bpy.context.window.scene = scene
key = scene.as_pointer()
cfg = scene.evacplan_simulation
cfg.detailed = False
cfg.automatic_stairs = False
bpy.ops.mesh.primitive_cube_add(size=1, location=(4, 5, -0.1))
bpy.context.object.dimensions = (9, 11, 0.2)


def marker(kind, x, y):
    scene.cursor.location = (x, y, 0)
    bpy.ops.evacplan.add_marker(kind=kind)
    return bpy.context.active_object


person = marker("PERSON", 0.25, 0.25)
person.evacplan_marker.walking_speed = 1.0
first = marker("EXIT", 7.25, 0.25)
second = marker("RESERVE", 0.25, 9.25)
scene.cursor.location = (0, 0, 0)
bpy.context.view_layer.update()


def route():
    return ep._walkthroughs[key][1][0]


def duration():
    return route()[1][-1] / route()[2]


def field():
    return ep._building_fires[key][0][0].fds


def run(rows, x=6.25):
    # Reversed columns and reordered DEVC parameters test that matching uses IDs.
    source.write_text(f"""&DEVC ID='hot', XYZ={x},.25,1.5, QUANTITY='TEMPERATURE' /
&DEVC QUANTITY="VISIBILITY", ID="fog",
  XYZ={x},.25,1.5 /
""")
    csv.write_text("s,m,C\nTime,fog,hot\n" + rows)
    assert bpy.ops.evacplan.load_devices(filepath=str(csv)) == {"FINISHED"}
    if key not in ep._walkthroughs:
        assert bpy.ops.evacplan.walk() == {"FINISHED"}
    assert field() and field().owners


with tempfile.TemporaryDirectory() as folder:
    source = Path(folder) / "floor.fds"
    csv = Path(folder) / "floor_devc.csv"
    run("0,30,20\n")
    free = duration()
    assert abs(free - 7) < 0.001 and route()[-2] == first.name
    assert route()[3] == 0
    for row in ("2,30,65", "2,1,20"):
        run("0,30,20\n" + row + "\n")
        assert route()[-2] == second.name and field().turns[person.name] == [2.0]
        assert max(p.x for p in route()[0]) == 2.25
        points = ep._building_fires[key][0][1]
        assert set(field().map_cells(points, 1, 1).values()) == {1}
        assert set(field().map_cells(points, 1, 2).values()) == {3}
        print(row, "reroute at 2s", duration())
    second.evacplan_marker.exit_blocked = True
    for row in ("0,30,45", "0,7,20", "0,7,45"):
        run(row + "\n")
        assert route()[-2] == first.name and duration() > free + 0.5
        assert person.name in field().slow
        print(row, "duration", duration())
    run("0,30,20\n3.75,1,20\n8,30,20\n")
    assert route()[-2] == first.name and duration() > free + 4
    assert any(a == b for a, b in zip(route()[0], route()[0][1:]))
    print("wait + resume", duration())
    run("0,30,20\n3.75,1,20\n")
    assert route()[-2] is None
    cfg.fds_motion = False
    assert bpy.ops.evacplan.walk() == {"FINISHED"}
    assert route()[-2] == first.name
    cfg.fds_motion = True
    cfg.detailed = True
    second.evacplan_marker.exit_blocked = False
    run("0,30,20\n2,1,20\n")
    assert route()[-2] == second.name
    scene.evacplan_simulation.second = 3
    assert bpy.ops.evacplan.walk() == {"FINISHED"}
    assert max(p.x for p in route()[0]) == 0.25
    source.unlink()
    assert bpy.ops.evacplan.load_devices(filepath=str(csv)) == {"FINISHED"}
    assert key not in ep.fds_motion.locations and field() is None
    assert route()[-2] == first.name

# Nearby nodes across a wall / on another floor do not receive the data.
points = {0: Vector((0, 0, 0)), 1: Vector((0.5, 0, 0)), 2: Vector((0, 0, 3)), 3: Vector((0, 1, 0))}
owners = ep.fds_motion.bind(
    points, {0: [3], 3: [0], 1: [], 2: []}, 1, {(0, 0, 0): {}}, lambda a, b: True
)
assert owners == {0: 0, 3: 0}

# Real FDS output, not the controlled time series used above.
example = Path(__file__).resolve().parents[1] / "Versions/EvacPlan-FDS-demo"
with bpy.data.libraries.load(str(example / "EvacPlan-FDS.blend")) as (src, dst):
    dst.scenes = src.scenes[:1]
scene = dst.scenes[0]
bpy.context.window.scene = scene
key = scene.as_pointer()
# Preserve the original four-neighbour reference timings for this narrow room.
scene.evacplan_simulation.theta = False
assert bpy.ops.evacplan.load_devices(filepath=str(example / "evacplan_devc.csv")) == {"FINISHED"}
assert ep._walk_summaries[key].reached == 2
assert field().slow == {"Илья"}
assert 7.5 < field().turns["Анна"][0] < 8.0
assert len(field().owners) == len(ep._building_fires[key][0][1])
print("Room replay", field().slow, field().turns)
ep.reset_scene_preview(bpy.context)
scene.evacplan_simulation.theta = True
assert bpy.ops.evacplan.walk() == {"FINISHED"}
trajectories = {r[-3]:r for r in ep._walkthroughs[key][1]}
# After the second reaction delay the remaining lane along the partition
# is narrower than the required lateral clearance on this grid.
assert trajectories["Илья"][-2] and not trajectories["Анна"][-2]
assert field().slow == {"Илья"} and field().turns["Илья"]
assert len(field().owners) == len(ep._building_fires[key][0][1])
print("FDS motion checks passed")
