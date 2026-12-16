"""Portable predictors for placement, requiring only Python's standard library."""

from heapq import nsmallest
from struct import pack, unpack


def score(entry, x, *, coverage=True):
    m = entry["model"]
    if entry["method"] == "catboost":
        fmt = f"{len(x)}f"
        a = unpack(fmt, pack(fmt, *x))
        total = 0.0
        for splits, leaves in m["trees"]:
            index = 0
            for bit, (feature, threshold) in enumerate(splits):
                if a[feature] > threshold:
                    index |= 1 << bit
            total += leaves[index]
        result = m["scale"] * total + m["bias"]
    else:
        z = [(v - mu) / sd for v, mu, sd in zip(x, m["mean"], m["scale"])]
        if entry["method"] == "ridge":
            result = m["bias"] + sum(v * w for v, w in zip(z, m["weights"]))
        elif entry["method"] == "knn":
            neighbors = nsmallest(
                5,
                enumerate(m["neighbors"]),
                key=lambda pair: sum((a - b) ** 2 for a, b in zip(z, pair[1])),
            )
            result = sum(m["scores"][i] for i, _ in neighbors) / 5
        else:
            raise ValueError(entry["method"])
    return min(1.0, max(0.0, result)) if coverage else result
