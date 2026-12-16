"""Run from the repository root with requirements.txt installed."""

import json
from pathlib import Path
import tempfile
import numpy as np
from scipy.spatial.distance import cdist
from catboost import CatBoostRegressor
from equipment import example, evaluate_plan, RADII

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data/equipment-cv"
OUT.mkdir(exist_ok=True)
methods = ["ridge", "knn", "catboost"]


def save(path, obj):
    path.write_text(json.dumps(obj, allow_nan=False) + "\n", encoding="utf8")


def fit(ids, hold):
    x = X[ids].reshape(-1, 4)
    y = Y[ids].ravel()
    q = X[hold].reshape(-1, 4)
    mu = x.mean(0)
    sd = x.std(0)
    sd[sd == 0] = 1
    z = (x - mu) / sd
    a = (q - mu) / sd
    w = np.linalg.solve(z.T @ z + np.eye(4), z.T @ (y - y.mean()))
    ridge = np.clip(a @ w + y.mean(), 0, 1)
    knn = []
    for chunk in np.array_split(a, 16):
        dist = cdist(chunk, z, "sqeuclidean")
        nearest = np.argsort(dist, kind="stable")[:, :5]
        knn.extend(y[nearest].mean(1))
    cb = CatBoostRegressor(
        iterations=200,
        depth=4,
        learning_rate=0.05,
        random_seed=0,
        thread_count=2,
        verbose=False,
        allow_writing_files=False,
    )
    cb.fit(x, y)
    scores = dict(ridge=ridge, knn=np.array(knn), catboost=np.clip(cb.predict(q), 0, 1))
    metrics = {}
    for name, pred in scores.items():
        p = pred.reshape(-1, 16)
        true = Y[hold]
        loss = true.max(1) - true[np.arange(len(hold)), p.argmax(1)]
        metrics[name] = dict(
            top1_loss=float(loss.mean()), mae=float(abs(p - true).mean())
        )
    common = dict(mean=mu.tolist(), scale=sd.tolist())
    models = dict(
        ridge=dict(**common, weights=w.tolist(), bias=float(y.mean())),
        knn=dict(**common, neighbors=z.tolist(), scores=y.tolist()),
    )
    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp) / "trees.json"
        cb.save_model(str(file), format="json")
        raw = json.loads(file.read_text())
        models["catboost"] = dict(
            scale=raw["scale_and_bias"][0],
            bias=raw["scale_and_bias"][1][0],
            trees=[
                [
                    [[s["float_feature_index"], s["border"]] for s in tree["splits"]],
                    tree["leaf_values"],
                ]
                for tree in raw["oblivious_trees"]
            ],
        )
    return metrics, models, scores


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
    foldscores = [fit(np.setdiff1d(np.arange(480), v), v)[0] for v in folds]
    avg = {
        m: {
            k: round(float(np.mean([f[m][k] for f in foldscores])), 10)
            for k in ("top1_loss", "mae")
        }
        for m in methods
    }
    best = min(methods, key=lambda m: (avg[m]["top1_loss"], avg[m]["mae"]))
    test, models, scores = fit(np.arange(480), np.arange(480, 600))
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
