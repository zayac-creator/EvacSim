"""Run in Blender with --factory-startup EvacPlan-office-models.blend."""

import sys
from itertools import combinations
from pathlib import Path
import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_extension as ep

ep.register()
scene = bpy.context.scene
cfg = scene.evacplan_simulation
key = scene.as_pointer()
cfg.experiments = 1000
cfg.show_tools = True
original = {o.name for o in scene.objects}
doors = [o for o in scene.objects if o.evacplan_marker.kind in ep.EXIT_KINDS]
assert bpy.ops.evacplan.design() == {"FINISHED"}
plan = ep.designer.results[key]
assert plan["total"] == 5 and plan["population"] == 13
assert len(plan["equipment"]) == 9
assert plan["choices"][0]["summary"][0] < plan["base"][0]
for row in plan["choices"]:
    assert row["landing"]
    assert all((Vector(row["xyz"]).xy - o.location.xy).length >= 2 for o in doors)
assert bpy.ops.evacplan.walk() == {"FINISHED"}
assert ep._walk_summaries[key].reached == 13
history = ep._building_fires[key][0][0]
assert history.queues
for i in range(800):
    t = i / 10
    moving = [ep.route_pose(r, t)[0] for r in ep._walkthroughs[key][1] if t < r[3] + r[1][-1] / r[2]]
    assert all((a - b).length >= 0.25 for a, b in combinations(moving, 2)), t
cfg.play_rate = "10"
cfg.playhead = 0.15
assert abs(ep.preview_elapsed(key) - ep._walkthroughs[key][3] * 0.15) < 0.001
assert ep.playback.rigs[key]
cfg.slice_z = 3.2
assert bpy.ops.evacplan.observe(mode="FLOOR") == {"FINISHED"}
assert ep.playback.hidden[key]
assert bpy.ops.evacplan.clear_walk() == {"FINISHED"}
assert key not in ep.playback.rigs and key not in ep.playback.hidden
assert bpy.ops.evacplan.clear_design() == {"FINISHED"}
assert {o.name for o in scene.objects} == original
for kind in ep.presets.TYPES:
    bpy.context.scene.evacplan_simulation.template = kind
    assert bpy.ops.evacplan.template() == {"FINISHED"}
    scene = bpy.context.scene
    key = scene.as_pointer()
    assert bpy.ops.evacplan.walk() == {"FINISHED"}
    summary = ep._walk_summaries[key]
    assert 0 < summary.reached <= summary.total
    if kind == "CLINIC":
        assert ep._building_fires[key][0][0].partners
    ep.reset_scene_preview(bpy.context)
    assert bpy.ops.evacplan.design() == {"FINISHED"}
    assert ep.designer.results[key]["choices"]
    print(kind, summary.reached, summary.total, flush=True)
print("Design, playback and preset checks passed")
