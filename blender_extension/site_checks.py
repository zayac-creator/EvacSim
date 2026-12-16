"""Teaching scenarios and horizontal clearance of two projected convex hulls."""
import bpy
from bpy.props import FloatProperty, EnumProperty, IntProperty
from mathutils import Vector, geometry


class Scenario(bpy.types.PropertyGroup):
    frequency: FloatProperty(name="Событий в год", min=0, precision=6)
    hours: FloatProperty(name="Часов на объекте в год", min=0, max=8760)
    fatality: FloatProperty(name="Вероятность гибели при событии", min=0, max=1, precision=5,
        description="Условная вероятность для присутствующего человека, от 0 до 1")


def annual(rows):
    return sum(r.frequency * r.hours / 8760 * r.fatality for r in rows)


class EditScenario(bpy.types.Operator):
    bl_idname = "evacplan.edit_industrial"
    bl_label = "Сценарий производства"
    bl_options = {"UNDO"}
    index: IntProperty(default=-1)

    def execute(self, context):
        rows = context.scene.ep_industrial
        if self.index < 0:
            item = rows.add()
            item.name = f"Сценарий {len(rows)}"
        elif self.index < len(rows):
            rows.remove(self.index)
        return {"FINISHED"}


def hull(obj, graph):
    mesh = obj.evaluated_get(graph)
    points = [(mesh.matrix_world @ v.co).xy for v in mesh.data.vertices]
    if len(points) < 3:
        raise ValueError("Нужны объекты с площадью в плане")
    shape = [points[i] for i in geometry.convex_hull_2d(points)]
    if len(shape) < 3:
        raise ValueError("Вырожденный контур в плане")
    return shape


def edges(poly):
    return zip(poly, poly[1:]+poly[:1])


def clearance(a,b):
    # Separating axis test includes nested polygons.
    for p,q in (*edges(a), *edges(b)):
        axis = Vector((q.y-p.y,p.x-q.x))
        u,v = [x.dot(axis) for x in a], [x.dot(axis) for x in b]
        if max(u)<min(v) or max(v)<min(u):
            break
    else:
        return 0.
    def distance(x,p,q):
        d = q-p
        t = (x-p).dot(d)/d.length_squared if d.length_squared else 0
        return (x-p-d*min(1,max(0,t))).length
    return min(distance(x,p,q) for left,right in ((a,b),(b,a))
               for x in left for p,q in edges(right))


class Measure(bpy.types.Operator):
    bl_idname = "evacplan.clearance"
    bl_label = "Измерить расстояние"
    bl_description = "Выделите две сетки зданий. Измеряется зазор между выпуклыми оболочками в плане"

    def execute(self, context):
        from . import meters_per_unit
        objects = context.selected_objects
        cfg = context.scene.evacplan_simulation
        cfg.gap_pair = ""
        if len(objects)!=2 or any(o.type!="MESH" or o.mode!="OBJECT" for o in objects):
            self.report({"ERROR"}, "В объектном режиме выделите две сетки зданий")
            return {"CANCELLED"}
        graph = context.evaluated_depsgraph_get()
        try:
            value = clearance(*(hull(o,graph) for o in objects))
        except ValueError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        cfg.gap_value = value * meters_per_unit(context.scene)
        cfg.gap_pair = " ↔ ".join(o.name for o in objects)
        return {"FINISHED"}


def gap_panel(box,cfg):
    box.label(text="Выделите две сетки зданий")
    box.label(text="Выпуклые контуры в плане XY")
    box.prop(cfg,"gap_target")
    box.operator("evacplan.clearance")
    if cfg.gap_pair:
        box.label(text=cfg.gap_pair)
        box.label(text=f"Последний замер · {cfg.gap_value:.3f} м")
        if cfg.gap_target:
            diff = cfg.gap_value-cfg.gap_target
            box.label(text=f"Разница с заданным · {diff:+.3f} м")
        box.label(text="После изменений повторите замер")


def industrial_panel(box,scene):
    box.label(text="Учебная оценка для одного человека")
    box.label(text="Отдельные события без двойного учёта")
    box.operator("evacplan.edit_industrial",text="Добавить сценарий",icon="ADD").index=-1
    for i,r in enumerate(scene.ep_industrial):
        b = box.box()
        row = b.row(align=True)
        row.prop(r,"name",text="")
        row.operator("evacplan.edit_industrial",text="",icon="X").index=i
        b.prop(r,"frequency")
        b.prop(r,"hours")
        b.prop(r,"fatality")
        b.label(text=f"Вклад · {annual([r]):.4g} 1/год")
    if scene.ep_industrial:
        box.label(text=f"Суммарная частота · {annual(scene.ep_industrial):.4g} 1/год")
        box.label(text="Частота × доля времени × вероятность")
    box.label(text="Без нормативного заключения",icon="INFO")
