"""Blender background test with Versions/EvacPlan-Rescue/Office-Rescue.blend."""
from pathlib import Path
import sys
import tempfile

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_extension as ep

ep.register()
scene = bpy.context.scene
key = scene.as_pointer()
assert bpy.ops.evacplan.walk() == {"FINISHED"}
data = ep.publish.snapshot(scene)
assert data["total"] == len(data["arrivals"]) == len(data["stats"]) == 13
assert len(data["floors"]) == 3
assert sum(job["delivered"] for job in data["rescues"]) == 2
assert abs(data["rset"] - data["arrivals"][-1]) < 0.01

with tempfile.TemporaryDirectory() as folder:
    for op, name, pages in (
        (bpy.ops.evacplan.pdf, "Полный отчёт", 4),
        (bpy.ops.evacplan.charts_pdf, "Графики", 1),
    ):
        output = Path(folder) / (name + ".pdf")
        assert op(filepath=str(output)) == {"FINISHED"}
        job = ep.publish.tasks[key]
        code = job["process"].wait(timeout=45)
        ep.publish.poll()
        assert not code, job["status"]
        pdf = output.read_bytes()
        assert pdf.startswith(b"%PDF-") and pdf.rstrip().endswith(b"%%EOF")
        assert pdf.count(b"/Type /Page\n") == pages
        print(name, pages, len(pdf))
ep.reset_scene_preview(bpy.context)
print("PDF exports passed")
