"""Lightweight ASCII DXF centre-line import and optional scene annotation."""

from pathlib import Path
from math import atan2, isfinite
import bpy
from mathutils import Vector
from bpy_extras.io_utils import ImportHelper


def kind(name):
    tag = name.upper()
    for code, words in [
        ("WINDOW", ("WIND", "ОКН", "ОКОН")),
        ("DOOR", ("DOOR", "ДВЕР")),
        ("STAIR", ("STAIR", "ЛЕСТНИ")),
        ("WALL", ("WALL", "СТЕН", "ПЕРЕГОРОД")),
    ]:
        if any(w in tag for w in words):
            return code


def parse(path):
    raw = Path(path).read_bytes()
    if b"\x00" in raw:
        raise ValueError("Нужен текстовый DXF")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeError:
        text = raw.decode("cp1251")
    lines = text.splitlines()
    if len(lines) % 2:
        raise ValueError("Неполная пара кодов DXF")
    groups = []
    for code, value in zip(lines[::2], lines[1::2]):
        code = int(code)
        if code == 0:
            groups.append((value.strip(), []))
        elif groups:
            groups[-1][1].append((code, value.strip()))
    active = False
    for entity, fields in groups:
        d = dict(fields)
        if entity == "SECTION":
            active = d.get(2) == "ENTITIES"
        if entity == "ENDSEC":
            active = False
        if not active or entity not in ("LINE", "LWPOLYLINE") or d.get(67) == "1":
            continue
        layer = d.get(8, "0")
        if not kind(layer) and layer != "0":
            continue
        if entity == "LINE":
            pts = [Vector(tuple(float(d.get(k + i, 0)) for k in (10, 20, 30))) for i in (0, 1)]
        else:
            if any(k == 42 and float(v) != 0 for k, v in fields):
                continue
            pts = []
            for k, v in fields:
                if k == 10:
                    x = float(v)
                if k == 20:
                    pts.append(Vector((x, float(v), float(d.get(38, 0)))))
            if int(d.get(70, 0)) & 1 and pts:
                pts.append(pts[0])
        for a, b in zip(pts, pts[1:]):
            if not all(isfinite(x) for x in (*a, *b)):
                raise ValueError("Проверьте координаты")
            if (a.xy - b.xy).length > 1e-6:
                yield layer, a, b


def stair(scene, a, b):
    curve = bpy.data.curves.new("Лестница DXF", "CURVE")
    curve.dimensions = "3D"
    line = curve.splines.new("POLY")
    line.points.add(1)
    for p, v in zip(line.points, (a, b)):
        p.co = (*v, 1)
    o = bpy.data.objects.new(curve.name, curve)
    scene.collection.objects.link(o)
    o.evacplan_marker.kind = "STAIR"


class Import(bpy.types.Operator, ImportHelper):
    bl_idname = "evacplan.dxf"
    bl_label = "Импорт плана DXF"
    bl_options = {"UNDO"}
    filename_ext = ".dxf"
    filter_glob: bpy.props.StringProperty(default="*.dxf", options={"HIDDEN"})
    scale: bpy.props.EnumProperty(
        name="Единицы", items=[("0.001", "мм", ""), ("0.01", "см", ""), ("1", "м", "")]
    )
    slab: bpy.props.BoolProperty(name="Прямоугольный пол по границам", default=True)

    def execute(self, context):
        from . import meters_per_unit, reset_scene_preview

        try:
            segments = list(parse(self.filepath))
            if not segments:
                raise ValueError("Нет отрезков на слоях 0, WALL, DOOR, WINDOW или STAIR")
        except (ValueError, OSError, UnboundLocalError) as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        reset_scene_preview(context)
        scene = context.scene
        u = meters_per_unit(scene)
        base = scene.cursor.location.copy()

        def block(name, center, dims, angle=0):
            bpy.ops.mesh.primitive_cube_add(size=1, location=center)
            obj = context.object
            obj.name = name
            obj.dimensions = Vector(dims) / u
            obj.rotation_euler.z = angle
            return obj

        pts = []
        for layer, a, b in segments:
            a, b = (base + v * float(self.scale) / u for v in (a, b))
            pts.extend((a, b))
            tag = kind(layer) or "WALL"
            if tag == "STAIR":
                if abs(a.z - b.z) * u > 0.3:
                    stair(scene, a, b)
                continue
            d = b - a
            w = d.xy.length * u
            angle = atan2(d.y, d.x)

            def piece(h, z):
                return block(
                    layer if layer != "0" else "Стена DXF",
                    (a + b) * 0.5 + Vector((0, 0, z / u)),
                    (w, 0.15, h),
                    angle,
                )

            if tag == "WALL":
                piece(2.8, 1.4)
            elif tag == "DOOR":
                door = piece(2.1, 1.05)
                door.evacplan_marker.opening = "DOOR"
                door.evacplan_marker.auto_door = True
                door.color = (0.64, 0.35, 0.15, 1)
            else:
                piece(0.9, 0.45)
                pane = piece(1.5, 1.65)
                pane.evacplan_marker.opening = "WINDOW"
                pane.color = (0.2, 0.65, 0.95, 1)
        if self.slab:
            low, high = [Vector([op(p[i] for p in pts) for i in range(3)]) for op in (min, max)]
            delta = (high - low) * u
            block(
                "Пол DXF",
                ((low.x + high.x) / 2, (low.y + high.y) / 2, low.z - 0.08 / u),
                (delta.x + 0.2, delta.y + 0.2, 0.16),
            )
        self.report({"INFO"}, f"Отрезков DXF · {len(segments)}")
        return {"FINISHED"}


class Recognize(bpy.types.Operator):
    bl_idname = "evacplan.recognize"
    bl_label = "Распознать конструкции"
    bl_options = {"UNDO"}

    def execute(self, context):
        from . import reset_scene_preview, meters_per_unit, scene_stairs, stair_points

        reset_scene_preview(context)
        u = meters_per_unit(context.scene)
        counts = dict(WALL=0, DOOR=0, WINDOW=0)
        for obj in context.visible_objects:
            m = obj.evacplan_marker
            if m.kind != "NONE" or obj.get("evacplan_preview"):
                continue
            tag = kind(obj.name)
            if obj.type == "CURVE" and tag == "STAIR" and stair_points(obj, u):
                m.kind = "STAIR"
                continue
            if obj.type != "MESH":
                continue
            if m.opening != "SOLID":
                if m.opening in counts:
                    counts[m.opening] += 1
                continue
            d = obj.dimensions * u
            w, thin = max(d.x, d.y), min(d.x, d.y)
            if tag == "WALL" or tag is None:
                if thin > 0.48 or d.z < 1.6:
                    continue
                tag = "WALL"
                if 0.65 < w < 1.6 and thin < 0.085 and 1.85 < d.z < 2.35:
                    tag = "DOOR"
                elif thin < 0.08 and any(
                    mat and "glass" in mat.name.lower() for mat in obj.data.materials
                ):
                    tag = "WINDOW"
            if tag in counts:
                counts[tag] += 1
                obj["ep_structure"] = tag
                if tag != "WALL":
                    m.opening = tag
        context.scene.evacplan_simulation.automatic_stairs = True
        n = len(scene_stairs(context, u))
        self.report({"INFO"}, "Стены %d · двери %d · окна %d · лестницы %d" % (*counts.values(), n))
        return {"FINISHED"}
