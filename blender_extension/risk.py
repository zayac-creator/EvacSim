"""Office scenario worksheet. EMERCOM Order 1140, clauses 9, 14–21, 41–44.
All times are in seconds. Simulation times are demonstration inputs only."""

import csv
from math import isfinite
import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    FloatProperty,
    IntProperty,
    StringProperty,
    EnumProperty,
)
from bpy_extras.io_utils import ExportHelper

LIMIT = 1e-6


def probability(tr, start, block, jam):
    if not all(isfinite(x) and x >= 0 for x in (tr, start, block, jam)) or not block:
        raise ValueError("Проверьте времена")
    margin = 0.8 * block - tr
    if jam > 360 or margin <= 0:
        return 0.0
    if margin >= start:
        return 0.999
    return 0.999 * margin / start


def start_time(g):
    if g.mode == "MANUAL":
        return g.start
    result = 180.0
    if g.mode == "ALARM":
        if min(g.threshold, g.inertia, g.notice) < 0:
            raise ValueError("Введите задержки по приложению 4")
        result = min(result, g.threshold + g.inertia + g.notice + 30.0)
    if g.origin:
        if g.area <= 0:
            raise ValueError("Укажите площадь помещения очага")
        result = min(result, 5.0 + 0.01 * g.area)
    return result


def calculate(case, group):
    if not 0 < case.hours <= 24 or case.frequency <= 0 or case.block <= 0:
        raise ValueError("Укажите частоту, присутствие и блокирование")
    start = start_time(group)
    if group.jam < 0 or start <= 0 or (not group.failed and group.travel <= 0):
        raise ValueError("Заполните времена группы")
    pe = 0.0 if group.failed else probability(group.travel, start, case.block, group.jam)
    ka = 0.9 * case.water
    kd, kn, ks = 0.8 * case.detection, 0.8 * case.notification, 0.8 * case.smoke
    kp = 1 - (1 - kd * kn) * (1 - kd * ks)
    risk = case.frequency * (1 - ka) * (case.hours / 24) * (1 - pe) * (1 - kp)
    return pe, kp, risk


class Group(bpy.types.PropertyGroup):
    mode: EnumProperty(
        name="Начало",
        items=[
            ("MANUAL", "Вручную", ""),
            ("ALARM", "Ф4 · сигнализация и СОУЭ", "П4.2"),
            ("TABLE", "Ф4 · таблица П4.1", "Без сигнализации или СОУЭ"),
        ],
    )
    threshold: FloatProperty(name="Достижение порога, с", min=-1, default=-1)
    inertia: FloatProperty(name="Инерция, с", min=-1, default=-1)
    notice: FloatProperty(name="Задержка СОУЭ, с", min=-1, default=-1)
    origin: BoolProperty(name="В помещении очага")
    area: FloatProperty(name="Площадь помещения, м²", min=0)
    name: StringProperty(name="Группа", default="М1")
    travel: FloatProperty(name="Движение, с", min=0, precision=2)
    start: FloatProperty(
        name="Начало, с", min=-1, default=-1, description="От возникновения пожара, приложение 4"
    )
    jam: FloatProperty(
        name="Скопления, с",
        min=-1,
        default=-1,
        description="Время при плотности свыше 0,5 м²/м². Введите 0 при отсутствии скоплений",
    )
    failed: BoolProperty(name="Есть не дошедшие · Pэ = 0")
    snapshot: StringProperty()


class Case(bpy.types.PropertyGroup):
    automatic: BoolProperty(
        name="Обновлять из эвакуации",
        description="При запуске обновляет только эту таблицу по этажам. Отключите для ручного ввода",
    )
    evidence: StringProperty()
    name: StringProperty(name="Сценарий", default="Пожар")
    frequency: FloatProperty(
        name="Частота, 1/год",
        min=0,
        precision=6,
        description="Приложение 3. При отсутствии статистики или неоднозначном типе здания по п. 15 допустимо 0,04",
    )
    hours: FloatProperty(name="Присутствие, ч/сут", min=0, max=24)
    block: FloatProperty(
        name="Блокирование, с",
        min=0,
        description="С начала пожара по расчёту ОФП. Не длительность FDS",
    )
    water: BoolProperty(name="АУП · 0,9")
    detection: BoolProperty(name="Сигнализация · 0,8")
    notification: BoolProperty(name="СОУЭ · 0,8")
    smoke: BoolProperty(name="Противодымная защита · 0,8")
    source: StringProperty(
        name="Основание", description="Источник исходных данных и обоснование коэффициентов"
    )
    groups: CollectionProperty(type=Group)
    index: IntProperty(min=0)


def on_walk(scene, summary, history, routes):
    from .risk_times import congestion
    from . import meters_per_unit

    cfg = scene.evacplan_simulation
    summary.jams = congestion(routes, meters_per_unit(scene), cfg.risk_area)
    summary.block, reason = getattr(history, "blocking", (None, "Нет привязанных данных FDS"))
    field = getattr(history, "measurements", None)
    if field:
        gases = sorted(
            {k for i in set(field.owners.values()) for k in field.columns[i]}
            - {"TEMPERATURE", "VISIBILITY", "FED"}
        )
        reason += f" | Узлы FDS · {len(field.owners)}/{field.node_count}"
        if gases:
            reason += " | " + ", ".join(gases)
    summary.evidence = f"{reason} | 70 °C · {cfg.risk_visibility:g} м | {cfg.risk_area:.3f} м²/чел."
    for case in scene.ep_cases:
        if case.automatic:
            try:
                snapshot(scene, case, routes)
            except ValueError as exc:
                case.block = 0.0
                case.evidence = str(exc)


def snapshot(scene, case, routes=None):
    from . import _walkthroughs, _walk_summaries, meters_per_unit

    key = scene.as_pointer()
    preview = _walkthroughs.get(key)
    if routes is None and preview:
        routes = preview[1]
    if not routes or sum(r[-1] for r in routes) != _walk_summaries[key].total:
        raise ValueError("Сначала запустите эвакуацию со всеми людьми")
    levels = {}
    for path, costs, speed, delay, height, name, goal, count in routes:
        z = round(path[0].z * meters_per_unit(scene), 2)
        stats = levels.setdefault(z, [0, 0, 0.0])
        stats[0] += count
        if goal:
            stats[1] += count
            stats[2] = max(stats[2], costs[-1] / speed)
    summary = _walk_summaries[key]
    case.block = summary.block or 0.0
    case.evidence = summary.evidence
    for i, (z, (total, reached, travel)) in enumerate(sorted(levels.items())):
        g = case.groups[i] if i < len(case.groups) else case.groups.add()
        if g.snapshot and g.name != f"Отметка {z:g} м":
            g.mode = "MANUAL"
            g.start = -1.0
        g.name = f"Отметка {z:g} м"
        g.travel = travel
        g.jam = summary.jams[z]
        g.failed = reached < total
        g.snapshot = f"EvacSim · дошли {reached}/{total} · {travel:.2f} с"
    while len(case.groups) > len(levels):
        case.groups.remove(len(case.groups) - 1)
    case.index = min(case.index, len(case.groups) - 1)


def rows(scene):
    if not scene.ep_cases:
        raise ValueError("Добавьте сценарий")
    for c in scene.ep_cases:
        if not c.groups:
            raise ValueError(f"{c.name} · добавьте группы")
        for g in c.groups:
            try:
                yield c, g, *calculate(c, g)
            except ValueError as exc:
                raise ValueError(f"{c.name} / {g.name} · {exc}") from exc


class Edit(bpy.types.Operator):
    bl_idname = "evacplan.risk_edit"
    bl_label = "Изменить таблицу риска"
    bl_options = {"UNDO"}
    action: StringProperty()

    def execute(self, context):
        from . import _walkthroughs

        s = context.scene
        items = s.ep_cases
        a = self.action
        if a in {"ADD", "RUN"}:
            c = items.add()
            c.name = f"Сценарий {len(items)}"
            if a == "RUN":
                try:
                    snapshot(s, c)
                except ValueError as exc:
                    items.remove(len(items) - 1)
                    self.report({"WARNING"}, str(exc))
                    return {"CANCELLED"}
                for other in items:
                    other.automatic = False
                c.automatic = True
            else:
                c.groups.add()
            s.ep_index = len(items) - 1
        elif items:
            i = min(s.ep_index, len(items) - 1)
            c = items[i]
            if a == "LINK":
                if not all(g.snapshot for g in c.groups):
                    return {"CANCELLED"}
                for other in items:
                    other.automatic = False
                c.automatic = True
                if s.as_pointer() in _walkthroughs:
                    try:
                        snapshot(s, c)
                    except ValueError as exc:
                        c.block = 0.0
                        c.evidence = str(exc)
            elif a == "UNLINK":
                c.automatic = False
            if a == "DELETE":
                items.remove(i)
                s.ep_index = max(0, i - 1)
            elif a == "GROUP":
                c.groups.add()
                c.index = len(c.groups) - 1
            elif a == "REMOVE" and len(c.groups) > 1:
                c.groups.remove(min(c.index, len(c.groups) - 1))
                c.index = max(0, c.index - 1)
        return {"FINISHED"}


def safe(text):
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


class Export(bpy.types.Operator, ExportHelper):
    bl_idname = "evacplan.risk_export"
    bl_label = "Сохранить расчёт риска"
    filename_ext = ".csv"

    def execute(self, context):
        try:
            data = list(rows(context.scene))
            worst = max(r[-1] for r in data)
            with open(self.filepath, "w", encoding="utf-8-sig", newline="") as stream:
                w = csv.writer(stream, delimiter=";")
                w.writerow(
                    [
                        "Предварительный расчёт по формулам 2–7 приказа МЧС №1140. Полнота исходных данных и сценариев не проверена"
                    ]
                )
                w.writerow(
                    "№;Сценарий;Группа;Qп;Часов;Pпр;Kап;Kобн;KСОУЭ;KПДЗ;Kпз;tбл с;tр с;tнэ с;tск с;Не дошли;Pэ;R год^-1;Максимум сценария;Основание;Снимок;Начало;Порог с;Инерция с;Задержка СОУЭ с;Площадь очага м²;Параметры прогона;RSET группы с;Запас ASET–RSET с".split(
                        ";"
                    )
                )
                peaks = {}
                for c, g, pe, kp, r in data:
                    peaks[c.as_pointer()] = max(peaks.get(c.as_pointer(), 0), r)
                for c, g, pe, kp, r in data:
                    w.writerow(
                        [
                            next(i for i, v in enumerate(context.scene.ep_cases, 1) if v == c),
                            safe(c.name),
                            safe(g.name),
                            c.frequency,
                            c.hours,
                            c.hours / 24,
                            0.9 * c.water,
                            0.8 * c.detection,
                            0.8 * c.notification,
                            0.8 * c.smoke,
                            kp,
                            c.block,
                            g.travel,
                            start_time(g),
                            g.jam,
                            int(g.failed),
                            pe,
                            r,
                            peaks[c.as_pointer()],
                            safe(c.source) or "Не указано",
                            safe(g.snapshot),
                            g.mode,
                            *(
                                [g.threshold, g.inertia, g.notice]
                                if g.mode == "ALARM"
                                else [""] * 3
                            ),
                            g.area if g.mode != "MANUAL" and g.origin else "",
                            safe(c.evidence),
                            None if g.failed else start_time(g) + g.travel,
                            None if g.failed else c.block - start_time(g) - g.travel,
                        ]
                    )
                w.writerow(
                    ["Максимум", worst, "Порог ст. 79 123-ФЗ", LIMIT, "Отношение", worst / LIMIT]
                )
        except (OSError, ValueError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


def button(row, action, label):
    row.operator("evacplan.risk_edit", text=label).action = action


def panel(box, s):
    from . import _walk_summaries

    box.label(text="МЧС № 1140 · формулы 2–7")
    box.label(text="Предварительно · без заключения", icon="INFO")
    box.prop(s.evacplan_simulation, "risk_visibility")
    box.prop(s.evacplan_simulation, "risk_area")
    box.label(text="Изменения применятся при запуске")
    summary = _walk_summaries.get(s.as_pointer())
    if summary and hasattr(summary, "jams"):
        sub = box.box()
        sub.label(text="Прогон · по доступным датчикам")
        sub.label(
            text=f"Блокирование · {summary.block:.2f} с"
            if summary.block
            else summary.evidence.split(" |")[0]
        )
        for z, seconds in sorted(summary.jams.items()):
            sub.label(text=f"Скопления · {z:g} м · {seconds:.2f} с")
    row = box.row(align=True)
    button(row, "ADD", "+ Сценарий")
    button(row, "RUN", "+ Из эвакуации")
    if not s.ep_cases:
        box.label(text="Запустите эвакуацию или введите данные")
        return
    try:
        data = list(rows(s))
        c, g, _, _, r = max(data, key=lambda x: x[-1])
        sub = box.box()
        sub.label(text=f"Все сценарии · максимум {r:.4e} в год")
        sub.label(text=f"{c.name} · {g.name}")
        sub.label(
            text=f"{r / LIMIT:.5g} × 10⁻⁶ · "
            + ("выше порога" if r > LIMIT else "в пределах порога")
        )
        sub.operator("evacplan.risk_export", text="Расчёт и данные CSV", icon="EXPORT")
    except ValueError as exc:
        box.label(text="Общий расчёт не завершён", icon="ERROR")
        box.label(text=str(exc))
    box.template_list("UI_UL_list", "risk_cases", s, "ep_cases", s, "ep_index", rows=2)
    c = s.ep_cases[min(s.ep_index, len(s.ep_cases) - 1)]
    box.prop(c, "name")
    if c.automatic:
        button(box, "UNLINK", "Автообновление включено · отключить")
    elif all(g.snapshot for g in c.groups):
        button(box, "LINK", "Обновлять этот сценарий из прогона")
    if c.evidence:
        for line in c.evidence.split(" | "):
            box.label(text=line)
        if not c.block:
            box.label(text="Нет tбл · расчёт не завершён", icon="INFO")
    try:
        peak = max(calculate(c, g)[2] for g in c.groups)
        box.label(text=f"Выбранный сценарий · {peak:.4e} в год")
    except ValueError:
        pass
    for prop in ("frequency", "hours", "block", "source"):
        if prop == "block" and c.automatic:
            if c.block:
                box.label(text=f"Блокирование · {c.block:.2f} с")
        else:
            box.prop(c, prop)
    box.label(text="Учитывать только при обосновании")
    for prop in ("water", "detection", "notification", "smoke"):
        box.prop(c, prop)
    box.template_list("UI_UL_list", "risk_groups", c, "groups", c, "index", rows=3)
    row = box.row(align=True)
    if not c.automatic:
        button(row, "GROUP", "+ Группа")
    if len(c.groups) > 1 and not c.automatic:
        button(row, "REMOVE", "Удалить группу")
    g = c.groups[min(c.index, len(c.groups) - 1)]
    if g.snapshot:
        box.label(text=g.snapshot)
        box.label(text="Снимок по этажу · учебная группа")
    if not c.automatic:
        box.prop(g, "name")
        box.prop(g, "failed")
        if not g.failed:
            box.prop(g, "travel")
    box.prop(g, "mode")
    if g.mode == "MANUAL":
        box.prop(g, "start")
    else:
        if g.mode == "ALARM":
            for name in ("threshold", "inertia", "notice"):
                box.prop(g, name)
        box.prop(g, "origin")
        if g.origin:
            box.prop(g, "area")
        try:
            box.label(text=f"Начало · {start_time(g):.2f} с")
        except ValueError:
            pass
    if c.automatic:
        box.label(text=f"Скопления · {g.jam:.2f} с")
    else:
        box.prop(g, "jam")
    if g.jam < 0 or (g.mode == "MANUAL" and g.start < 0):
        box.label(text="−1 означает, что время не задано")
    try:
        pe, kp, r = calculate(c, g)
        if not g.failed:
            need = start_time(g) + g.travel
            box.label(text=f"RSET группы по tнэ · {need:.2f} с")
            box.label(text=f"Запас группы · {c.block - need:+.2f} с")
        box.label(text=f"Pэ {pe:.6f}  ·  Kпз {kp:.4f}")
        box.label(text=f"Риск группы {r:.4e} в год")
    except ValueError as exc:
        box.label(text=str(exc))
    button(box, "DELETE", "Удалить выбранный сценарий")
