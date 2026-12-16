"""Lightweight queue surrogate shared by training and the design comparison."""

import random
from statistics import mean


def features(existing, extra):
    old = [min(row) for row in existing]
    new = [min(a, b) for a, b in zip(old, extra)]
    saves = [a - b for a, b in zip(old, new)]
    users = sum(s > 0 for s in saves)
    return [
        mean(saves),
        max(saves),
        max(old) - max(new),
        users / len(old),
        mean(extra),
        min(extra),
        max(extra),
        len(old) / (len(existing[0]) + 1),
        users,
        mean(max(0, b - a) for a, b in zip(old, extra)),
        mean(sorted(saves)[len(old) // 2 :]),
        len(existing[0]),
        mean(old),
    ]


def score(model, x):
    return model["bias"] + sum(
        w * (v - m) / s for w, v, m, s in zip(model["weights"], x, model["mean"], model["scale"])
    )


def trials(table, widths, n, seed, speeds=None, delays=None):
    """Common random numbers for baseline and candidate. Last column is the optional door."""
    rng = random.Random(seed)
    speeds = speeds or [1.25] * len(table)
    delays = delays or [1] * len(table)
    for _ in range(n):
        closed = rng.randrange(len(widths)) if rng.random() < 0.35 else -1
        demand = []
        for i, row in enumerate(table):
            speed = speeds[i] * rng.uniform(0.72, 1.22)
            start = delays[i] + rng.uniform(0, 5)
            demand.append((start, speed, row))
        yield closed, demand, rng.uniform(0.7, 1.3)


def queue_time(trial, widths, extra=None):
    closed, demand, interval = trial
    queues = [[] for _ in widths]
    if extra is not None:
        queues.append([])
    remaining = 0
    for i, (start, speed, row) in enumerate(demand):
        options = [(d, j) for j, d in enumerate(row) if j != closed and d < 1e5]
        if extra is not None and extra[i] < 1e5:
            options.append((extra[i], len(widths)))
        if not options:
            remaining += 1
            continue
        d, j = min(options)
        queues[j].append(start + d / speed)
    last = 0
    for queue, width in zip(queues, [*widths, 1.2]):
        end = 0
        for arrival in sorted(queue):
            end = max(end, arrival) + interval / max(0.5, width)
        last = max(last, end)
    return last, remaining


def compare(table, widths, candidates, n, seed=712, speeds=None, delays=None):
    sums = [[0.0, 0.0, 0.0] for _ in range(1 + len(candidates))]
    for trial in trials(table, widths, n, seed, speeds, delays):
        for acc, extra in zip(sums, [None, *candidates]):
            t, missing = queue_time(trial, widths, extra)
            acc[0] += t
            acc[1] += missing
            acc[2] += t if not missing else max(180, t)
    return [[round(x / n, 4) for x in row] for row in sums]
