"""Run with openpyxl and the NIST TN 1839 archive. Writes only aggregates.
https://www.nist.gov/document/nist-tn-1839-spreadsheetszip
Kuligowski, E. D., et al. Movement on Stairs During Building Evacuation.
NIST Technical Note 1839, Gaithersburg, MD (2014).
"""

import io, json, sys, zipfile, statistics
from pathlib import Path
import openpyxl


def speeds(archive, name, low, high):
    book = openpyxl.load_workbook(io.BytesIO(archive.read(name)), read_only=True, data_only=True)
    distances = {}
    for row in book.active.values:
        if row[0] == "F":
            distances[row[1]] = row[2]
        if row[0] == "C":
            assert row[20] == row[27] == "Enter Time"
        if row[0] != "E":
            continue
        if not isinstance(row[9], (float, int)) or row[9] <= high:
            continue
        if not all(isinstance(row[i], (int, float)) for i in (20, 21, 27, 28)):
            continue
        elapsed = 60 * (row[20] - row[27]) + row[21] - row[28]
        if elapsed > 0:
            yield (distances[high] - distances[low]) / elapsed


if __name__ == "__main__":
    with zipfile.ZipFile(sys.argv[1]) as archive:
        result = {}
        for name, low, high in [("Building1A.xlsx", 2, 3), ("Building3E.xlsx", 4, 6)]:
            data = list(speeds(archive, name, low, high))
            result[f"{name[:-5]} · {high} → {low}"] = dict(
                count=len(data),
                mean=statistics.mean(data),
                median=statistics.median(data),
                sd=statistics.stdev(data),
            )
        print(result)
        (Path(__file__).resolve().parents[1] / "blender_extension" / "nist_stairs.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
