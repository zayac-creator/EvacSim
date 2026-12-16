"""Use Blender background mode with --factory-startup EvacPlan-office-models.blend."""
import csv
import sys
import tempfile
from pathlib import Path

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_extension as ep

ep.register()
scene = bpy.context.scene
key = scene.as_pointer()
scene.cursor.location = (-1.85, 8.15, 5.4)
assert bpy.ops.evacplan.add_marker(kind="FIRE") == {"FINISHED"}
scene.cursor.location = (0, 0, 0)
bpy.context.view_layer.update()
original = {o.name: o.location.copy() for o in scene.objects
            if o.evacplan_marker.kind in {"PERSON", "EXTINGUISHER"}}
assert bpy.ops.evacplan.walk() == {"FINISHED"}
settings = scene.evacplan_simulation
preview = ep._walkthroughs[key]
assert sum(ep.review.density(preview[1], 0, 1).values()) == 13
settings.playhead = .25
assert abs(ep.preview_elapsed(key) - preview[3]*.25) < .001
assert any((scene.objects[n].location-p).length > .1 for n,p in original.items())
settings.playhead = 0
assert all((scene.objects[n].location-p).length < .001 for n,p in original.items())
with tempfile.TemporaryDirectory() as folder:
    sample = Path(folder)/"example_devc.csv"
    sample.write_text("s,C,m\nTime,T1,V1\n0,21,30\n5,33,12\n")
    assert bpy.ops.evacplan.load_devices(filepath=str(sample)) == {"FINISHED"}
    assert ep.review.devices[key][2][1] == (33,12)
    output = Path(folder)/"history.csv"
    assert bpy.ops.evacplan.export_history(filepath=str(output)) == {"FINISHED"}
    with output.open(encoding="utf-8-sig") as file:
        rows = list(csv.reader(file, delimiter=";"))
    assert int(rows[-1][2]) == ep._walk_summaries[key].reached == 9
    assert sum(map(len, ep.review.door_times[key].values())) == 9
    assert sum(sum(map(int, row[-3:])) for row in rows[1:]) == 9
print("Playback, doors and CSV checks passed")
