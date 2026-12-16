"""Rank equipment locations on synthetic, metre-scale teaching plans."""
# SPDX-License-Identifier: GPL-3.0-or-later
import argparse
import json
import random
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender_extension"))
from simulation import distances


# Illustrative travel/coverage radii in grid cells.
RADII = {"extinguisher": 5, "hose": 8, "sprinkler": 3}


def example(seed):
    rng = random.Random(seed)
    width, height = rng.randint(9, 17), rng.randint(8, 15)
    wall, door = rng.randint(3, width - 4), rng.randrange(height)
    cells = [(x, y) for x in range(width) for y in range(height) if x != wall or y == door]
    return dict(id=f"synthetic-{seed}", cells=cells, workplaces=rng.sample(cells, 10),
                candidates=rng.sample(cells, 16))


def floor_graph(cells):
    graph = {}
    for x, y in cells:
        adjacent = ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1))
        graph[x, y] = [cell for cell in adjacent if cell in cells]
    return graph


def evaluate_plan(plan, kind, labels=True):
    cells = set(map(tuple, plan["cells"]))
    workplaces = list(map(tuple, plan["workplaces"]))
    candidates = list(map(tuple, plan["candidates"]))
    if not workplaces or not candidates or not cells.issuperset(workplaces + candidates):
        raise ValueError("Workplaces and candidates must be nonempty and lie on the floor.")
    graph = floor_graph(cells)
    radius = RADII[kind]
    features, targets = [], []
    for x, y in candidates:
        direct = np.array([abs(x-a) + abs(y-b) for a, b in workplaces])
        features.append([direct.min()/radius, direct.mean()/radius, np.mean(direct <= radius),
                         len(graph[x, y])/4])
        if labels:
            walks = distances(graph, [(x, y)])
            targets.append(sum(walks.get(p, float("inf")) <= radius for p in workplaces)/len(workplaces))
    return np.array(features), np.array(targets)


def fit(plans, kind):
    pairs = [evaluate_plan(plan, kind) for plan in plans]
    x, y = (np.concatenate(items) for items in zip(*pairs))
    mean, scale = x.mean(axis=0), x.std(axis=0)
    scale[scale == 0] = 1
    z = (x - mean)/scale
    weights = np.linalg.solve(z.T @ z + np.eye(z.shape[1]), z.T @ (y-y.mean()))
    return dict(mean=mean.tolist(), scale=scale.tolist(), weights=weights.tolist(), bias=float(y.mean()),
                neighbors=z.tolist(), scores=y.tolist())


def predict(model, x, method, booster=None):
    if method == "catboost":
        return np.clip(booster.predict(x, thread_count=1), 0, 1)
    z = (x - model["mean"])/model["scale"]
    if method == "ridge":
        return np.clip(z @ model["weights"] + model["bias"], 0, 1)
    squared = ((z[:, None, :] - np.array(model["neighbors"]))**2).sum(axis=2)
    nearest = np.argsort(squared, axis=1, kind="stable")[:, :5]
    return np.array(model["scores"])[nearest].mean(axis=1)


def metrics(plans, kind, model, method, booster):
    errors, regrets = [], []
    for plan in plans:
        x, y = evaluate_plan(plan, kind)
        scores = predict(model, x, method, booster)
        errors.extend(abs(scores-y))
        regrets.append(y.max() - y[scores.argmax()])
    return dict(mae=round(float(np.mean(errors)), 5), top1_loss=round(float(np.mean(regrets)), 5))


def draw_worst_hose(out, plans, model, method, booster):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import ListedColormap

    cases = []
    for plan in plans:
        x, y = evaluate_plan(plan, "hose")
        selected = predict(model, x, method, booster).argmax()
        best = y.argmax()
        loss = round(100 * (y[best] - y[selected]))
        cases.append((loss, plan, selected, best))
    loss, plan, selected, best = max(cases, key=lambda case: case[0])
    cells = set(map(tuple, plan["cells"]))
    graph = floor_graph(cells)
    width, height = np.max(plan["cells"], axis=0) + 1
    fig, axes = plt.subplots(1, 2, figsize=(10, 5), layout="constrained")
    scenarios = []
    for ax, index, label in zip(axes, (selected, best), (f"Выбор {method}", "Лучший кандидат")):
        tap = plan["candidates"][index]
        walks = distances(graph, [tap])
        covered = {p for p, d in walks.items() if d <= RADII["hose"]}
        scenarios.append(dict(Tap=tap, Covered=sorted(covered)))
        grid = np.zeros((height, width))
        for x, y in cells:
            grid[y, x] = 2 if (x, y) in covered else 1
        ax.imshow(grid, origin="lower", interpolation="nearest", vmin=0, vmax=2,
                  cmap=ListedColormap(["#344054", "#f0f3f5", "#a9dfd4"]))
        ax.scatter(*zip(*plan["workplaces"]), color="#25334d", s=32, label="Рабочее место")
        ax.scatter(*tap, color="#cb421f", edgecolors="white", marker="D", s=110, label="Пожарный кран")
        count = sum(p in covered for p in map(tuple, plan["workplaces"]))
        ax.set_title(f"{label} · {count} из {len(plan['workplaces'])}\nКран {tuple(tap)}")
        ax.set_xlabel("X, м")
        ax.set_ylabel("Y, м")
    fig.suptitle(f"{plan['id']}  |  Потеря покрытия {loss} п. п.\nЗелёным показана досягаемость по проходам")
    fig.legend(*axes[0].get_legend_handles_labels(), loc="outside lower center", ncols=2)
    fig.savefig(out / "worst-hose.png", dpi=150)
    plt.close(fig)
    scene = dict(Id=plan["id"], Method=method, Cells=plan["cells"],
                 Workplaces=plan["workplaces"], Scenarios=scenarios)
    (out / "worst-hose.json").write_text(json.dumps(scene) + "\n", encoding="utf-8")
    print(f"Worst test hose: {plan['id']} ({method}), {plan['candidates'][selected]} vs "
          f"{plan['candidates'][best]}, loss {loss} pp", file=sys.stderr)


def train(out):
    from catboost import CatBoostRegressor

    plans = [example(seed) for seed in range(60)]
    out.mkdir(parents=True, exist_ok=True)
    report, models = {}, {}
    for kind in RADII:
        model = fit(plans[:40], kind)
        booster = CatBoostRegressor(iterations=200, depth=4, learning_rate=0.05, random_seed=0,
                                    thread_count=1, verbose=False, allow_writing_files=False)
        pairs = [evaluate_plan(plan, kind) for plan in plans[:40]]
        booster.fit(*(np.concatenate(parts) for parts in zip(*pairs)))
        methods = ("ridge", "knn", "catboost")
        validation = {m: metrics(plans[40:50], kind, model, m, booster) for m in methods}
        winner = min(validation, key=lambda m: (validation[m]["top1_loss"], validation[m]["mae"]))
        models[kind] = dict(method=winner, model=model)
        if winner == "catboost":
            booster.save_model(str(out / f"{kind}.cbm"))
        test = {m: metrics(plans[50:], kind, model, m, booster) for m in methods}
        report[kind] = dict(validation=validation, selected=winner, test=test[winner], test_by_method=test)
        if kind == "hose":
            draw_worst_hose(out, plans[50:], model, winner, booster)
    targets = {plan["id"]: {kind: evaluate_plan(plan, kind)[1].tolist() for kind in RADII}
               for plan in plans}
    for name, value in (("plans", plans), ("targets", targets), ("models", models),
                        ("metrics", report), ("example", plans[-1])):
        (out / f"{name}.json").write_text(json.dumps(value, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("train")
    rank = commands.add_parser("rank")
    rank.add_argument("plan", type=Path, help="JSON file containing one plan")
    rank.add_argument("kind", choices=RADII)
    args = parser.parse_args()
    out = ROOT / "data" / "equipment-pilot"
    if args.command == "train":
        train(out)
    else:
        plan = json.loads(args.plan.read_text(encoding="utf-8-sig"))
        saved = json.loads((out / "models.json").read_text())[args.kind]
        x, _ = evaluate_plan(plan, args.kind, labels=False)
        booster = None
        if saved["method"] == "catboost":
            from catboost import CatBoostRegressor
            booster = CatBoostRegressor().load_model(str(out / f"{args.kind}.cbm"))
        scores = predict(saved["model"], x, saved["method"], booster)
        print(json.dumps([{"cell": plan["candidates"][i], "score": round(float(scores[i]), 4)}
                          for i in np.argsort(-scores, kind="stable")]))
