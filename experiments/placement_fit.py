import json
from pathlib import Path
import tempfile
import numpy as np
from scipy.spatial.distance import cdist
from catboost import CatBoostRegressor


def fit(X, Y, ids, hold, coverage=True):
    def output(v):
        return np.clip(v, 0, 1) if coverage else v

    x = X[ids].reshape(-1, X.shape[-1])
    y = Y[ids].ravel()
    q = X[hold].reshape(-1, X.shape[-1])
    mu = x.mean(0)
    sd = x.std(0)
    sd[sd == 0] = 1
    z = (x - mu) / sd
    a = (q - mu) / sd
    w = np.linalg.solve(z.T @ z + np.eye(z.shape[1]), z.T @ (y - y.mean()))
    ridge = output(a @ w + y.mean())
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
    scores = dict(ridge=ridge, knn=np.array(knn), catboost=output(cb.predict(q)))
    metrics = {}
    for name, pred in scores.items():
        p = pred.reshape(-1, Y.shape[1])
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
