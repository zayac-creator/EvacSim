"""Run from the repository root with requirements.txt installed."""

import json
from pathlib import Path
import numpy as np
from placement_fit import fit
from equipment import example, evaluate_plan, RADII

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data/equipment-cv"
OUT.mkdir(exist_ok=True)
methods = ["ridge", "knn", "catboost"]


def save(path, obj):
    path.write_text(json.dumps(obj, allow_nan=False) + "\n", encoding="utf8")


def geometry(plan):
    return tuple(map(tuple, plan["cells"]))


plans = []
seen = set()
seed = 0
while len(plans) < 600:
    plan = example(seed)
    seed += 1
    if geometry(plan) not in seen:
        seen.add(geometry(plan))
        plans.append(plan)
assert len(set(map(geometry, plans))) == 600
folds = np.array_split(np.random.default_rng(42).permutation(480), 5)
save(OUT / "plans.json", plans)
save(
    OUT / "split.json",
    dict(validation=[v.tolist() for v in folds], test=list(range(480, 600))),
)
report = {}
chosen = {}
targets = {}
for kind in RADII:
    X, Y = map(np.array, zip(*(evaluate_plan(plan, kind) for plan in plans)))
    targets[kind] = Y.tolist()
    foldscores = [fit(X, Y, np.setdiff1d(np.arange(480), v), v)[0] for v in folds]
    avg = {
        m: {
            k: round(float(np.mean([f[m][k] for f in foldscores])), 10)
            for k in ("top1_loss", "mae")
        }
        for m in methods
    }
    best = min(methods, key=lambda m: (avg[m]["top1_loss"], avg[m]["mae"]))
    test, models, scores = fit(X, Y, np.arange(480), np.arange(480, 600))
    report[kind] = dict(
        validation=avg, folds=foldscores, selected=best, test_by_method=test
    )
    chosen[kind] = dict(method=best, model=models[best])
    print(kind, best, avg, test, flush=True)
    from equipment_runtime import score

    actual = np.array(
        [score(chosen[kind], row.tolist()) for row in X[480:].reshape(-1, 4)]
    )
    np.testing.assert_allclose(actual, scores[best], atol=1e-8)
save(OUT / "targets.json", targets)
save(OUT / "metrics.json", report)
save(ROOT / "blender_extension/equipment.json", chosen)
