"""Run in Blender with EvacPlan-office-models.blend and the installed extension."""
import bpy
import bl_ext.user_default.evacplan as ep

scene = bpy.context.scene
cfg = scene.evacplan_simulation
cfg.experiments = 100
for name in ("auto", "ridge", "knn", "catboost"):
    cfg.exit_predictor = name
    assert bpy.ops.evacplan.design() == {"FINISHED"}
    plan = ep.designer.results[scene.as_pointer()]
    assert plan["method"] == (ep.designer.model["selected"] if name == "auto" else name)
    assert 1 <= len(plan["choices"]) <= 5
    best = plan["choices"][0]
    assert best["landing"]
    print(name, best["xyz"], plan["base"], best["summary"])
    bpy.ops.evacplan.clear_design()
