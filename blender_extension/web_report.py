"""Self-contained comparison viewer. No network requests or external scripts."""

import json
import math
from pathlib import Path
import bpy
from bpy_extras.io_utils import ExportHelper
from . import audit


def clean(value):
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


class Web(bpy.types.Operator, ExportHelper):
    bl_idname = "evacplan.web"
    bl_label = "Сравнение в браузере · HTML"
    filename_ext = ".html"

    def execute(self, context):
        from . import _walkthroughs

        key = context.scene.as_pointer()
        run = audit.runs.get(key)
        if run:
            data = {k: run[k] for k in ("before", "after", "changes", "stats", "fires") if k in run}
            data["n"] = run["plan"]["n"]
            data["doors"] = run["plan"]["batch"]["doors"]
        elif key in _walkthroughs:
            data = dict(before=audit.snapshot(context))
        else:
            self.report({"ERROR"}, "Сначала запустите эвакуацию")
            return {"CANCELLED"}
        try:
            payload = json.dumps(
                clean(data), ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ).replace("<", "\\u003c")
            page = Path(__file__).with_name("replay.html").read_text(encoding="utf-8")
            Path(bpy.path.abspath(self.filepath)).write_text(
                page.replace("__PAYLOAD__", payload), encoding="utf-8"
            )
        except (ValueError, TypeError, OSError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}
