"""IFC import and preliminary office checks, SP 1.13130.2020."""

import os
import subprocess
import tempfile
from pathlib import Path
import json

import bpy
from bpy_extras.io_utils import ImportHelper


class ImportIFC(bpy.types.Operator, ImportHelper):
    bl_idname = "evacplan.import_ifc"
    bl_label = "Импорт модели IFC"
    bl_options = {"UNDO"}
    filename_ext = ".ifc"
    filter_glob: bpy.props.StringProperty(default="*.ifc", options={"HIDDEN"})

    def execute(self, context):
        from . import meters_per_unit, reset_scene_preview

        exe = (
            Path(os.environ.get("LOCALAPPDATA", Path.home()))
            / "EvacPlan"
            / "ifc-python"
            / "Scripts"
            / "python.exe"
        )
        unit = meters_per_unit(context.scene)
        if not exe.exists():
            self.report({"ERROR"}, "Не найдено окружение EvacPlan/ifc-python с IfcOpenShell")
            return {"CANCELLED"}
        try:
            with tempfile.TemporaryDirectory() as d:
                out = Path(d) / "mesh.jsonl"
                proc = subprocess.run(
                    [
                        str(exe),
                        "-I",
                        str(Path(__file__).with_name("ifc_worker.py")),
                        self.filepath,
                        str(out),
                    ],
                    capture_output=True,
                    timeout=240,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if proc.returncode:
                    print(proc.stderr.decode(errors="replace")[-2000:])
                    raise ValueError("Ошибка чтения IFC. Проверьте формат и геометрию")
                errors = json.loads(proc.stdout.strip().splitlines()[-1])
                if not out.stat().st_size:
                    raise ValueError("Нет доступной архитектурной геометрии")
                reset_scene_preview(context)
                root = bpy.data.collections.new("IFC · " + Path(self.filepath).stem)
                context.scene.collection.children.link(root)
                levels = {}
                count = 0
                with out.open(encoding="utf-8") as stream:
                    for line in stream:
                        data = json.loads(line)
                        level = data["level"]
                        if level not in levels:
                            levels[level] = bpy.data.collections.new(level)
                            root.children.link(levels[level])
                        mesh = bpy.data.meshes.new(data["type"])
                        vertices = iter(x / unit for x in data["verts"])
                        faces = iter(data["faces"])
                        mesh.from_pydata(
                            list(zip(vertices, vertices, vertices)),
                            [],
                            list(zip(faces, faces, faces)),
                        )
                        mesh.update()
                        obj = bpy.data.objects.new(data["name"], mesh)
                        levels[level].objects.link(obj)
                        obj["IFC GlobalId"] = data["id"]
                        obj["IFC type"] = data["type"]
                        obj["IFC level"] = level
                        if data["kind"] in {"IfcDoor", "IfcWindow"}:
                            obj.evacplan_marker.opening = (
                                "DOOR" if data["kind"] == "IfcDoor" else "WINDOW"
                            )
                            obj.color = (0.23, 0.56, 0.78, 1)
                        count += 1
                root["IFC skipped"] = str(errors)
                self.report(
                    {"WARNING"} if errors else {"INFO"},
                    f"IFC · объектов {count}, ошибок {len(errors)}. Назначьте выходы",
                )
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


def access(walk, starts, doors, closed):
    counts = dict.fromkeys(starts, 0)
    for door in doors:
        if door in closed:
            continue
        seen = {door}
        queue = [door]
        while queue:
            node = queue.pop()
            if node in counts:
                counts[node] += 1
            for b in walk[node]:
                if b not in seen and b not in closed:
                    seen.add(b)
                    queue.append(b)
    return counts


def checks(scene):
    from . import ACTIVE_EXIT_KINDS, meters_per_unit, review, _building_fires

    unit = meters_per_unit(scene)
    key = scene.as_pointer()
    crossed = review.door_times.get(key, {})
    doors = [o for o in scene.objects if o.evacplan_marker.kind in ACTIVE_EXIT_KINDS and o.visible_get()]
    if not doors:
        yield "Нет меток основных выходов", True
    for o in doors:
        if o.evacplan_marker.exit_blocked:
            yield f"{o.name} · закрыт", True
            continue
        scale = o.matrix_world.to_scale()
        w, h = abs(scale.x * unit), abs(scale.z * unit)
        limit = 1.2 if len(crossed.get(o.name, ())) >= 50 else 0.8
        yield f"{o.name} · {w:.2f} × {h:.2f} м", False
        if w + 1e-5 < limit:
            yield f"Ширина < {limit:g} м · п. 4.2.19", True
        if h + 1e-5 < 1.9:
            yield "Высота < 1,9 м · п. 4.2.18", True
    building = _building_fires.get(key)
    if building:
        counts = building[0][0].access
        for z, n in building[0][0].floor_access.items():
            yield f"{z:g} м · выходов и спусков {n}", n < 2
        yield "Ориентир 2 · п. 4.2.9, есть исключения", False
        missing = [name for name, n in counts.items() if not n]
        single = [name for name, n in counts.items() if n == 1]
        yield f"Стартов без доступа к выходу · {len(missing)}", bool(missing)
        yield f"Доступ к одному выходу · {len(single)}", bool(single)
        for name in (missing + single)[:4]:
            yield f"{name} · доступно {counts[name]}", True
        if single:
            yield "Проверьте применимость п. 4.2.14", True
    else:
        yield "Для проверки связности запустите людей", False


def panel(box, scene):
    box.operator("evacplan.import_ifc", icon="IMPORT")
    box.label(text="Офис · СП 1.13130.2020")
    box.label(text="Размеры меток · без учёта исключений")
    for item, warn in checks(scene):
        box.label(text=item, icon="ERROR" if warn else "INFO")
    box.label(text="Связность до пожара по последнему прогону")
    box.label(text="Проверьте чистые размеры проёмов")
