"""Run with blender -b --factory-startup EvacPlan-office-models.blend --python-exit-code 1 --python experiments/check_theta.py."""

from itertools import combinations
from pathlib import Path
import sys
import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_extension as ep
from blender_extension import theta, dynamics
from blender_extension.simulation import ScenarioResult

ep.register()
context = bpy.context
scene = context.scene
key = scene.as_pointer()
assert scene.evacplan_simulation.theta
assert bpy.ops.evacplan.walk() == {"FINISHED"}
routes = ep._walkthroughs[key][1]
assert len(routes) == 13 and all(r[-2] for r in routes)
(hist, pts, unit), base = ep._building_fires[key]
for path, costs, v, delay, _, name, _, _ in routes:
    for i, p in enumerate(path[1:], 1):
        assert costs[i] > costs[i - 1]
        if p != path[i - 1]:
            assert not hist.burning(hist.lookup[tuple(p)], base + delay + costs[i] / v)
    if name.endswith(("3.3", "3.4")):
        front = path[: next(i for i, p in enumerate(path) if p.y > 4.1) + 1]
        steps = [(b - a).normalized() for a, b in zip(front, front[1:]) if (b - a).length > 0.001]
        turns = sum(a.dot(b) < 0.9999 for a, b in zip(steps, steps[1:]))
        print(name, "turns to opening", turns)
        assert turns == (0 if name.endswith("3.3") else 1)
for i in range(int(max(r[3] + r[1][-1] / r[2] for r in routes) * 10)):
    t = i / 10
    moving = [ep.route_pose(r, t)[0] for r in routes if t < r[3] + r[1][-1] / r[2]]
    assert all((a - b).length >= 0.25 for a, b in combinations(moving, 2)), t
ep.reset_scene_preview(context)

room = bpy.data.scenes.new("Theta tests")
context.window.scene = room
bpy.ops.mesh.primitive_cube_add(size=1, location=(2.25, 1.25, 0.78))
table = context.object
table.dimensions = (0.8, 0.85, 0.06)
context.view_layer.update()
points = {
    (0, x, y): Vector((x * 0.5 + 0.25, y * 0.5 + 0.25, 0)) for x in range(10) for y in range(7)
}
walk = {k: [n for n in points if abs(k[1] - n[1]) + abs(k[2] - n[2]) == 1] for k in points}
hist = ScenarioResult({}, {}, [], 0, {}, {}, False, None)
hist.lookup = {}
hist.fds = None
start, end, mid = (0, 0, 2), (0, 9, 2), (0, 4, 2)
traffic = dynamics.Traffic(points, 1)
router = theta.Router(context, points, walk, 1, hist, traffic, set(), None)


def run(goal=end):
    return router.search(
        start, {goal}, 10, 1, lambda a, b, v: (points[a] - points[b]).length, True, ()
    )


def length(path):
    return sum((points[a] - points[b]).length for a, b in zip(path, path[1:]))


assert not router.clear(points[start], points[end])
path = run()
assert length(path) > 4.5 and all(
    router.clear(points[a], points[b]) for a, b in zip(path, path[1:])
)
table.location.z = 1.1
table.dimensions = (0.06, 5, 2)
context.view_layer.update()
router.mesh = theta.geometry(context)
router.lines.clear()
assert not run()
router.mesh = None
router.lines.clear()
assert abs(length(run((0, 9, 6))) - (points[start] - points[0, 9, 6]).length) < 0.0001
hist.fire[mid] = 0.0
assert mid not in map(router.cell, run())
hist.fire.clear()
hist.smoke[mid] = 0.0
assert dynamics.obscurity(hist, mid, 9) > dynamics.obscurity(hist, mid, 1)
assert mid not in map(router.cell, run())
hist.smoke.clear()
traffic.theta = True
traffic.hold(mid, 9, 15, 0)
assert mid not in map(router.cell, run())
traffic.active.clear()
assert abs(length(run()) - 4.5) < 0.0001
print("Theta* office, crowd, shortcut, table, wall, fire and smoke checks passed")
