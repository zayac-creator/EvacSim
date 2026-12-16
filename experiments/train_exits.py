"""Train three exit rankers. Run with the root requirements installed."""

import sys
import json
import random
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender_extension"))
from ranking import compare, features
from placement_fit import fit
from equipment_runtime import score
from simulation import distances


def example(seed):
    r = random.Random(seed)
    w, h = r.randint(9, 24), r.randint(8, 18)
    partitions = {x: r.randrange(1, h - 1) for x in range(4, w - 2, 6)}
    cells = {
        (x, y)
        for x in range(w)
        for y in range(h)
        if x not in partitions or abs(y - partitions[x]) <= 1
    }
    graph = {
        p: [q for q in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)) if q in cells]
        for p in sorted(cells)
        for x, y in [p]
    }
    people = r.choices(list(graph), k=r.randint(4, 44))
    edge = [p for p in graph if p[0] in (0, w - 1) or p[1] in (0, h - 1)]
    m = r.randint(1, 3)
    doors = r.sample(edge, m + 10)

    def paths(d):
        field = distances(graph, [d])
        return [field[p] + 0.5 for p in people]

    table = list(zip(*(paths(d) for d in doors[:m])))
    extra = [paths(d) for d in doors[m:]]
    values = compare(table, [1.2] * m, extra, 16, seed + 2000)
    return dict(
        seed=seed,
        width=w,
        height=h,
        partitions=partitions,
        people=people,
        existing=doors[:m],
        candidates=doors[m:],
        scores=[v[2] for v in values[1:]],
        baseline=values[0][2],
    ), [features(table, col) for col in extra]


def save(p, data):
    p.write_text(json.dumps(data, allow_nan=False) + "\n", encoding="utf8")


def main():
    out = ROOT / "data/exit-cv"
    out.mkdir(exist_ok=True)
    plans = []
    seen = set()
    rows = []
    seed = 10000
    while len(plans) < 600:
        plan, x = example(seed)
        seed += 1
        geom = (plan["width"], plan["height"], tuple(plan["partitions"].items()))
        if geom in seen:
            continue
        seen.add(geom)
        plans.append(plan)
        rows.append(x)
    save(out / "plans.json", plans)
    X = np.array(rows)
    times = np.array([p["scores"] for p in plans])
    Y = times.mean(axis=1, keepdims=True) - times
    folds = np.array_split(np.random.default_rng(42).permutation(480), 5)
    save(
        out / "split.json",
        dict(validation=[v.tolist() for v in folds], test=list(range(480, 600))),
    )
    results = [fit(X, Y, np.setdiff1d(np.arange(480), v), v, False)[0] for v in folds]
    avg = {
        m: {k: float(np.mean([f[m][k] for f in results])) for k in ("top1_loss", "mae")}
        for m in results[0]
    }
    best = min(avg, key=lambda m: (avg[m]["top1_loss"], avg[m]["mae"]))
    test, models, pred = fit(X, Y, np.arange(480), np.arange(480, 600), False)
    metrics = dict(
        validation=avg,
        test_by_method=test,
        selected=best,
        folds=results,
        random_test=float(Y[480:].max(1).mean()),
    )
    print(avg, best, test, metrics["random_test"], flush=True)
    save(out / "metrics.json", metrics)
    folder = ROOT / "models/exits"
    folder.mkdir(exist_ok=True)
    for name, model in models.items():
        entry = dict(method=name, model=model)
        actual = [
            score(entry, row.tolist(), coverage=False)
            for row in X[480:].reshape(-1, X.shape[-1])
        ]
        np.testing.assert_allclose(actual, pred[name], atol=1e-8)
        save(folder / (name + ".json"), entry)
    bundle = dict(selected=best, models={k: dict(method=k, model=v) for k,v in models.items()})
    save(ROOT / "blender_extension/exit_model.json", bundle)
    save(ROOT / "models/exit_model.json", bundle)


if __name__ == "__main__":
    main()
