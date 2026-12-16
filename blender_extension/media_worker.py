"""Standalone local renderer. Receives only JSON and an output path."""

import os
from pathlib import Path
import math
import sys
import json
from bisect import bisect_right
from functools import lru_cache

sys.path.insert(0, str(Path(os.environ.get("LOCALAPPDATA", ".")) / "EvacPlan" / "packages"))
fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
regular, bold = str(fonts / "segoeui.ttf"), str(fonts / "segoeuib.ttf")


def project(data, x, y, w, h):
    pts = data["floor"] or [p[1:] for _, _, track in data["tracks"] for p in track]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    k = min(w / (max(xs) - min(xs) + 2), h / (max(ys) - min(ys) + 2))
    return lambda a, b: (x + w / 2 + (a - cx) * k, y + h / 2 + (b - cy) * k), k


def pdf(data, out):
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.lib.colors import HexColor

    for name, file in (("r", regular), ("b", bold)):
        pdfmetrics.registerFont(TTFont(name, file))
    c = Canvas(str(out), pagesize=(595, 842))
    c.setTitle("EvacSim · " + data["name"])
    ink, dim, green, soft, orange = "#112e42", "#486278", "#087569", "#eef4f6", "#be491d"

    def rect(x, y, w, h, color, r=0):
        c.setFillColor(HexColor(color))
        c.roundRect(x, 842 - y - h, w, h, r, fill=1, stroke=0)

    def label(x, y, msg, size=10, color=ink, font="r", limit=500):
        msg = str(msg)
        while msg and pdfmetrics.stringWidth(msg, font, size) > limit:
            msg = msg[:-2] + "…" if len(msg) > 2 else ""
        c.setFillColor(HexColor(color))
        c.setFont(font, size)
        c.drawString(x, 842 - y, msg)

    def frame(page, heading):
        rect(0, 0, 595, 7, green)
        label(38, 42, "EVACSIM   /   ПРОЕКТНАЯ ЛАБОРАТОРИЯ", 10, green, "b")
        label(477, 42, f"ОТЧЁТ   {page:02d}", 10, dim, "b")
        label(38, 86, heading, 26, ink, "b")
        label(39, 111, data["name"] or "Сцена Blender", 12, dim)
        rect(38, 788, 519, 1, "#cad7df")
        label(
            38,
            809,
            "Учебная модель. Для проектирования требуется отдельная инженерная проверка.",
            9,
            dim,
        )

    times = data["arrivals"]
    total = data["total"]
    stop = max(times, default=0)
    stats = data.get("stats", {})
    jobs = data.get("rescues", [])
    saved = {j["person"]: j["end"] for j in jobs if j["delivered"]}
    falls = [max(0, s["down"]) for s in stats.values() if s["down"] is not None]
    blue = "#3764ad"
    rule = "#dbe5e8"

    def num(value, digits=1):
        return "-" if value is None else f"{value:.{digits}f}".replace(".", ",")

    def charts(page):
        frame(page, "Динамика эвакуации")
        horizon = max(10, math.ceil(max([stop, *falls, data["duration"]]) / 10) * 10)
        series = [("Дошли до цели", times, green)]
        if stats:
            series += [
                ("Потеряли сознание", falls, orange),
                ("Вынесены", list(saved.values()), blue),
            ]
        for i, (name, values, color) in enumerate(series):
            x = (38, 224, 432)[i]
            rect(x, 140, 11, 4, color, 2)
            label(x + 17, 146, f"{name}   {len(values)}", 10, color, "b")
        label(38, 174, "Человек, накопительно", 9, dim)
        for count in sorted({round(total * i / 4) for i in range(5)}):
            y = 328 - 137 * count / max(1, total)
            rect(69, y, 465, 0.6, rule)
            label(38, y + 3, count, 9, dim)
        for i in range(6):
            label(64 + 93 * i, 346, f"{horizon * i // 5} с", 9, dim)
        for _, values, color in series:
            if not values:
                continue
            c.setStrokeColor(HexColor(color))
            c.setLineWidth(2.2)
            pen = c.beginPath()
            y = 514
            pen.moveTo(69, y)
            for i, t in enumerate(sorted(values), 1):
                x = 69 + 465 * t / horizon
                pen.lineTo(x, y)
                y = 514 + 137 * i / max(1, total)
                pen.lineTo(x, y)
            pen.lineTo(534, y)
            c.drawPath(pen)
        label(
            38,
            370,
            "Вынесенные входят в число дошедших. Время указано от запуска эвакуации."
            if stats
            else "Время указано от запуска эвакуации.",
            9,
            dim,
        )

        def ranking(top, heading, values, unit, color, empty):
            label(38, top, heading, 14, ink, "b")
            rows = sorted(((v, k) for k, v in values.items() if v > 0), reverse=True)[:5]
            if not rows:
                label(38, top + 36, empty, 10, dim)
                return
            for i, (v, k) in enumerate(rows):
                y = top + 30 + 24 * i
                label(38, y, k, 9, ink, "r", 162)
                rect(211, y - 8, 273, 9, soft, 3)
                rect(211, y - 8, max(0.6, 273 * v / rows[0][0]), 9, color, 2)
                label(494, y, num(v, 3 if unit == "FED" else 1) + " " + unit, 9, color, "b", 67)

        ranking(
            412,
            "Самое долгое ожидание в очередях",
            data["waits"],
            "с",
            blue,
            "Ожидание в очередях не зарегистрировано.",
        )
        measured = any(v["measured"] for v in stats.values())
        ranking(
            590,
            "Наибольшая накопленная доза" if measured else "Наибольшая учебная доза дыма",
            {n: v["dose"] for n, v in stats.items()},
            "FED" if measured else "балл.",
            orange,
            "Нет зарегистрированных доз." if stats else "Расчёт доз отключён.",
        )
        label(38, 751, "Для каждого показателя приведено до пяти наибольших значений.", 9, dim)
        if stats:
            label(
                38,
                766,
                "FED рассчитана по доступным данным FDS. Возможны пропуски измерений."
                if measured
                else "Учебные баллы зависят от сценария. Порог потери сознания в модели равен 100 баллам.",
                9,
                dim,
            )

    if data.get("charts_only"):
        charts(1)
        c.save()
        return

    frame(1, "Как проходила эвакуация")
    for i, (name, value) in enumerate(
        (
            ("Дошли до цели", f"{len(times)} из {total}"),
            ("Не дошли", total - len(times)),
            ("Последнее прибытие", num(stop) + " с" if times else "-"),
        )
    ):
        x = 38 + i * 176
        rect(x, 137, 166, 81, soft, 8)
        label(x + 12, 160, name, 10, dim)
        label(x + 12, 197, value, 21, orange if i == 1 and total > len(times) else green, "b")
    label(38, 258, "Прибытие к цели, человек", 14, ink, "b")
    horizon = max(1, math.ceil(stop / 10) * 10)
    for count in sorted({round(total * i / 4) for i in range(5)}):
        y = 404 - count * 116 / max(total, 1)
        rect(66, y, 480, 0.6, "#dbe5e8")
        label(39, y + 3, count, 8, dim)
    for i in range(96):
        v = bisect_right(times, (i + 1) * horizon / 96)
        if v:
            rect(66 + 5 * i, 404 - 116 * v / max(total, 1), 4.8, 116 * v / max(total, 1), green)
    for i in range(5):
        label(61 + 119 * i, 422, f"{horizon * i / 4:g} с", 9, dim)
    label(38, 464, "Проходы через двери", 14, ink, "b")
    label(347, 464, "Всего", 10, dim)
    label(423, 464, "Последний проход", 10, dim)
    for i, (name, series) in enumerate(list(data["times"].items())[:6]):
        y = 478 + i * 29
        if not i % 2:
            rect(38, y, 519, 28, soft, 3)
        label(45, y + 18, name, 10, ink, "r", 185)
        if series:
            maximum = max(map(len, data["times"].values()))
            rect(239, y + 11, 92 * len(series) / maximum, 7, green, 2)
        label(350, y + 18, len(series), 10, ink, "b")
        label(425, y + 18, num(max(series)) + " с" if series else "-")
    if not data["times"]:
        label(38, 501, "Нет дверей с включённой меткой проёма.", 10, dim)
    if len(data["times"]) > 6:
        label(38, 668, "Продолжение списка дверей приведено в конце отчёта.", 9, dim)
    label(38, 698, "Задержки движения", 14, ink, "b")
    waits = data["waits"]
    label(
        38,
        723,
        f"В очередях ждали {len(waits)} чел. Суммарное ожидание составило {num(sum(waits.values()))} чел·с.",
    )
    if waits:
        who = max(waits, key=waits.get)
        label(38, 744, f"Дольше всех ждал {who}  ·  {num(waits[who])} с.")
    if jobs:
        label(
            38,
            765,
            f"Дошли самостоятельно   {len(times) - len(saved)}       Вынесли в безопасную зону   {len(saved)}",
            10,
            green,
            "b",
        )
    c.showPage()
    charts(2)
    c.showPage()
    frame(3, "Маршруты и время эвакуации")
    plan = data["design"]

    def floor_map():
        level = data["levels"][0]
        rect(38, 132, 519, 306, ink, 9)
        xy, k = project(data, 50, 146, 495, 278)
        for x, y, z, *_ in data["floor"]:
            if abs(z - level) > 0.25:
                continue
            a, b = xy(x, y)
            rect(a - k * 0.24, 570 - b - k * 0.24, 0.48 * k, 0.48 * k, "#335267")
        for x0, x1, y0, y1, lo, hi in data["walls"]:
            if lo <= level + 0.8 <= hi:
                a, b = xy(x0, y1)
                rect(a, 570 - b, max(1.3, k * (x1 - x0)), max(1.3, k * (y1 - y0)), "#a3b6c4")
        for name, _, track in data["tracks"]:
            coords = [xy(x, y) for t, x, y, z in track if abs(z - level) < 0.25]
            c.setStrokeColor(HexColor("#69b6c8"))
            c.setLineWidth(0.9)
            for (x, y), (xx, yy) in zip(coords, coords[1:]):
                if math.hypot(x - xx, y - yy) < k * 2:
                    c.line(x, 272 + y, xx, 272 + yy)
        for name, (x, y, z) in data["doors"]:
            if abs(z - level) < 1.6:
                a, b = xy(x, y)
                rect(a - 4, 570 - b - 4, 8, 8, "#62e3be", 1)
        if plan and plan["choices"]:
            for i, row in enumerate(plan["choices"][:3]):
                x, y, z = [v * plan["unit"] for v in row["xyz"]]
                a, b = xy(x, y)
                rect(a - 9, 570 - b - 9, 18, 18, "#ffc971", 9)
                label(a - 3, 574 - b, i + 1, 10, ink, "b")
        label(39, 456, "Зелёные метки — двери, голубые линии — пути людей на нижнем этаже.", 9, dim)

    floor_map()
    label(38, 495, "Время эвакуации по этажам", 15, ink, "b")
    label(
        38, 518, "Группы по высоте старта. Время прибытия отсчитывается от начала сценария.", 9, dim
    )
    for x, title in zip((44, 205, 381), ("Высота пола, м", "Скопление, с", "Все дошли, с")):
        label(x, 548, title, 10, dim, "b")
    floors = data.get("floors", [])
    for i, (z, jam, finish) in enumerate(floors[:5]):
        y = 556 + 24 * i
        if not i % 2:
            rect(38, y, 519, 24, soft, 3)
        for x, val in zip(
            (44, 205, 381),
            (num(z, 2), num(jam), num(finish) if finish is not None else "Не все дошли"),
        ):
            label(x, y + 16, val, 10)
    if len(floors) > 5:
        label(38, 688, "Остальные этажи приведены в конце отчёта.", 9, dim)
    label(38, 713, "Блокирование путей (ASET)", 10, dim)
    label(
        260,
        713,
        num(data["block"], 2) + " с"
        if data.get("block") is not None
        else data.get("evidence", "Нет данных"),
        10,
        ink,
        "b",
        295,
    )
    label(38, 735, "Завершение эвакуации (RSET)", 10, dim)
    label(
        260,
        735,
        num(data["rset"], 2) + " с" if data.get("rset") is not None else "Не все дошли",
        10,
        ink,
        "b",
    )
    label(38, 757, "Старт эвакуации от начала сценария", 10, dim)
    label(260, 757, num(data.get("offset", 0)) + " с", 10, ink, "b")
    page = 3
    if plan and plan["choices"]:
        c.showPage()
        page += 1
        frame(page, "Дополнительные выходы")
        floor_map()
        label(38, 491, f"Сравнение по {plan['n']} прогонам на вариант", 15, ink, "b")
        label(
            38,
            513,
            f"До дверей изнутри здания идут {plan['total']} из {plan['population']} чел. Каждый вариант добавляет одну дверь.",
            10,
            dim,
        )
        label(38, 538, "Вариант", 10, dim)
        label(212, 538, "Координаты, м", 10, dim)
        label(356, 538, "Среднее", 10, dim)
        label(451, 538, "Без пути, чел.", 10, dim)
        for i, row in enumerate([None, *plan["choices"][:3]]):
            y = 548 + i * 32
            if i % 2 == 0:
                rect(38, y, 519, 31, soft, 4)
            t, missing, _ = row["summary"] if row else plan["base"]
            name = f"Выход № {i}" if i else "Текущий план"
            if row and not row["landing"]:
                name += " + площадка"
            label(46, y + 20, name, 10, green if i == 1 else ink, "b")
            if row:
                x, y0, z = [v * plan["unit"] for v in row["xyz"]]
                label(212, y + 20, f"{x:.1f}   /   {y0:.1f}")
            label(356, y + 20, f"{t:.1f} с")
            label(451, y + 20, f"{missing:.2f}")
        label(
            38,
            703,
            "Модель обучена на синтетических планах. Сравнение учитывает очереди и блокировки.",
            10,
            dim,
        )
        label(
            38,
            724,
            "Время считается для дошедших. Среднее число оставшихся показано отдельно.",
            10,
            dim,
        )
        label(
            38,
            745,
            "До места сбора может потребоваться дополнительное время. Проверьте фасад и подходы.",
            10,
            dim,
        )

    def table(title, subtitle, columns, rows, inline=None):
        nonlocal page
        for start in range(0, len(rows), 23):
            top = 156
            if inline is not None and not start:
                top = inline
                label(38, top - 40, title, 15, ink, "b")
            else:
                c.showPage()
                page += 1
                frame(page, title)
            label(38, top - 17, subtitle, 9, dim)
            rect(38, top, 519, 26, ink, 3)
            for x, head in columns:
                label(x, top + 17, head, 9, "#ffffff", "b")
            for i, row in enumerate(rows[start : start + 23]):
                y = top + 27 + i * 25
                if not i % 2:
                    rect(38, y, 519, 25, soft, 2)
                for j, ((x, _), value) in enumerate(zip(columns, row)):
                    end = columns[j + 1][0] if j + 1 < len(columns) else 557
                    color = (
                        orange
                        if value in ("Не дошёл", "Не доставлен")
                        else green
                        if value in ("Вынесен", "Доставлен")
                        else ink
                    )
                    label(x, y + 16, value, 9, color, "b" if color != ink else "r", end - x - 6)

    people = []
    for name, dest, path in data["tracks"]:
        st = stats.get(name, {})
        outcome = "Вынесен" if name in saved else "Дошёл" if dest else "Не дошёл"
        people.append(
            (
                name,
                outcome,
                num(path[-1][0] if dest else None),
                num(data["waits"].get(name, 0)),
                num(st.get("dose"), 3 if st.get("measured") else 1),
                num(max(0, st["down"]) if st.get("down") is not None else None),
            )
        )
    dose_label = "FED" if any(v["measured"] for v in stats.values()) else "Баллы"
    table(
        "Участники эвакуации",
        "Время от запуска в секундах. Прочерк означает отсутствие события или данных.",
        [
            (45, "Участник"),
            (208, "Результат"),
            (291, "Прибытие"),
            (355, "Очередь"),
            (414, dose_label),
            (471, "Потеря созн."),
        ],
        people,
    )
    table(
        "Помощь пострадавшим",
        "Начало переноски и прибытие в безопасную зону указаны в секундах от запуска.",
        [
            (45, "Пострадавший"),
            (165, "Помощник"),
            (282, "Ширина, м"),
            (347, "Начало"),
            (403, "Прибытие"),
            (472, "Результат"),
        ],
        [
            (
                j["person"],
                j["helper"],
                num(j["width"], 2),
                num(j["pickup"]),
                num(j["end"] if j["delivered"] else None),
                "Доставлен" if j["delivered"] else "Не доставлен",
            )
            for j in jobs
        ],
        inline=263 + 25 * len(people) if len(people) + len(jobs) <= 19 else None,
    )
    table(
        "Проходы через двери",
        "Продолжение первой страницы.",
        [(45, "Проём"), (325, "Проходов"), (410, "Последний проход, с")],
        [(n, len(ts), num(max(ts, default=None))) for n, ts in list(data["times"].items())[6:]],
    )
    table(
        "Остальные этажи",
        "Группы по высоте старта.",
        [(45, "Высота, м"), (205, "Скопление, с"), (381, "Все дошли, с")],
        [
            (num(z, 2), num(jam), num(t) if t is not None else "Не все дошли")
            for z, jam, t in floors[5:]
        ],
    )
    c.save()


def video(data, out):
    import numpy as np
    import cv2
    from PIL import Image, ImageDraw, ImageFont

    @lru_cache(maxsize=32)
    def font(n):
        return ImageFont.truetype(bold, n)

    fps = 15
    writer = cv2.VideoWriter(str(out), cv2.VideoWriter_fourcc(*"mp4v"), fps, (1280, 720))
    if not writer.isOpened():
        raise ValueError("Нет кодека MP4")
    base = Image.new("RGB", (1280, 720), "#0d2133")
    draw = ImageDraw.Draw(base)
    draw.text((42, 26), "EVACSIM    /    ЭВАКУАЦИЯ", font=font(18), fill="#62e3be")
    draw.text((42, 57), data["name"][:43], font=font(28), fill="white")
    levels = data["levels"]
    cols = min(3, len(levels))
    rows = math.ceil(len(levels) / cols)
    w, h = 1200 / cols, 482 / rows
    transforms = []
    cells = []
    for i, z in enumerate(levels):
        x, y = 40 + w * (i % cols), 125 + h * (i // cols)
        draw.rounded_rectangle((x, y, x + w - 10, y + h - 10), radius=12, fill="#183347")
        draw.text((x + 15, y + 10), f"Этаж {i + 1}     {z:g} м", font=font(17), fill="#b8d7e9")
        xy, k = project(data, x + 10, y + 42, w - 30, h - 62)

        def pos(a, b, xy=xy, y=y, h=h):
            x0, y0 = xy(a, b)
            return round(x0), round(2 * y + h + 22 - y0)

        transforms.append(pos)
        r = max(1, round(k * 0.23))
        for a, b, c, sm, f, end in data["floor"]:
            if abs(c - z) < 0.25:
                px, py = pos(a, b)
                draw.rectangle((px - r, py - r, px + r, py + r), fill="#345468")
                cells.append((px, py, r, sm, f, end))
        for x0, x1, y0, y1, lo, hi in data["walls"]:
            if lo <= z + 0.8 <= hi:
                draw.rectangle((*pos(x0, y1), *pos(x1, y0)), fill="#b1c6d6")
        for _, (a, b, c) in data["doors"]:
            if abs(c - z) < 1.6:
                px, py = pos(a, b)
                draw.rectangle((px - 6, py - 6, px + 6, py + 6), fill="#57e5ac")
    draw.text(
        (40, 658),
        "Люди  •  голубой      Выходы  •  зелёный      Огонь  •  оранжевый      Дым  •  серый",
        font=font(17),
        fill="#c4d6e5",
    )
    draw.text((1020, 658), "Учебная симуляция", font=font(17), fill="#c4d6e5")
    static = cv2.cvtColor(np.asarray(base), cv2.COLOR_RGB2BGR)
    seconds = data["duration"]
    count = max(1, math.ceil(seconds * fps / data["rate"]))
    tracks = [(dest, track, [p[0] for p in track]) for name, dest, track in data["tracks"]]
    try:
        for frame in range(count + 1):
            t = frame * seconds / count
            img = static.copy()
            for px, py, r, sm, f, end in cells:
                if sm <= t:
                    color = (42, 94, 255) if f <= t < end else (143, 128, 116)
                    cv2.rectangle(img, (px - r, py - r), (px + r, py + r), color, -1)
            for dest, track, times in tracks:
                if dest and t >= times[-1]:
                    continue
                j = max(0, bisect_right(times, t) - 1)
                a, b = track[j], track[min(j + 1, len(track) - 1)]
                frac = min(1, max(0, (t - a[0]) / max(0.00001, b[0] - a[0])))
                x, y, z = [u + (v - u) * frac for u, v in zip(a[1:], b[1:])]
                ix = min(range(len(levels)), key=lambda i: abs(levels[i] - z))
                p = transforms[ix](x, y)
                cv2.circle(img, p, 7, (32, 37, 8), -1, cv2.LINE_AA)
                cv2.circle(img, p, 5, (248, 216, 51), -1, cv2.LINE_AA)
            n = bisect_right(data["arrivals"], t)
            cv2.putText(
                img,
                f"{t:05.1f} s     {n} / {data['total']}     x{data['rate']}",
                (845, 77),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.85,
                (225, 240, 240),
                2,
                cv2.LINE_AA,
            )
            cv2.rectangle(img, (40, 620), (1230, 630), (73, 57, 38), -1)
            cv2.rectangle(
                img, (40, 620), (40 + round(frame / count * 1190), 630), (184, 221, 68), -1
            )
            writer.write(img)
    finally:
        writer.release()


if __name__ == "__main__":
    data = json.loads(Path("data.json").read_text(encoding="utf-8"))
    path = Path(sys.argv[1])
    target = Path("result" + path.suffix)
    (pdf if path.suffix.lower() == ".pdf" else video)(data, target)
    import shutil

    shutil.move(str(target), str(path))
