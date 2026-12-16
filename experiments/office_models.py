"""Run in Blender background mode with EvacPlan-office-two-stairs.blend."""
import json
import sys
from pathlib import Path

import bpy
from mathutils import Vector

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
import blender_extension as ep
from experiments.equipment import RADII, evaluate_plan
from blender_extension.equipment_runtime import score

ep.register()
scene = bpy.context.scene
models = json.loads((root / "blender_extension/equipment.json").read_text())
report = bpy.data.texts.new("EvacPlan · Прогноз по этажам")
report.write("Учебное ранжирование CatBoost по стартовым местам людей. Оценка — доля мест в условной зоне действия.\n")
report.write("Акустическое тушение · эксперимент Kaggle. Точность на отложенных расстояниях\n")
for key, label in (("tree","Дерево"), ("ensemble","Ансамбль")):
    metric = ep.SCENARIO_MODELS["acoustic"]["metrics"][key]
    report.write(f"{label} {metric['accuracy']:.2%}\n")
for obj in list(scene.objects):
    if obj.evacplan_marker.kind in ep.EQUIPMENT_KINDS:
        bpy.data.objects.remove(obj, do_unlink=True)
scene.evacplan_simulation.behavior_profile = "RegularVisitors"
for number, z in enumerate([0,3.2,6.4],1):
    groups = ep.floor_markers(bpy.context,z,1)
    people = ep.occupied_markers(groups)
    positions, graph = ep.scenario_grid(bpy.context,[Vector((-7,-5,z)),Vector((7,5,z))],z,1)
    cells = {c for c in positions if -7 <= c[0] < 7 and -5 <= c[1] < 5}
    starts = [min(cells,key=lambda c:(positions[c]-o.location).length) for o in people]
    available = sorted(c for c in cells if c not in starts and len(graph[c])>=2
                       and all((positions[c]-o.location).length>.8 for o in people))
    report.write(f"\nЭтаж {number} · {len(people)} стартовых мест\n")
    for kind, marker in (("extinguisher","EXTINGUISHER"),("hose","FIRE_HOSE"),("sprinkler","SPRINKLER")):
        plan = dict(cells=list(cells),workplaces=starts,candidates=available)
        features,_ = evaluate_plan(plan,kind,labels=False)
        scores = [score(models[kind], row.tolist()) for row in features]
        best = max(range(len(scores)), key=scores.__getitem__)
        cell = available.pop(best)
        point = positions[cell].copy()
        if marker=="SPRINKLER":
            point.z += 2.65
        scene.cursor.location = point
        bpy.ops.evacplan.add_marker(kind=marker)
        obj = bpy.context.object
        obj.name = f"{ep.MARKERS[marker][0]} · этаж {number}"
        obj.evacplan_marker.equipment_range = RADII[kind]
        obj["CatBoost"] = float(scores[best])
        report.write(f"{obj.name} · X {point.x:g}, Y {point.y:g}, Z {point.z:g} м · {scores[best]:.1%}\n")
scene.cursor.location=(0,0,0)
bpy.context.view_layer.update()
print(report.as_string())
bpy.ops.wm.save_as_mainfile(filepath=str(root / "EvacPlan-office-models.blend"))
