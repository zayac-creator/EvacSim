"""Run in factory-startup Blender, background mode."""
import sys
from pathlib import Path
import bpy
from mathutils import Vector
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import blender_extension as ep

ep.register()
s = bpy.context.scene
c = s.evacplan_simulation
c.layer = "FLOW"
r = ([Vector((0,0,0)), Vector((10,0,0))], [0,10], 1, 0, 1.7, "A", "Exit", 1)
def field(t,n=1):
    return ep.people_flow.surface([r]*n,t,1,c)

v,col,tris = field(3)
assert tris and col[v.index((3,0,.055))][1]>.9
assert field(3,3)[1][v.index((3,0,.055))][0]>.9
assert not field(12)[0]
assert field(10.2)[0]
c.flow_tail=0
assert not field(10.2)[0]
c.slice_enabled=True
c.slice_z=3
assert not field(2)[0]
c.site_kind="INDUSTRIAL"
for i in range(2):
    bpy.ops.evacplan.edit_industrial()
    row=s.ep_industrial[i]
    row.frequency=.02
    row.hours=4380
    row.fatality=.1
assert abs(ep.site_checks.annual(s.ep_industrial)-.002)<1e-8
bpy.ops.evacplan.edit_industrial(index=0)
assert len(s.ep_industrial)==1
a=bpy.data.objects["Cube"]
bpy.ops.mesh.primitive_cube_add(location=(5,0,0))
b=bpy.context.object
a.select_set(True)
def measure():
    bpy.context.view_layer.update()
    assert bpy.ops.evacplan.clearance()=={"FINISHED"}
    return c.gap_value
assert abs(measure()-3)<1e-6
b.rotation_euler.z=.785398
assert abs(measure()-(4-2**.5))<1e-5
b.location.x=0
assert measure()==0
b.location.x=5
s.unit_settings.system="METRIC"
s.unit_settings.scale_length=.1
assert abs(measure()-(4-2**.5)*.1)<1e-5
ep.unregister()
print("EvacSim checks OK")
