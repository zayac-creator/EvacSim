"""Blender background test with Versions/EvacPlan-Audit/Office-Audit.blend."""

import sys
from pathlib import Path
import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_extension as ep

ep.register()
context = bpy.context
scene = context.scene
cfg = scene.evacplan_simulation
cfg.glass_break = False  # Isolate the outdoor boundary with fixed windows.
key = scene.as_pointer()
assert cfg.outdoor_enabled
cfg.wind_speed = 0  # Bound the extent of the plume under still air.
assert scene.objects["Сотрудник 1.2"].evacplan_marker.reaction_delay > 90
cfg.skip_personal_delay = True


def walk(street):
    context.view_layer.update()
    assert bpy.ops.evacplan.walk() == {"FINISHED"}
    (h, points, unit), base = ep._building_fires[key]
    assert len(h.outside) > 500
    assert all(abs(points[cell].x) > 7 or abs(points[cell].y) > 5 for cell in h.outside)
    if street:
        assert set(h.fire) <= h.outside and len(h.fire) == 1
        assert len(h.smoke) < 30
    else:
        assert len(h.fire) > 30 and h.outside.isdisjoint(h.fire)
        assert len(h.outside.intersection(h.smoke)) < 100
    routes = ep._walkthroughs[key][1]
    assert len(routes) == 13
    for route in routes:
        path, costs, v, delay, _, name, dest, n = route
        assert dest and scene.objects[dest].evacplan_marker.kind == "SAFE_ZONE", name
        assert delay < 10 and delay + costs[-1] / v < 90, name
        assert h.lookup[tuple(path[-1])] in h.outside
        for p, c in zip(path, costs):
            assert not h.burning(h.lookup[tuple(p)], base + delay + c / v), name
    print(
        "Outside ignition" if street else "Inside ignition",
        len(h.fire),
        len(h.smoke),
        ep._walk_summaries[key].duration,
    )
    ep.reset_scene_preview(context)


walk(True)
scene.objects["Очаг пожара"].location = (-5.25, 3.75, 0)
scene.cursor.location.z = 0
walk(False)
assert bpy.ops.evacplan.simulate() == {"FINISHED"}
hist = ep._simulations[key][0]
assert hist.outside and hist.fire and hist.outside.isdisjoint(hist.fire)
assert scene.objects["Сотрудник 1.2"].evacplan_marker.reaction_delay > 90
print("Street tests passed")
