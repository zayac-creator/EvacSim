"""Export axis-aligned teaching geometry and run the external FDS process."""

import os
from math import floor, prod
from pathlib import Path
import subprocess
import tempfile

import bpy
from .designer import bounds
from . import review, fds_motion

root = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "EvacPlan" / "6.11.2" / "firemodels"
binary = root / "FDS6" / "bin" / "fds_openmp.exe"
viewer = root / "SMV6" / "smokeview.exe"
jobs = {}


def export(context, folder, sources=None):
    from . import meters_per_unit

    unit = meters_per_unit(context.scene)
    cfg = context.scene.evacplan_simulation
    spacing = 0.25

    def snap(x):
        return round(x * unit / spacing)

    def numbers(row):
        return ",".join(f"{x * spacing:g}" for x in row)

    boxes, fires, probes = [], [], []
    fans = {}
    fire_points = {}
    for obj in context.scene.objects:
        m = obj.evacplan_marker
        if not obj.visible_get() and not m.invisible_wall:
            continue
        p = obj.matrix_world.translation
        if m.kind == "FIRE":
            fires.append(tuple(map(snap, p)))
            fire_points[fires[-1]] = tuple(round(v * unit, 4) for v in p)
        elif m.kind in {"DETECTOR", "EXIT", "TECH", "RESERVE", "PERSON"}:
            probes.append((snap(p.x), snap(p.y), snap(p.z) + (6 if m.kind == "PERSON" else 1)))
        elif (
            obj.type == "MESH"
            and m.kind == "NONE"
            and not obj.get("evacplan_preview")
            and (m.opening == "SOLID" or not m.is_open or (m.opening == "VENT" and m.flow))
        ):
            box = []
            for lo, hi in bounds(obj):
                a, b = snap(lo), snap(hi)
                if a == b:
                    a = floor(lo * unit / spacing)
                    b = a + 1
                box.extend((a, b))
            boxes.append(tuple(box))
            if m.opening == "VENT" and m.is_open and m.flow:
                fans[tuple(box)] = (int(m.fan_face), m.flow)
    if not fires or not boxes:
        raise ValueError("Для FDS нужна геометрия и хотя бы один очаг.")
    extents = []
    for i in range(3):
        v = [b[2 * i] for b in boxes] + [b[2 * i + 1] for b in boxes] + [p[i] for p in fires]
        extents.extend((min(v) - 3, max(v) + 9))
    dims = [extents[i + 1] - extents[i] for i in (0, 2, 4)]
    if prod(dims) > 2500000:
        raise ValueError("Слишком большая сетка FDS. Выделите здание в отдельную сцену.")

    def free(point):
        return all(
            extents[2 * i] < x < extents[2 * i + 1] - 1 for i, x in enumerate(point)
        ) and not any(all(b[2 * i] <= x < b[2 * i + 1] for i, x in enumerate(point)) for b in boxes)

    lines = [
        "&HEAD CHID='evacplan', TITLE='EvacSim teaching model' /",
        f"&MESH IJK={','.join(map(str, dims))}, XB={numbers(extents)} /",
        f"&TIME T_END={cfg.fds_seconds:g} /",
        "&DUMP DT_DEVC=0.25, DT_SLCF=0.5 /",
        f"&REAC FUEL='PROPANE', SOOT_YIELD=0.02, CO_YIELD={cfg.co_yield:.6f} /",
    ]
    for j, box in enumerate(dict.fromkeys(boxes)):
        if box not in fans:
            lines.append(f"&OBST XB={numbers(box)} /")
            continue
        face, flow = fans[box]
        area = prod((box[i + 1] - box[i]) * spacing for i in (0, 2, 4) if i // 2 != face // 2)
        surfaces = ["'INERT'"] * 6
        surfaces[face] = f"'FAN{j}'"
        lines.append(f"&SURF ID='FAN{j}', VEL={flow / area:.6f} /")
        lines.append(f"&OBST XB={numbers(box)}, SURF_ID6={','.join(surfaces)} /")
    for j, (x, y, z) in enumerate(fires):
        if sources is not None:
            sources.append(fire_points[(x, y, z)])
        h = next((h for h in range(z, z + 4) if free((x, y, h)) and free((x, y, h + 1))), None)
        if h is None:
            raise ValueError("Очаг внутри геометрии FDS. Уточните позицию.")
        box = (x, x + 1, y, y + 1, h, h + 1)
        boxes.append(box)
        lines.append(f"&SURF ID='SOURCE{j}', HRRPUA=250. /")
        lines.append(f"&OBST XB={numbers(box)}, SURF_IDS='SOURCE{j}','INERT','INERT' /")
    for face in ("XMIN", "XMAX", "YMIN", "YMAX", "ZMAX"):
        lines.append(f"&VENT MB='{face}', SURF_ID='OPEN' /")
    lines += [
        f"&SLCF PBY={fires[0][1] * spacing + 0.125}, QUANTITY='{q}' /"
        for q in ("TEMPERATURE", "VISIBILITY")
    ]
    gases = (("C", "CARBON MONOXIDE"), ("D", "CARBON DIOXIDE"), ("O", "OXYGEN"))
    lines += [
        f"&SLCF PBY={fires[0][1] * spacing + 0.125}, QUANTITY='DENSITY', SPEC_ID='{gas}' /"
        for _, gas in gases
    ]
    anchors = fds_motion.add_probes(context, unit, probes, snap, free)
    for (x, y, z), foot in fire_points.items():
        p = (x, y, floor((foot[2] + 1.7) / spacing))
        if free(p):
            probes.insert(0, p)
            anchors[p] = foot
    for i, p in enumerate(dict.fromkeys(probes)):
        if free(p):
            if p in anchors:
                lines.append(f"! EVACPLAN_POINT {i + 1} " + " ".join(map(str, anchors[p])))
            xyz = numbers([v + 0.5 for v in p])
            if p in anchors:
                xyz = xyz.rsplit(",", 1)[0] + f",{anchors[p][2] + 1.7:.5f}"
            for code, q in (("T", "TEMPERATURE"), ("V", "VISIBILITY")):
                lines.append(f"&DEVC XYZ={xyz}, ID='{code}{i + 1}', QUANTITY='{q}' /")
            for code, gas in gases:
                lines.append(
                    f"&DEVC XYZ={xyz}, ID='{code}{i + 1}', QUANTITY='DENSITY', SPEC_ID='{gas}' /"
                )
            lines.append(f"&DEVC XYZ={xyz}, ID='F{i + 1}', QUANTITY='FED' /")
    if not any(line.startswith("&DEVC") for line in lines):
        raise ValueError("Нет свободного места для датчиков.")
    lines.append("&TAIL /")
    (folder / "evacplan.fds").write_text("\n".join(lines) + "\n", encoding="ascii")
    return dims


def launch(folder):
    env = dict(os.environ, OMP_NUM_THREADS="2", I_MPI_ROOT=str(binary.parent / "mpi"))
    env["PATH"] = os.pathsep.join([str(binary.parent), env["I_MPI_ROOT"], env["PATH"]])
    with (folder / "run.log").open("wb") as log:
        return subprocess.Popen(
            [str(binary), "evacplan.fds"],
            env=env,
            cwd=folder,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )


def suppression(scene, job):
    """Offline one-step coupling. Change prescribed heat release only within the wet footprint."""
    from . import _building_fires, _manual_actions, _rescue_events, tool_history
    from mathutils import Vector

    key = scene.as_pointer()
    (hist, points, unit), base = _building_fires[key]
    actions = list(_manual_actions.get(key, ()))
    for event in _rescue_events.get(key, {}).values():
        for e in tool_history(event):
            for (_, t), p in zip(e["actions"], e["targets"]):
                actions.append((t + base, p, 1.0, e["tool"]))
    hits = {}
    for j, source in enumerate(job["sources"]):
        p = Vector(source)
        near = [(t, name) for t, x, r, name in actions if (p - Vector(x) * unit).length <= r]
        if hist.watered:
            node = min(points, key=lambda k: (points[k] * unit - p).length_squared)
            if node in hist.watered and (points[node] * unit - p).length < 0.8:
                near.append((hist.watered[node], "Спринклер"))
        if near:
            t, name = min(near)
            if 0 <= t < job["seconds"] - 0.01:
                hits[j] = (t, name)
    return hits


def second_pass(scene, job):
    hits = suppression(scene, job)
    if not hits:
        job["status"] = "FDS · нет тушения в области источников"
        return False
    first = job["path"]
    text = (first / "evacplan.fds").read_text(encoding="ascii")
    for j, (t, name) in hits.items():
        ramp = f"REDUCE{j}"
        initial = f"&SURF ID='SOURCE{j}', HRRPUA=250. /"
        lines = [
            f"&SURF ID='SOURCE{j}', HRRPUA=250., RAMP_Q='{ramp}' /",
            f"&RAMP ID='{ramp}', T=0., F=1. /",
        ]
        if t > 0.001:
            lines.append(f"&RAMP ID='{ramp}', T={t:.6f}, F=1. /")
        lines.append(
            f"&RAMP ID='{ramp}', T={min(t + 1.0, job['seconds']):.6f}, F={1 - job['reduction'] / 100:.6f} /"
        )
        text = text.replace(initial, "\n".join(lines))
    folder = first / "coupled"
    folder.mkdir()
    (folder / "evacplan.fds").write_text(text, encoding="ascii")
    job.update(
        process=launch(folder),
        path=folder,
        first=first,
        hits=hits,
        done=False,
        ok=False,
        status="FDS · проход 2 с тушением",
    )
    return True


def refresh():
    pending = False
    for scene in bpy.data.scenes:
        key = scene.as_pointer()
        job = jobs.get(key)
        if not job or job["done"]:
            continue
        if job["process"].poll() is None:
            pending = True
            continue
        job["done"] = True
        folder = job["path"]
        try:
            if (
                "completed successfully"
                not in (folder / "evacplan.out").read_text(errors="ignore").lower()
            ):
                raise ValueError("Расчёт прерван. См. run.log")
            job["status"] = review.load_results(scene, folder / "evacplan_devc.csv", automatic=True)
            job["ok"] = True
            if job.get("feedback"):
                from . import _building_fires

                history = _building_fires.get(key)
                field = getattr(history[0][0], "fds", None) if history else None
                if not field or field.samples is not review.devices[key][2]:
                    job["status"] = "Нет связи с эвакуацией · проверьте сцену"
                elif job.get("first"):
                    job["status"] = "Готово · два прохода FDS"
                elif second_pass(scene, job):
                    pending = True
        except (OSError, ValueError) as exc:
            job["status"] = str(exc)
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()
    return 1.0 if pending else None


class Solve(bpy.types.Operator):
    bl_idname = "evacplan.fds"
    bl_label = "Запустить FDS"

    def execute(self, context):
        from . import reset_scene_preview

        key = context.scene.as_pointer()
        if key in jobs and not jobs[key]["done"]:
            return {"CANCELLED"}
        try:
            if not binary.exists():
                raise ValueError("Не найден локальный FDS 6.11.2.")
            out = root.parent.parent / "runs"
            out.mkdir(parents=True, exist_ok=True)
            folder = Path(tempfile.mkdtemp(dir=out, prefix="case-"))
            reset_scene_preview(context)
            sources = []
            cfg = context.scene.evacplan_simulation
            if cfg.feedback and not (cfg.fds_motion and cfg.fds_autoplay):
                raise ValueError("Для связи включите движение и автозапуск после FDS")
            export(context, folder, sources)
            process = launch(folder)
        except (OSError, ValueError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        review.devices.pop(key, None)
        fds_motion.locations.pop(key, None)
        jobs[key] = dict(
            path=folder,
            process=process,
            done=False,
            status="Выполняется…",
            ok=False,
            feedback=cfg.feedback,
            sources=sources,
            seconds=cfg.fds_seconds,
            reduction=cfg.reduction,
        )
        if not bpy.app.timers.is_registered(refresh):
            bpy.app.timers.register(refresh, first_interval=1.0)
        return {"FINISHED"}


class Manage(bpy.types.Operator):
    bl_idname = "evacplan.fds_manage"
    bl_label = "Результаты FDS"
    action: bpy.props.StringProperty()

    def execute(self, context):
        folder = jobs[context.scene.as_pointer()]["path"]
        if self.action == "stop":
            (folder / "evacplan.stop").touch()
        elif self.action == "view":
            subprocess.Popen([str(viewer), "evacplan.smv"], cwd=folder)
        else:
            bpy.ops.wm.path_open(filepath=str(folder))
        return {"FINISHED"}


def panel(box, scene):
    box.label(text="Сетка 25 см · прямоугольные объёмы")
    cfg = scene.evacplan_simulation
    box.prop(cfg, "fds_seconds")
    box.prop(cfg, "co_yield")
    box.prop(cfg, "feedback")
    if cfg.feedback:
        box.prop(cfg, "reduction")
        box.label(text="Два прохода · условное снижение HRR")
    box.prop(cfg, "fds_motion")
    if cfg.fds_motion:
        box.prop(cfg, "fds_autoplay")
        box.label(text="Учебные пороги закрытия пути")
        box.prop(cfg, "fds_heat")
        box.prop(cfg, "fds_visibility")
    if scene.as_pointer() in review.devices:
        box.operator("evacplan.walk", text="Пересчитать маршруты", icon="FILE_REFRESH")
    if bpy.data.filepath:
        csv = Path(bpy.data.filepath).with_name("evacplan_devc.csv")
        if csv.is_file() and csv.with_name("evacplan.fds").is_file():
            row = box.row()
            row.operator_context = "EXEC_DEFAULT"
            row.operator(
                "evacplan.load_devices", text="Загрузить FDS из папки сцены", icon="IMPORT"
            ).filepath = str(csv)
    job = jobs.get(scene.as_pointer())
    if not job or job["done"]:
        box.operator("evacplan.fds", icon="PLAY")
    if job:
        box.label(text=job["status"])
        for j, (t, name) in job.get("hits", {}).items():
            box.label(text=f"Очаг {j + 1} · {name} · {t:.1f} с")
        if job["ok"]:
            box.operator("evacplan.fds_manage", text="Smokeview").action = "view"
        elif not job["done"]:
            box.operator("evacplan.fds_manage", text="Остановить FDS").action = "stop"
        box.operator("evacplan.fds_manage", text="Папка расчёта").action = "open"
