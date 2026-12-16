"""Blender background test with Versions/EvacPlan-Street/Office-Street.blend."""

import sys
from pathlib import Path
from math import radians, inf
import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_extension as ep
from blender_extension.airflow import Flow

ep.register()
context = bpy.context
scene = context.scene
cfg = scene.evacplan_simulation
cfg.glass_break = False  # Check manually opened and permanently closed glazing.
key = scene.as_pointer()
scene.cursor.location.z = 0
glass = scene.objects["Стекло"].evacplan_marker
glass.opening = "WINDOW"
zone = next(o for o in scene.objects if o.evacplan_marker.kind == "SAFE_ZONE")
zone.rotation_euler.z = radians(27)
zone.scale.x = 5


def test(speed, angle):
    cfg.wind_speed = speed
    cfg.wind_direction = angle
    context.view_layer.update()
    assert bpy.ops.evacplan.simulate() == {"FINISHED"}
    h = ep._simulations[key][0]
    assert h.safe and not h.safe.intersection(h.fire.keys() | h.smoke.keys())
    f = h.flow
    assert any(abs(p.x) < 1 and p.y < -5 for _, p, _ in f.plumes)
    assert any(-3 < p.x < -1.5 and p.y < -5 for _, p, _ in f.plumes) == glass.is_open
    for t in (15, 35, 60):
        assert all(not f.excluded(p, r) for _, p, r, _ in f.clouds(t))
    return next(tr for _, p, tr in f.plumes if p.x < -4 and p.y < -5)


calm = test(0, 0)
glass.is_open = True
east = test(3, 0)
west = test(3, 180)
south = test(3, 270)


def drift(tr):
    return tr[-1][1] - tr[0][1]


assert drift(calm).length < 1.6 and drift(east).x > 2 and drift(west).x < -2 and drift(south).y < -2
assert east[0][-1] < calm[0][-1]
assert not list(ep._simulations[key][0].flow.clouds(0))
# Isolate a single automatic door, with no second route around it.
pts = {0: Vector((0.25, -4.75, 0)), 1: Vector((0.25, -5.25, 0)), 2: Vector((2.4, -7.95, 0))}
edges = {0: [1], 1: [0, 2], 2: [1]}
flow = Flow(context, pts, 1, edges, edges, [0, 2], 0.5)
assert flow.sources == [0] and 2 in flow.safe
assert flow.smoke({(0, 1): inf}) == {0: 0} and not flow.plumes
times = flow.smoke({(0, 1): 12})
assert times[1] >= 12 and 2 not in times
assert not list(flow.clouds(11))
# A protected indoor zone cuts both graphs, without deleting pedestrian edges.
zone.location = (0, 0, 0.25)
zone.scale = (1, 1, 0.5)
context.view_layer.update()
pts = {0: Vector((-2, 0, 0)), 1: Vector((0, 0, 0)), 2: Vector((2, 0, 0))}
flow = Flow(context, pts, 1, edges, edges, [0], 0.5)
assert flow.smoke() == {0: 0} and flow.spread[0] == [] and edges[0] == [1]
print("Wind, doors, windows, protected areas OK")
zone.location = (2.4, -7.95, 0.25)
zone.scale = (4, 2.2, 0.5)
scene.objects["Очаг пожара"].location = (-5.25, -5.75, 0)
context.view_layer.update()
for material in ("DEFAULT", "WOOD"):
    scene.objects["Дорожка перед офисом"].evacplan_marker.surface = material
    assert bpy.ops.evacplan.simulate() == {"FINISHED"}
    h = ep._simulations[key][0]
    assert h.safe.isdisjoint(h.fire.keys() | h.smoke.keys())
    if material == "DEFAULT":
        assert len(h.fire) == 1
    else:
        assert len(h.fire) > 1 and h.outside.intersection(h.fire) <= h.flow.fuel | set(
            h.flow.sources
        )
    print(material, len(h.fire))
scene.objects["Очаг пожара"].location = zone.location.copy()
context.view_layer.update()
assert bpy.ops.evacplan.simulate() == {"FINISHED"}
h = ep._simulations[key][0]
assert h.flow.ignored and not h.fire and not h.smoke
print("Outdoor materials OK")
