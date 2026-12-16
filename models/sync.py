"""Refresh the model catalog from the files used by EvacSim."""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCES = {
    "equipment.json": "data/equipment-pilot/models.json",
    "exit_model.json": "blender_extension/exit_model.json",
    "scenario_models.json": "blender_extension/scenario_models.json",
    "queues.json": "Versions/EvacPlan-Audit/Batch/model.json",
}

if __name__ == "__main__":
    for name, source in SOURCES.items():
        content = (HERE.parent / source).read_bytes()
        json.loads(content)
        (HERE / name).write_bytes(content)
