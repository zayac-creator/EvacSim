"""Run with blender -b --factory-startup Versions/EvacPlan-Wind/Office-Wind.blend."""

import sys
from pathlib import Path
import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_extension as ep
from blender_extension.airflow import Flow
from blender_extension.simulation import fire_history

ep.register()
context = bpy.context
s = context.scene
cfg = s.evacplan_simulation
cfg.glass_break = False  # This test models fixed closed panes. See check_glass.py.
cfg.wind_speed = 2
cfg.wind_direction = 270
for o in s.objects:
    if o.name.startswith("Стекло") and o.location.y > 4.5:
        m = o.evacplan_marker
        m.opening = "WINDOW"
        m.is_open = True
        o.display_type = "WIRE"
bpy.context.view_layer.update()
pts, walk, _, _, closed, _, _, sources = ep.building_fire.run(
    context, ep.scene_stairs(context, 1), 1, 0, {}, design_level=0
)
air, spread, step = ep.dynamics.environment(context.visible_objects, pts, walk, closed, 1)


def trial(speed, angle):
    cfg.wind_speed = speed
    cfg.wind_direction = angle
    f = Flow(context, pts, 1, air, spread, sources, 0.5, closed)
    fire, _ = fire_history(f.spread, f.sources, step, [], (), facade=f.facade)
    smoke = f.smoke(fire=fire)
    assert f.safe.isdisjoint(fire.keys() | smoke.keys())
    for _, t, a, b, path in f.facade.events:
        assert b[0] == a[0] + 1 and b not in walk[a]
        assert smoke[b] <= t and abs(t - fire[b]) < 1e-6
    print(speed, angle, [(a, b, round(t, 2)) for _, t, a, b, _ in f.facade.events[:2]], flush=True)
    return f, fire


def first(pair):
    return pair[0].facade.events[0][1]


calm = trial(0, 0)
toward = trial(2, 270)
away = trial(2, 90)
assert first(toward) < first(calm) < first(away)
assert any(b[0] == 2 for _, _, _, b, _ in toward[0].facade.events)
east = trial(7, 0)
west = trial(7, 180)
for direction, pair in [(1, east), (-1, west)]:
    f = pair[0]
    assert f.facade.events
    assert all((pts[b].x - pts[a].x) * direction > 0 for _, _, a, b, _ in f.facade.events)
    forward = f.facade.travel((0, -10, 9), (0, -9, 9), 3)
    assert (forward - 3) * direction < 0
f = calm[0]
_, t, a, b, _ = f.facade.events[0]
fire_history(f.spread, f.sources, step, [(t - 0.1, {a})], (), facade=f.facade)
assert not any(x == a and y == b for _, _, x, y, _ in f.facade.events)
cfg.window_fire = False
assert not trial(2, 270)[0].facade.events
cfg.window_fire = True
for obj in s.objects:
    if obj.evacplan_marker.opening == "WINDOW" and 3 < obj.location.z < 6:
        obj.evacplan_marker.is_open = False
closed_test = trial(2, 270)
assert not closed_test[0].facade.events and all(k[0] == 0 for k in closed_test[1])
print("Window transfer tests passed")
