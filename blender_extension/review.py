"""Playback analysis and per-scene FDS device results."""
import csv
from bisect import bisect_right
from math import ceil, floor, isfinite

import bpy
from bpy.props import StringProperty
from bpy_extras.io_utils import ImportHelper, ExportHelper

devices = {}
door_times = {}


def crossings(routes, doors, unit):
    """Interpolate outward crossings of the local Y=0 plane of each portal."""
    from .analysis_results import DEPARTURE_INTERVAL
    result = {}
    for door in doors:
        marker = door.evacplan_marker
        if not marker.door_portal or marker.exit_blocked:
            continue
        times = result[door.name] = []
        origin = door.matrix_world.translation
        inverse = door.matrix_world.to_quaternion().inverted()
        for path, costs, speed, delay, _, _, _, count in routes:
            local = [(inverse @ (p-origin))*unit for p in path]
            for i, (a,b) in enumerate(zip(local, local[1:])):
                if not (a.y > 0 >= b.y):
                    continue
                fraction = a.y/(a.y-b.y)
                point = a.lerp(b, fraction)
                if abs(point.x) > marker.exit_width/2 or abs(point.z) > 1.5:
                    continue
                t = delay + (costs[i]+fraction*(costs[i+1]-costs[i]))/speed
                times.extend(t+j*DEPARTURE_INTERVAL for j in range(count))
        times.sort()
    return result


def read_devices(stream):
    rows = csv.reader(stream, skipinitialspace=True)
    units, names = next(rows, []), next(rows, [])
    if len(names) < 2 or len(units) != len(names) or names[0].strip().lower() != "time":
        raise ValueError("Ожидается файл FDS _devc.csv с единицами и строкой Time.")
    times, samples = [], []
    for row in rows:
        if not row:
            continue
        if len(row) != len(names):
            raise ValueError(f"Неполная строка {rows.line_num}")
        values = tuple(float(v) for v in row)
        if not all(map(isfinite, values)) or (times and values[0] < times[-1]):
            raise ValueError(f"Проверьте данные в строке {rows.line_num}")
        times.append(values[0])
        samples.append(values[1:])
    if not times:
        raise ValueError("Нет показаний датчиков.")
    return list(zip(names[1:], units[1:])), times, samples


def load_results(scene,path,automatic=False):
    from . import fds_motion,_walkthroughs,_building_fires,PEOPLE_KINDS,EXIT_KINDS
    key = scene.as_pointer()
    cfg = scene.evacplan_simulation
    try:
        with open(path,encoding="utf-8-sig",newline="") as stream:
            data = read_devices(stream)
    except csv.Error as error:
        raise ValueError(str(error)) from error
    channels = fds_motion.device_locations(path,data[0],scene)
    devices[key] = data
    cfg.device_index = 1
    fds_motion.locations.pop(key,None)
    if channels:
        fds_motion.locations[key] = channels
    active = key in _walkthroughs
    previous = _building_fires.get(key)
    replacing = previous and getattr(previous[0][0],"fds",None)
    launch = channels and (cfg.fds_motion or any(c.automatic for c in scene.ep_cases)) and (cfg.fds_autoplay or (active and not automatic))
    if (launch or replacing) and scene == bpy.context.scene and bpy.context.mode=="OBJECT":
        kinds = {o.evacplan_marker.kind for o in bpy.context.visible_objects}
        if kinds & PEOPLE_KINDS and kinds & EXIT_KINDS:
            try:
                if bpy.ops.evacplan.walk()=={"FINISHED"} and launch:
                    history = _building_fires[key][0][0]
                    if history.fds:return "Готово · маршруты по FDS"
                    return "FDS · только анализ риска" if history.measurements else "Нет датчиков у путей"
            except RuntimeError as error:
                print("EvacSim:",error)
                return "Проверьте сцену и запустите людей"
    return "Показания загружены" if channels else "Нет координат · только просмотр"


def density(routes, elapsed, unit):
    from . import route_pose
    counts = {}
    for route in routes:
        for i in range(route[-1]):
            point, _, t, distance = route_pose(route, elapsed, i)
            if route[-2] and t >= 0 and distance >= route[1][-1]:
                continue
            cell = (floor(point.x*unit), floor(point.y*unit), round(point.z*unit, 1))
            counts[cell] = counts.get(cell, 0) + 1
    return counts


class LoadDevices(bpy.types.Operator, ImportHelper):
    bl_idname = "evacplan.load_devices"
    bl_label = "Загрузить датчики FDS"
    filename_ext = ".csv"
    filter_glob: StringProperty(default="*.csv", options={"HIDDEN"})

    def execute(self, context):
        try:
            status = load_results(context.scene,self.filepath)
        except (OSError, ValueError, csv.Error) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.report({"INFO"},status)
        return {"FINISHED"}


class ExportHistory(bpy.types.Operator, ExportHelper):
    bl_idname = "evacplan.export_history"
    bl_label = "Сохранить статистику CSV"
    filename_ext = ".csv"
    filter_glob: StringProperty(default="*.csv", options={"HIDDEN"})

    def execute(self, context):
        from . import _walk_summaries, _walkthroughs, meters_per_unit
        key = context.scene.as_pointer()
        if key not in _walkthroughs:
            return {"CANCELLED"}
        summary = _walk_summaries[key]
        _, routes, _, duration = _walkthroughs[key]
        unit = meters_per_unit(context.scene)
        doors = door_times.get(key, {})
        try:
            with open(self.filepath, "w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream, delimiter=";")
                writer.writerow(["Время, с", "Осталось", "Дошли", "Прибыли за секунду",
                                 "Макс. чел/м²", *("Прибыли • "+n for n in summary.arrivals_by_exit),
                                 *("Прошли за секунду • "+n for n in doors)])
                previous = 0
                for t in range(ceil(duration)+1):
                    reached = summary.arrived_at(t)
                    peak = max(density(routes, t, unit).values(), default=0)
                    writer.writerow([t, summary.total-reached, reached, reached-previous,
                                     peak, *summary.exits_at(t).values(),
                                     *(bisect_right(v,t)-bisect_right(v,t-1) for v in doors.values())])
                    previous = reached
        except OSError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}


def panel(layout, scene, preview, elapsed, offset):
    from . import meters_per_unit
    settings = scene.evacplan_simulation
    box = layout.box()
    box.label(text="Анализ симуляции", icon="GRAPH")
    if preview:
        box.label(text=f"Просмотр · {elapsed:.1f} из {preview[3]:.1f} с")
        box.prop(settings, "playhead", slider=True, text="Перемотка")
        box.prop(settings, "layer", text="Карта")
        box.prop(settings, "slice_enabled")
        if settings.slice_enabled:
            box.prop(settings, "slice_z")
        if settings.layer == "FLOW":
            box.prop(settings, "flow_tail")
            box.label(text="Синий · край потока")
            box.label(text="Зелёный · отдельные люди")
            box.label(text="Жёлтый → красный · скопление")
            box.label(text="Цвет показывает относительную нагрузку")
        if settings.layer == "DENSITY":
            counts = density(preview[1], elapsed, meters_per_unit(scene))
            peak = max((n for (_, _, z), n in counts.items() if visible(settings, z)), default=0)
            box.label(text=f"Максимум на карте • {peak} чел/м²")
            box.label(text="1 зелёный · 2 жёлтый · 3+ красный")
        if settings.layer == "ARRIVAL":
            box.label(text="Дым от начала пожара, весь прогноз")
            box.label(text="До 10 с красный · до 30 жёлтый · далее синий")
        if settings.layer == "FDS":
            box.label(text="Синий · без замедления по FDS")
            box.label(text="Жёлтый · медленнее, красный · вход закрыт")
            box.label(text="Без цвета · нет данных")
        if settings.layer in {"CO","CO2","O2"}:
            box.label(text="Синий · около фона")
            box.label(text="Жёлтый · изменение к порогу > 1 %")
            box.label(text="Красный · достигнут порог")
            box.label(text="Без цвета · нет замеров на эту секунду")
        doors = door_times.get(scene.as_pointer(), {})
        if doors:
            box.label(text="Через двери · всего / за 1 с")
            for name, times in doors.items():
                n = bisect_right(times,elapsed)
                box.label(text=f"{name} · {n} / {n-bisect_right(times,elapsed-1)}")
        box.operator("evacplan.export_history", icon="EXPORT")
    else:
        box.label(text="Поток людей · запустите эвакуацию")
    box.operator("evacplan.load_devices", text="Датчики FDS · _devc.csv", icon="IMPORT")
    data = devices.get(scene.as_pointer())
    if data:
        from . import fds_motion, _building_fires
        labels, times, samples = data
        channels = fds_motion.locations.get(scene.as_pointer())
        building = _building_fires.get(scene.as_pointer())
        field = getattr(building[0][0],"fds",None) if building else None
        if not channels:
            box.label(text="Только просмотр · нет координат",icon="INFO")
            box.label(text="Положите рядом исходный .fds")
        elif field:
            count = len(set(field.owners.values()))
            box.label(text=f"Движение по FDS · точек {count}")
            box.label(text=f"За прогон · медленнее {len(field.slow)}")
            box.label(text=f"Сменили путь по FDS · {len(field.turns)} чел.")
            if not settings.fds_motion or (field.hot,field.blind)!=(settings.fds_heat,settings.fds_visibility):
                box.label(text="Пересчитайте маршруты",icon="INFO")
        elif settings.fds_motion:
            box.label(text="Пересчитайте пути и проверьте точки" if preview else f"Точек FDS · {len(channels)}")
        else:
            box.label(text="Движение по FDS отключено")
        if not preview:
            box.prop(settings, "second")
        box.prop(settings, "device_index", text=f"Датчик 1–{len(labels)}")
        col = settings.device_index-1
        if col >= len(labels):
            box.label(text="Выберите номер из списка датчиков")
            return
        time = elapsed+offset if preview else settings.second
        i = bisect_right(times, time)-1
        if i < 0:
            box.label(text=f"Данные с {times[0]:g} до {times[-1]:g} с")
        else:
            if time > times[-1]:
                box.label(text="Последний замер FDS",icon="INFO")
            name, unit = labels[col]
            box.label(text=f"FDS · {name} · {times[i]:g} с")
            box.label(text=f"{samples[i][col]:g} {unit}")


def visible(settings, z):
    return not settings.slice_enabled or abs(settings.slice_z-z) <= .25
