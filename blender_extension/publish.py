"""Hand a numeric snapshot to the local PDF / video process."""

from pathlib import Path
import tempfile
import json
import os
import shutil
import subprocess

import bpy
from mathutils import Vector
from bpy_extras.io_utils import ExportHelper

from . import designer, review

tasks = {}


def snapshot(scene):
    from . import _walk_summaries, _walkthroughs, _building_fires, meters_per_unit, EXIT_KINDS

    key = scene.as_pointer()
    unit = meters_per_unit(scene)
    _, routes, _, duration = _walkthroughs[key]
    graph = _walk_summaries[key]

    def coord(p):
        return [round(v * unit, 3) for v in p]

    doors = [
        (o.name, coord(o.matrix_world.translation))
        for o in scene.objects
        if o.evacplan_marker.kind in EXIT_KINDS
        and o.evacplan_marker.door_portal
        and not o.evacplan_marker.exit_blocked
    ]
    tracks = []
    for path, costs, v, delay, _, name, dest, n in routes:
        from .analysis_results import DEPARTURE_INTERVAL

        for i in range(n):
            tracks.append(
                [
                    name,
                    dest,
                    [
                        [delay + c / v + i * DEPARTURE_INTERVAL, *coord(p)]
                        for p, c in zip(path, costs)
                    ],
                ]
            )
    floor = []
    weather = None
    levels = set()
    waits = {}
    walls = []
    glazing=_building_fires[key][0][0].flow.glass if key in _building_fires else None
    panes={p[0] for p in glazing.panes.values()} if glazing else set()
    for obj in scene.objects:
        if obj.name in panes:continue
        m = obj.evacplan_marker
        if obj.get("evacplan_preview") or obj.type != "MESH" or m.kind != "NONE" or (m.opening == "DOOR" and m.is_open):
            continue
        (a, b), (c, d), (lo, hi) = designer.bounds(obj)
        if (hi - lo) * unit > 0.65 and min(b - a, d - c) * unit < 0.7:
            spans=[(a,b,c,d)]
            for mod in obj.modifiers:
                if mod.type!="BOOLEAN" or not mod.object or mod.object.get("evacplan_preview")!="cutter":
                    continue
                (x,X),(y,Y),_=designer.bounds(mod.object)
                parts=[]
                for l,r,f,g in spans:
                    if b-a>d-c:
                        parts.extend(((l,min(x,r),f,g),(max(X,l),r,f,g)))
                    else:
                        parts.extend(((l,r,f,min(y,g)),(l,r,max(Y,f),g)))
                spans=[s for s in parts if s[1]>s[0] and s[3]>s[2]]
            for rect in spans:
                walls.append([round(x * unit, 3) for x in (*rect, lo, hi)])
    if key in _building_fires:
        ((hist, points, _), base) = _building_fires[key]
        waits = getattr(hist, "queues", {})
        flow=getattr(hist,"flow",None)
        if flow:
            weather=dict(speed=flow.speed,direction=flow.direction,
                glass=[[name,coord(center),list(side),width,height,
                        glazing.broken[a]-base if a in glazing.broken else None,
                        round(points[a].z*unit,2)] for a,(name,center,side,width,height) in glazing.panes.items()],
                transfers=[[start-base,end-base,a[0]+1,b[0]+1,[coord(p) for p in path],
                            hist.cleared.get(a,1e9)-base]
                           for start,end,a,b,path in (flow.facade.events if flow.facade else ())],
                zones=[[coord(obj.matrix_world @ Vector((x,y,-.5))) for x,y in
                       ((-.5,-.5),(.5,-.5),(.5,.5),(-.5,.5))]
                       for obj in scene.objects if obj.evacplan_marker.kind=="SAFE_ZONE"],
                outside=[],trails=[[round(origin.z*unit,2),
                    [[round(t-base,4),*coord(p),round(z,3),round(r,3),round(strength,4)]
                    for t,p,z,r,strength in trail]] for _,origin,trail in flow.plumes])
        for cell, p in points.items():
            if flow and cell in hist.outside:
                weather["outside"].append(len(floor))
            if cell[0] >= 0:
                levels.add(round(p.z * unit, 2))
            floor.append(
                [
                    *coord(p),
                    hist.smoke.get(cell, 1e9) - base,
                    hist.fire.get(cell, 1e9) - base,
                    hist.cleared.get(cell, 1e9) - base,
                ]
            )
    if not levels:
        levels.update(round(row[2][0][3], 1) for row in tracks)
    stats = {}
    for name, track in graph.breathing.items():
        stats[name] = dict(
            down=track.down, dose=track.values[-1], limit=track.limit, measured=track.measured
        )
    rescues = [
        dict(
            helper=j.helper,
            person=j.person,
            width=j.width,
            start=j.start,
            pickup=j.pickup if j.pickup < float("inf") else None,
            end=j.end if j.end < float("inf") else None,
            delivered=j.delivered,
        )
        for j in graph.carries
    ]
    return dict(
        stats=stats,
        rescues=rescues,
        block=graph.block,
        rset=graph.rset,
        evidence=graph.evidence.split(" |")[0],
        floors=[(z, graph.jams.get(z, 0), t) for z, t in sorted(graph.completion.items())],
        offset=base if key in _building_fires else 0,
        horizon=duration,
        name=Path(bpy.data.filepath).stem if scene.name == "Scene" else scene.name,
        total=graph.total,
        arrivals=graph.arrival_times,
        doors=doors,
        times=review.door_times.get(key, {}),
        tracks=tracks,
        levels=sorted(levels),
        floor=floor,
        weather=weather,
        walls=walls,
        waits=waits,
        design=designer.results.get(key),
        duration=max(1, max(row[2][-1][0] for row in tracks)),
        rate=int(scene.evacplan_simulation.play_rate),
    )


def poll():
    running = False
    for job in tasks.values():
        if job["done"]:
            continue
        if job["process"].poll() is None:
            running = True
            continue
        job["done"] = True
        try:
            if job["process"].returncode:
                error = (job["work"] / "log").read_text(encoding="utf-8", errors="replace")
                job["status"] = (
                    error.strip().splitlines()[-1] if error.strip() else "Ошибка экспорта"
                )
                print(error)
            else:
                job["status"] = "Готово · " + job["target"].name
        finally:
            job["temp"].cleanup()
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()
    return 0.6 if running else None


def start(op, context):
    from . import _walkthroughs

    key = context.scene.as_pointer()
    if key not in _walkthroughs:
        op.report({"ERROR"}, "Сначала запустите эвакуацию")
        return {"CANCELLED"}
    if key in tasks and not tasks[key]["done"]:
        return {"CANCELLED"}
    python = shutil.which("python")
    local = Path(os.environ.get("LOCALAPPDATA", ".")) / "Programs/Python/Python313/python.exe"
    if local.is_file():
        python = str(local)
    if not python:
        op.report({"ERROR"}, "Требуется Python с ReportLab, OpenCV, NumPy и Pillow.")
        return {"CANCELLED"}
    tmp = tempfile.TemporaryDirectory()
    work = Path(tmp.name)
    path = Path(bpy.path.abspath(op.filepath))
    if path.suffix.lower() != op.filename_ext:
        path = Path(str(path) + op.filename_ext)
    try:
        (work / "data.json").write_text(
            json.dumps(
                dict(snapshot(context.scene), charts_only=isinstance(op, Charts)), allow_nan=False
            ),
            encoding="utf-8",
        )
        with (work / "log").open("wb") as stream:
            proc = subprocess.Popen(
                [
                    python,
                    "-I",
                    "-X",
                    "utf8",
                    str(Path(__file__).with_name("media_worker.py")),
                    str(path.absolute()),
                ],
                cwd=work,
                stdout=stream,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
    except (OSError, ValueError) as exc:
        tmp.cleanup()
        op.report({"ERROR"}, str(exc))
        return {"CANCELLED"}
    tasks[key] = dict(
        work=work, temp=tmp, target=path, process=proc, done=False, status="Создаётся " + path.name
    )
    if not bpy.app.timers.is_registered(poll):
        bpy.app.timers.register(poll, first_interval=0.6)
    return {"FINISHED"}


class PDF(bpy.types.Operator, ExportHelper):
    bl_idname = "evacplan.pdf"
    bl_label = "Отчёт PDF"
    filename_ext = ".pdf"
    execute = start


class Charts(bpy.types.Operator, ExportHelper):
    bl_idname = "evacplan.charts_pdf"
    bl_label = "Графики PDF"
    bl_description = "Сохранить страницу графиков за весь прогон"
    filename_ext = ".pdf"
    execute = start


class Video(bpy.types.Operator, ExportHelper):
    bl_idname = "evacplan.video"
    bl_label = "Видео MP4"
    filename_ext = ".mp4"
    execute = start


def panel(layout, key):
    job = tasks.get(key)
    group = layout.column(align=True)
    group.enabled = not job or job["done"]
    row = group.row(align=True)
    row.operator("evacplan.pdf", icon="FILE_TEXT")
    row.operator("evacplan.charts_pdf", icon="GRAPH")
    group.operator("evacplan.video")
    if job:
        layout.label(text=job["status"][:55])
