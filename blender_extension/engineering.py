"""Run-level measurements. Compare stair speeds with public NIST TN 1839 data."""

import csv
import json
from pathlib import Path
from statistics import mean
from bisect import bisect_right
import bpy
from bpy_extras.io_utils import ExportHelper

NIST = json.loads(Path(__file__).with_name("nist_stairs.json").read_text(encoding="utf-8"))


def cumulative(field, col, t):
    i = field.index(t)
    if i < 0:
        return None
    if i + 1 == len(field.times):
        return field.samples[i][col]
    fraction = (t - field.times[i]) / (field.times[i + 1] - field.times[i])
    return field.samples[i][col] * (1 - fraction) + field.samples[i + 1][col] * fraction


def exposure(field, lookup, route, base, horizon):
    """Integrate increments of fixed-probe FED; never add absolute doses across probes."""
    path, costs, v, delay, _, name, dest, _ = route
    times = [0.0]
    dose = [0.0]
    covered = [0.0]
    finish = delay + costs[-1] / v if dest else horizon

    def add(left, right, k):
        sensor = field.owners.get(k)
        col = field.columns[sensor].get("FED") if sensor is not None else None
        left = max(left, field.times[0])
        right = min(right, field.times[-1])
        if col is None or right <= left:
            return
        if left > times[-1]:
            times.append(left)
            dose.append(dose[-1])
            covered.append(covered[-1])
        prev = cumulative(field, col, left)

        def record(t, val):
            dose.append(dose[-1] + max(0.0, val - prev))
            covered.append(covered[-1] + t - times[-1])
            times.append(t)

        for i in range(field.index(left) + 1, field.index(right) + 1):
            t = field.times[i]
            if t <= times[-1]:
                continue
            val = field.samples[i][col]
            record(t, val)
            prev = val
        if right > times[-1]:
            record(right, cumulative(field, col, right))

    nodes = [lookup.get(tuple(p)) for p in path]
    if nodes[0] is None and len(nodes) > 1:
        nodes[0] = nodes[1]
    add(0, base + delay, nodes[0])
    for i, (l, r) in enumerate(zip(costs, costs[1:])):
        a, b = base + delay + l / v, base + delay + r / v
        add(a, (a + b) / 2, nodes[i])
        add((a + b) / 2, b, nodes[i + 1])
    if not dest:
        add(base + delay + costs[-1] / v, base + horizon, nodes[-1])
    return times, dose, covered, base + finish


def sample(series, t):
    times, dose, covered, _ = series
    i = bisect_right(times, t) - 1
    if i < 0:
        return 0.0, 0.0
    if i + 1 == len(times):
        return dose[i], covered[i]
    x = (t - times[i]) / (times[i + 1] - times[i])
    return tuple(values[i] + x * (values[i + 1] - values[i]) for values in (dose, covered))


def analyze(scene, summary, hist, base, routes, duration):
    from . import meters_per_unit

    unit = meters_per_unit(scene)
    summary.rset = base + summary.duration if summary.reached == summary.total else None
    summary.fed = {}
    summary.breathing = getattr(hist,"breathing",{})
    summary.carries = getattr(hist,"carries",[])
    summary.stairs = []
    field = getattr(hist, "measurements", None)
    summary.completion = {}
    from .analysis_results import DEPARTURE_INTERVAL

    has_dose = field and any("FED" in c for c in field.columns)
    for route in routes:
        path, costs, v, delay, _, name, dest, count = route
        z = round(path[0].z * unit, 2)
        latest = summary.completion.get(z, 0.0)
        summary.completion[z] = (
            max(latest, base + delay + costs[-1] / v + (count - 1) * DEPARTURE_INTERVAL)
            if dest and latest is not None
            else None
        )
        if has_dose:
            summary.fed[name] = exposure(field, hist.lookup, route, base, duration)
        # Descending flights, including intermediate landings and stops.
        desc = [i for i, (a, b) in enumerate(zip(path, path[1:])) if (a.z - b.z) * unit > 0.025]
        if desc:
            start, end = desc[0], desc[-1] + 1
            if (path[start].z - path[end].z) * unit < 2.0:
                continue
            dt = (costs[end] - costs[start]) / v
            if dt > 0:
                summary.stairs.append(
                    sum((path[i + 1] - path[i]).length * unit for i in range(start, end)) / dt
                )


def person(box, hist, route, base, t, node):
    from . import _walk_summaries

    data = _walk_summaries[bpy.context.scene.as_pointer()]
    field = hist.measurements
    i = field.index(base + t)
    owner = field.owners.get(node)
    if owner is not None and i >= 0 and base + t <= field.times[-1]:
        cols = field.columns[owner]
        for gas in ("CO", "CO2", "O2", "HCl"):
            if gas in cols:
                box.label(text=f"{gas} · {field.samples[i][cols[gas]] * 1000:.3g} г/м³")
    series = data.fed.get(route[-3])
    if series:
        value, coverage = sample(series, base + t)
        box.label(
            text=f"FED · {value:.4g} за {coverage:.1f} с" if coverage else "FED · нет измерений"
        )
        if coverage + 0.01 < min(base + t, series[-1]):
            box.label(text="Неполное покрытие FED", icon="INFO")


def panel(box, scene):
    from . import _walk_summaries

    summary = _walk_summaries.get(scene.as_pointer())
    if not summary or not hasattr(summary, "rset"):
        return
    box.label(
        text=f"ASET ≈ {summary.block:.2f} с" if summary.block else "ASET · недостаточно данных"
    )
    box.label(
        text=f"RSET · {summary.rset:.2f} с"
        if summary.rset is not None
        else "RSET · эвакуация не завершена"
    )
    if summary.block and summary.rset is not None:
        box.label(text=f"Запас · {summary.block - summary.rset:+.2f} с")
    if summary.stairs:
        model = mean(summary.stairs)
        box.label(text=f"Лестницы · {model:.3f} м/с · {len(summary.stairs)} чел.")
        box.label(text="Сопоставление · NIST TN 1839")
        for stair, values in NIST.items():
            box.label(text=f"{stair} · {values['mean']:.3f} м/с")
            box.label(text=f"Разница {model - values['mean']:+.3f} м/с · n={values['count']}")
    if summary.fed:
        used = [x for x in summary.fed.values() if x[2][-1] > 0]
        if used:
            box.label(text=f"Макс. FED по замерам · {max(x[1][-1] for x in used):.3g}")
            box.label(
                text=f"Полное покрытие · {sum(x[2][-1] + 0.01 >= x[3] for x in used)}/{summary.total}"
            )
    box.operator("evacplan.engineering_csv", text="ASET, RSET и дозы CSV")


class Export(bpy.types.Operator, ExportHelper):
    bl_idname = "evacplan.engineering_csv"
    bl_label = "Результаты прогона"
    filename_ext = ".csv"

    def execute(self, context):
        from . import _walk_summaries, risk

        summary = _walk_summaries.get(context.scene.as_pointer())
        if not summary or not hasattr(summary, "rset"):
            return {"CANCELLED"}
        try:
            with open(self.filepath, "w", encoding="utf-8-sig", newline="") as stream:
                w = csv.writer(stream, delimiter=";")
                w.writerow(["Предварительная оценка", summary.evidence])
                w.writerow(["ASET с", "RSET с", "Запас с", "Дошли", "Всего"])
                w.writerow(
                    [
                        summary.block,
                        summary.rset,
                        summary.block - summary.rset
                        if summary.block and summary.rset is not None
                        else None,
                        summary.reached,
                        summary.total,
                    ]
                )
                w.writerow(["Уровень м", "Скопления с", "RSET с"])
                for z, jam in sorted(summary.jams.items()):
                    w.writerow([z, jam, summary.completion[z]])
                w.writerow(
                    ["Человек", "FED по измерениям", "Измерено с", "Интервал с", "Полная запись"]
                )
                for name, (_, d, c, end) in summary.fed.items():
                    w.writerow(
                        [
                            risk.safe(name),
                            d[-1] if c[-1] else None,
                            c[-1],
                            end,
                            int(c[-1] + 0.01 >= end),
                        ]
                    )
                if summary.breathing:
                    w.writerow(["Человек", "Шкала", "Доза до выхода или потери сознания",
                                "Порог", "Пригибание с", "Ползание с", "Без сознания с"])
                    for name,track in summary.breathing.items():
                        def first(mode):
                            return next((max(0.,t) for t,m in track.changes if m==mode),None)
                        w.writerow([risk.safe(name), "FED" if track.measured else "Учебные баллы",
                                    track.values[-1],track.limit,first(1),first(2),first(3)])
                if summary.carries:
                    w.writerow(["Пострадавший","Помощник","Начало подхода с","Подъём с",
                                "Переноска с","Завершение с","Результат","Ширина пары, м"])
                    for job in summary.carries:
                        w.writerow([risk.safe(job.person),risk.safe(job.helper),job.start,
                                    job.lift if job.lift<float("inf") else None,
                                    job.pickup if job.pickup<float("inf") else None,
                                    job.end if job.end<float("inf") else None,
                                    "В безопасной зоне" if job.delivered else "Не доставлен",job.width])
                if summary.stairs:
                    w.writerow(["NIST TN 1839", "n", "Наблюдения м/с", "Модель м/с", "Разница м/с"])
                    for name, stats in NIST.items():
                        w.writerow(
                            [
                                name,
                                stats["count"],
                                stats["mean"],
                                mean(summary.stairs),
                                mean(summary.stairs) - stats["mean"],
                            ]
                        )
        except OSError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}
