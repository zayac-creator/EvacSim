"""Build the three comparison charts from the published equipment metrics."""
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data/equipment-cv/metrics.json"
NAMES = {"extinguisher": "Огнетушитель", "hose": "Пожарный кран", "sprinkler": "Спринклер"}
METHODS = {"ridge": "Ridge Regression", "knn": "k-NN", "catboost": "CatBoost"}
SPLITS = [("validation", "CV × 5", "#3855BB"), ("test_by_method", "Тест", "#008575")]
INK = "#132B43"


def draw(kind, metrics):
    exits = kind == "exits"
    fig = plt.figure(figsize=(12, 5.4), facecolor="white")

    def label(x, y, text, size=12, color=INK, weight="normal"):
        fig.text(x, y, text, fontsize=size, color=color, weight=weight, va="center")

    label(.035, .93, "EVACSIM    /    ВЫБОР МЕСТА ДЛЯ ДВЕРИ" if exits else "EVACSIM    /    РАЗМЕЩЕНИЕ ОБОРУДОВАНИЯ", 11, "#3855BB", "bold")
    label(.035, .82, "Дополнительный выход" if exits else NAMES[kind], 24, weight="bold")
    for i, (_, title, color) in enumerate(SPLITS):
        x = .645 + .185*i
        fig.add_artist(Rectangle((x, .811), .014, .027, color=color))
        label(x+.023, .825, title, 13)
    label(.035, .707, "Модель", 13, weight="bold")
    for j, (metric, title) in enumerate([
        ("top1_loss", "Отставание от лучшего, с" if exits else "Потеря покрытия, п. п."),
        ("mae", "Ошибка прогноза (MAE), с" if exits else "Ошибка прогноза (MAE), п. п."),
    ]):
        left = .225 + j*.39
        label(left, .707, title, 13, weight="bold")
        ax = fig.add_axes([left, .19, .35, .47])
        step = (.1, .3)[j] if exits else {"extinguisher": 1, "hose": 2, "sprinkler": .25}[kind]
        ax.set(xlim=(0, 7*step), ylim=(-.5, 2.5), xticks=[i*step for i in range(6)], yticks=[])
        ax.spines[:].set_visible(False)
        ax.tick_params(length=0, colors="#50657B", labelsize=11)
        ax.set_axisbelow(True)
        ax.grid(axis="x", color="#DFE6EF")
        for row, (key, method) in enumerate(METHODS.items()):
            if not j:
                label(.035, .19 + (2.5-row)*.47/3, method, 13)
            for i, (split, _, color) in enumerate(SPLITS):
                value = metrics[split][key][metric]*(1 if exits else 100)
                y = 2-row + (.16 if i == 0 else -.16)
                ax.barh(y, value, height=.235, color=color)
                if value == 0:
                    ax.scatter(0, y, s=25, color=color, clip_on=False)
                text = f"{value:.3f}".replace(".", ",")
                ax.text(value+.1*step, y, text, color=color, va="center", weight="bold", fontsize=11)
    label(.035, .058, "Меньше — лучше     •     480 планов для кросс-валидации     /     120 для теста", 12, "#42586D")
    fig.savefig(HERE / f"{kind}.png", dpi=160)
    plt.close(fig)


if __name__ == "__main__":
    data = json.loads(DATA.read_text(encoding="utf8"))
    for kind in NAMES:
        draw(kind, data[kind])
    draw("exits", json.loads((HERE.parent / "data/exit-cv/metrics.json").read_text()))
