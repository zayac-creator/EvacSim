"""Reproducible queue experiments. Also runs without Blender on another PC."""

import json
import random
from statistics import mean
from pathlib import Path
from hashlib import sha256


def signature(config):
    return sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()[:20]


def evaluate(cfg, i):
    rng = random.Random(7411 + i)
    widths = cfg["widths"]
    fire = rng.randrange(len(widths))
    onset = rng.uniform(3, 60)
    reaction = rng.uniform(0.5, 2)
    interval = rng.uniform(0.7, 1.3)
    approach = [
        (d * reaction + rng.uniform(0, 5), v * rng.uniform(0.72, 1.22))
        for d, v in zip(cfg["delays"], cfg["speeds"])
    ]

    def test(extra=None, widen=-1):
        lanes = widths + ([1.2] if extra is not None else [])
        queues = [[] for _ in lanes]
        missing = 0
        last = 0.0
        for j, (start, speed) in enumerate(approach):
            direct = cfg["direct"][j]
            if direct is not None:
                if direct >= 1e5:
                    missing += 1
                else:
                    last = max(last, start + direct / speed)
                continue
            row = list(cfg["table"][j]) + ([extra[j]] if extra is not None else [])
            choices = [
                (start + d / speed, k)
                for k, d in enumerate(row)
                if d < 1e5 and (k != fire or start + d / speed < onset)
            ]
            if not choices:
                missing += 1
                continue
            t, k = min(choices)
            queues[k].append(t)
        waits = []
        for k, q in enumerate(queues):
            end = wait = 0.0
            for t in sorted(q):
                end = max(end, t) + interval / max(0.5, lanes[k] + (0.6 if k == widen else 0))
                if k == fire and end >= onset:
                    missing += 1
                    continue
                wait = max(
                    wait, end - t - interval / max(0.5, lanes[k] + (0.6 if k == widen else 0))
                )
                last = max(last, end)
            waits.append(round(wait, 4))
        return [round(last, 4), missing, waits]

    return dict(
        id=i,
        door=fire,
        at=round(onset, 3),
        reaction=round(reaction, 3),
        interval=round(interval, 3),
        base=test(),
        extra=[test(e) for e in cfg["extras"]],
        wide=[test(widen=j) for j in range(len(widths))],
    )


def train(cfg, rows):
    # Per-door ridge regressions of peak waiting time with a deterministic holdout.
    def features(row):
        t = row["at"] / 60
        return [1.0, t, t * t, row["reaction"], row["interval"]] + [
            float(row["door"] == i) for i in range(len(cfg["widths"]))
        ]

    x = [features(r) for r in rows]
    n = len(x[0])
    learn = [i for i in range(len(rows)) if i % 5]
    check = [i for i in range(len(rows)) if not i % 5]
    result = []
    for door in range(len(cfg["widths"])):
        y = [r["base"][2][door] for r in rows]
        m = [
            [sum(x[i][a] * x[i][b] for i in learn) + (0.01 if a == b else 0) for b in range(n)]
            + [sum(x[i][a] * y[i] for i in learn)]
            for a in range(n)
        ]
        for a in range(n):
            m[a] = [v / m[a][a] for v in m[a]]
            for b in range(n):
                if a != b:
                    m[b] = [v - m[b][a] * w for v, w in zip(m[b], m[a])]
        weights = [r[-1] for r in m]

        def predict(i):
            return max(0.0, sum(a * b for a, b in zip(weights, x[i])))

        result.append(
            dict(
                weights=weights,
                mae=mean(abs(predict(i) - y[i]) for i in check),
                peak=max(predict(i) for i in check),
            )
        )
    return result


def summarize(cfg, rows):
    if sorted(r["id"] for r in rows) != list(range(cfg["n"])):
        raise ValueError("Нужны все прогоны без повторов")
    rows.sort(key=lambda r: r["id"])

    def avg(series):
        return [mean(t[1] for t in series), mean(t[0] for t in series)]

    worst = max(rows, key=lambda r: (r["base"][1], r["base"][0]))
    return dict(
        model=train(cfg, rows),
        worst=worst,
        base=avg([r["base"] for r in rows]),
        extra=[avg([r["extra"][j] for r in rows]) for j in range(len(cfg["extras"]))],
        wide=[avg([r["wide"][j] for r in rows]) for j in range(len(cfg["widths"]))],
    )


def worker(folder, index, count):
    cfg = json.loads((folder / "input.json").read_text(encoding="utf8"))
    if not 1 <= index <= count <= cfg["n"]:
        raise ValueError("Expected 1 <= index <= count <= n")
    rows = [evaluate(cfg, i) for i in range(index - 1, cfg["n"], count)]
    (folder / f"part-{index}-{count}.json").write_text(
        json.dumps(dict(run=signature(cfg), rows=rows)), encoding="utf8"
    )


def merge(folder):
    cfg = json.loads((folder / "input.json").read_text(encoding="utf8"))
    rows = []
    for path in folder.glob("part-*.json"):
        part = json.loads(path.read_text(encoding="utf8"))
        if part["run"] != signature(cfg):
            raise ValueError("Different input files")
        rows.extend(part["rows"])
    result = summarize(cfg, rows)
    (folder / "model.json").write_text(json.dumps(result, indent=2), encoding="utf8")
    return result


if __name__ == "__main__":
    import sys

    root = Path(__file__).parent
    if sys.argv[1:] == ["merge"]:
        print(merge(root)["base"])
    else:
        worker(root, *map(int, sys.argv[1:]))
