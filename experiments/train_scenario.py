"""Fit the classroom acoustic and evacuation models from the attributed archives."""
import csv
import json
import re
from pathlib import Path
from zipfile import ZipFile

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/external"
FUELS = ["gasoline", "thinner", "kerosene", "lpg"]


def tree(x, y, depth=0):
    rate = float(y.mean())
    best_loss = len(y) * rate * (1-rate)
    split = None
    if depth < 8 and best_loss:
        for column in range(x.shape[1]):
            for cut in np.unique(np.quantile(x[:, column], np.linspace(0, 1, 13))):
                left = x[:, column] <= cut
                n = left.sum()
                if min(n, len(y)-n) < 16:
                    continue
                a, b = y[left].mean(), y[~left].mean()
                loss = n*a*(1-a) + (len(y)-n)*b*(1-b)
                if loss < best_loss:
                    best_loss, split = loss, (column, float(cut), left)
    if split is None:
        return rate
    column, cut, mask = split
    return [column, cut, tree(x[mask], y[mask], depth+1), tree(x[~mask], y[~mask], depth+1)]


def estimate(node, row):
    while isinstance(node, list):
        column, cut, left, right = node
        node = left if row[column] <= cut else right
    return node


def acoustic():
    with ZipFile(DATA / "acoustic" / "acoustic-v1.zip") as archive:
        name = next(n for n in archive.namelist() if n.endswith(".arff"))
        raw = archive.read(name).decode().split("@DATA")[1].strip()
    rows = [[float(size), FUELS.index(fuel), *map(float, rest)]
            for size, fuel, *rest in csv.reader(raw.splitlines())]
    matrix = np.array(rows)
    x, y = matrix[:, :-1], matrix[:, -1]
    test = np.isin(x[:, 2], [30, 80, 130, 180])
    model = tree(x[~test], y[~test])
    rng = np.random.default_rng(42)
    train_ids = np.flatnonzero(~test)
    ensemble = []
    for _ in range(15):
        sample = rng.choice(train_ids, len(train_ids), replace=True)
        ensemble.append(tree(x[sample], y[sample]))

    def evaluate(trees):
        scores = np.array([np.mean([estimate(t, row) for t in trees]) for row in x[test]])
        truth = y[test]
        predicted = scores >= .5
        return dict(accuracy=float(np.mean(predicted == truth)),
                    brier=float(np.mean((scores-truth)**2)),
                    false_positive=int(np.sum(predicted & (truth == 0))),
                    false_negative=int(np.sum(~predicted & (truth == 1))))

    metrics = dict(tree=evaluate([model]), ensemble=evaluate(ensemble))
    presets = [next(row.tolist() for row in x if row[0] == 1 and row[1] == 0
                    and row[2] == 30 and row[5] == freq) for freq in [20, 40, 60, 75]]
    return dict(tree=model, ensemble=ensemble, metrics=metrics, presets=presets,
                train_rows=len(train_ids), test_rows=int(test.sum()), accuracy=metrics["tree"]["accuracy"])


def behavior():
    groups = {}
    errors = []
    with ZipFile(DATA / "evacuation" / "EvacuationSimulationDataset.zip") as archive:
        for profile in ["FirstTimeVisitors", "RegularVisitors", "Staff"]:
            folder = f"dataset/Experiment_02/{profile}/"
            params = archive.read(folder+"Parameters.txt").decode()
            start = int(re.search(r"FireStartTime = (\d+)", params)[1])
            count = int(re.search(r"AgentCount = (\d+)", params)[1])
            train, test = [], []
            for name in sorted(archive.namelist()):
                if not name.startswith(folder) or not name.endswith(".csv"):
                    continue
                rows = csv.DictReader(archive.read(name).decode("utf-8-sig").splitlines(), delimiter=";")
                delay = next((int(r["time"])-start for r in rows if int(r["time"]) >= start and
                              int(r["evacuating"])+int(r["escaped"]) >= count*0.2), 20)
                seed = int(re.search(r"_seed(-?\d+)_", name)[1])
                (test if seed % 5 == 0 else train).append(min(20, delay))
            prediction = float(np.mean(train))
            groups[profile] = dict(delay=prediction, train=len(train), test=len(test))
            errors.extend(abs(value-prediction) for value in test)
    return dict(groups=groups, test_mae=float(np.mean(errors)))


if __name__ == "__main__":
    result = dict(acoustic=acoustic(), behavior=behavior())
    (ROOT / "blender_extension/scenario_models.json").write_text(json.dumps(result)+"\n")
    print(result["behavior"], result["acoustic"]["metrics"], result["acoustic"]["test_rows"])
