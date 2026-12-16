"""Audit of the current building and an independent Blender scene alternative."""

from pathlib import Path
import json
import shutil
import bpy
from bpy_extras.io_utils import ExportHelper, ImportHelper
from mathutils import Vector
from . import designer, ensemble, publish, engineering, fds_motion

runs = {}


def snapshot(context):
    from . import _walk_summaries, _building_fires

    scene = context.scene
    key = scene.as_pointer()
    h = _walk_summaries[key]
    data = publish.snapshot(scene)
    data.pop("design", None)
    data["validate"] = [
        (name, values["count"], values["mean"], sum(h.stairs) / len(h.stairs))
        for name, values in engineering.NIST.items()
        if h.stairs
    ]
    data["equipment"] = sum(
        o.evacplan_marker.kind in {"SPRINKLER", "EXTINGUISHER", "FIRE_HOSE"} for o in scene.objects
    )
    if key in _building_fires:
        hist = _building_fires[key][0][0]
        data["injuries"] = getattr(hist, "injuries", {})
        data["fatal"] = getattr(hist, "fatal", {})
    return data


def batch(plan):
    cfg = plan["batch"]
    rows = [ensemble.evaluate(cfg, i) for i in range(cfg["n"])]
    return ensemble.summarize(cfg, rows), rows


def partition(context, report, unit):
    """Reward more free space along observed paths. Only move detached partitions."""
    boxes = {
        o: designer.bounds(o)
        for o in context.visible_objects
        if o.type == "MESH" and not o.get("evacplan_preview")
    }
    paths = [p[1:] for _, _, track in report["tracks"] for p in track]
    best = None
    for wall, box in boxes.items():
        if (
            wall.parent
            or wall.modifiers
            or not any(tag in wall.name.lower() for tag in ("перегород", "partition"))
        ):
            continue
        axis = min(range(2), key=lambda a: box[a][1] - box[a][0])
        if (box[axis][1] - box[axis][0]) * unit > 0.45:
            continue
        items = [
            p[axis]
            for p in paths
            if box[2][0] * unit < p[2] + 1 < box[2][1] * unit
            and box[1 - axis][0] * unit <= p[1 - axis] <= box[1 - axis][1] * unit
        ]
        center = sum(box[axis]) * unit / 2
        for step in (-0.4, 0.4):
            swept = list(box)
            lo, hi = box[axis]
            swept[axis] = (lo + min(0, step) / unit, hi + max(0, step) / unit)
            if any(
                other != wall
                and all(
                    a < d - 0.01 / unit and b > c + 0.01 / unit
                    for (a, b), (c, d) in zip(swept, bounds)
                )
                for other, bounds in boxes.items()
            ):
                continue
            gain = sum(min(1.5, abs(p - center - step)) - min(1.5, abs(p - center)) for p in items)
            if gain > 0.1 and (best is None or gain > best[0]):
                best = gain, wall.name, axis, step
    return best


def fingerprint(context):
    cfg = context.scene.evacplan_simulation
    settings = tuple(
        getattr(cfg, k)
        for k in (
            "second",
            "ground_level",
            "theta",
            "detailed",
            "extended",
            "layered",
            "outdoor_enabled",
            "wind_speed",
            "wind_direction",
            "window_fire",
            "glass_break",
            "glass_temperature",
            "skip_personal_delay",
            "smoke_response",
            "smoke_load",
            "rescue_people",
            "crowd_physics",
            "fatal_factor",
            "wait_for_alarm",
        )
    )
    return settings, sorted(
        [
            (
                o.name,
                tuple(tuple(row) for row in o.matrix_world),
                tuple(o.dimensions),
                o.evacplan_marker.kind,
                o.evacplan_marker.exit_blocked,
                o.evacplan_marker.occupants,
                tuple(
                    getattr(o.evacplan_marker, k)
                    for k in (
                        "role",
                        "team",
                        "stress",
                        "walking_speed",
                        "reaction_delay",
                        "floor_area",
                        "opening",
                        "is_open",
                        "breakable_glass",
                        "auto_door",
                        "collapse_after",
                        "surface",
                    )
                ),
            )
            for o in context.visible_objects
            if not o.get("evacplan_preview")
        ]
    )


class Audit(bpy.types.Operator):
    bl_idname = "evacplan.audit"
    bl_label = "ИИ-аудит здания"

    def execute(self, context):
        from . import reset_scene_preview

        s = context.scene
        k = s.as_pointer()
        reset_scene_preview(context)
        runs.pop(k, None)
        designer.remove_preview(s)
        designer.results.pop(k, None)
        try:
            plan = designer.analyse(context)
            stats, rows = batch(plan)
            idx = min(range(len(stats["extra"])), key=stats["extra"].__getitem__)
            plan["selected"] = idx
            plan["batch"]["scene"] = s.name
            # Keep only proposals covering at least one currently uncovered start.
            unit = plan["unit"]
            needed = []
            for name, xyz in plan["equipment"]:
                kind, radius = {
                    "Спринклер": ("SPRINKLER", 3),
                    "Кран": ("FIRE_HOSE", 8),
                    "Огнетушитель": ("EXTINGUISHER", 5),
                }[name]
                p = Vector(xyz)
                old = [
                    o.matrix_world.translation
                    for o in context.visible_objects
                    if o.evacplan_marker.kind == kind
                    and -0.1 <= (o.matrix_world.translation.z - p.z) * unit < 3.2
                ]
                starts = [
                    o.matrix_world.translation
                    for o in context.visible_objects
                    if o.evacplan_marker.kind in {"PERSON", "WORKPLACE", "PEOPLE"}
                    and abs(o.matrix_world.translation.z - p.z) * unit < 1.6
                ]
                if any(
                    (v.xy - p.xy).length * unit <= radius
                    and all((v.xy - q.xy).length * unit > radius for q in old)
                    for v in starts
                ):
                    needed.append((name, xyz))
            plan["equipment"] = needed
            s.evacplan_simulation.show_tools = True
            designer.results[k] = plan
            designer.display(s, plan)
            context.view_layer.update()
            sign = fingerprint(context)
            if bpy.ops.evacplan.walk() != {"FINISHED"}:
                return {"CANCELLED"}
            before = snapshot(context)
            before["name"] = s.name
            runs[k] = dict(
                before=before,
                plan=plan,
                stats=stats,
                rows=rows,
                signature=sign,
                shift=partition(context, before, unit),
            )
        except (ValueError, RuntimeError) as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        return {"FINISHED"}


def cut(context, p, axis, width, unit):
    # A non-rendering Boolean operand stays in the alternative scene for editing.
    p = Vector(p)
    p.z += 1.09 / unit
    dims = Vector((width, 1.05, 2.24) if axis else (1.05, width, 2.24)) / unit
    targets = []
    for o in context.visible_objects:
        if o.type != "MESH" or o.evacplan_marker.kind != "NONE" or o.get("evacplan_preview"):
            continue
        box = designer.bounds(o)
        if box[2][1] < p.z - 0.85 / unit or box[2][0] > p.z + 1 / unit:
            continue
        if all(
            lo < p[i] + dims[i] / 2 and hi > p[i] - dims[i] / 2 for i, (lo, hi) in enumerate(box)
        ):
            targets.append(o)
    if not targets:
        raise ValueError("Не найдена геометрия для проёма")
    bpy.ops.mesh.primitive_cube_add(size=1, location=p)
    tool = context.object
    tool.name = "Контур проёма"
    tool.dimensions = dims
    tool.display_type = "WIRE"
    tool.hide_render = True
    tool["evacplan_preview"] = "cutter"
    for obj in targets:
        mod = obj.modifiers.new("EvacSim · проём", "BOOLEAN")
        mod.operation = "DIFFERENCE"
        mod.object = tool
        mod.solver = "EXACT"
    tool.hide_set(True)
    context.view_layer.update()


class Apply(bpy.types.Operator):
    bl_idname = "evacplan.apply_audit"
    bl_label = "Применить к копии и пересчитать"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        from . import reset_scene_preview, clear_walk_segment

        s = context.scene
        key = s.as_pointer()
        run = runs.get(key)
        if not run or "after" in run:
            return {"CANCELLED"}
        if key in fds_motion.locations:
            self.report(
                {"ERROR"},
                "Для новой геометрии нужен отдельный расчёт FDS. Сравните копии без загруженных измерений.",
            )
            return {"CANCELLED"}
        reset_scene_preview(context)
        if fingerprint(context) != run["signature"]:
            self.report({"ERROR"}, "Изменились объекты. Повторите аудит.")
            return {"CANCELLED"}
        plan = run["plan"]
        cfg = s.evacplan_simulation
        unit = plan["unit"]
        idx = plan["selected"]
        option = plan["choices"][idx]
        level = cfg.ground_level / unit
        changes = []
        try:
            bpy.ops.scene.new(type="FULL_COPY")
            copy = context.window.scene
            if copy == s:
                raise ValueError("Не удалось создать копию сцены")
            copy.name = s.name + " · После аудита"
            designer.remove_preview(copy)

            # Blender renames every copied object. Keep original names in the
            # comparison for actors with a unique matching start and type.
            def identity(o):
                return (o.evacplan_marker.kind, tuple(o.matrix_world.translation))

            from . import PEOPLE_KINDS

            originals = {}
            for o in s.objects:
                if o.evacplan_marker.kind in PEOPLE_KINDS:
                    originals.setdefault(identity(o), []).append(o.name)
            labels = {
                o.name: originals[identity(o)][0]
                for o in copy.objects
                if len(originals.get(identity(o), ())) == 1
            }
            cursor = copy.cursor.location.copy()

            def marker(kind, xyz):
                copy.cursor.location = xyz
                bpy.ops.evacplan.add_marker(kind=kind)
                return context.active_object

            if cfg.shift_wall and run["shift"]:
                _, name, axis, step = run["shift"]
                source = s.objects[name]
                wall = min(
                    (
                        o
                        for o in copy.objects
                        if o.type == "MESH" and o.name.startswith(name.split(".")[0])
                    ),
                    key=lambda o: (o.location - source.location).length,
                )
                if (wall.location - source.location).length > 0.001:
                    raise ValueError("Не найдена перегородка в копии")
                wall.location[axis] += step / unit
                context.view_layer.update()
                changes.append(f"{name} · {'XY'[axis]} {step:+.1f} м")
            if cfg.add_exit:
                if not option["landing"]:
                    raise ValueError("Нет проверенной наружной площадки")
                p = Vector(option["xyz"])
                axis = option["axis"]
                cut(context, p, axis, 1.2, unit)
                offset = Vector((0, 0, 0))
                offset[axis] = 0.65 / unit
                if not clear_walk_segment(
                    copy, context.evaluated_depsgraph_get(), p - offset, p + offset, unit
                ):
                    raise ValueError("Проём остался перекрыт. Проверьте стену в копии.")
                door = marker("EXIT", p + Vector((0, 0, 0.98 / unit)))
                door.scale = Vector((1.2, 0.18, 2)) / unit
                if not axis:
                    door.rotation_euler.z = 1.57079632679
                door.name = "Новый выход · ИИ"
                changes.append("Дополнительный выход 1,2 м")
            if cfg.widen:
                j = best_width(run)
                source = s.objects[plan["batch"]["doors"][j]]
                door = min(
                    (
                        o
                        for o in copy.objects
                        if o.evacplan_marker.kind == source.evacplan_marker.kind
                    ),
                    key=lambda o: (o.location - source.location).length,
                )
                p = door.matrix_world.translation.copy()
                p.z = level
                axis = int(abs(door.matrix_world[0][0]) >= abs(door.matrix_world[1][0]))
                width = door.evacplan_marker.exit_width + 0.6
                cut(context, p, axis, width, unit)
                door.evacplan_marker.exit_width = width
                changes.append("Расширен проём · " + source.name)
            if cfg.add_devices:
                for name, xyz in plan["equipment"]:
                    p = Vector(xyz)
                    p.z += (2.55 if name == "Спринклер" else 0.45) / unit
                    marker(
                        {
                            "Кран": "FIRE_HOSE",
                            "Огнетушитель": "EXTINGUISHER",
                            "Спринклер": "SPRINKLER",
                        }[name],
                        p,
                    )
                changes.append(f"Добавлено средств · {len(plan['equipment'])}")
            copy.cursor.location = cursor
            context.view_layer.update()
            if bpy.ops.evacplan.walk() != {"FINISHED"}:
                raise ValueError("Не удалось пересчитать копию")
            report = dict(run, after=snapshot(context), changes=changes)
            report["after"]["name"] = copy.name
            report["after"]["labels"] = labels
            runs[copy.as_pointer()] = report
        except (ValueError, RuntimeError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class Ignitions(bpy.types.Operator):
    bl_idname = "evacplan.ignitions"
    bl_label = "Проверить очаги по этажам"
    bl_description = "Добавить по одному очагу к исходному сценарию в трёх отдельных расчётах"

    def execute(self, context):
        from . import building_fire, scene_stairs, reset_scene_preview

        s = context.scene
        key = s.as_pointer()
        run = runs.get(key)
        if not run or "after" in run:
            return {"CANCELLED"}
        if key in fds_motion.locations:
            self.report({"ERROR"}, "Для другого очага нужен отдельный расчёт FDS")
            return {"CANCELLED"}
        reset_scene_preview(context)
        if fingerprint(context) != run["signature"]:
            self.report({"ERROR"}, "Повторите аудит после изменения сцены")
            return {"CANCELLED"}
        before = run["before"]
        unit = run["plan"]["unit"]
        stairs = scene_stairs(context, unit)
        results = []
        starts = [path[0][1:] for _, _, path in before["tracks"]]
        try:
            x0, x1, y0, y1 = run["plan"]["footprint"]
            for z in before["levels"]:
                routes = [
                    [(x, y) for t, x, y, h in path if abs(h - z) < 0.15]
                    for _, _, path in before["tracks"]
                ]
                candidates = [
                    (x, y, h)
                    for x, y, h, _, burn, _ in before["floor"]
                    if abs(h - z) < 0.05
                    and burn > 0
                    and x0 + 0.4 < x < x1 - 0.4
                    and y0 + 0.4 < y < y1 - 0.4
                    and all((x - a) ** 2 + (y - b) ** 2 + (z - c) ** 2 > 1 for a, b, c in starts)
                ]
                if not candidates:
                    continue

                def score(p):
                    return sum(
                        any((p[0] - x) ** 2 + (p[1] - y) ** 2 < 0.64 for x, y in path)
                        for path in routes
                    )

                point = max(candidates, key=score)
                paths, _, total, _ = building_fire.run(
                    context,
                    stairs,
                    unit,
                    s.evacplan_simulation.second,
                    {},
                    extra_fire=Vector(point) / unit,
                )
                times = [d + c[-1] / v for _, c, v, d, _, _, dest, _ in paths if dest]
                results.append(
                    dict(point=point, missing=total - len(times), last=max(times, default=0))
                )
                if len(results) == 3:
                    break
            if not results:
                raise ValueError("Нужен прогон с сеткой движения")
            run["fires"] = sorted(results, key=lambda r: (r["missing"], r["last"]), reverse=True)
        except ValueError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


def best_width(run):
    rows = run["stats"]["wide"][: run["plan"]["batch"]["facade_count"]]
    return min(range(len(rows)), key=rows.__getitem__)


class Jobs(bpy.types.Operator, ExportHelper):
    bl_idname = "evacplan.audit_jobs"
    bl_label = "Пакет расчётов для ПК"
    filename_ext = ".json"

    def execute(self, context):
        run = runs.get(context.scene.as_pointer())
        if not run:
            return {"CANCELLED"}
        root = Path(bpy.path.abspath(self.filepath)).with_suffix("")
        try:
            root.mkdir(parents=True, exist_ok=False)
            (root / "input.json").write_text(json.dumps(run["plan"]["batch"]), encoding="utf8")
            (root / "model.json").write_text(json.dumps(run["stats"], indent=2), encoding="utf8")
            (root / "samples.json").write_text(json.dumps(run["rows"]), encoding="utf8")
            shutil.copyfile(Path(__file__).with_name("ensemble.py"), root / "ensemble.py")
            (root / "README.txt").write_text(
                "Для двух ПК скопируйте папку. На первом выполните python ensemble.py 1 2, на втором python ensemble.py 2 2. Соберите part-*.json рядом с input.json и выполните python ensemble.py merge. В Blender загрузите input.json с частями. Для N машин укажите номер от 1 до N и N. Нужен Python 3.10+ без пакетов.",
                encoding="utf8",
            )
            self.report({"INFO"}, str(root))
        except OSError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        return {"FINISHED"}


class Merge(bpy.types.Operator, ImportHelper):
    bl_idname = "evacplan.audit_merge"
    bl_label = "Собрать части · input.json"
    filename_ext = ".json"

    def execute(self, context):
        run = runs.get(context.scene.as_pointer())
        if not run:
            return {"CANCELLED"}
        try:
            path = Path(self.filepath)
            if path.name != "input.json" or ensemble.signature(
                json.loads(path.read_text(encoding="utf8"))
            ) != ensemble.signature(run["plan"]["batch"]):
                raise ValueError("Пакет от другого расчёта")
            run["stats"] = ensemble.merge(path.parent)
        except (ValueError, KeyError, TypeError, OSError, IndexError) as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        return {"FINISHED"}


def panel(box, context):
    s = context.scene
    cfg = s.evacplan_simulation
    box.prop(cfg, "experiments")
    box.operator("evacplan.audit", icon="LIGHT")
    run = runs.get(s.as_pointer())
    if not run:
        return
    plan, stats = run["plan"], run["stats"]
    idx = plan["selected"]
    doors = plan["batch"]["doors"]
    worst = stats["worst"]
    box.label(
        text=f"Очереди · {plan['n']} × {len(plan['batch']['table'])} из {plan['population']} чел."
    )
    box.label(text=f"Тяжёлый сценарий № {worst['id'] + 1}")
    box.label(text=f"{doors[worst['door']]} закрыт с {worst['at']:.1f} с")
    peak = max(range(len(doors)), key=lambda i: stats["model"][i]["peak"])
    model = stats["model"][peak]
    box.label(text="Прогноз очереди · " + doors[peak])
    box.label(text=f"Пик {model['peak']:.2f} с · ошибка {model['mae']:.2f} с")
    box.label(text=f"Выход № {idx + 1} · {stats['base'][1]:.1f} → {stats['extra'][idx][1]:.1f} с")
    if "after" not in run:
        box.operator("evacplan.ignitions")
        for item in run.get("fires", []):
            x, y, z = item["point"]
            box.label(text=f"Z {z:g} м · не вышли {item['missing']} · {item['last']:.1f} с")
            box.label(text=f"X {x:g} м · Y {y:g} м")
        box.prop(cfg, "add_exit")
        if run["shift"]:
            _, name, axis, step = run["shift"]
            box.prop(cfg, "shift_wall", text=f"{name} · {'XY'[axis]} {step:+.1f} м")
        box.prop(cfg, "widen", text="Расширить на 0,6 м · " + doors[best_width(run)])
        box.prop(cfg, "add_devices", text=f"Добавить средства · {len(plan['equipment'])}")
        box.operator("evacplan.apply_audit")
    else:
        for label, field in (("До", "before"), ("После", "after")):
            v = run[field]
            box.label(
                text=f"{label} · {len(v['arrivals'])}/{v['total']} · {max(v['arrivals'], default=0):.1f} с"
            )
            if v["arrivals"]:
                box.label(
                    text=f"Среднее прибытие · {sum(v['arrivals']) / len(v['arrivals']):.1f} с"
                )
    box.operator("evacplan.web")
    box.operator("evacplan.audit_jobs")
    box.operator("evacplan.audit_merge")
