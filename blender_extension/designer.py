"""Additional doors are virtual alternatives, never active portals."""

import json
from heapq import heappop, heappush
from pathlib import Path
from statistics import mean

import bpy
from mathutils import Vector

from . import building_fire, ranking, equipment_runtime

equipment_models = json.loads(Path(__file__).with_name("equipment.json").read_text())

model = json.loads(Path(__file__).with_name("exit_model.json").read_text())
METHODS = {"catboost": "CatBoost", "ridge": "Ridge Regression", "knn": "k-NN"}
results = {}


def bounds(obj):
    pts = [obj.matrix_world @ Vector(v) for v in obj.bound_box]
    return tuple((min(p[i] for p in pts), max(p[i] for p in pts)) for i in range(3))


def field(graph, points, unit, start, blocked):
    queue = [(0, start)]
    dist = {start: 0}
    while queue:
        d, node = heappop(queue)
        if dist[node] != d:
            continue
        for other in graph[node]:
            if other in blocked:
                continue
            cost = d + (points[node] - points[other]).length * unit
            if cost < dist.get(other, 1e6):
                dist[other] = cost
                heappush(queue, (cost, other))
    return dist


def analyse(context):
    from . import (
        meters_per_unit,
        stair_points,
        automatic_stair_routes,
        personal_delay,
        occupant_count,
        clear_walk_segment,
        hits_building,
        EXIT_KINDS,
    )

    scene = context.scene
    cfg = scene.evacplan_simulation
    unit = meters_per_unit(scene)
    z = cfg.ground_level / unit
    objects = list(context.visible_objects)
    stairs = [(o, stair_points(o, unit)) for o in objects if o.evacplan_marker.kind == "STAIR"]
    stairs = [(o, p) for o, p in stairs if p]
    if cfg.automatic_stairs:
        stairs += automatic_stair_routes(context, unit, stairs)
    points, graph, people, doors, closed, levels, assembly, sources = building_fire.run(
        context, stairs, unit, 0, {}, design_level=z
    )
    floor = {k: p for k, p in points.items() if k[0] == levels.index(z)}
    slabs = []
    for o in objects:
        if o.type != "MESH" or o.evacplan_marker.kind != "NONE":
            continue
        (x0, x1), (y0, y1), (lo, hi) = bounds(o)
        if abs(hi - z) * unit <= 0.15 and (hi - lo) * unit < 0.8:
            slabs.append(((x1 - x0) * (y1 - y0), x0, x1, y0, y1))
    if not slabs or not floor:
        raise ValueError("Укажите высоту плиты первого этажа.")
    _, x0, x1, y0, y1 = max(slabs)

    def inside(p):
        return x0 < p.x < x1 and y0 < p.y < y1

    indoor = {k: p for k, p in floor.items() if inside(p)}
    if not indoor:
        raise ValueError("Не найден пол внутри здания.")
    agents = [(o, k) for o, k in people for _ in range(occupant_count(o.evacplan_marker))]
    if not agents or len(agents) > 500 or any(k is None for o, k in agents):
        raise ValueError("Проверьте положение людей на полу и лимит 500 человек.")
    existing = [
        o
        for o in objects
        if o.evacplan_marker.kind in EXIT_KINDS and abs(o.matrix_world.translation.z - z) * unit < 1.5
    ]
    usable = [
        o
        for o in existing
        if o.evacplan_marker.kind in ("EXIT", "RESERVE", "TECH") and not o.evacplan_marker.exit_blocked
    ]
    if not usable:
        raise ValueError("Для сравнения нужен действующий выход на первом этаже.")
    blocked = closed | set(sources)
    # Do not reward a facade door for a person who has already descended
    # an exterior flight. A comparison ends at the first outdoor threshold.
    stop = blocked | {k for k, p in points.items() if abs(p.z - z) * unit < 0.12 and not inside(p)}
    fields = [
        field(graph, points, unit, near_key, stop)
        for near_key in (
            min(indoor, key=lambda k: (indoor[k] - o.matrix_world.translation).length_squared)
            for o in usable
        )
    ]
    all_agents = agents
    agents = [(o, k) for o, k in agents if any(k in distances for distances in fields)]
    if not agents:
        raise ValueError("Нет людей с внутренним подходом к дверям первого этажа.")

    def costs(node):
        d = field(graph, points, unit, node, stop)
        return [d.get(k, 1e6) + 0.5 for o, k in agents]

    def near(p, grid):
        return min(grid, key=lambda k: (grid[k] - p).length_squared)

    old = [[d.get(k, 1e6) + 0.5 for o, k in agents] for d in fields]
    table = list(zip(*old))
    widths = [o.evacplan_marker.exit_width for o in usable]
    if any(min(row) > 1e5 for row in table):
        raise ValueError("Нет пути от части людей к выходам. Проверьте лестницы и очаги.")
    deps = context.evaluated_depsgraph_get()
    outside = {k: p for k, p in floor.items() if not inside(p)}
    if assembly:
        reachable = set()
        for start in assembly:
            reachable.update(field(graph, points, unit, start, blocked | set(indoor)))
        outside = {k: p for k, p in outside.items() if k in reachable}
    method = model["selected"] if cfg.exit_predictor == "auto" else cfg.exit_predictor
    predictor = model["models"][method]
    options = []
    for axis, edge, sign, lo, hi in (
        (0, x0, -1, y0, y1),
        (0, x1, 1, y0, y1),
        (1, y0, -1, x0, x1),
        (1, y1, 1, x0, x1),
    ):
        outward = Vector((0, 0, 0))
        outward[axis] = sign / unit
        tangent = Vector((0, 0, 0))
        tangent[1 - axis] = 1 / unit
        for j in range(2, int((hi - lo) * unit * 2) - 1):
            p = Vector((0, 0, z))
            p[axis], p[1 - axis] = edge, lo + 0.5 * j / unit
            if any(
                (o.matrix_world.translation.xy - p.xy).length * unit
                < max(2, 0.8 + o.evacplan_marker.exit_width / 2)
                for o in existing
            ):
                continue
            if any((points[k] - p).length * unit < 2 for k in sources):
                continue
            # Require a facade, a walkable approach, and an exterior landing.
            if not all(
                hits_building(
                    scene,
                    deps,
                    p + tangent * dx - outward * 0.6 + Vector((0, 0, 0.4 / unit)),
                    outward.normalized(),
                    1 / unit,
                    unit,
                )
                for dx in (-0.7, -0.35, 0, 0.35, 0.7)
            ):
                continue
            a = near(p - outward * 0.75, indoor)
            if a in blocked or (indoor[a] - p + outward * 0.75).length * unit > 0.45:
                continue
            landing = bool(outside) and all(
                (outside[near(q, outside)] - q).length * unit <= 0.46
                for q in (p + outward * 0.75 + tangent * i for i in (-0.45, 0, 0.45))
            )
            if not landing and assembly:
                continue
            if not all(
                clear_walk_segment(
                    scene, deps, p + outward * i - tangent * 0.52, p + outward * i + tangent * 0.52, unit
                )
                for i in (-0.75, 0.75)
            ):
                continue
            extra = costs(a)
            if any(d > 1e5 for d in extra):
                continue
            value = equipment_runtime.score(predictor, ranking.features(table, extra), coverage=False)
            options.append(dict(xyz=tuple(p), axis=axis, value=value, distances=extra, landing=landing))
    if any(opt["landing"] for opt in options):
        options = [opt for opt in options if opt["landing"]]
    shortlist = []
    for opt in sorted(options, key=lambda o: -o["value"]):
        if all((Vector(o["xyz"]) - Vector(opt["xyz"])).length * unit >= 2 for o in shortlist):
            shortlist.append(opt)
        if len(shortlist) == 5:
            break
    if not shortlist:
        raise ValueError("Нет свободного фасада с площадкой снаружи. Проверьте плиту и наружные дорожки.")
    n = cfg.experiments
    values = ranking.compare(
        table,
        widths,
        [o["distances"] for o in shortlist],
        n,
        speeds=[o.evacplan_marker.walking_speed for o, k in agents],
        delays=[personal_delay(scene,o.evacplan_marker) for o, k in agents],
    )
    for opt, summary in zip(shortlist, values[1:]):
        opt["summary"] = summary
        opt["users"] = sum(d < min(row) for d, row in zip(opt["distances"], table))
    shortlist.sort(key=lambda o: (o["summary"][1], o["summary"][2], -o["value"]))
    equipment = []
    for i, level in enumerate(levels):
        starts = [points[k] for o, k in all_agents if k[0] == i]
        if not starts:
            continue
        cells = [
            k
            for k, p in points.items()
            if k[0] == i
            and inside(p)
            and k not in blocked
            and len(graph[k]) >= 2
            and all((p - q).length * unit > 0.65 for q in starts)
        ]
        for kind, name, r in (
            ("extinguisher", "Огнетушитель", 5),
            ("hose", "Кран", 8),
            ("sprinkler", "Спринклер", 3),
        ):
            other = [
                o.matrix_world.translation
                for o in objects
                if o.evacplan_marker.kind
                == {"extinguisher": "EXTINGUISHER", "hose": "FIRE_HOSE", "sprinkler": "SPRINKLER"}[kind]
                and -0.1 <= (o.matrix_world.translation.z - level) * unit < 3.2
            ]

            def estimate(k):
                p = points[k]
                d = [(abs(q.x - p.x) + abs(q.y - p.y)) * unit for q in starts]
                return equipment_runtime.score(
                    equipment_models[kind],
                    [min(d) / r, mean(d) / r, sum(v <= r for v in d) / len(d), min(len(graph[k]), 4) / 4],
                )

            eligible = [k for k in cells if all((points[k].xy - p.xy).length * unit > 1 for p in other)]
            eligible = [
                k
                for k in eligible
                if all((points[k] - Vector(p)).length * unit > 0.8 for _, p in equipment)
                and all(
                    (points[k].xy - o.matrix_world.translation.xy).length * unit > 1.1 for o in existing
                )
            ]
            if eligible:
                best = max(eligible, key=estimate)
                equipment.append((name, tuple(points[best])))
    # The facade ranker only compares interior approaches. The queue simulation
    # also serves people who descend outside without using a ground-floor door.
    lanes=[o.name for o in usable]
    landing_fields=[]
    seen=set()
    for k,p in points.items():
        if k[0]>=0 or k[0] in seen or inside(p) or abs(p.z-z)*unit>.12 or k in blocked:
            continue
        if not any(j in outside for j in graph[k]):
            continue
        distances=field(graph,points,unit,k,blocked|set(floor))
        if not any(j in distances for _,j in all_agents):
            continue
        seen.add(k[0])
        lanes.append(f"Наружный марш № {-k[0]}")
        landing_fields.append(distances)
    full=fields+landing_fields
    queues=all_agents
    assembly_fields=[field(graph,points,unit,k,blocked|set(indoor)) for k in assembly]
    direct=[min((f.get(k,1e6) for f in assembly_fields),default=0.) if k in outside else None
            for _,k in queues]
    extra_fields=[dict(zip((k for _,k in agents),opt["distances"])) for opt in shortlist]
    batch=dict(table=[[f.get(k,1e6)+.5 for f in full] for _,k in queues],
               widths=widths+[1.]*len(landing_fields),facade_count=len(usable),
               extras=[[f.get(k,1e6) for _,k in queues] for f in extra_fields],
               doors=lanes,n=n,direct=direct,
               speeds=[o.evacplan_marker.walking_speed for o,k in queues],
               delays=[personal_delay(scene,o.evacplan_marker) for o,k in queues])
    return dict(
        method=method,
        base=values[0],
        batch=batch,
        choices=shortlist,
        n=n,
        total=len(agents),
        population=len(all_agents),
        footprint=[x0*unit,x1*unit,y0*unit,y1*unit],
        equipment=equipment,
        unit=unit,
    )


def remove_preview(scene):
    for obj in list(scene.objects):
        if obj.get("evacplan_preview") == "design" and obj.type == "EMPTY":
            if obj.users_scene and len(obj.users_scene) == 1:
                bpy.data.objects.remove(obj, do_unlink=True)


def display(scene, plan):
    remove_preview(scene)
    unit = plan["unit"]

    def mark(name, xyz, scale, color):
        obj = bpy.data.objects.new(name, None)
        scene.collection.objects.link(obj)
        obj["evacplan_preview"] = "design"
        obj.location = xyz
        obj.scale = Vector(scale) / unit
        obj.empty_display_type = "CUBE"
        obj.empty_display_size = 0.5
        obj.show_name = obj.show_in_front = True
        obj.color = color

    for i, opt in enumerate(plan["choices"]):
        selected=i==plan.get("selected")
        if i>=3 and not selected:
            continue
        scale = (1.2, 0.22, 2.1) if opt["axis"] else (0.22, 1.2, 2.1)
        mark(
            "ИИ · Выход " + str(i + 1) + (" · выбран" if selected else ""),
            Vector(opt["xyz"]) + Vector((0, 0, 1.05 / unit)),
            scale,
            (0.1, 0.95, 0.55, 1),
        )
    if scene.evacplan_simulation.show_tools:
        for name, xyz in plan["equipment"]:
            mark(
                "ИИ · " + name,
                Vector(xyz) + Vector((0, 0, (2.55 if name == "Спринклер" else 0.45) / unit)),
                (0.42, 0.42, 0.42),
                (0.95, 0.63, 0.1, 1),
            )


class Design(bpy.types.Operator):
    bl_idname = "evacplan.design"
    bl_label = "ИИ-анализ здания"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        from . import reset_scene_preview

        reset_scene_preview(context)
        scene = context.scene
        remove_preview(scene)
        results.pop(scene.as_pointer(), None)
        try:
            plan = analyse(context)
        except ValueError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        results[scene.as_pointer()] = plan
        display(scene, plan)
        return {"FINISHED"}


class Clear(bpy.types.Operator):
    bl_idname = "evacplan.clear_design"
    bl_label = "Убрать варианты"
    bl_options = {"UNDO"}

    def execute(self, context):
        remove_preview(context.scene)
        results.pop(context.scene.as_pointer(), None)
        return {"FINISHED"}


def panel(box, scene):
    cfg = scene.evacplan_simulation
    box.prop(cfg, "ground_level")
    box.prop(cfg, "experiments")
    box.prop(cfg, "exit_predictor")
    box.prop(cfg, "show_tools")
    box.operator("evacplan.design", icon="LIGHT")
    plan = results.get(scene.as_pointer())
    if plan:
        box.label(text=f"Отбор мест · {METHODS[plan['method']]}")
        if plan["method"] != (model["selected"] if cfg.exit_predictor == "auto" else cfg.exit_predictor):
            box.label(text="Повторите анализ для новой модели", icon="INFO")
        box.label(text=f"{plan['n']} прогонов · {plan['total']} из {plan['population']} чел.")
        if plan["total"] != plan["population"]:
            box.label(text="Только с подходом изнутри здания")
        box.label(text="До дверей · среднее время / без пути")
        box.label(text=f"Сейчас   {plan['base'][0]:.1f} с / {plan['base'][1]:.2f} чел.")
        for i, row in enumerate(plan["choices"][:3]):
            t, missing, _ = row["summary"]
            x, y, z = Vector(row["xyz"]) * plan["unit"]
            c = box.box()
            c.label(text=f"№ {i + 1}     {t:.1f} с / {missing:.2f} чел.")
            c.label(text=f"X {x:.1f} · Y {y:.1f} м · короче для {row['users']} чел.")
            delta = t - plan["base"][0]
            c.label(text=f"Изменение времени {delta:+.1f} с")
            if delta >= 0 and missing >= plan["base"][1]:
                c.label(text="Улучшения не найдено", icon="INFO")
            if not row["landing"]:
                c.label(text="Нужна наружная площадка", icon="ERROR")
        box.label(text="Варианты по одному. Стены сохранены.")
        box.label(text="Учебная оценка. Проверьте проёмы.")
    if plan or any(o.get("evacplan_preview") for o in scene.objects):
        box.operator("evacplan.clear_design")
