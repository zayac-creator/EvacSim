import sys, bpy
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_extension as ep

ep.register()
s = bpy.context.scene
cfg = s.evacplan_simulation
k = s.as_pointer()
for obj in s.objects:
    if obj.name.startswith("Стекло"):
        obj.evacplan_marker.opening = "WINDOW"
        obj.evacplan_marker.is_open = False
        obj.display_type = "SOLID"
cfg.glass_break = True
cfg.wind_speed = 0
bpy.context.view_layer.update()
assert bpy.ops.evacplan.walk() == {"FINISHED"}
h, pts, u = ep._building_fires[k][0]
f = h.flow
g = f.glass
print(
    "glass",
    len(g.panes),
    [(g.panes[a][0], round(t, 2)) for a, t in sorted(g.broken.items(), key=lambda r: r[1])][:9],
)
print(
    "hops",
    [(round(start, 1), round(end, 1), a, b) for start, end, a, b, path in f.facade.events[:5]],
)
print(
    "first",
    [min([v for a, v in h.fire.items() if a[0] == z], default=None) for z in range(3)],
    ep._walk_summaries[k].reached,
)
print("smoke", [(round(t, 2), tuple(round(v, 1) for v in p)) for t, p, tr in f.plumes][:8])
a = min(g.broken, key=g.broken.get)
first = g.broken[a]
obj = s.objects[g.panes[a][0]]
orig = obj.matrix_basis.copy()
duration = ep._walkthroughs[k][3]
assert f.facade.events and all(t >= first for t, p, tr in f.plumes) and f.plumes
assert list(g.fragments(first + 0.15, 1))
for t in (first - 0.1, first + 0.15, first - 0.1, first + 0.2):
    cfg.playhead = t / duration
    bpy.context.view_layer.update()
    print(t, tuple(obj.scale))
    assert (obj.scale.length == 0) == (t >= first)
from blender_extension import publish

assert publish.snapshot(s)["weather"]["glass"]
ep.reset_scene_preview(bpy.context)
assert obj.matrix_basis == orig
g.bind(
    SimpleNamespace(
        owners={a: 0}, columns=[{"TEMPERATURE": 0}], times=[0, 2, 6], samples=[[20], [100], [200]]
    )
)
g.reset()
assert g.broken[a] == 6
g.bind(None)
g.reset()
g.finish({a: 0}, {a: 1})
assert a not in g.broken
cfg.glass_temperature = 800
assert bpy.ops.evacplan.walk() == {"FINISHED"}
assert not ep._building_fires[k][0][0].flow.glass.broken
print("GLASS OK")
