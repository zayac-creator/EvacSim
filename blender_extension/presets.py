"""Parametric teaching scenes, each in a new Blender scene."""

import bpy

TYPES = {
    "SCHOOL": ("Школа", 2, 3, (0.12, 0.43, 0.84)),
    "MALL": ("Торговый центр", 2, 4, (0.68, 0.22, 0.35)),
    "CLINIC": ("Больница", 3, 3, (0.03, 0.54, 0.51)),
    "HOSTEL": ("Общежитие", 3, 4, (0.86, 0.42, 0.09)),
    "HOME": ("Жилой дом", 4, 3, (0.34, 0.48, 0.23)),
    "FACTORY": ("Производственный цех", 1, 5, (0.39, 0.38, 0.55)),
}


def build(context, kind):
    from . import MARKERS, CUBE_VERTICES, CUBE_TRIANGLES, person_mesh, equipment_mesh

    label, levels, rooms, accent = TYPES[kind]
    scene = bpy.data.scenes.new("EvacSim · " + label)
    context.window.scene = scene
    scene.unit_settings.system = "METRIC"
    scene.evacplan_simulation.automatic_stairs = False
    scene.evacplan_simulation.detailed = True
    layer = scene.collection
    meshes = {}
    white = (0.78, 0.82, 0.86)
    slab = (0.46, 0.54, 0.61)
    steel = (0.14, 0.22, 0.31)

    def obj(name, mesh, p, scale):
        o = bpy.data.objects.new(name, mesh)
        layer.objects.link(o)
        o.location, o.scale = p, scale
        return o

    def cube(name, p, size, color=white, mat="DEFAULT"):
        if color not in meshes:
            mesh = bpy.data.meshes.new("EvacSim · Блок")
            mesh.from_pydata([tuple(v) for v in CUBE_VERTICES], [], CUBE_TRIANGLES)
            material = bpy.data.materials.new("EvacSim · " + name)
            material.diffuse_color = (*color, 1)
            mesh.materials.append(material)
            meshes[color] = mesh
        o = obj(name, meshes[color], p, size)
        o.evacplan_marker.surface = mat
        return o

    def marker(k, p, name=None):
        data = None
        if k in {"EXTINGUISHER", "SPRINKLER", "FIRE_HOSE", "PERSON"}:
            if k not in meshes:
                meshes[k] = person_mesh() if k == "PERSON" else equipment_mesh(k)
            data = meshes[k]
        o = obj(name or MARKERS[k][0], data, p, (1.7,) * 3 if k == "PERSON" else (1, 1, 1))
        o.evacplan_marker.kind = k
        o.color = MARKERS[k][2]
        o.show_in_front = True
        o.show_name = k in {"FIRE", "EXIT", "RESERVE", "SAFE_ZONE"}
        if not data:
            o.empty_display_type = MARKERS[k][1]
            o.empty_display_size = 0.5
        if k in {"EXIT", "RESERVE"}:
            o.evacplan_marker.door_portal = True
            o.scale = (1.6, 0.18, 2.1)
        if k == "EXTINGUISHER":
            o.evacplan_marker.equipment_range = 2.0
        if k == "SPRINKLER":
            o.evacplan_marker.equipment_range = 2.5
        return o

    w = rooms * 2
    cube("Площадь", (0, -7, -0.1), (2 * w + 5, 4, 0.2), slab)
    cube("Площадка", (0, 8, -0.1), (2 * w + 5, 6, 0.2), slab)
    for sign in (-1, 1):
        cube("Тротуар", (sign * (w + 1.25), 0, -0.1), (2.5, 10, 0.2), slab)
        marker("EXIT" if sign < 0 else "RESERVE", (sign * (w - 1.5), -4.9, 1.05))
    marker("SAFE_ZONE", (0, -8, 0.1)).scale = (3, 1.5, 0.2)
    marker("FIRE", (0, 2.5, 0))
    for f in range(levels):
        layer = bpy.data.collections.new(f"{label} · Этаж {f + 1}")
        scene.collection.children.link(layer)
        z = f * 3.2
        cube("Плита этажа", (0, 0, z - 0.1), (2 * w, 10, 0.2), slab)
        for side in (-1, 1):
            cube("Стена", (side * (w - 0.08), 0, z + 1.5), (0.16, 10, 3))
        for sign in (-1, 1):
            y = sign * 4.92
            if (sign < 0 and f == 0) or (sign > 0 and levels > 1):
                cube("Стена", (0, y, z + 1.5), (2 * w - 4.8, 0.16, 3))
                for side in (-1, 1):
                    cube("Простенок", (side * (w - 0.3), y, z + 1.5), (0.6, 0.16, 3))
                    cube("Перемычка", (side * (w - 1.5), y, z + 2.65), (1.8, 0.16, 0.7), accent)
                    door = cube("Дверь", (side * (w - 1.5), y, z + 1.1), (1.76, 0.08, 2.2), accent)
                    door.evacplan_marker.opening = "DOOR"
                    door.evacplan_marker.is_open = True
                    door.display_type = "WIRE"
                    door.hide_render = True
            else:
                for r in range(rooms):
                    x = -w + 2 + 4 * r
                    cube("Подоконная стена", (x, y, z + 0.45), (4, 0.15, 0.9))
                    cube("Пояс", (x, y, z + 2.7), (4, 0.15, 0.6), accent)
                    cube("Стойка", (x - 1.55, y, z + 1.65), (0.9, 0.15, 1.5))
                    win = cube("Окно", (x + 0.45, y, z + 1.65), (3.1, 0.07, 1.5), (0.19, 0.42, 0.57))
                    win.evacplan_marker.opening = "WINDOW"
        for r in range(rooms):
            x = -w + 2 + 4 * r
            if kind not in {"FACTORY", "MALL"}:
                if r:
                    cube("Перегородка", (x - 2, 2.9, z + 1.25), (0.12, 3.8, 2.5))
                cube("Перегородка", (x + 0.75, 1, z + 1.25), (2.5, 0.12, 2.5))
            if kind == "SCHOOL":
                cube("Доска", (x, 4.7, z + 1.5), (3, 0.08, 1.15), steel)
                for dx in (-0.8, 0.8):
                    cube("Парта", (x + dx, 3.3, z + 0.68), (1.2, 0.7, 0.14), accent, "WOOD")
                    cube("Стойка парты", (x + dx, 3.3, z + 0.32), (0.25, 0.35, 0.64), steel)
            elif kind in {"CLINIC", "HOSTEL"}:
                for dx in (-0.9, 0.9):
                    cube("Кровать", (x + dx, 3.5, z + 0.33), (0.95, 2, 0.66), white, "FABRIC")
                    cube("Подушка", (x + dx, 4.15, z + 0.73), (0.77, 0.42, 0.15), accent, "FABRIC")
                    if kind == "HOSTEL":
                        cube("Шкаф", (x + dx, -3, z + 0.94), (0.8, 0.65, 1.88), accent, "WOOD")
            elif kind == "HOME":
                cube("Диван", (x, 3.4, z + 0.35), (2.5, 1, 0.7), accent, "FABRIC")
                cube("Спинка", (x, 3.9, z + 0.78), (2.5, 0.25, 0.7), accent, "FABRIC")
                cube("Кухня", (x, -3.6, z + 0.5), (2, 0.6, 1), steel, "WOOD")
            elif kind == "FACTORY":
                for y in (-2.9, 3.4):
                    cube("Станок", (x, y, z + 0.6), (2.1, 1.35, 1.2), steel)
                    cube("Пульт", (x + 0.6, y, z + 1.45), (0.7, 1, 0.5), accent)
            else:
                cube("Витрина", (x, 3, z + 0.65), (2, 2, 1.3), accent, "WOOD")
                cube("Торговый остров", (x, -2.8, z + 0.5), (1.8, 1, 1), steel)
            for j, (px, py) in enumerate(((x - 1, 1.85), (x, -1.2), (x + 0.7, -0.25))):
                p = marker("PERSON", (px, py, z), f"{label} {f + 1}.{r + 1}.{j + 1}")
                m = p.evacplan_marker
                m.role = (
                    ("LIMITED", "HELPER", "STAFF") if kind == "CLINIC" else ("STAFF", "VISITOR", "VISITOR")
                )[j]
                m.reaction_delay = (r + j) % 3 * 0.5
                m.stress = 0.25 * j
            marker("SPRINKLER", (x, 2, z + 2.75))
        marker("DETECTOR", (0, 0, z + 2.65))
        marker("EXTINGUISHER", (-w + 0.4, -2, z))
        marker("FIRE_HOSE", (w - 0.35, 0, z + 1))
        if f:
            for side in (-1, 1):
                x = side * (w - 1.5)
                cube("Лестничная площадка", (x, 5.75, z - 0.1), (2.7, 1.5, 0.2), steel)
                cube("Поворот", (x, 9.6, z - 1.7), (2.7, 1.4, 0.2), steel)
                coords = [(x, 4.25, z), (x, 5.7, z), (x - 0.64, 6.35, z)]
                for flight in range(2):
                    xx = x + (-0.64 if flight == 0 else 0.64)
                    for i in range(8):
                        yy = 6.65 + 0.30 * i if flight == 0 else 8.75 - 0.30 * i
                        h = z - (flight * 8 + i + 1) * 0.2
                        cube("Ступень", (xx, yy, h - 0.07), (1.23, 0.31, 0.14), steel)
                        coords.append((xx, yy, h))
                    if flight == 0:
                        coords += [(x - 0.64, 9.4, z - 1.6), (x + 0.64, 9.4, z - 1.6)]
                coords += [(x, 5.75, z - 3.2), (x, 4.25, z - 3.2)]
                curve = bpy.data.curves.new("Марш", "CURVE")
                curve.dimensions = "3D"
                spline = curve.splines.new("POLY")
                spline.points.add(len(coords) - 1)
                for pt, co in zip(spline.points, coords):
                    pt.co = (*co, 1)
                obj("Лестничный маршрут", curve, (0, 0, 0), (1, 1, 1)).evacplan_marker.kind = "STAIR"
    cube("Крыша", (0, 0, levels * 3.2 - 0.1), (2 * w, 10, 0.2), slab).hide_set(True)
    context.view_layer.update()
    if context.space_data and context.space_data.type == "VIEW_3D":
        rv = context.space_data.region_3d
        rv.view_location = (0, 1, levels * 1.35)
        rv.view_distance = 31
        context.space_data.shading.color_type = "MATERIAL"
    return scene


class Create(bpy.types.Operator):
    bl_idname = "evacplan.template"
    bl_label = "Создать в новой сцене"

    def execute(self, context):
        from . import reset_scene_preview

        reset_scene_preview(context)
        build(context, context.scene.evacplan_simulation.template)
        return {"FINISHED"}
