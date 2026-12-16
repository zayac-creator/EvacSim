"""Educational time estimates, separated from steering and its thresholds."""

from collections import defaultdict, Counter
from math import floor
from .analysis_results import DEPARTURE_INTERVAL
from .fds_motion import LIMITS


def loss_time(walk, starts, goals, closed, field, visibility):
    """Sweep interpolated threshold events. Only test connectivity on closures."""
    if field is None or not field.owners:
        return None, "Нет привязанных данных FDS"
    if not starts or not goals or None in starts:
        return None, "Проверьте начальные точки и выходы"
    if field.times[0] > 1e-6:
        return None, "Нет данных FDS с начала пожара"
    occupied = defaultdict(set)
    for k, i in field.owners.items():
        occupied[i].add(k)
    blocked = set(closed)

    def isolated():
        seen = set(goals) - blocked
        todo = list(seen)
        while todo:
            k = todo.pop()
            for b in walk[k]:
                if b not in seen and b not in blocked:
                    seen.add(b)
                    todo.append(b)
        return starts - seen

    if isolated():
        return None, "Нет пути уже без воздействия FDS"
    events = defaultdict(list)
    for i in occupied:
        for kind, limit, sign in (
            ("TEMPERATURE", 70.0, 1),
            ("VISIBILITY", visibility, -1),
            *LIMITS,
        ):
            col = field.columns[i].get(kind)
            if col is None:
                continue
            previous, last = None, 0.0
            for t, row in zip(field.times, field.samples):
                value = sign * (row[col] - limit)
                if previous is None:
                    if value >= 0:
                        events[t].append((i, kind, 1, col))
                elif (value >= 0) != (previous >= 0):
                    when = last + (t - last) * (-previous) / (value - previous)
                    events[when].append((i, kind, 1 if value >= 0 else -1, col))
                previous, last = value, t
    active = Counter()
    for t, changes in sorted(events.items()):
        closing = []
        for i, kind, delta, col in changes:
            active[i] += delta
            if active[i] == 0:
                blocked.difference_update(occupied[i] - closed)
            elif active[i] == 1 and delta == 1:
                blocked.update(occupied[i])
                closing.append((kind, col))
        if closing and isolated():
            if t <= 0:
                return None, "Путь закрыт с начала FDS"
            detail = ", ".join(
                {"TEMPERATURE": "T", "VISIBILITY": "V"}.get(kind, kind) + f" · канал {col + 1}"
                for kind, col in closing[:3]
            )
            return t, detail
    return None, f"Блокирование не выявлено за {field.times[-1]:g} с"


def pieces(a, b):
    # Split a straight step exactly at every vertical and horizontal grid plane.
    cut = {0.0, 1.0}
    for x, y in zip(a, b):
        for plane in range(floor(min(x, y)) + 1, floor(max(x, y)) + 1):
            cut.add((plane - x) / (y - x))
    cut = sorted(cut)
    for lo, hi in zip(cut, cut[1:]):
        if hi > lo:
            yield lo, hi, tuple(floor(x + (y - x) * (lo + hi) * 0.5) for x, y in zip(a, b))


def congestion(routes, unit, area):
    """Union of crowded intervals experienced by each starting-level group."""
    events = defaultdict(list)
    result = {}
    end = max(
        (r[3] + (r[-1] - 1) * DEPARTURE_INTERVAL + r[1][-1] / r[2] for r in routes), default=0.0
    )
    for path, costs, v, delay, _, _, goal, count in routes:
        level = round(path[0].z * unit, 2)
        result[level] = 0.0
        points = [tuple(x * unit for x in p) for p in path]
        for j in range(count):
            start = delay + j * DEPARTURE_INTERVAL
            spans = []

            def append(a, b, from_t, to_t):
                if to_t <= from_t:
                    return
                if a == b:
                    parts = [(0.0, 1.0, tuple(map(floor, a)))]
                else:
                    parts = pieces(a, b)
                for lo, hi, cell in parts:
                    left = from_t + lo * (to_t - from_t)
                    right = from_t + hi * (to_t - from_t)
                    if spans and spans[-1][0] == cell:
                        spans[-1] = (cell, spans[-1][1], right)
                    else:
                        spans.append((cell, left, right))

            append(points[0], points[0], 0.0, start)
            for i, (a, b) in enumerate(zip(points, points[1:])):
                append(a, b, start + costs[i] / v, start + costs[i + 1] / v)
            if not goal:
                append(points[-1], points[-1], start + costs[-1] / v, end)
            for cell, left, right in spans:
                events[cell].extend(((left, 1, level), (right, -1, level)))
    intervals = defaultdict(list)
    for changes in events.values():
        members = Counter()
        last = 0.0
        size = 0
        for t, delta, z in sorted(changes):
            if t > last and size * round(area, 6) > 0.5:
                for group in members:
                    intervals[group].append((last, t))
            members[z] += delta
            if not members[z]:
                del members[z]
            size += delta
            last = t
    for z, segments in intervals.items():
        until = 0.0
        for a, b in sorted(segments):
            result[z] += max(0.0, b - max(a, until))
            until = max(until, b)
    return result
