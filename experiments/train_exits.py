"""Deterministic plan-level split. Run with Python and NumPy from the repository."""

import sys
import json
import random
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender_extension"))
from ranking import compare, features, score
from simulation import distances


def example(seed):
    r = random.Random(seed)
    w, h = r.randint(9, 24), r.randint(8, 18)
    partitions = {x: r.randrange(1, h - 1) for x in range(4, w - 2, 6)}
    cells = {
        (x, y) for x in range(w) for y in range(h) if x not in partitions or abs(y - partitions[x]) <= 1
    }
    graph = {
        p: [q for q in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)) if q in cells]
        for p in sorted(cells)
        for x, y in [p]
    }
    people = r.choices(list(graph), k=r.randint(4, 44))
    edge = [p for p in graph if p[0] in (0, w - 1) or p[1] in (0, h - 1)]
    doors = r.sample(edge, 11)

    def paths(d):
        field = distances(graph, [d])
        return [field[p] + 0.5 for p in people]

    m = r.randint(1, 3)
    table = list(zip(*(paths(d) for d in doors[:m])))
    extra = [paths(d) for d in doors[m:]]
    values = compare(table, [1.2] * m, extra, 16, seed + 2000)
    return [(features(table, col), values[0][2] - v[2]) for col, v in zip(extra, values[1:])]


plans = [example(i) for i in range(240)]
x, y = map(np.array, zip(*(pair for p in plans[:200] for pair in p)))
mu, sd = x.mean(axis=0), x.std(axis=0)
z = (x - mu) / sd
weights = np.linalg.solve(z.T @ z + np.eye(z.shape[1]), z.T @ (y - y.mean()))
model = dict(mean=mu.tolist(), scale=sd.tolist(), weights=weights.tolist(), bias=float(y.mean()))
loss, random_loss = [], []
for p in plans[200:]:
    best = max(v for _, v in p)
    loss.append(best - max(p, key=lambda pair: score(model, pair[0]))[1])
    random_loss.append(best - np.mean([v for _, v in p]))
model.update(
    train=len(y), held_out=40, regret=float(np.mean(loss)), random_regret=float(np.mean(random_loss))
)
equipment = json.loads((ROOT / "data/equipment-pilot/models.json").read_text())
model["equipment"] = {
    k: {f: v for f, v in equipment[k]["model"].items() if f in ("mean", "scale", "weights", "bias")}
    for k in ("extinguisher", "hose", "sprinkler")
}
(ROOT / "blender_extension/exit_model.json").write_text(json.dumps(model, indent=2) + "\n")
print(model["train"], model["regret"], model["random_regret"])
