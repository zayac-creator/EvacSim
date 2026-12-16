"""Run in the isolated local IfcOpenShell environment, outside Blender."""

import json
import sys
import ifcopenshell
import ifcopenshell.geom
import ifcopenshell.util.element


def convert(source, output):
    model = ifcopenshell.open(source)
    settings = ifcopenshell.geom.settings()
    settings.set(settings.USE_WORLD_COORDS, True)
    accepted = (
        "IfcWall",
        "IfcSlab",
        "IfcDoor",
        "IfcWindow",
        "IfcColumn",
        "IfcBeam",
        "IfcRoof",
        "IfcStair",
        "IfcStairFlight",
        "IfcRailing",
        "IfcRamp",
        "IfcRampFlight",
        "IfcCurtainWall",
        "IfcFurnishingElement",
        "IfcPlate",
        "IfcMember",
        "IfcBuildingElementProxy",
    )
    errors = []
    with open(output, "w", encoding="utf-8") as file:
        for obj in model.by_type("IfcElement"):
            kind = next((cls for cls in accepted if obj.is_a(cls)), None)
            if not kind or not obj.Representation:
                continue
            try:
                shape = ifcopenshell.geom.create_shape(settings, obj)
                if not shape.geometry.faces:
                    continue
                level = ifcopenshell.util.element.get_container(obj)
                record = dict(
                    type=obj.is_a(),
                    kind=kind,
                    name=obj.Name or kind,
                    id=obj.GlobalId,
                    level=(level.Name if level else None) or "IFC",
                    verts=shape.geometry.verts,
                    faces=shape.geometry.faces,
                )
                file.write(json.dumps(record, allow_nan=False) + "\n")
            except Exception:
                errors.append(obj.GlobalId)
    print(json.dumps(errors))


if __name__ == "__main__":
    convert(*sys.argv[1:])
