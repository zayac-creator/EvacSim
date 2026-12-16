"""Run with blender -b --factory-startup EvacPlan-office-models.blend --python-exit-code 1 --python experiments/check_stair_fire.py"""
import sys
from pathlib import Path

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_extension as ep

ep.register()
scene = bpy.context.scene
# This suppression fixture requires combustible stair landings around both origins.
scene.evacplan_simulation.outdoor_enabled = False
key = scene.as_pointer()


def check_walk(expected):
    bpy.context.view_layer.update()
    assert bpy.ops.evacplan.walk() == {"FINISHED"}
    summary = ep._walk_summaries[key]
    assert (summary.reached, summary.total) == (expected, 13), summary
    (history, points, _), base = ep._building_fires[key]
    nodes = {}
    for cell, point in points.items():
        nodes.setdefault(tuple(point), []).append(cell)
    # Theta* samples between grid centres also retain their owning fire cell.
    for pos, cell in history.lookup.items():
        nodes.setdefault(pos, []).append(cell)
    for path, costs, speed, delay, _, actor, _, _ in ep._walkthroughs[key][1]:
        for i in range(1, len(path)):
            assert costs[i] > costs[i-1]
            if path[i] == path[i-1]:
                continue
            arrival = base + delay + costs[i]/speed
            assert any(not history.burning(cell, arrival) for cell in nodes[tuple(path[i])]), (actor, arrival)
    events = ep._rescue_events[key]
    sources = {c for c, t in history.fire.items() if t == 0}
    for event in events.values():
        assert sources.isdisjoint(event["cells"])
        if "charges" in event:
            assert len(event["actions"]) <= event["charges"]
            assert len(event["cells"]) <= 4 * len(event["actions"])
    ep.reset_scene_preview(bpy.context)
    print(f"Reached {summary.reached}/{summary.total} with {len(events)} tools")
    return events


assert not check_walk(13)
scene.cursor.location = (-1.85, 8.15, 5.4)
assert bpy.ops.evacplan.add_marker(kind="FIRE") == {"FINISHED"}
scene.cursor.location = (0, 0, 0)
# Each single-file stair now has a permanent source directly on its path.
actions = check_walk(9)
assert {bool(event.get("hose")) for event in actions.values()} == {True, False}
assert any(event["actions"] and event["cells"] for event in actions.values())
for obj in scene.objects:
    if obj.evacplan_marker.kind == "FIRE_HOSE":
        obj.hide_set(True)
scene.evacplan_simulation.second = 12
assert any(len(event["actions"]) > 1 for event in check_walk(9).values())
for obj in scene.objects:
    if obj.evacplan_marker.kind == "EXTINGUISHER":
        obj.evacplan_marker.extinguisher_charges = 1
assert any(len(event["actions"]) == 1 for event in check_walk(9).values())
scene.evacplan_simulation.second = 0
for obj in scene.objects:
    if obj.evacplan_marker.kind in {"FIRE_HOSE", "EXTINGUISHER"}:
        obj.hide_set(True)
assert not check_walk(9)

# Isolate one responder so nobody else can take the replacement first.
for obj in scene.objects:
    marker = obj.evacplan_marker
    if marker.kind in ep.PEOPLE_KINDS:
        obj.hide_set(not obj.name.endswith("3.3"))
    if marker.kind == "EXTINGUISHER" and obj.location.z > 6:
        obj.hide_set(False)
        first = obj
original = first.matrix_basis.copy()
for kind in ("EXTINGUISHER", "FIRE_HOSE"):
    scene.cursor.location = (-1.25, 5.75, 6.4)
    assert bpy.ops.evacplan.add_marker(kind=kind) == {"FINISHED"}
    spare = bpy.context.object
    scene.cursor.location = (0, 0, 0)
    bpy.context.view_layer.update()
    scene.evacplan_simulation.second = 12
    assert bpy.ops.evacplan.walk() == {"FINISHED"}
    latest, = ep._rescue_events[key].values()
    replacement, spent = ep.tool_history(latest)
    assert spent["tool"] == first.name and replacement["tool"] == spare.name
    assert spent["drop"] == spent["finish"] < replacement["pickup"]
    assert len(spent["actions"]) == 1 and spent["cells"] and replacement["cells"]
    assert spent["cells"].isdisjoint(replacement["cells"])
    assert ep.tool_at(latest, spent["pickup"]) is spent
    assert ep.tool_at(latest, replacement["pickup"]) is replacement
    start = ep._walkthroughs[key][0]
    ep.move_walkthrough_people(key, start + spent["drop"] + .01)
    dropped = first.location.copy()
    ep.move_walkthrough_people(key, start + replacement["finish"])
    assert (dropped-first.location).length < 1e-5
    ep.reset_scene_preview(bpy.context)
    assert (first.location-original.translation).length < 1e-5
    bpy.data.objects.remove(spare, do_unlink=True)
    print("Replacement OK", kind)
